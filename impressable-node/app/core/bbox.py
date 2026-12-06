"""Bounding box conversion helpers.

Phase 1 requires standardizing how we move between model coordinate
spaces (e.g., 0-640 or 0-1000 grids) and normalized coordinates (0-1).
These helpers provide clamp-aware conversions that can be shared by the
inference pipeline, annotation storage, and future ROI utilities.
"""

from __future__ import annotations

from typing import Iterable, Sequence

BBox = tuple[float, float, float, float]

VIRTUAL_CANVAS_SIZE: float = 1000.0


def sanitize_virtual_bbox(
    bbox: Sequence[float], size: float = VIRTUAL_CANVAS_SIZE
) -> BBox:
    x1, y1, x2, y2 = _ensure_bbox(bbox)
    x1 = _clamp(float(x1), 0.0, size)
    y1 = _clamp(float(y1), 0.0, size)
    x2 = _clamp(float(x2), 0.0, size)
    y2 = _clamp(float(y2), 0.0, size)

    # enforce ordering again after clamp in case clamp inverted them? (unlikely but safe)
    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1

    # integers per contract (still typed float for Pydantic compatibility)
    return (round(x1), round(y1), round(x2), round(y2))


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))


def _ensure_bbox(bbox: Sequence[float]) -> BBox:
    if len(bbox) != 4:
        raise ValueError("bbox must contain exactly four coordinates")
    x1, y1, x2, y2 = bbox
    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1
    return (float(x1), float(y1), float(x2), float(y2))


def _validate_dimensions(width: float, height: float) -> None:
    if width <= 0 or height <= 0:
        raise ValueError("width and height must be positive")


def bbox_to_normalized(
    bbox: Sequence[float],
    width: float,
    height: float,
    clamp: bool = True,
) -> BBox:
    """Normalize an absolute/model-space bbox into 0-1 coordinates."""

    _validate_dimensions(width, height)
    x1, y1, x2, y2 = _ensure_bbox(bbox)
    coords = (
        x1 / width,
        y1 / height,
        x2 / width,
        y2 / height,
    )
    if clamp:
        coords = tuple(_clamp(v, 0.0, 1.0) for v in coords)
    return coords


def bbox_from_normalized(
    normalized: Sequence[float],
    width: float,
    height: float,
    clamp: bool = True,
) -> BBox:
    """Convert a normalized bbox back into absolute/model coordinates."""

    _validate_dimensions(width, height)
    x1, y1, x2, y2 = _ensure_bbox(normalized)
    if clamp:
        x1, y1, x2, y2 = (_clamp(v, 0.0, 1.0) for v in (x1, y1, x2, y2))
    coords = (
        x1 * width,
        y1 * height,
        x2 * width,
        y2 * height,
    )
    return coords


def model_bbox_to_normalized(
    bbox: Sequence[float],
    model_width: float,
    model_height: float,
) -> BBox:
    """Convenience wrapper for model coordinate grids (e.g., 640 or 1000)."""

    return bbox_to_normalized(bbox, model_width, model_height)


def normalized_bbox_to_model(
    normalized: Sequence[float],
    model_width: float,
    model_height: float,
) -> BBox:
    """Convert normalized coordinates back into a model grid."""

    return bbox_from_normalized(normalized, model_width, model_height)


def normalized_to_canvas(
    normalized: Sequence[float],
    canvas_width: float,
    canvas_height: float,
) -> BBox:
    """Map normalized coordinates to an arbitrary canvas dimension."""

    return bbox_from_normalized(normalized, canvas_width, canvas_height)


def canvas_to_normalized(
    canvas_bbox: Sequence[float],
    canvas_width: float,
    canvas_height: float,
) -> BBox:
    """Normalize a bbox from canvas/pixel space."""

    return bbox_to_normalized(canvas_bbox, canvas_width, canvas_height)
