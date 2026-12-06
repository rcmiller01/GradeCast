"""Cover-footprint extraction and topology-only proposal filtering.

The footprint is computed in the exact image coordinate space used by the
premium proposal detectors. Proposal confidence never participates in this
gate: a box is either inside the nominal cover, crosses its boundary, lies
entirely outside it, or cannot be classified because the footprint is unknown.
"""

from __future__ import annotations

import asyncio
import math
import os
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Protocol

from PIL import Image, ImageOps

from app.models.premium import CoverFootprintEvidence, ViewSlot


COVER_FOOTPRINT_GEOMETRY_VERSION = "cover-footprint-v1"
_DOMINANT_QUAD_MIN_FRAME_FRACTION = 0.50
_PROTECTED_PROPOSAL_SOURCES = frozenset({"gold_roi", "human_added"})
_RELATIONS = ("inside", "boundary", "outside", "unknown")


class ReferenceCoverAligner(Protocol):
    async def align_cover(self, scan_path: str, clean_path: str) -> Mapping[str, Any]:
        """Return clean-to-scan homography metadata for a validated reference."""


@dataclass
class CoverFootprintGateStats:
    """Telemetry for one application of the footprint gate."""

    enabled: bool
    footprint_state: str
    footprint_source: str
    footprint: dict[str, Any]
    examined: int = 0
    kept: int = 0
    rejected: int = 0
    would_reject: int = 0
    protected_bypass: int = 0
    relation_counts: Counter[str] = field(default_factory=Counter)
    rejected_by_class: Counter[str] = field(default_factory=Counter)
    rejected_proposals: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "geometry_version": COVER_FOOTPRINT_GEOMETRY_VERSION,
            "footprint_state": self.footprint_state,
            "footprint_source": self.footprint_source,
            "footprint": self.footprint,
            "examined": self.examined,
            "kept": self.kept,
            "rejected": self.rejected,
            "would_reject": self.would_reject,
            "protected_bypass": self.protected_bypass,
            "relation_counts": {
                relation: int(self.relation_counts.get(relation, 0))
                for relation in _RELATIONS
            },
            "rejected_by_class": dict(self.rejected_by_class.most_common()),
            "rejected_proposals": list(self.rejected_proposals),
        }


class CoverFootprintService:
    """Resolve the nominal cover polygon before proposal generation."""

    def __init__(self, reference_aligner: Optional[ReferenceCoverAligner] = None) -> None:
        self._reference_aligner = reference_aligner

    async def resolve(
        self,
        *,
        image: Image.Image,
        image_path: str | Path | None,
        view: ViewSlot,
        clean_reference_path: str | Path | None = None,
        explicit_polygon: Optional[Sequence[Sequence[float]]] = None,
        is_slabbed: bool = False,
    ) -> CoverFootprintEvidence:
        """Return a footprint in the detector image's coordinate space.

        Resolution order is reference homography, explicit book-window polygon,
        then a dominant raw-cover quadrilateral. Slabs never fall back to their
        outer shell: without a reference or book-window polygon they fail open.
        """

        image_width, image_height = image.size
        if view == ViewSlot.CENTERFOLD:
            return self._unavailable(
                image_width,
                image_height,
                reason="centerfold_has_no_single_cover_footprint",
            )

        reference_reason = ""
        if clean_reference_path and image_path:
            try:
                clean_polygon: list[list[float]] = []
                try:
                    with Image.open(clean_reference_path) as clean_source:
                        clean_image = (
                            ImageOps.exif_transpose(clean_source)
                            .convert("RGB")
                            .copy()
                        )
                    clean_polygon, _clean_polygon_reason = await asyncio.to_thread(
                        _dominant_image_quadrilateral,
                        clean_image,
                    )
                except Exception:  # noqa: BLE001
                    clean_polygon = []
                alignment = await self._aligner().align_cover(
                    str(image_path),
                    str(clean_reference_path),
                )
                footprint = footprint_from_reference_alignment(
                    alignment,
                    image_size=image.size,
                    clean_cover_polygon=clean_polygon or None,
                )
                if footprint.state == "resolved":
                    return footprint
                reference_reason = footprint.reason or "reference_alignment_unresolved"
            except Exception as exc:  # noqa: BLE001
                reference_reason = f"reference_alignment_failed:{type(exc).__name__}"

        if explicit_polygon:
            polygon = _validated_polygon(explicit_polygon, image.size)
            if polygon:
                return CoverFootprintEvidence(
                    state="resolved",
                    source="slab_book_window" if is_slabbed else "explicit_polygon",
                    polygon_xy=polygon,
                    image_width=image_width,
                    image_height=image_height,
                    reason="explicit_nominal_cover_polygon",
                    geometry_version=COVER_FOOTPRINT_GEOMETRY_VERSION,
                )

        if is_slabbed:
            reason = "slab_book_window_unavailable"
            if reference_reason:
                reason = f"{reason};{reference_reason}"
            return CoverFootprintEvidence(
                state="ambiguous",
                source="none",
                image_width=image_width,
                image_height=image_height,
                reason=reason,
                geometry_version=COVER_FOOTPRINT_GEOMETRY_VERSION,
            )

        polygon, quad_reason = await asyncio.to_thread(
            _dominant_image_quadrilateral,
            image.copy(),
        )
        if polygon and _edge_snap_enabled():
            snapped = await asyncio.to_thread(_edge_snapped_polygon, image.copy(), polygon)
            if snapped:
                polygon, quad_reason = snapped, f"{quad_reason}+edge_snap"
        if polygon and _scan_guard_enabled():
            trusted = await asyncio.to_thread(outline_trusted, image.copy(), polygon)
            if not trusted:
                quad_reason = f"{quad_reason}+{UNTRUSTED_OUTLINE}"
        if polygon:
            return CoverFootprintEvidence(
                state="resolved",
                source="image_quadrilateral",
                polygon_xy=polygon,
                image_width=image_width,
                image_height=image_height,
                reason=quad_reason,
                geometry_version=COVER_FOOTPRINT_GEOMETRY_VERSION,
            )

        reason = quad_reason
        if reference_reason:
            reason = f"{reason};{reference_reason}" if reason else reference_reason
        return self._unavailable(image_width, image_height, reason=reason)

    def _aligner(self) -> ReferenceCoverAligner:
        if self._reference_aligner is None:
            from app.services.clean_cover_diff_service import CleanCoverDiffService

            self._reference_aligner = CleanCoverDiffService()
        return self._reference_aligner

    @staticmethod
    def _unavailable(
        image_width: int,
        image_height: int,
        *,
        reason: str,
    ) -> CoverFootprintEvidence:
        return CoverFootprintEvidence(
            state="unavailable",
            source="none",
            image_width=image_width,
            image_height=image_height,
            reason=reason,
            geometry_version=COVER_FOOTPRINT_GEOMETRY_VERSION,
        )


def footprint_from_reference_alignment(
    alignment: Mapping[str, Any],
    *,
    image_size: tuple[int, int],
    clean_cover_polygon: Optional[Sequence[Sequence[float]]] = None,
) -> CoverFootprintEvidence:
    """Project the clean-reference rectangle into detector-image coordinates."""

    image_width, image_height = image_size
    status = str(alignment.get("status") or "").lower()
    clean_size = list(alignment.get("clean_size") or [])
    cover_to_image = _matrix3(alignment.get("homography_clean_to_scan"))
    image_to_cover = _matrix3(alignment.get("homography_scan_to_clean"))
    if status != "homography" or cover_to_image is None or len(clean_size) < 2:
        return CoverFootprintEvidence(
            state="unavailable",
            source="reference_homography",
            image_width=image_width,
            image_height=image_height,
            reason=f"reference_alignment_status:{status or 'missing'}",
            geometry_version=COVER_FOOTPRINT_GEOMETRY_VERSION,
        )

    try:
        clean_width = float(clean_size[0])
        clean_height = float(clean_size[1])
    except (TypeError, ValueError):
        clean_width = clean_height = 0.0
    if clean_width <= 0.0 or clean_height <= 0.0:
        return CoverFootprintEvidence(
            state="unavailable",
            source="reference_homography",
            image_width=image_width,
            image_height=image_height,
            reason="reference_clean_size_invalid",
            geometry_version=COVER_FOOTPRINT_GEOMETRY_VERSION,
        )

    validated_clean_polygon = _validated_polygon(
        clean_cover_polygon or [],
        (round(clean_width), round(clean_height)),
    )
    clean_corners = validated_clean_polygon or [
        [0.0, 0.0],
        [clean_width, 0.0],
        [clean_width, clean_height],
        [0.0, clean_height],
    ]
    projected = [_project_point(point, cover_to_image) for point in clean_corners]
    if any(point is None for point in projected):
        return CoverFootprintEvidence(
            state="unavailable",
            source="reference_homography",
            image_width=image_width,
            image_height=image_height,
            reason="reference_corner_projection_failed",
            geometry_version=COVER_FOOTPRINT_GEOMETRY_VERSION,
        )

    polygon = _validated_polygon(
        [point for point in projected if point is not None],
        image_size,
    )
    if not polygon:
        return CoverFootprintEvidence(
            state="unavailable",
            source="reference_homography",
            image_width=image_width,
            image_height=image_height,
            reason="reference_polygon_outside_image",
            geometry_version=COVER_FOOTPRINT_GEOMETRY_VERSION,
        )

    return CoverFootprintEvidence(
        state="resolved",
        source="reference_homography",
        polygon_xy=polygon,
        image_width=image_width,
        image_height=image_height,
        image_to_cover_homography=image_to_cover,
        cover_to_image_homography=cover_to_image,
        reason=(
            "validated_reference_homography:reference_cover_quadrilateral"
            if validated_clean_polygon
            else "validated_reference_homography:reference_frame_fallback"
        ),
        geometry_version=COVER_FOOTPRINT_GEOMETRY_VERSION,
    )


def apply_cover_footprint_gate(
    detections: Iterable[Mapping[str, Any]],
    *,
    footprint: CoverFootprintEvidence,
    enabled: bool = True,
    only_unclassified: bool = False,
) -> tuple[list[dict[str, Any]], CoverFootprintGateStats]:
    """Remove only proposals with zero geometric intersection with the cover."""

    stats = CoverFootprintGateStats(
        enabled=enabled,
        footprint_state=footprint.state,
        footprint_source=footprint.source,
        footprint=footprint.model_dump(),
    )
    kept: list[dict[str, Any]] = []
    for raw in detections:
        detection = dict(raw)
        if only_unclassified and detection.get("cover_footprint_relation"):
            kept.append(detection)
            continue

        relation = polygon_bbox_relation(footprint, detection.get("bbox"))
        detection["cover_footprint_relation"] = relation
        detection["cover_footprint_source"] = footprint.source
        detection["cover_footprint_geometry_version"] = COVER_FOOTPRINT_GEOMETRY_VERSION
        stats.examined += 1
        stats.relation_counts[relation] += 1

        if relation != "outside":
            stats.kept += 1
            kept.append(detection)
            continue

        stats.would_reject += 1
        protected_sources = _proposal_sources(detection) & _PROTECTED_PROPOSAL_SOURCES
        if protected_sources:
            detection["cover_footprint_gate_bypassed"] = True
            detection["cover_footprint_gate_bypass_reason"] = (
                "protected_source:" + ",".join(sorted(protected_sources))
            )
            stats.protected_bypass += 1
            stats.kept += 1
            kept.append(detection)
            continue

        if not enabled:
            detection["cover_footprint_would_reject"] = True
            stats.kept += 1
            kept.append(detection)
            continue

        stats.rejected += 1
        class_name = str(detection.get("class_name") or "unknown")
        stats.rejected_by_class[class_name] += 1
        stats.rejected_proposals.append(
            {
                "detection_id": detection.get("detection_id"),
                "class_name": class_name,
                "bbox": list(detection.get("bbox") or []),
                "confidence": detection.get("confidence"),
                "source": detection.get("source"),
                "reason": "off_cover_geometry",
            }
        )

    return kept, stats


def polygon_bbox_relation(
    footprint: CoverFootprintEvidence,
    bbox: Any,
) -> str:
    """Classify one xywh rectangle against a resolved convex footprint."""

    if footprint.state != "resolved" or len(footprint.polygon_xy) < 3:
        return "unknown"
    try:
        x, y, width, height = [float(value) for value in list(bbox)[:4]]
    except (TypeError, ValueError):
        return "unknown"
    if not all(math.isfinite(value) for value in (x, y, width, height)):
        return "unknown"
    if width <= 0.0 or height <= 0.0:
        return "unknown"

    rectangle = [
        [x, y],
        [x + width, y],
        [x + width, y + height],
        [x, y + height],
    ]
    cover = [[float(point[0]), float(point[1])] for point in footprint.polygon_xy]
    intersection = _clip_polygon_to_convex(rectangle, cover)
    if len(intersection) < 3 or abs(_signed_area(intersection)) <= 1e-7:
        return "outside"
    if all(_point_in_convex_polygon(point, cover) for point in rectangle):
        return "inside"
    return "boundary"


def merge_cover_footprint_stats(
    current: Optional[Mapping[str, Any]],
    update: CoverFootprintGateStats,
) -> dict[str, Any]:
    """Merge repeated initial/reference-stage gate applications for one view."""

    incoming = update.as_dict()
    if not current:
        return incoming
    merged = dict(current)
    for key in ("examined", "kept", "rejected", "would_reject", "protected_bypass"):
        merged[key] = int(merged.get(key) or 0) + int(incoming.get(key) or 0)
    merged["enabled"] = bool(merged.get("enabled") or incoming.get("enabled"))
    merged["footprint"] = incoming["footprint"]
    merged["footprint_state"] = incoming["footprint_state"]
    merged["footprint_source"] = incoming["footprint_source"]
    merged["geometry_version"] = incoming["geometry_version"]
    merged["relation_counts"] = dict(
        Counter(merged.get("relation_counts") or {})
        + Counter(incoming.get("relation_counts") or {})
    )
    merged["rejected_by_class"] = dict(
        Counter(merged.get("rejected_by_class") or {})
        + Counter(incoming.get("rejected_by_class") or {})
    )
    merged["rejected_proposals"] = [
        *(merged.get("rejected_proposals") or []),
        *(incoming.get("rejected_proposals") or []),
    ]
    return merged


def aggregate_cover_footprint_metrics(
    by_view: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Aggregate footprint gate telemetry without discarding per-view polygons."""

    totals: dict[str, Any] = {
        "enabled": any(bool(item.get("enabled")) for item in by_view.values()),
        "resolved_views": 0,
        "ambiguous_views": 0,
        "unavailable_views": 0,
        "examined": 0,
        "kept": 0,
        "rejected": 0,
        "would_reject": 0,
        "protected_bypass": 0,
        "relation_counts": Counter(),
        "rejected_by_class": Counter(),
        "source_counts": Counter(),
    }
    for item in by_view.values():
        state = str(item.get("footprint_state") or "unavailable")
        state_key = f"{state}_views"
        if state_key in totals:
            totals[state_key] += 1
        totals["source_counts"][str(item.get("footprint_source") or "none")] += 1
        for key in ("examined", "kept", "rejected", "would_reject", "protected_bypass"):
            totals[key] += int(item.get(key) or 0)
        totals["relation_counts"].update(item.get("relation_counts") or {})
        totals["rejected_by_class"].update(item.get("rejected_by_class") or {})

    return {
        "geometry_version": COVER_FOOTPRINT_GEOMETRY_VERSION,
        "by_view": {view: dict(item) for view, item in by_view.items()},
        "totals": {
            **{
                key: value
                for key, value in totals.items()
                if not isinstance(value, Counter)
            },
            "relation_counts": {
                relation: int(totals["relation_counts"].get(relation, 0))
                for relation in _RELATIONS
            },
            "rejected_by_class": dict(totals["rejected_by_class"].most_common()),
            "source_counts": dict(totals["source_counts"].most_common()),
        },
    }


def _dominant_image_quadrilateral(
    image: Image.Image,
) -> tuple[list[list[float]], str]:
    """Find a dominant outer quadrilateral for an unslabbed cover photo."""

    try:
        import cv2
        import numpy as np
    except ImportError:
        return [], "opencv_unavailable"

    rgb = np.asarray(image.convert("RGB"))
    image_height, image_width = rgb.shape[:2]
    if image_width <= 1 or image_height <= 1:
        return [], "image_too_small"

    scale = min(1.0, 1200.0 / max(image_width, image_height))
    if scale < 1.0:
        work = cv2.resize(
            rgb,
            (max(1, round(image_width * scale)), max(1, round(image_height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        work = rgb

    gray = cv2.cvtColor(work, cv2.COLOR_RGB2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(gray, 40, 120)
    edges = cv2.morphologyEx(
        edges,
        cv2.MORPH_CLOSE,
        np.ones((5, 5), dtype=np.uint8),
        iterations=2,
    )
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    work_height, work_width = work.shape[:2]
    center = (work_width / 2.0, work_height / 2.0)
    candidates: list[tuple[float, Any]] = []
    for contour in contours:
        perimeter = cv2.arcLength(contour, True)
        if perimeter <= 0.0:
            continue
        approximations = []
        for epsilon_fraction in (0.01, 0.02, 0.03, 0.04):
            approx = cv2.approxPolyDP(contour, epsilon_fraction * perimeter, True)
            if len(approx) == 4 and cv2.isContourConvex(approx):
                approximations.append(approx)
        for approx in approximations:
            area = abs(float(cv2.contourArea(approx)))
            if area <= 0.0 or cv2.pointPolygonTest(approx, center, False) < 0:
                continue
            candidates.append((area, approx))

    if not candidates:
        return [], "dominant_outer_quadrilateral_not_found"
    area, selected = max(candidates, key=lambda item: item[0])
    frame_area = float(work_width * work_height)
    if area < frame_area * _DOMINANT_QUAD_MIN_FRAME_FRACTION:
        return [], "outer_quadrilateral_not_dominant"

    inverse_scale = 1.0 / scale
    polygon = [
        [float(point[0][0]) * inverse_scale, float(point[0][1]) * inverse_scale]
        for point in selected
    ]
    validated = _validated_polygon(polygon, (image_width, image_height))
    if not validated:
        return [], "outer_quadrilateral_invalid"
    return validated, "dominant_outer_quadrilateral"


# Fractions of the cover height (the former 40 px / 90 px on a ~2,250 px cover), so the
# correction behaves the same at any photo resolution.
EDGE_SNAP_BAND_FRACTION = 0.040
# A corner is replaced only when it looks swallowed: it touches the photo border (how
# the dominant quad fails when an object lies beside the cover) or the snapped corner
# is far away. Good corners are left alone, which matters at low resolution where the
# snapped lines are noisier.
EDGE_SNAP_BORDER_FRACTION = 0.01
EDGE_SNAP_FAR_FRACTION = 0.04
EDGE_SNAP_SAMPLES = 80


UNTRUSTED_OUTLINE = "untrusted_outline"
OUTLINE_BORDER_MAX_VARIATION = 30   # median border deviation: backgrounds sit well below, cover art above
OUTLINE_BAND_BACKGROUND_SHARE = 0.5
OUTLINE_BAND_MIN_SIDES = 3


def _scan_guard_enabled() -> bool:
    return os.getenv("PREMIUM_COVER_SCAN_GUARD", "").strip().lower() in {"1", "true", "yes", "on"}


def outline_trusted(image: Image.Image, polygon: Sequence[Sequence[float]]) -> bool:
    """Whether the cover outline sits on a real cover edge with background outside it.

    Trusted when the photo's border looks like background (little colour variation, as
    on a table or a scanner bed) and a band just outside the outline matches that border
    on at least three sides. Full-bleed digital covers (art to the image edge, no paper
    edge) and outlines locked onto an inner frame fail it; the cover clipping and
    off-cover rules must not run on them (held-out gold covers: those outlines lost
    ~20-40% of real edge labels, trusted ones 0.4%). Table photos pass.
    """
    try:
        import cv2  # noqa: F401
        import numpy as np
    except ImportError:
        return False
    rgb = np.asarray(image.convert("RGB")).astype(np.int16)
    height, width = rgb.shape[:2]
    k = max(2, min(height, width) // 150)
    border = np.concatenate([rgb[:k].reshape(-1, 3), rgb[-k:].reshape(-1, 3),
                             rgb[:, :k].reshape(-1, 3), rgb[:, -k:].reshape(-1, 3)])
    background = np.median(border, axis=0)
    deviation = np.abs(border - background).max(axis=1)
    if float(np.median(deviation)) >= OUTLINE_BORDER_MAX_VARIATION:
        return False
    tolerance = max(30.0, 2.5 * float(np.percentile(deviation, 75)))
    quad = np.float32(polygon).reshape(-1, 2)
    if len(quad) != 4:
        return False
    center = quad.mean(axis=0)
    cover_height = float((np.linalg.norm(quad[3] - quad[0]) + np.linalg.norm(quad[2] - quad[1])) / 2.0)
    background_sides = 0
    for index in range(4):
        start, end = quad[index], quad[(index + 1) % 4]
        direction = (end - start) / max(float(np.linalg.norm(end - start)), 1e-6)
        normal = np.array([-direction[1], direction[0]])
        if (center - start) @ normal > 0:
            normal = -normal
        samples = []
        for t in np.linspace(0.1, 0.9, 40):
            for offset in np.linspace(0.015 * cover_height, 0.045 * cover_height, 6):
                x, y = start + t * (end - start) + offset * normal
                if 0 <= x < width and 0 <= y < height:
                    samples.append(rgb[int(y), int(x)])
        if len(samples) < 20:
            continue
        samples = np.array(samples)
        share = float((np.abs(samples - background).max(axis=1) < tolerance).mean())
        background_sides += share >= OUTLINE_BAND_BACKGROUND_SHARE
    return background_sides >= OUTLINE_BAND_MIN_SIDES


def _edge_snap_enabled() -> bool:
    return os.getenv("PREMIUM_COVER_EDGE_SNAP", "").strip().lower() in {"1", "true", "yes", "on"}


def _edge_snapped_polygon(
    image: Image.Image,
    polygon: Sequence[Sequence[float]],
) -> list[list[float]]:
    """Correct corners the dominant quadrilateral got wrong, keeping the ones it got right.

    The dominant quadrilateral is accurate to ~10 px on most corners but swallows
    objects lying beside the cover (on four owner-checked photos the bottom-right
    corner was 52-160 px out, often snapped to the photo edge). Each side is re-fit
    as a straight line through the strongest edge near it, with RANSAC ignoring the
    stretch that wandered off; a corner moves to the new line intersection only when
    the original corner touches the photo border or is more than
    EDGE_SNAP_FAR_FRACTION of the cover height from the snapped one.
    Returns [] when it can't fit.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []
    points = np.float32(polygon).reshape(-1, 2)
    if len(points) != 4:
        return []
    sums, diffs = points.sum(axis=1), points[:, 1] - points[:, 0]
    quad = np.float32([points[np.argmin(sums)], points[np.argmin(diffs)],
                       points[np.argmax(sums)], points[np.argmax(diffs)]])
    gray = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2GRAY).astype(np.float32)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    grad_x = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    grad_y = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    height, width = gray.shape
    center = quad.mean(axis=0)
    height_px = float((np.linalg.norm(quad[3] - quad[0]) + np.linalg.norm(quad[2] - quad[1])) / 2.0)
    band = max(3, int(round(EDGE_SNAP_BAND_FRACTION * height_px)))
    far_px = EDGE_SNAP_FAR_FRACTION * height_px
    border_px = EDGE_SNAP_BORDER_FRACTION * max(width, height)
    rng = np.random.default_rng(0)
    lines = []
    for index in range(4):
        start, end = quad[index], quad[(index + 1) % 4]
        direction = (end - start) / max(float(np.linalg.norm(end - start)), 1e-6)
        normal = np.array([-direction[1], direction[0]], dtype=np.float32)
        if (center - start) @ normal < 0:
            normal = -normal
        offsets = np.arange(-band, band + 1, dtype=np.float32)
        edge_points = []
        for t in np.linspace(0.06, 0.94, EDGE_SNAP_SAMPLES):
            probe = start + t * (end - start)
            xy = probe[None, :] + offsets[:, None] * normal[None, :]
            inside = (xy[:, 0] >= 0) & (xy[:, 0] < width - 1) & (xy[:, 1] >= 0) & (xy[:, 1] < height - 1)
            if inside.sum() < 5:
                continue
            xy = xy[inside]
            xi, yi = xy[:, 0].astype(int), xy[:, 1].astype(int)
            strength = np.abs(grad_x[yi, xi] * normal[0] + grad_y[yi, xi] * normal[1])
            peak = int(np.argmax(strength))
            # A probe with no real edge in its band would vote for wherever the band
            # starts; keep it only when its peak stands out from its own band.
            if strength[peak] > 0 and strength[peak] >= 2.0 * float(np.median(strength)):
                edge_points.append(xy[peak])
        if len(edge_points) < 10:
            return []
        edge_points = np.float32(edge_points)
        best = None
        for _ in range(400):
            a, b = edge_points[rng.choice(len(edge_points), 2, replace=False)]
            span = b - a
            length = float(np.linalg.norm(span))
            if length < 1e-6:
                continue
            side_normal = np.array([-span[1], span[0]]) / length
            inliers = np.abs((edge_points - a) @ side_normal) < 3.0
            if best is None or inliers.sum() > best.sum():
                best = inliers
        if best is None or best.sum() < 5:
            return []
        vx, vy, x0, y0 = cv2.fitLine(edge_points[best], cv2.DIST_L2, 0, 0.01, 0.01).ravel()
        lines.append((np.array([x0, y0]), np.array([vx, vy])))
    corrected = []
    for index in range(4):
        (p1, d1), (p2, d2) = lines[index - 1], lines[index]
        try:
            t = np.linalg.solve(np.array([d1, -d2]).T, p2 - p1)
        except np.linalg.LinAlgError:
            return []
        snapped = p1 + t[0] * d1
        original = quad[index]
        on_border = (original[0] <= border_px or original[1] <= border_px
                     or original[0] >= width - 1 - border_px or original[1] >= height - 1 - border_px)
        keep = not on_border and float(np.linalg.norm(snapped - original)) <= far_px
        corrected.append([float(v) for v in (original if keep else snapped)])
    return _validated_polygon(corrected, image.size)


def _validated_polygon(
    polygon: Sequence[Sequence[float]],
    image_size: tuple[int, int],
) -> list[list[float]]:
    try:
        points = [
            [float(point[0]), float(point[1])]
            for point in polygon
            if len(point) >= 2
        ]
    except (TypeError, ValueError):
        return []
    if len(points) < 3 or not all(math.isfinite(v) for point in points for v in point):
        return []
    points = _order_polygon(points)
    clipped = _clip_polygon_to_image(points, image_size)
    if len(clipped) < 3 or abs(_signed_area(clipped)) <= 1e-7:
        return []
    return [[round(point[0], 3), round(point[1], 3)] for point in clipped]


def _matrix3(value: Any) -> Optional[list[list[float]]]:
    try:
        matrix = [[float(item) for item in row] for row in value]
    except (TypeError, ValueError):
        return None
    if len(matrix) != 3 or any(len(row) != 3 for row in matrix):
        return None
    if not all(math.isfinite(item) for row in matrix for item in row):
        return None
    return matrix


def _project_point(
    point: Sequence[float],
    homography: Sequence[Sequence[float]],
) -> Optional[list[float]]:
    x, y = float(point[0]), float(point[1])
    denominator = homography[2][0] * x + homography[2][1] * y + homography[2][2]
    if not math.isfinite(denominator) or abs(denominator) <= 1e-12:
        return None
    projected_x = (
        homography[0][0] * x + homography[0][1] * y + homography[0][2]
    ) / denominator
    projected_y = (
        homography[1][0] * x + homography[1][1] * y + homography[1][2]
    ) / denominator
    if not math.isfinite(projected_x) or not math.isfinite(projected_y):
        return None
    return [projected_x, projected_y]


def _proposal_sources(detection: Mapping[str, Any]) -> set[str]:
    sources = {str(detection.get("source") or "").lower()}
    for key in ("proposal_sources", "consensus_sources"):
        value = detection.get(key) or []
        if isinstance(value, str):
            value = [value]
        sources.update(str(item).lower() for item in value if item)
    return {source for source in sources if source}


def _order_polygon(points: Sequence[Sequence[float]]) -> list[list[float]]:
    center_x = sum(float(point[0]) for point in points) / len(points)
    center_y = sum(float(point[1]) for point in points) / len(points)
    return sorted(
        [[float(point[0]), float(point[1])] for point in points],
        key=lambda point: math.atan2(point[1] - center_y, point[0] - center_x),
    )


def _signed_area(points: Sequence[Sequence[float]]) -> float:
    if len(points) < 3:
        return 0.0
    return 0.5 * sum(
        float(points[index][0]) * float(points[(index + 1) % len(points)][1])
        - float(points[(index + 1) % len(points)][0]) * float(points[index][1])
        for index in range(len(points))
    )


def _point_in_convex_polygon(
    point: Sequence[float],
    polygon: Sequence[Sequence[float]],
) -> bool:
    if len(polygon) < 3:
        return False
    orientation = 1.0 if _signed_area(polygon) >= 0.0 else -1.0
    px, py = float(point[0]), float(point[1])
    for index, first in enumerate(polygon):
        second = polygon[(index + 1) % len(polygon)]
        cross = (
            (float(second[0]) - float(first[0])) * (py - float(first[1]))
            - (float(second[1]) - float(first[1])) * (px - float(first[0]))
        )
        if orientation * cross < -1e-7:
            return False
    return True


def _clip_polygon_to_image(
    polygon: Sequence[Sequence[float]],
    image_size: tuple[int, int],
) -> list[list[float]]:
    image_width, image_height = image_size
    frame = [
        [0.0, 0.0],
        [float(image_width), 0.0],
        [float(image_width), float(image_height)],
        [0.0, float(image_height)],
    ]
    return _clip_polygon_to_convex(polygon, frame)


def _clip_polygon_to_convex(
    subject: Sequence[Sequence[float]],
    clip_polygon: Sequence[Sequence[float]],
) -> list[list[float]]:
    """Sutherland-Hodgman clipping for a convex clip polygon."""

    output = [[float(point[0]), float(point[1])] for point in subject]
    if len(output) < 3 or len(clip_polygon) < 3:
        return []
    orientation = 1.0 if _signed_area(clip_polygon) >= 0.0 else -1.0
    for index, clip_start in enumerate(clip_polygon):
        clip_end = clip_polygon[(index + 1) % len(clip_polygon)]
        input_points = output
        output = []
        if not input_points:
            break
        previous = input_points[-1]
        previous_inside = _inside_edge(previous, clip_start, clip_end, orientation)
        for current in input_points:
            current_inside = _inside_edge(current, clip_start, clip_end, orientation)
            if current_inside:
                if not previous_inside:
                    intersection = _line_intersection(previous, current, clip_start, clip_end)
                    if intersection is not None:
                        output.append(intersection)
                output.append(current)
            elif previous_inside:
                intersection = _line_intersection(previous, current, clip_start, clip_end)
                if intersection is not None:
                    output.append(intersection)
            previous = current
            previous_inside = current_inside
    return output


def _inside_edge(
    point: Sequence[float],
    edge_start: Sequence[float],
    edge_end: Sequence[float],
    orientation: float,
) -> bool:
    cross = (
        (float(edge_end[0]) - float(edge_start[0]))
        * (float(point[1]) - float(edge_start[1]))
        - (float(edge_end[1]) - float(edge_start[1]))
        * (float(point[0]) - float(edge_start[0]))
    )
    return orientation * cross >= -1e-7


def _line_intersection(
    first_start: Sequence[float],
    first_end: Sequence[float],
    second_start: Sequence[float],
    second_end: Sequence[float],
) -> Optional[list[float]]:
    x1, y1 = float(first_start[0]), float(first_start[1])
    x2, y2 = float(first_end[0]), float(first_end[1])
    x3, y3 = float(second_start[0]), float(second_start[1])
    x4, y4 = float(second_end[0]), float(second_end[1])
    denominator = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denominator) <= 1e-12:
        return None
    determinant_first = x1 * y2 - y1 * x2
    determinant_second = x3 * y4 - y3 * x4
    x = (
        determinant_first * (x3 - x4)
        - (x1 - x2) * determinant_second
    ) / denominator
    y = (
        determinant_first * (y3 - y4)
        - (y1 - y2) * determinant_second
    ) / denominator
    return [x, y]
