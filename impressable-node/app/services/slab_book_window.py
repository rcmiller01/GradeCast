"""Geometry-first extraction of the comic window from a slab photograph."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from PIL import Image, ImageOps

from app.models.premium import SlabBookWindowEvidence

SLAB_BOOK_WINDOW_GEOMETRY_VERSION = "slab-book-window-v1"
_LABEL_BAND_ANCHOR_FIELDS = frozenset(
    {
        "cert_no",
        "grade",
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
    }
)


@dataclass(frozen=True)
class SlabBookWindowCrop:
    evidence: SlabBookWindowEvidence
    native_path: Optional[Path] = None


class SlabBookWindowCropper:
    """Remove slab label/case context before cover-defect inference.

    The label detector contributes only the already-localized metadata band.
    Window resolution itself is based on cover geometry; no label-detection
    confidence or defect-proposal confidence participates in this decision.
    """

    def crop(
        self,
        *,
        image_path: str | Path,
        label_detections: Sequence[Any],
        output_path: str | Path,
    ) -> SlabBookWindowCrop:
        source_path = Path(image_path)
        with Image.open(source_path) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")

        polygon, source, reason = _resolve_book_polygon(image, label_detections)
        if not polygon:
            return SlabBookWindowCrop(
                evidence=SlabBookWindowEvidence(
                    source_image_width=image.width,
                    source_image_height=image.height,
                    reason=reason,
                    geometry_version=SLAB_BOOK_WINDOW_GEOMETRY_VERSION,
                )
            )

        crop = _perspective_rectify(image, polygon)
        if crop is None:
            return SlabBookWindowCrop(
                evidence=SlabBookWindowEvidence(
                    source_image_width=image.width,
                    source_image_height=image.height,
                    polygon_xy=polygon,
                    source=source,
                    reason="book_window_perspective_rectification_failed",
                    geometry_version=SLAB_BOOK_WINDOW_GEOMETRY_VERSION,
                )
            )

        destination = Path(output_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        crop.save(destination, "JPEG", quality=95)
        return SlabBookWindowCrop(
            evidence=SlabBookWindowEvidence(
                state="resolved",
                source=source,
                polygon_xy=polygon,
                source_image_width=image.width,
                source_image_height=image.height,
                crop_width=crop.width,
                crop_height=crop.height,
                perspective_rectified=True,
                reason=reason,
                geometry_version=SLAB_BOOK_WINDOW_GEOMETRY_VERSION,
            ),
            native_path=destination,
        )


def _resolve_book_polygon(
    image: Image.Image,
    label_detections: Sequence[Any],
) -> tuple[list[list[float]], str, str]:
    label_bottom = _label_band_bottom(label_detections, image.size)
    dominant = _dominant_quadrilateral(image)
    if dominant and label_bottom is not None:
        if min(point[1] for point in dominant) >= label_bottom:
            return dominant, "dominant_cover_quadrilateral", "cover_quadrilateral_below_label_band"

    if label_bottom is None:
        return [], "none", "slab_label_band_anchor_unavailable"

    body_frame = _label_band_body_frame(image, label_bottom)
    if body_frame:
        return body_frame, "label_band_body_frame", "label_removed_body_geometry"

    return [], "none", "slab_book_window_geometry_unresolved"


def _label_band_bottom(
    detections: Sequence[Any],
    image_size: tuple[int, int],
) -> Optional[float]:
    height = float(image_size[1])
    extents: list[tuple[float, float]] = []
    for detection in detections:
        field_name, bbox = _field_name_and_bbox(detection)
        if field_name not in _LABEL_BAND_ANCHOR_FIELDS or len(bbox) < 4:
            continue
        try:
            top = float(bbox[1])
            bottom = float(bbox[3])
        except (TypeError, ValueError):
            continue
        if math.isfinite(top) and math.isfinite(bottom) and bottom > top:
            extents.append((max(0.0, min(height, bottom)), bottom - top))
    if not extents:
        return None
    bottom, field_height = max(extents, key=lambda item: item[0])
    # A detector field can end on the final text line rather than the label
    # edge. Extend by half of that same field's observed height before looking
    # for the first slab-body separator.
    return min(height, bottom + field_height / 2.0)


def _field_name_and_bbox(detection: Any) -> tuple[str, list[Any]]:
    if isinstance(detection, Mapping):
        return str(detection.get("field_name") or ""), list(
            detection.get("bbox_xyxy") or []
        )
    return str(getattr(detection, "field_name", "")), list(
        getattr(detection, "bbox_xyxy", []) or []
    )


def _dominant_quadrilateral(image: Image.Image) -> list[list[float]]:
    try:
        from app.services.cover_footprint import _dominant_image_quadrilateral
    except ImportError:
        return []
    polygon, _reason = _dominant_image_quadrilateral(image)
    return polygon


def _label_band_body_frame(
    image: Image.Image,
    label_bottom: float,
) -> list[list[float]]:
    """Find the label-free slab body when the cover contour is inseparable.

    This fallback deliberately starts beneath the localized label band and
    uses long slab-body lines only to bound the body. It is a non-label crop,
    not a claim that the resulting frame is a cover-tight contour.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []

    rgb = np.asarray(image.convert("RGB"))
    height, width = rgb.shape[:2]
    scale = min(1.0, 1600.0 / max(width, height))
    if scale < 1.0:
        work = cv2.resize(
            rgb,
            (max(1, round(width * scale)), max(1, round(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        work = rgb

    gray = cv2.cvtColor(work, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 40, 120)
    lines = cv2.HoughLinesP(
        edges,
        rho=1,
        theta=math.pi / 180.0,
        threshold=80,
        minLineLength=max(80, round(work.shape[1] * 0.12)),
        maxLineGap=30,
    )
    if lines is None:
        return []

    # OpenCV normally returns (N, 1, 4), but some builds/callers provide
    # (N, 4). Normalize both forms before unpacking so a NumPy scalar cannot
    # escape this fallback and make a detected slab look like a raw upload.
    try:
        line_segments = np.asarray(lines).reshape(-1, 4)
    except (TypeError, ValueError):
        return []

    label_y = label_bottom * scale
    center_x = work.shape[1] / 2.0
    horizontal: list[tuple[float, float, float, float]] = []
    vertical: list[tuple[float, float, float]] = []
    for raw_line in line_segments:
        try:
            x1, y1, x2, y2 = [float(value) for value in raw_line]
        except (TypeError, ValueError):
            continue
        if not all(math.isfinite(value) for value in (x1, y1, x2, y2)):
            continue
        dx = x2 - x1
        dy = y2 - y1
        length = math.hypot(dx, dy)
        if length <= 0.0:
            continue
        if abs(dy) <= abs(dx) * 0.12:
            left, right = sorted((x1, x2))
            y = (y1 + y2) / 2.0
            if y >= label_y and left <= center_x <= right:
                horizontal.append((right - left, y, left, right))
        elif abs(dx) <= abs(dy) * 0.12:
            top, bottom = sorted((y1, y2))
            x = (x1 + x2) / 2.0
            if bottom >= label_y:
                vertical.append((x, top, bottom))

    if len(horizontal) < 2 or len(vertical) < 2:
        return []
    top_y = min(item[1] for item in horizontal)
    bottom_y = max(item[1] for item in horizontal)
    if bottom_y <= top_y:
        return []

    left_candidates = [item for item in vertical if item[0] < center_x]
    right_candidates = [item for item in vertical if item[0] > center_x]
    if not left_candidates or not right_candidates:
        return []
    left_x = min(item[0] for item in left_candidates)
    right_x = max(item[0] for item in right_candidates)
    if right_x <= left_x:
        return []

    inverse = 1.0 / scale
    return [
        [left_x * inverse, top_y * inverse],
        [right_x * inverse, top_y * inverse],
        [right_x * inverse, bottom_y * inverse],
        [left_x * inverse, bottom_y * inverse],
    ]


def _perspective_rectify(
    image: Image.Image,
    polygon: Sequence[Sequence[float]],
) -> Optional[Image.Image]:
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    if len(polygon) != 4:
        return None

    points = np.asarray(polygon, dtype=np.float32)
    ordered = _order_corners(points)
    if ordered is None:
        return None
    top_left, top_right, bottom_right, bottom_left = ordered
    crop_width = round(max(
        float(np.linalg.norm(bottom_right - bottom_left)),
        float(np.linalg.norm(top_right - top_left)),
    ))
    crop_height = round(max(
        float(np.linalg.norm(top_right - bottom_right)),
        float(np.linalg.norm(top_left - bottom_left)),
    ))
    if crop_width < 2 or crop_height < 2:
        return None

    destination = np.asarray(
        [
            [0.0, 0.0],
            [float(crop_width - 1), 0.0],
            [float(crop_width - 1), float(crop_height - 1)],
            [0.0, float(crop_height - 1)],
        ],
        dtype=np.float32,
    )
    matrix = cv2.getPerspectiveTransform(ordered, destination)
    rgb = np.asarray(image.convert("RGB"))
    warped = cv2.warpPerspective(rgb, matrix, (crop_width, crop_height))
    return Image.fromarray(warped, mode="RGB")


def _order_corners(points: Any) -> Optional[Any]:
    try:
        import numpy as np
    except ImportError:
        return None
    if points.shape != (4, 2) or not np.isfinite(points).all():
        return None
    sums = points.sum(axis=1)
    diffs = np.diff(points, axis=1).reshape(-1)
    indices = [int(np.argmin(sums)), int(np.argmin(diffs)), int(np.argmax(sums)), int(np.argmax(diffs))]
    if len(set(indices)) != 4:
        return None
    return points[indices]
