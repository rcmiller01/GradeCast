"""Proposal geometry policy for structural-family bbox snapping."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol


STRUCTURAL_SNAP_CLASSES = {
    "spine_stress",
    "spine_issue",
    "corner_wear",
    "crease_bend",
    "tear_chip",
    "missing_piece",
    "tape",
    "staple_detached",
    "staple_issue",
    "detached_cover",
}
DIFFUSE_SNAP_EXCLUDED_CLASSES = {
    "stain",
    "foxing",
    "water_damage",
    "surface_wear",
    "color_fading",
    "writing_marking",
}
REFERENCE_PROPOSAL_SOURCES = {
    "clean_diff",
    "dino_reference_delta",
}
ELONGATED_STRUCTURAL_CLASSES = {
    "spine_stress",
    "spine_issue",
    "crease_bend",
}


@dataclass(frozen=True)
class ProposalSnapResult:
    """One bbox snap result from a geometry refiner such as box-prompted SAM."""

    bbox: List[float]
    source: str = "sam_box_prompt"
    mask_rle: Optional[str] = None
    confidence: Optional[float] = None
    reason: Optional[str] = None


class ProposalGeometrySnapper(Protocol):
    """Adapter protocol for a future box-prompted SAM/SAM3 implementation."""

    def snap(
        self,
        image: Any,
        detection: Mapping[str, Any],
    ) -> Optional[ProposalSnapResult | Dict[str, Any]]:
        """Return a snapped bbox in COCO xywh image coordinates, or None."""


@dataclass
class ProposalGeometryStats:
    enabled: bool = True
    eligible_structural: int = 0
    skipped_family: int = 0
    skipped_source: int = 0
    attempted: int = 0
    applied: int = 0
    rejected: int = 0
    no_result: int = 0
    boxes_resized_after_snap: int = 0

    def as_dict(self) -> Dict[str, int | bool]:
        return {
            "enabled": self.enabled,
            "eligible_structural": self.eligible_structural,
            "skipped_family": self.skipped_family,
            "skipped_source": self.skipped_source,
            "attempted": self.attempted,
            "applied": self.applied,
            "rejected": self.rejected,
            "no_result": self.no_result,
            "boxes_resized_after_snap": self.boxes_resized_after_snap,
        }


def apply_structural_proposal_snaps(
    detections: Iterable[Mapping[str, Any]],
    *,
    image: Any,
    snapper: Optional[ProposalGeometrySnapper],
    enabled: bool = True,
    image_size: Optional[tuple[int, int]] = None,
) -> tuple[List[Dict[str, Any]], ProposalGeometryStats]:
    """Apply bbox snapping only to structural-family detector proposals.

    Diffuse tonal families intentionally keep their detector/component boxes
    because box-prompted segmentation tends to latch onto artwork edges there.
    """

    stats = ProposalGeometryStats(enabled=enabled)
    output: List[Dict[str, Any]] = []
    if image_size is None:
        image_size = getattr(image, "size", (0, 0))
    img_w, img_h = int(image_size[0] or 0), int(image_size[1] or 0)

    for raw in detections:
        detection = dict(raw)
        source_name = _source_root(detection.get("source"))

        if not _is_structural_snap_eligible(detection):
            stats.skipped_source += int(source_name in REFERENCE_PROPOSAL_SOURCES)
            stats.skipped_family += int(source_name not in REFERENCE_PROPOSAL_SOURCES)
            detection.setdefault(
                "geometry_snap_skip_reason",
                (
                    "source_excluded"
                    if source_name in REFERENCE_PROPOSAL_SOURCES
                    else "family_not_structural"
                ),
            )
            output.append(detection)
            continue

        stats.eligible_structural += 1
        detection["geometry_snap_family_gate"] = "structural"
        if not enabled or snapper is None:
            detection["geometry_snap_skip_reason"] = (
                "disabled" if not enabled else "snapper_unavailable"
            )
            output.append(detection)
            continue

        stats.attempted += 1
        detection["geometry_snap_attempted"] = True
        snap = _coerce_snap_result(snapper.snap(image, detection))
        if snap is None:
            stats.no_result += 1
            detection["geometry_snap_applied"] = False
            detection["geometry_snap_reject_reason"] = "no_snap_result"
            output.append(detection)
            continue

        validation = _validate_snap_bbox(
            original_bbox=detection.get("bbox", []),
            snapped_bbox=snap.bbox,
            class_name=str(detection.get("class_name") or ""),
            img_w=img_w,
            img_h=img_h,
        )
        detection.update(validation.metadata)
        if not validation.accepted:
            stats.rejected += 1
            detection["geometry_snap_applied"] = False
            detection["geometry_snap_reject_reason"] = validation.reason
            output.append(detection)
            continue

        original_bbox = [float(value) for value in detection.get("bbox", [])[:4]]
        detection["geometry_snap_original_bbox"] = original_bbox
        detection["bbox"] = validation.bbox
        detection["geometry_snap_bbox"] = validation.bbox
        detection["geometry_snap_source"] = snap.source
        detection["geometry_snap_reason"] = snap.reason
        detection["geometry_snap_confidence"] = snap.confidence
        detection["geometry_snap_applied"] = True
        if snap.mask_rle:
            detection["mask_rle"] = snap.mask_rle
        stats.applied += 1
        if _bbox_changed(original_bbox, validation.bbox):
            stats.boxes_resized_after_snap += 1
        output.append(detection)

    return output, stats


@dataclass(frozen=True)
class _SnapValidation:
    accepted: bool
    bbox: List[float]
    reason: str
    metadata: Dict[str, Any]


def _is_structural_snap_eligible(detection: Mapping[str, Any]) -> bool:
    class_name = str(detection.get("class_name") or "")
    if class_name in DIFFUSE_SNAP_EXCLUDED_CLASSES:
        return False
    if class_name not in STRUCTURAL_SNAP_CLASSES:
        return False
    if bool(detection.get("proposal_only")):
        return False
    source_names = {
        _source_root(detection.get("source")),
        *(_source_root(source) for source in _string_list(detection.get("proposal_sources"))),
    }
    return not bool(source_names & REFERENCE_PROPOSAL_SOURCES)


def _coerce_snap_result(value: Any) -> Optional[ProposalSnapResult]:
    if value is None:
        return None
    if isinstance(value, ProposalSnapResult):
        return value
    if isinstance(value, Mapping):
        bbox = value.get("bbox")
        if bbox is None:
            return None
        return ProposalSnapResult(
            bbox=[float(item) for item in list(bbox)[:4]],
            source=str(value.get("source") or "sam_box_prompt"),
            mask_rle=value.get("mask_rle"),
            confidence=_optional_float(value.get("confidence")),
            reason=value.get("reason"),
        )
    return None


def _validate_snap_bbox(
    *,
    original_bbox: Any,
    snapped_bbox: Any,
    class_name: str,
    img_w: int,
    img_h: int,
) -> _SnapValidation:
    try:
        original = _clamp_xywh(_as_bbox(original_bbox), img_w, img_h)
        snapped = _clamp_xywh(_as_bbox(snapped_bbox), img_w, img_h)
    except ValueError as exc:
        return _SnapValidation(False, [], str(exc), {})

    original_area = _area_xywh(original)
    snapped_area = _area_xywh(snapped)
    if original_area <= 0 or snapped_area <= 0:
        return _SnapValidation(False, snapped, "degenerate_bbox", {})

    original_xyxy = _to_xyxy(original)
    snapped_xyxy = _to_xyxy(snapped)
    iou = _iou_xyxy(original_xyxy, snapped_xyxy)
    overlap_min = _overlap_over_min_area(original_xyxy, snapped_xyxy)
    area_ratio = snapped_area / max(original_area, 1e-6)
    metadata = {
        "geometry_snap_iou": round(iou, 4),
        "geometry_snap_overlap_min": round(overlap_min, 4),
        "geometry_snap_area_ratio": round(area_ratio, 4),
    }

    if overlap_min < 0.35:
        return _SnapValidation(False, snapped, "snap_too_far_from_proposal", metadata)
    if area_ratio < 0.05:
        return _SnapValidation(False, snapped, "snap_too_small", metadata)
    if area_ratio > 3.0:
        return _SnapValidation(False, snapped, "snap_too_large", metadata)
    if _would_over_shrink_elongated_box(original, snapped, class_name):
        return _SnapValidation(False, snapped, "elongated_structural_over_shrink", metadata)

    return _SnapValidation(True, snapped, "accepted", metadata)


def _would_over_shrink_elongated_box(
    original: Sequence[float],
    snapped: Sequence[float],
    class_name: str,
) -> bool:
    if class_name not in ELONGATED_STRUCTURAL_CLASSES:
        return False
    ow, oh = max(float(original[2]), 1.0), max(float(original[3]), 1.0)
    sw, sh = max(float(snapped[2]), 1.0), max(float(snapped[3]), 1.0)
    original_aspect = max(ow / oh, oh / ow)
    if original_aspect < 4.0:
        return False

    original_long, original_short = max(ow, oh), min(ow, oh)
    snapped_long, snapped_short = max(sw, sh), min(sw, sh)
    return snapped_long < original_long * 0.50 or snapped_short < original_short * 0.45


def _bbox_changed(first: Sequence[float], second: Sequence[float]) -> bool:
    return any(abs(float(a) - float(b)) > 0.5 for a, b in zip(first, second))


def _as_bbox(value: Any) -> List[float]:
    bbox = [float(item) for item in list(value)[:4]]
    if len(bbox) != 4:
        raise ValueError("bbox_missing")
    return bbox


def _clamp_xywh(bbox: Sequence[float], img_w: int, img_h: int) -> List[float]:
    x, y, w, h = [float(value) for value in bbox]
    if img_w <= 0 or img_h <= 0:
        return [x, y, max(0.0, w), max(0.0, h)]
    x1 = max(0.0, min(float(img_w), x))
    y1 = max(0.0, min(float(img_h), y))
    x2 = max(0.0, min(float(img_w), x + max(0.0, w)))
    y2 = max(0.0, min(float(img_h), y + max(0.0, h)))
    return [x1, y1, max(0.0, x2 - x1), max(0.0, y2 - y1)]


def _to_xyxy(bbox: Sequence[float]) -> List[float]:
    x, y, w, h = [float(value) for value in bbox]
    return [x, y, x + max(0.0, w), y + max(0.0, h)]


def _area_xywh(bbox: Sequence[float]) -> float:
    return max(0.0, float(bbox[2])) * max(0.0, float(bbox[3]))


def _iou_xyxy(box_a: Sequence[float], box_b: Sequence[float]) -> float:
    xa = max(float(box_a[0]), float(box_b[0]))
    ya = max(float(box_a[1]), float(box_b[1]))
    xb = min(float(box_a[2]), float(box_b[2]))
    yb = min(float(box_a[3]), float(box_b[3]))
    intersection = max(0.0, xb - xa) * max(0.0, yb - ya)
    area_a = max(0.0, float(box_a[2]) - float(box_a[0])) * max(
        0.0, float(box_a[3]) - float(box_a[1])
    )
    area_b = max(0.0, float(box_b[2]) - float(box_b[0])) * max(
        0.0, float(box_b[3]) - float(box_b[1])
    )
    union = area_a + area_b - intersection
    return intersection / max(union, 1e-6)


def _overlap_over_min_area(box_a: Sequence[float], box_b: Sequence[float]) -> float:
    xa = max(float(box_a[0]), float(box_b[0]))
    ya = max(float(box_a[1]), float(box_b[1]))
    xb = min(float(box_a[2]), float(box_b[2]))
    yb = min(float(box_a[3]), float(box_b[3]))
    intersection = max(0.0, xb - xa) * max(0.0, yb - ya)
    area_a = max(0.0, float(box_a[2]) - float(box_a[0])) * max(
        0.0, float(box_a[3]) - float(box_a[1])
    )
    area_b = max(0.0, float(box_b[2]) - float(box_b[0])) * max(
        0.0, float(box_b[3]) - float(box_b[1])
    )
    return intersection / max(min(area_a, area_b), 1e-6)


def _source_root(value: Any) -> str:
    return str(value or "").strip().split(":", 1)[0]


def _string_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    try:
        return [str(item) for item in value if str(item)]
    except TypeError:
        return [str(value)]


def _optional_float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
