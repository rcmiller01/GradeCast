"""CPU-only RapidOCR and barcode evidence for raw comic covers.

The engine is deliberately lazy: importing this module never initializes
ONNX Runtime and never fetches model files. On first use, the exact RapidOCR
3.9.2 PP-OCR bundle is copied from the installed wheel when available (or
downloaded from RapidOCR's versioned ModelScope URLs), verified against the
published per-file SHA-256 values, and loaded from the repo-configured cache.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import os
import shutil
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

from PIL import Image, ImageOps

from app.core.config import settings
from app.services.ocr_providers import (
    BoundingBox,
    OCRRegion,
    OCRResult,
    classify_text_region,
)

RAPIDOCR_VERSION = "3.9.2"
ONNXRUNTIME_VERSION = "1.27.0"
ZXING_CPP_VERSION = "3.1.0"
TITLE_BAND_RATIO = 0.30
BOTTOM_BAND_RATIO = 0.35


@dataclass(frozen=True)
class _ModelSpec:
    filename: str
    url: str
    sha256: str


_MODEL_BASE = (
    "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/"
    f"v{RAPIDOCR_VERSION}/onnx"
)
MODEL_SPECS = (
    _ModelSpec(
        "PP-OCRv6_det_small.onnx",
        f"{_MODEL_BASE}/PP-OCRv6/det/PP-OCRv6_det_small.onnx",
        "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
    ),
    _ModelSpec(
        "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        f"{_MODEL_BASE}/PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
    ),
    _ModelSpec(
        "PP-OCRv6_rec_small.onnx",
        f"{_MODEL_BASE}/PP-OCRv6/rec/PP-OCRv6_rec_small.onnx",
        "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
    ),
)


@dataclass(frozen=True)
class BarcodeDecode:
    symbology: str
    digits: str
    source_crop: str


@dataclass(frozen=True)
class LocalCoverOCRRun:
    result: OCRResult
    engine_identity: str
    latency_ms: float
    barcode: Optional[BarcodeDecode]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _bundle_sha256(paths: Iterable[Path]) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths, key=lambda item: item.name):
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        digest.update(b"\0")
    return digest.hexdigest()


def _installed_model_path(filename: str) -> Optional[Path]:
    try:
        import rapidocr
    except ImportError:
        return None
    candidate = Path(rapidocr.__file__).resolve().parent / "models" / filename
    return candidate if candidate.is_file() else None


def _download_verified(spec: _ModelSpec, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{spec.filename}.", suffix=".download", dir=destination.parent
    )
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        packaged = _installed_model_path(spec.filename)
        if packaged is not None and _sha256(packaged) == spec.sha256:
            shutil.copyfile(packaged, temporary)
        else:
            with urllib.request.urlopen(spec.url, timeout=120) as response:
                with temporary.open("wb") as handle:
                    shutil.copyfileobj(response, handle, length=1024 * 1024)
        actual = _sha256(temporary)
        if actual != spec.sha256:
            raise RuntimeError(
                f"RapidOCR model hash mismatch for {spec.filename}: "
                f"expected {spec.sha256}, got {actual}"
            )
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def ensure_model_bundle(cache_dir: str | Path) -> tuple[dict[str, Path], str]:
    """Materialize and verify the exact model bundle, returning paths + hash."""
    cache = Path(cache_dir).expanduser().resolve()
    paths: dict[str, Path] = {}
    for spec in MODEL_SPECS:
        destination = cache / spec.filename
        if not destination.is_file() or _sha256(destination) != spec.sha256:
            _download_verified(spec, destination)
        actual = _sha256(destination)
        if actual != spec.sha256:
            raise RuntimeError(
                f"RapidOCR cached model hash mismatch for {spec.filename}: {actual}"
            )
        paths[spec.filename] = destination
    return paths, _bundle_sha256(paths.values())


def _package_version(name: str, expected: str) -> str:
    actual = importlib.metadata.version(name)
    if actual != expected:
        raise RuntimeError(f"{name} version must be {expected}, found {actual}")
    return actual


def _bounded(image: Image.Image, max_side: int) -> Image.Image:
    image = ImageOps.exif_transpose(image).convert("RGB")
    longest = max(image.size)
    if longest <= max_side:
        return image.copy()
    scale = max_side / float(longest)
    target = (
        max(1, int(round(image.width * scale))),
        max(1, int(round(image.height * scale))),
    )
    return image.resize(target, Image.Resampling.LANCZOS)


def _box_from_polygon(polygon: Any) -> tuple[float, float, float, float]:
    points = list(polygon) if polygon is not None else []
    if not points:
        return 0.0, 0.0, 0.0, 0.0
    xs = [float(point[0]) for point in points]
    ys = [float(point[1]) for point in points]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    return x0, y0, max(0.0, x1 - x0), max(0.0, y1 - y0)


class RapidOCRProvider:
    """Lazy, thread-safe RapidOCR cover reader bound to CPU ONNX Runtime."""

    def __init__(
        self,
        *,
        cache_dir: str | Path | None = None,
        max_side: int | None = None,
        engine: Any = None,
        engine_identity: str | None = None,
    ) -> None:
        self.cache_dir = Path(
            cache_dir or settings.INTAKE_IDENTITY_OCR_CACHE_DIR
        ).expanduser()
        self.max_side = max(320, int(max_side or settings.INTAKE_IDENTITY_OCR_MAX_SIDE))
        self._engine = engine
        self._engine_identity = engine_identity or (
            "mock" if engine is not None else ""
        )
        self._init_lock = threading.Lock()
        self._inference_lock = threading.Lock()

    def _get_engine(self) -> tuple[Any, str]:
        if self._engine is not None:
            return self._engine, self._engine_identity
        with self._init_lock:
            if self._engine is not None:
                return self._engine, self._engine_identity

            rapidocr_version = _package_version("rapidocr", RAPIDOCR_VERSION)
            onnxruntime_version = _package_version("onnxruntime", ONNXRUNTIME_VERSION)
            paths, bundle_sha = ensure_model_bundle(self.cache_dir)

            from rapidocr import RapidOCR

            params = {
                "Global.log_level": "error",
                "Global.model_root_dir": str(self.cache_dir.resolve()),
                "Global.max_side_len": self.max_side,
                "Det.model_path": str(paths["PP-OCRv6_det_small.onnx"]),
                "Cls.model_path": str(paths["ch_ppocr_mobile_v2.0_cls_mobile.onnx"]),
                "Rec.model_path": str(paths["PP-OCRv6_rec_small.onnx"]),
                "Det.limit_type": "max",
                "Det.limit_side_len": min(self.max_side, 960),
                "EngineConfig.onnxruntime.use_cuda": False,
                "EngineConfig.onnxruntime.use_dml": False,
                "EngineConfig.onnxruntime.use_cann": False,
                "EngineConfig.onnxruntime.use_coreml": False,
            }
            self._engine = RapidOCR(params=params)
            self._engine_identity = (
                f"rapidocr/{rapidocr_version}+onnxruntime/{onnxruntime_version};"
                f"models_sha256={bundle_sha}"
            )
        return self._engine, self._engine_identity

    def _read_pass(self, image: Image.Image, source_pass: str) -> list[OCRRegion]:
        engine, _ = self._get_engine()
        with self._inference_lock:
            output = engine(image)
        raw_texts = getattr(output, "txts", None)
        raw_boxes = getattr(output, "boxes", None)
        raw_scores = getattr(output, "scores", None)
        texts = list(raw_texts) if raw_texts is not None else []
        boxes = list(raw_boxes) if raw_boxes is not None else []
        scores = list(raw_scores) if raw_scores is not None else []
        regions: list[OCRRegion] = []
        for index, text_value in enumerate(texts):
            text = str(text_value).strip()
            if not text:
                continue
            x, y, width, height = _box_from_polygon(
                boxes[index] if index < len(boxes) else []
            )
            confidence = float(scores[index]) if index < len(scores) else 0.0
            regions.append(
                OCRRegion(
                    text=text,
                    bounding_box=BoundingBox(x=x, y=y, width=width, height=height),
                    normalized_bounding_box=BoundingBox(
                        x=max(0.0, min(1.0, x / max(1, image.width))),
                        y=max(0.0, min(1.0, y / max(1, image.height))),
                        width=max(0.0, min(1.0, width / max(1, image.width))),
                        height=max(0.0, min(1.0, height / max(1, image.height))),
                    ),
                    confidence=max(0.0, min(1.0, confidence)),
                    type=classify_text_region(text),
                    source_pass=source_pass,
                )
            )
        return regions

    @staticmethod
    def _decode_barcode(image: Image.Image) -> Optional[BarcodeDecode]:
        try:
            import numpy as np
            import zxingcpp

            _package_version("zxing-cpp", ZXING_CPP_VERSION)
            formats = zxingcpp.BarcodeFormat.EANUPC
            scans = (
                ("full_cover", image),
                (
                    "bottom_band",
                    image.crop(
                        (
                            0,
                            max(
                                0, int(round(image.height * (1.0 - BOTTOM_BAND_RATIO)))
                            ),
                            image.width,
                            image.height,
                        )
                    ),
                ),
            )
            for source, crop in scans:
                for decoded in zxingcpp.read_barcodes(
                    np.asarray(crop.convert("RGB")), formats=formats
                ):
                    digits = "".join(
                        character for character in decoded.text if character.isdigit()
                    )
                    if len(digits) not in {8, 12, 13, 14}:
                        continue
                    symbology = str(decoded.format).split(".")[-1]
                    return BarcodeDecode(symbology, digits, source)
        except Exception:
            # Barcode absence, decoder import trouble, and malformed symbols
            # are all non-fatal evidence misses by contract.
            return None
        return None

    def read_cover(self, image_path: str | Path) -> LocalCoverOCRRun:
        started = time.perf_counter()
        with Image.open(image_path) as source:
            full = _bounded(source, self.max_side)
        band_height = max(1, int(round(full.height * TITLE_BAND_RATIO)))
        title_band = full.crop((0, 0, full.width, band_height))

        regions = self._read_pass(full, "full_cover")
        regions.extend(self._read_pass(title_band, "title_band"))
        barcode = self._decode_barcode(full)
        _, identity = self._get_engine()
        latency_ms = (time.perf_counter() - started) * 1000.0
        confidences = [region.confidence for region in regions]
        result = OCRResult(
            full_text="\n".join(region.text for region in regions),
            regions=regions,
            confidence=(sum(confidences) / len(confidences)) if confidences else 0.0,
            engine=identity,
            latency_ms=latency_ms,
        )
        return LocalCoverOCRRun(result, identity, latency_ms, barcode)

    def read_bytes(self, image_bytes: bytes) -> OCRResult:
        started = time.perf_counter()
        import io

        with Image.open(io.BytesIO(image_bytes)) as source:
            image = _bounded(source, self.max_side)
        regions = self._read_pass(image, "full_cover")
        _, identity = self._get_engine()
        latency_ms = (time.perf_counter() - started) * 1000.0
        confidences = [region.confidence for region in regions]
        return OCRResult(
            full_text="\n".join(region.text for region in regions),
            regions=regions,
            confidence=(sum(confidences) / len(confidences)) if confidences else 0.0,
            engine=identity,
            latency_ms=latency_ms,
        )


_provider: Optional[RapidOCRProvider] = None
_provider_lock = threading.Lock()


def get_local_ocr_provider() -> RapidOCRProvider:
    global _provider
    if _provider is None:
        with _provider_lock:
            if _provider is None:
                _provider = RapidOCRProvider()
    return _provider


async def rapidocr_ocr(image_bytes: bytes) -> OCRResult:
    """One-pass RapidOCR dispatch used by ocr_providers.extract_text()."""
    return await asyncio.to_thread(get_local_ocr_provider().read_bytes, image_bytes)


async def extract_local_cover_ocr(
    image_path: str | Path,
    *,
    provider: RapidOCRProvider | None = None,
) -> LocalCoverOCRRun:
    """Run full-cover + title-band OCR and UPC/EAN decode off the event loop."""
    active = provider or get_local_ocr_provider()
    return await asyncio.to_thread(active.read_cover, image_path)


__all__ = [
    "BarcodeDecode",
    "LocalCoverOCRRun",
    "RapidOCRProvider",
    "ensure_model_bundle",
    "extract_local_cover_ocr",
    "get_local_ocr_provider",
    "rapidocr_ocr",
]
