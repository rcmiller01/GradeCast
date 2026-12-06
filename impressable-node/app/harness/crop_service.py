"""
Harness-level CropService — in-memory crop extraction for the detection pipeline.

Provides a lightweight, dependency-free crop store that:
  - Extracts padded ROI crops from full images
  - Registers each crop under a stable key for downstream challenger/severity stages
  - Works without ArtifactStore (no disk I/O, suitable for unit tests)

``CropArtifact``
    Holds the cropped PIL image, its registration key, original image dimensions,
    and the context ratio used so later stages can reason about crop geometry.

``CropService``
    In-memory dict-backed service.  ``extract()`` extracts and registers in one call.
    ``get(key)`` retrieves a previously registered artifact.

``CropVariant``
    Named constants for context-ratio presets used by lane families.
"""

from __future__ import annotations

import hashlib
import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from PIL import Image

from app.models.premium import ViewSlot
from app.harness.proposal_native_tile import extract_proposal_native_tile


# ---------------------------------------------------------------------------
# CropVariant — context-ratio presets
# ---------------------------------------------------------------------------

class CropVariant:
    """Named context-ratio presets for ROI crop extraction.

    ``STANDARD`` (0.30) — used by most defect families.
    ``WIDE``     (0.50) — used by spine and corner lanes for full-extent context.
    ``FOXING``   (0.50) — wider context for foxing audit mode.
    """
    STANDARD = "standard"
    WIDE     = "wide"
    FOXING   = "foxing"


_VARIANT_CONTEXT: Dict[str, float] = {
    CropVariant.STANDARD: 0.30,
    CropVariant.WIDE:     0.50,
    CropVariant.FOXING:   0.50,
}

_MIN_CROP_PX: int = 64
_RUN_CROP_KEYS: ContextVar[Optional[List[str]]] = ContextVar(
    "harness_run_crop_keys",
    default=None,
)


# ---------------------------------------------------------------------------
# CropArtifact — immutable crop result
# ---------------------------------------------------------------------------

@dataclass
class CropArtifact:
    """A registered ROI crop with its metadata.

    Attributes:
        key:           Unique registration key for retrieval via ``CropService.get()``.
        image:         Cropped PIL image with context padding.
        image_width:   Original (full) image width in pixels.
        image_height:  Original (full) image height in pixels.
        crop_xyxy:     Crop bounds in original full-image coordinates.
        context_ratio: Padding ratio used when extracting the crop.
        view:          Which view slot this crop came from.
    """
    key: str
    image: Image.Image
    image_width: int
    image_height: int
    crop_xyxy: List[float]
    context_ratio: float
    view: ViewSlot = ViewSlot.FRONT_FLAT
    native_tile_geometry: Optional[Dict[str, Any]] = None

    def content_sha256(self) -> str:
        """Pixel-level content hash of the crop image.

        Hashes mode + size + raw pixel bytes, so identity is independent of
        any later encode step (JPEG wire encoding, file format). Two crops
        with the same hash rendered from the same pipeline are the same
        packet; replays can verify identity instead of eyeballing RMS
        diffs. Cached after first computation.
        """
        cached = getattr(self, "_content_sha256", None)
        if cached:
            return cached
        img = self.image
        digest = hashlib.sha256()
        digest.update(img.mode.encode("ascii"))
        digest.update(f"{img.width}x{img.height}".encode("ascii"))
        digest.update(img.tobytes())
        value = digest.hexdigest()
        object.__setattr__(self, "_content_sha256", value)
        return value


# ---------------------------------------------------------------------------
# Low-level extract helper (also exported for direct use in tests)
# ---------------------------------------------------------------------------

def _roi_crop_bounds(
    image: Image.Image,
    bbox: List[float],
    context_ratio: float = 0.30,
    min_crop_px: int = _MIN_CROP_PX,
) -> List[int]:
    """Return padded crop bounds [x1, y1, x2, y2] for *bbox*."""
    img_w, img_h = image.size
    x, y, w, h = bbox

    pad_x = max(w * context_ratio, min_crop_px / 2)
    pad_y = max(h * context_ratio, min_crop_px / 2)

    x1 = max(0, int(x - pad_x))
    y1 = max(0, int(y - pad_y))
    x2 = min(img_w, int(x + w + pad_x))
    y2 = min(img_h, int(y + h + pad_y))

    # Enforce minimum crop size by expanding from center
    if (x2 - x1) < min_crop_px:
        cx = (x1 + x2) // 2
        x1 = max(0, cx - min_crop_px // 2)
        x2 = min(img_w, x1 + min_crop_px)
    if (y2 - y1) < min_crop_px:
        cy = (y1 + y2) // 2
        y1 = max(0, cy - min_crop_px // 2)
        y2 = min(img_h, y1 + min_crop_px)

    return [x1, y1, x2, y2]


def _extract_roi_crop(
    image: Image.Image,
    bbox: List[float],
    context_ratio: float = 0.30,
    min_crop_px: int = _MIN_CROP_PX,
) -> Image.Image:
    """Extract a padded ROI crop from *image* around *bbox*.

    Args:
        image:         Full PIL image.
        bbox:          [x, y, w, h] in absolute pixels (COCO format).
        context_ratio: Fraction of bbox side-length added as padding.
        min_crop_px:   Minimum crop dimension (enforced by expansion from center).

    Returns:
        Cropped PIL image.  Never raises; clamps to image bounds.
    """
    x1, y1, x2, y2 = _roi_crop_bounds(
        image,
        bbox,
        context_ratio=context_ratio,
        min_crop_px=min_crop_px,
    )
    return image.crop((x1, y1, x2, y2))


# ---------------------------------------------------------------------------
# CropService — in-memory crop store
# ---------------------------------------------------------------------------

class CropService:
    """Extract and register ROI crops for harness pipeline stages.

    Crops are stored in an in-memory dict keyed by a short UUID hex.
    The service is intentionally lightweight — it never touches disk or
    ArtifactStore so it works in unit tests without FastAPI setup.

    Usage::

        svc = CropService()
        art = svc.extract(full_image, [x, y, w, h], ViewSlot.FRONT_FLAT)
        # art.key is stable for the lifetime of this CropService instance
        later = svc.get(art.key)   # identical object
    """

    def __init__(self) -> None:
        self._store: Dict[str, CropArtifact] = {}

    # ── Public API ───────────────────────────────────────────────────────────

    def extract(
        self,
        image: Image.Image,
        bbox: List[float],
        view: ViewSlot,
        variant: str = CropVariant.STANDARD,
    ) -> CropArtifact:
        """Extract a crop, register it, and return the ``CropArtifact``.

        Args:
            image:   Full PIL image.
            bbox:    [x, y, w, h] absolute pixels (COCO format).
            view:    Which view slot the image comes from.
            variant: ``CropVariant`` constant selecting the context ratio.

        Returns:
            Registered ``CropArtifact`` with a unique key.
        """
        context_ratio = _VARIANT_CONTEXT.get(variant, _VARIANT_CONTEXT[CropVariant.STANDARD])
        img_w, img_h = image.size
        crop_xyxy = _roi_crop_bounds(image, bbox, context_ratio=context_ratio)
        crop_img = image.crop(tuple(crop_xyxy))
        key = uuid.uuid4().hex[:12]
        artifact = CropArtifact(
            key=key,
            image=crop_img,
            image_width=img_w,
            image_height=img_h,
            crop_xyxy=[float(value) for value in crop_xyxy],
            context_ratio=context_ratio,
            view=view,
        )
        self._store[key] = artifact
        tracked_keys = _RUN_CROP_KEYS.get()
        if tracked_keys is not None:
            tracked_keys.append(key)
        return artifact

    def extract_many(
        self,
        image: Image.Image,
        bboxes: List[List[float]],
        view: ViewSlot,
        variant: str = CropVariant.STANDARD,
    ) -> List[CropArtifact]:
        """Extract and register multiple crops at once."""
        return [self.extract(image, bbox, view, variant=variant) for bbox in bboxes]

    def extract_native_tile(
        self,
        image: Image.Image,
        bbox: List[float],
        view: ViewSlot,
    ) -> CropArtifact:
        """Extract the resolver's proposal-anchored 384px native source tile.

        This calls the same source-pixel utility packaged with resolver
        training, preventing train/serve geometry or padding skew. It does not
        activate a resolver or alter the existing default ROI crop path.
        """

        tile, geometry = extract_proposal_native_tile(image, bbox)
        key = uuid.uuid4().hex[:12]
        artifact = CropArtifact(
            key=key,
            image=tile,
            image_width=image.width,
            image_height=image.height,
            crop_xyxy=[float(value) for value in geometry["requested_xyxy_pixels"]],
            context_ratio=0.0,
            view=view,
            native_tile_geometry=geometry,
        )
        self._store[key] = artifact
        tracked_keys = _RUN_CROP_KEYS.get()
        if tracked_keys is not None:
            tracked_keys.append(key)
        return artifact

    def get(self, key: str) -> Optional[CropArtifact]:
        """Retrieve a previously registered crop by key.  Returns ``None`` if absent."""
        return self._store.get(key)

    def register_image(
        self,
        image: Image.Image,
        view: ViewSlot,
        *,
        image_width: Optional[int] = None,
        image_height: Optional[int] = None,
        crop_xyxy: Optional[List[float]] = None,
        context_ratio: float = 0.0,
    ) -> CropArtifact:
        """Register an already-built visual packet as a ``CropArtifact``.

        Production judge packets sometimes use generated reviewer sheets rather
        than a raw ROI crop.  The full-image dimensions remain the comic image
        dimensions so bbox normalization continues to describe the original
        cover, not the generated sheet canvas.
        """
        sheet_w, sheet_h = image.size
        key = uuid.uuid4().hex[:12]
        artifact = CropArtifact(
            key=key,
            image=image,
            image_width=int(image_width or sheet_w),
            image_height=int(image_height or sheet_h),
            crop_xyxy=[
                float(value)
                for value in (crop_xyxy or [0.0, 0.0, float(sheet_w), float(sheet_h)])
            ],
            context_ratio=float(context_ratio),
            view=view,
        )
        self._store[key] = artifact
        tracked_keys = _RUN_CROP_KEYS.get()
        if tracked_keys is not None:
            tracked_keys.append(key)
        return artifact

    def clear(self) -> None:
        """Remove all registered crops."""
        self._store.clear()

    def discard_many(self, keys: List[str]) -> None:
        """Remove the requested crop keys without disturbing other runs."""
        for key in set(keys):
            self._store.pop(key, None)

    def begin_run_tracking(self) -> Token[Optional[List[str]]]:
        """Track crop keys created by the current ContextVar task/run."""
        return _RUN_CROP_KEYS.set([])

    def finish_run_tracking(self, token: Token[Optional[List[str]]]) -> None:
        """Delete run-local crops and restore the previous tracking context."""
        tracked_keys = _RUN_CROP_KEYS.get() or []
        self.discard_many(tracked_keys)
        _RUN_CROP_KEYS.reset(token)

    def __len__(self) -> int:
        return len(self._store)
