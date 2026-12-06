"""Feature-flagged slab intake detection and label crop capture."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Protocol

from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from app.core.config import settings
from app.models.premium import SlabMetadata, SlabMetadataSource, SlabService
from app.services.slab_cert_lookup import (
    CGCCertLookupClient,
    CertLookupClient,
    InvalidCertNumber,
    validate_numeric_cert,
)
from app.services.slab_metadata import (
    apply_cert_lookup_result,
    cert_lookup_skip_metadata,
    merge_slab_metadata,
    resolve_slab_metadata,
    slab_metadata_from_mapping,
)
from app.services.slab_book_window import SlabBookWindowCrop, SlabBookWindowCropper
from app.services.slab_ocr import (
    SlabOCRProvider,
    get_default_slab_ocr_provider,
    slab_metadata_from_ocr,
)

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SLAB_LABEL_DETECTOR_PATH = (
    _REPO_ROOT / "models" / "slab_label_fields_v2" / "best.pt"
)

SLAB_LABEL_FIELD_NAMES = [
    "cert_no",
    "grade",
    "title_1",
    "title_2",
    "publisher",
    "issue_no",
    "issue_date",
    "header",
    "cgc_front",
    "cgc_back",
    "cbcs_front",
    "cbcs_back",
    "pgx_front",
    "pgx_back",
]
_SERVICE_CLASS_TO_SLAB_SERVICE = {
    "cgc_front": "cgc",
    "cgc_back": "cgc",
    "cbcs_front": "cbcs",
    "cbcs_back": "cbcs",
    "pgx_front": "pgx",
    "pgx_back": "pgx",
}
_SLAB_CLASS_NAMES = set(_SERVICE_CLASS_TO_SLAB_SERVICE)
_MIN_LABEL_FIELDS_FOR_SLAB = 3


class SlabLabelFieldDetection(BaseModel):
    field_name: str
    bbox_xyxy: list[float] = Field(..., min_length=4, max_length=4)
    confidence: float = Field(0.0, ge=0.0, le=1.0)


@dataclass(frozen=True)
class SlabIntakeResult:
    """Per-view slab intake output, including phase-2 window evidence."""

    metadata: Optional[SlabMetadata]
    detections: list[SlabLabelFieldDetection]
    book_window: Optional[SlabBookWindowCrop] = None
    label_crop_paths: dict[str, str] | None = None


class SlabLabelFieldDetector(Protocol):
    def detect(self, image_path: str | Path) -> list[SlabLabelFieldDetection]:
        ...


class NullSlabLabelFieldDetector:
    def detect(self, image_path: str | Path) -> list[SlabLabelFieldDetection]:
        return []


class UltralyticsSlabLabelFieldDetector:
    """YOLO label-field detector loaded lazily from local weights."""

    def __init__(
        self,
        *,
        weights_path: str | Path | None = None,
        conf: float = 0.25,
    ) -> None:
        self.weights_path = Path(
            weights_path
            or os.getenv("SLAB_LABEL_DETECTOR_PATH")
            or DEFAULT_SLAB_LABEL_DETECTOR_PATH
        )
        self.conf = conf
        self._model: Any = None

    def detect(self, image_path: str | Path) -> list[SlabLabelFieldDetection]:
        if not self.weights_path.exists():
            logger.info("Slab label detector weights not found: %s", self.weights_path)
            return []
        try:
            from ultralytics import YOLO
        except Exception as exc:
            logger.warning("Ultralytics unavailable for slab intake: %s", exc)
            return []
        if self._model is None:
            self._model = YOLO(str(self.weights_path))
        results = self._model.predict(
            source=str(image_path),
            imgsz=640,
            conf=self.conf,
            verbose=False,
            device="cpu",
        )
        detections: list[SlabLabelFieldDetection] = []
        if not results:
            return detections
        result = results[0]
        names = getattr(result, "names", None) or {
            idx: name for idx, name in enumerate(SLAB_LABEL_FIELD_NAMES)
        }
        boxes = getattr(result, "boxes", None)
        if boxes is None:
            return detections
        for box in boxes:
            cls_id = int(box.cls[0].item())
            field_name = str(names.get(cls_id, cls_id))
            xyxy = [float(value) for value in box.xyxy[0].tolist()]
            confidence = float(box.conf[0].item())
            detections.append(
                SlabLabelFieldDetection(
                    field_name=field_name,
                    bbox_xyxy=xyxy,
                    confidence=confidence,
                )
            )
        return detections


class SlabIntakeService:
    """Runs slab detection at upload time when `SLAB_INTAKE_ENABLED` is on."""

    def __init__(
        self,
        *,
        detector: Optional[SlabLabelFieldDetector] = None,
        ocr_provider: Optional[SlabOCRProvider] = None,
        book_window_cropper: Optional[SlabBookWindowCropper] = None,
        cert_lookup_client: Optional[CertLookupClient] = None,
    ) -> None:
        self.detector = detector or UltralyticsSlabLabelFieldDetector()
        self.ocr_provider = ocr_provider or get_default_slab_ocr_provider()
        self.book_window_cropper = book_window_cropper or SlabBookWindowCropper()
        self.cert_lookup_client = cert_lookup_client

    async def process_view(
        self,
        *,
        image_path: str | Path,
        output_dir: str | Path,
        filename: str,
        user_metadata: Mapping[str, Any] | SlabMetadata | None = None,
    ) -> Optional[SlabMetadata]:
        """Backward-compatible label/metadata-only slab intake surface."""
        result = await self.process_view_with_book_window(
            image_path=image_path,
            output_dir=output_dir,
            filename=filename,
            user_metadata=user_metadata,
        )
        return result.metadata

    async def process_view_with_book_window(
        self,
        *,
        image_path: str | Path,
        output_dir: str | Path,
        filename: str,
        user_metadata: Mapping[str, Any] | SlabMetadata | None = None,
        book_window_output_path: str | Path | None = None,
        confirmed_slab: bool = False,
        metadata_override: Mapping[str, Any] | SlabMetadata | None = None,
        run_ocr: bool = True,
    ) -> SlabIntakeResult:
        """Capture slab metadata and, when requested, persist a book crop.

        ``confirmed_slab`` is the unified-intake/session routing decision.  It
        allows partial back-label anchors to reach geometry without asking the
        label localizer to classify the view.  ``metadata_override`` carries a
        front-authoritative VLM read so this method can localize/crop without a
        second OCR call.
        """
        detections = self.detector.detect(image_path)
        if not confirmed_slab and not _is_slab_view(detections):
            return SlabIntakeResult(metadata=None, detections=detections)

        crop_paths = crop_label_fields(
            image_path=image_path,
            detections=detections,
            output_dir=output_dir,
        )
        detected_service = _service_from_detections(detections)
        detector_confidence = max((d.confidence for d in detections), default=0.0)

        if run_ocr:
            ocr_result = await self.ocr_provider.read_label_fields(crop_paths)
            ocr_metadata = slab_metadata_from_ocr(ocr_result, crop_paths=crop_paths)
            detector_metadata = slab_metadata_from_mapping(
                {
                    "is_slabbed": True,
                    "slab_service": detected_service,
                    "label_confidence": detector_confidence,
                    "label_crop_paths": crop_paths,
                },
                source=SlabMetadataSource.LABEL_OCR,
            )
            label_metadata = merge_slab_metadata(detector_metadata, ocr_metadata)
            if label_metadata and detected_service:
                label_metadata.slab_service = SlabService(detected_service)
            metadata = resolve_slab_metadata(
                label_ocr=label_metadata,
                filename=filename,
                user=user_metadata,
            )
        else:
            metadata = slab_metadata_from_mapping(
                metadata_override,
                source=SlabMetadataSource.LABEL_OCR,
            )
            if metadata is not None:
                metadata = metadata.model_copy(deep=True)
                if metadata.slab_service is None and detected_service:
                    metadata.slab_service = SlabService(detected_service)
                metadata.label_crop_paths.update(crop_paths)
                if metadata.label_confidence is None:
                    metadata.label_confidence = detector_confidence
                else:
                    metadata.label_confidence = max(
                        metadata.label_confidence,
                        detector_confidence,
                    )
        if metadata is not None:
            metadata = await self._maybe_apply_cert_lookup(metadata)
        book_window = None
        if book_window_output_path is not None:
            book_window = await _crop_book_window(
                self.book_window_cropper,
                image_path=image_path,
                detections=detections,
                output_path=book_window_output_path,
            )
        return SlabIntakeResult(
            metadata=metadata,
            detections=detections,
            book_window=book_window,
            label_crop_paths=crop_paths,
        )

    async def _maybe_apply_cert_lookup(self, metadata: SlabMetadata) -> SlabMetadata:
        if not slab_cert_lookup_enabled():
            return metadata
        if metadata.slab_service != SlabService.CGC:
            return cert_lookup_skip_metadata(metadata, status="skipped_non_cgc")
        if not metadata.cert_no:
            return cert_lookup_skip_metadata(metadata, status="skipped_no_valid_cert")
        try:
            cert_no = validate_numeric_cert(metadata.cert_no)
        except InvalidCertNumber as exc:
            return cert_lookup_skip_metadata(
                metadata,
                status="skipped_no_valid_cert",
                error=str(exc),
            )

        client = self.cert_lookup_client or CGCCertLookupClient()
        try:
            result = await client.lookup(cert_no)
        except Exception as exc:
            logger.info("CGC cert lookup failed for %s: %s", cert_no, exc)
            return cert_lookup_skip_metadata(
                metadata,
                status="error",
                error=f"{type(exc).__name__}: {exc}",
            )
        return apply_cert_lookup_result(metadata, result)


def slab_intake_enabled() -> bool:
    return os.getenv("SLAB_INTAKE_ENABLED", "0").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def slab_cert_lookup_enabled() -> bool:
    value = os.getenv("SLAB_CERT_LOOKUP_ENABLED")
    if value is None:
        value = getattr(settings, "SLAB_CERT_LOOKUP_ENABLED", False)
    if isinstance(value, bool):
        return value
    return str(value).lower() in {"1", "true", "yes", "on"}


async def _crop_book_window(
    cropper: SlabBookWindowCropper,
    *,
    image_path: str | Path,
    detections: list[SlabLabelFieldDetection],
    output_path: str | Path,
) -> SlabBookWindowCrop:
    """Keep CPU/OpenCV geometry work off the async request path."""
    import asyncio

    return await asyncio.to_thread(
        cropper.crop,
        image_path=image_path,
        label_detections=detections,
        output_path=output_path,
    )


def crop_label_fields(
    *,
    image_path: str | Path,
    detections: list[SlabLabelFieldDetection],
    output_dir: str | Path,
) -> dict[str, str]:
    """Crop best detection per label field for OCR/audit display."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    best_by_field: dict[str, SlabLabelFieldDetection] = {}
    for detection in detections:
        current = best_by_field.get(detection.field_name)
        if current is None or detection.confidence > current.confidence:
            best_by_field[detection.field_name] = detection

    crop_paths: dict[str, str] = {}
    with Image.open(image_path) as src:
        image = ImageOps.exif_transpose(src).convert("RGB")
        width, height = image.size
        for field_name, detection in best_by_field.items():
            x1, y1, x2, y2 = _clamp_xyxy(detection.bbox_xyxy, width, height)
            if x2 <= x1 or y2 <= y1:
                continue
            crop = image.crop((x1, y1, x2, y2))
            crop_path = out_dir / f"{_safe_name(field_name)}.jpg"
            crop.save(crop_path, "JPEG", quality=95)
            crop_paths[field_name] = str(crop_path)
    return crop_paths


def _is_slab_view(detections: list[SlabLabelFieldDetection]) -> bool:
    if any(d.field_name in _SLAB_CLASS_NAMES for d in detections):
        return True
    label_fields = {
        d.field_name
        for d in detections
        if d.field_name not in _SLAB_CLASS_NAMES and d.confidence >= 0.20
    }
    return len(label_fields) >= _MIN_LABEL_FIELDS_FOR_SLAB


def _service_from_detections(detections: list[SlabLabelFieldDetection]) -> Optional[str]:
    service_detections = [
        detection
        for detection in detections
        if detection.field_name in _SERVICE_CLASS_TO_SLAB_SERVICE
    ]
    if not service_detections:
        return None
    best = max(service_detections, key=lambda detection: detection.confidence)
    return _SERVICE_CLASS_TO_SLAB_SERVICE[best.field_name]


def _clamp_xyxy(values: list[float], width: int, height: int) -> tuple[int, int, int, int]:
    x1, y1, x2, y2 = values[:4]
    return (
        max(0, min(width, int(round(x1)))),
        max(0, min(height, int(round(y1)))),
        max(0, min(width, int(round(x2)))),
        max(0, min(height, int(round(y2)))),
    )


def _safe_name(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in value)
