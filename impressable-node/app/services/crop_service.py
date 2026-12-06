"""
CropService — extract ROI crops and persist them via ArtifactStore.

Centralises all crop-extraction geometry so that:
  - The pipeline and the replay/export tools use identical crop geometry.
  - Crops are stored as artifacts with a stable artifact_id so they can
    be referenced by DetectorRecord.crop_artifact_id and FamilyResult.crop_artifact_id.

Usage in the pipeline:

    from app.services.crop_service import get_crop_service

    crop_svc = get_crop_service()
    crop_img, ref = crop_svc.extract_and_persist(full_image, bbox)
    # ref.artifact_id  →  store in DetectorRecord.crop_artifact_id

Usage in training export:

    store = get_artifact_store()
    crop_svc = get_crop_service()

    for fr in store.list_typed_records(FamilyResult, job_id):
        if not fr.accepted:
            continue
        crop_bytes = store.get_blob(fr.crop_artifact_id)
        # write crop_bytes + label to training dataset

Context padding contract
------------------------
All crops include `context_ratio` padding beyond the defect bbox on each
side.  The adjusted_bbox returned by extract_only() is in crop-local coords
(origin at the crop's top-left corner).  This matches ROIExtractor.extract_roi_crop()
in premium_pipeline.py — both use the same padding formula.
"""

from __future__ import annotations

import io
import logging
from typing import Optional, Tuple

from PIL import Image

from app.services.artifact_store import ArtifactRef, ArtifactStore, get_artifact_store

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# CropService
# ---------------------------------------------------------------------------


class CropService:
    """Extracts ROI crops from images and persists them as ArtifactStore blobs."""

    # Context padding: 30 % of defect bbox per side (matches M2F_CROP_CONTEXT_RATIO)
    DEFAULT_CONTEXT_RATIO: float = 0.3
    MIN_CROP_PX: int = 64
    JPEG_QUALITY: int = 90

    def __init__(self, store: Optional[ArtifactStore] = None) -> None:
        self._store = store or get_artifact_store()

    # ── Public API ───────────────────────────────────────────────────────────

    def extract_and_persist(
        self,
        image: Image.Image,
        bbox: list,  # [x, y, w, h] absolute pixels
        artifact_id: Optional[str] = None,
        context_ratio: float = DEFAULT_CONTEXT_RATIO,
        min_crop_px: int = MIN_CROP_PX,
    ) -> Tuple[Image.Image, ArtifactRef]:
        """Extract an ROI crop and immediately persist it as a blob.

        Returns (crop_image, artifact_ref).

        The caller should store ref.artifact_id in the DetectorRecord or
        FamilyResult so the crop can be retrieved later for replay or
        training export.
        """
        crop, _adj_bbox = self._extract(image, bbox, context_ratio, min_crop_px)
        ref = self._persist(crop, artifact_id)
        return crop, ref

    def extract_only(
        self,
        image: Image.Image,
        bbox: list,  # [x, y, w, h]
        context_ratio: float = DEFAULT_CONTEXT_RATIO,
        min_crop_px: int = MIN_CROP_PX,
    ) -> Tuple[Image.Image, list]:
        """Extract crop without persisting.  Returns (crop, adjusted_bbox).

        adjusted_bbox is in crop-local coordinates (origin at crop top-left).
        """
        return self._extract(image, bbox, context_ratio, min_crop_px)

    def persist_existing(
        self,
        crop: Image.Image,
        artifact_id: Optional[str] = None,
    ) -> ArtifactRef:
        """Persist an already-extracted crop image.

        Use when the crop was produced by a different code path (e.g.
        ROIExtractor.extract_roi_crop) and you want to store it without
        re-extracting.
        """
        return self._persist(crop, artifact_id)

    # ── Internal helpers ─────────────────────────────────────────────────────

    def _extract(
        self,
        image: Image.Image,
        bbox: list,
        context_ratio: float,
        min_crop_px: int,
    ) -> Tuple[Image.Image, list]:
        """Compute padded crop geometry and extract.

        Mirrors the geometry in ROIExtractor.extract_roi_crop() in
        premium_pipeline.py exactly so that crops are identical.
        """
        img_w, img_h = image.size
        x, y, w, h = bbox

        pad_x = max(w * context_ratio, min_crop_px / 2)
        pad_y = max(h * context_ratio, min_crop_px / 2)

        x1 = max(0, int(x - pad_x))
        y1 = max(0, int(y - pad_y))
        x2 = min(img_w, int(x + w + pad_x))
        y2 = min(img_h, int(y + h + pad_y))

        # Enforce minimum crop size
        if (x2 - x1) < min_crop_px:
            cx = (x1 + x2) // 2
            x1 = max(0, cx - min_crop_px // 2)
            x2 = min(img_w, cx + min_crop_px // 2)
        if (y2 - y1) < min_crop_px:
            cy = (y1 + y2) // 2
            y1 = max(0, cy - min_crop_px // 2)
            y2 = min(img_h, cy + min_crop_px // 2)

        crop = image.crop((x1, y1, x2, y2))
        # Return bbox adjusted to crop-local coords
        adj_bbox = [x - x1, y - y1, w, h]
        return crop, adj_bbox

    def _persist(
        self,
        crop: Image.Image,
        artifact_id: Optional[str],
    ) -> ArtifactRef:
        buf = io.BytesIO()
        crop = crop.convert("RGB")  # ensure no alpha channel
        crop.save(buf, format="JPEG", quality=self.JPEG_QUALITY)
        buf.seek(0)
        return self._store.put_blob(
            buf.read(),
            artifact_id=artifact_id,
            content_type="image/jpeg",
        )


# ---------------------------------------------------------------------------
# Singleton factory (matches get_artifact_store() pattern)
# ---------------------------------------------------------------------------

_crop_service_instance: Optional[CropService] = None


def get_crop_service(store: Optional[ArtifactStore] = None) -> CropService:
    """Return the process-global CropService, creating it on first call."""
    global _crop_service_instance
    if _crop_service_instance is None or store is not None:
        _crop_service_instance = CropService(store)
    return _crop_service_instance
