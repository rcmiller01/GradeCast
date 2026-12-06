"""Same-view proposal fusion shared by audit and production harnesses."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Dict, Iterable, List, Sequence

from app.services.defect_class_relationships import (
    classes_can_fuse_for_proposal,
    fusion_family_for_class,
    is_elongated_fusion_class,
)


def fuse_same_view_proposals(
    detections: Iterable[Dict[str, Any]],
    *,
    bbox_format: str = "xywh",
    iou_threshold: float = 0.55,
    overlap_min_threshold: float = 0.80,
    containment_area_ratio_threshold: float = 0.35,
    image_width: int | None = None,
    image_height: int | None = None,
    resolution_scale: float | None = None,
) -> List[Dict[str, Any]]:
    """Fuse duplicate proposals from detector sources within one image view.

    This is proposal-level fusion, not grading consensus. Multiple detector
    boxes become one candidate with proposal provenance, while grading
    consensus remains single-source until VLM or clean-diff confirms it.
    """
    if resolution_scale is None:
        resolution_scale = _resolution_scale(image_width, image_height)

    prepared: List[Dict[str, Any]] = []
    for index, detection in enumerate(detections):
        try:
            bbox_xyxy = _to_xyxy(detection.get("bbox", []), bbox_format)
        except ValueError:
            continue

        det = dict(detection)
        proposal_source = _proposal_source_identity(det)
        existing_sources = _as_string_list(det.get("proposal_sources"))
        source_identities = {
            source.strip()
            for source in existing_sources
            if source.strip().lower() != "fused"
        }
        # ``fused`` describes the aggregation operation, not an independent
        # proposer.  A previously fused input must retain its real members
        # without manufacturing a new source identity on a second pass.
        if proposal_source.lower() == "fused":
            if not source_identities:
                source_identities.add("unknown")
        else:
            source_identities.add(proposal_source)
        det["proposal_sources"] = sorted(source_identities)
        det["proposal_source_count"] = len(det["proposal_sources"])
        det["_fusion_index"] = index
        det["_bbox_xyxy"] = bbox_xyxy
        det["_proposal_source"] = proposal_source
        det["_fusion_members"] = _member_records(
            det,
            bbox_xyxy=bbox_xyxy,
            proposal_source=proposal_source,
        )
        prepared.append(det)

    if len(prepared) < 2:
        return [_strip_internal(_finalize_singleton(det)) for det in prepared]

    used: set[int] = set()
    groups: List[tuple[int, List[Dict[str, Any]]]] = []
    for index, seed in enumerate(prepared):
        if index in used:
            continue
        group = [seed]
        used.add(index)

        for candidate_index, candidate in enumerate(prepared):
            if candidate_index in used:
                continue
            if _same_view_match(
                seed,
                candidate,
                iou_threshold=iou_threshold,
                overlap_min_threshold=overlap_min_threshold,
                containment_area_ratio_threshold=containment_area_ratio_threshold,
                resolution_scale=resolution_scale,
            ):
                group.append(candidate)
                used.add(candidate_index)

        first_index = min(int(item["_fusion_index"]) for item in group)
        groups.append((first_index, group))

    groups.sort(key=lambda item: item[0])
    fused = [_merge_group(group, bbox_format=bbox_format) for _, group in groups]
    absorbed = _absorb_contained_duplicates(
        fused,
        bbox_format=bbox_format,
        resolution_scale=resolution_scale,
    )
    return [_strip_internal(det) for det in absorbed]


def _absorb_contained_duplicates(
    detections: List[Dict[str, Any]],
    *,
    bbox_format: str,
    resolution_scale: float,
) -> List[Dict[str, Any]]:
    """Remove nested same-class duplicates the grouping pass cannot reach
    (WO-2026-07-29-A step 3b).

    The grouping pass deliberately refuses three things -- diffuse
    containment fusion, tick-into-strip collapse, and transitive
    chain-merging -- and this pass preserves all three refusals:

      * diffuse families are skipped entirely (a dense spot inside a wash
        is a separate observation for the judge);
      * boxes of different shape kind (compact vs strip) never absorb, so
        tick-level granularity inside a long spine box survives;
      * the keeper's bbox NEVER changes, so absorption cannot grow a box
        and therefore cannot cascade into a chain-merge.

    What it does remove is the pure duplicate: a same-class box sitting
    almost entirely (>= 0.85 of its own area; strips >= 0.90) inside a
    same-shaped sibling. Absorption only deletes boxes, so iterating to a
    fixpoint terminates trivially.
    """
    kept = [dict(det) for det in detections]
    changed = True
    while changed:
        changed = False
        for i, keeper in enumerate(kept):
            if keeper is None:
                continue
            for j, candidate in enumerate(kept):
                if i == j or candidate is None:
                    continue
                if _absorbs(keeper, candidate,
                            bbox_format=bbox_format,
                            resolution_scale=resolution_scale):
                    _record_absorption(keeper, candidate)
                    kept[j] = None
                    changed = True
    return [det for det in kept if det is not None]


def _absorbs(
    keeper: Dict[str, Any],
    candidate: Dict[str, Any],
    *,
    bbox_format: str,
    resolution_scale: float,
) -> bool:
    if keeper.get("view") != candidate.get("view"):
        return False
    left_class = _normalized(keeper.get("class_name"))
    right_class = _normalized(candidate.get("class_name"))
    if not left_class or left_class != right_class:
        return False
    family = _fusion_family(left_class)
    if family == "diffuse":
        return False
    try:
        keeper_box = _to_xyxy(keeper.get("bbox", []), bbox_format)
        candidate_box = _to_xyxy(candidate.get("bbox", []), bbox_format)
    except ValueError:
        return False

    keeper_strip = _shape_profile(keeper_box)["aspect"] >= 3.0
    candidate_strip = _shape_profile(candidate_box)["aspect"] >= 3.0
    if keeper_strip != candidate_strip:
        return False              # tick-in-strip granularity survives
    if keeper_strip and _separate_elongated_defects(
        keeper_box, candidate_box, left_class,
        resolution_scale=resolution_scale,
    ):
        return False              # distinct parallel strips survive

    threshold = 0.90 if keeper_strip else 0.85
    if _overlap_over_min_area(keeper_box, candidate_box) < threshold:
        return False
    # the SMALLER box is absorbed; keeper must be the larger-or-equal one
    return _area_xyxy(keeper_box) >= _area_xyxy(candidate_box)


def _record_absorption(keeper: Dict[str, Any], candidate: Dict[str, Any]) -> None:
    absorbed = list(keeper.get("absorbed_duplicates") or [])
    absorbed.append({
        "class_name": candidate.get("class_name"),
        "bbox": candidate.get("bbox"),
        "confidence": round(float(candidate.get("confidence", 0.0) or 0.0), 4),
        "proposal_sources": _as_string_list(candidate.get("proposal_sources")),
    })
    keeper["absorbed_duplicates"] = absorbed
    final_confidence = max(
        float(keeper.get("confidence", 0.0) or 0.0),
        float(candidate.get("confidence", 0.0) or 0.0),
    )
    keeper["confidence"] = final_confidence
    keeper["_fusion_members"] = [
        *_fusion_members(keeper),
        *_fusion_members(candidate),
    ]
    _apply_final_fusion_metadata(
        keeper,
        keeper["_fusion_members"],
        final_confidence=final_confidence,
    )


def _normalized(class_name: Any) -> str:
    return str(class_name or "").strip().lower()


def _same_view_match(
    left: Dict[str, Any],
    right: Dict[str, Any],
    *,
    iou_threshold: float,
    overlap_min_threshold: float,
    containment_area_ratio_threshold: float,
    resolution_scale: float,
) -> bool:
    if left.get("view") != right.get("view"):
        return False
    left_class = str(left.get("class_name") or "")
    right_class = str(right.get("class_name") or "")
    if not _classes_can_fuse(left_class, right_class):
        return False

    left_box = left["_bbox_xyxy"]
    right_box = right["_bbox_xyxy"]
    class_name = _fusion_rule_class(left_class, right_class)
    rule = _family_rule(
        class_name,
        iou_threshold=iou_threshold,
        overlap_min_threshold=overlap_min_threshold,
        containment_area_ratio_threshold=containment_area_ratio_threshold,
    )
    if _separate_elongated_defects(
        left_box,
        right_box,
        class_name,
        resolution_scale=resolution_scale,
    ):
        return False
    iou_value = _iou_xyxy(left_box, right_box)
    if iou_value >= rule["iou_threshold"]:
        return True
    if _same_local_defect_area(
        left_box,
        right_box,
        left_class=left_class,
        right_class=right_class,
        class_name=class_name,
        resolution_scale=resolution_scale,
    ):
        return True
    if _area_ratio(left_box, right_box) < rule["containment_area_ratio_threshold"]:
        return False
    return _overlap_over_min_area(left_box, right_box) >= rule["overlap_min_threshold"]


def _classes_can_fuse(left_class: str, right_class: str) -> bool:
    return classes_can_fuse_for_proposal(left_class, right_class)


def _fusion_rule_class(left_class: str, right_class: str) -> str:
    if _fusion_family(left_class) == _fusion_family(right_class):
        return left_class
    return ""


def _merge_group(
    group: Sequence[Dict[str, Any]],
    *,
    bbox_format: str,
) -> Dict[str, Any]:
    if len(group) == 1:
        return _finalize_singleton(group[0])

    ordered = sorted(
        group,
        key=lambda item: float(item.get("confidence", 0.0) or 0.0),
        reverse=True,
    )
    best = dict(ordered[0])
    merged_xyxy = _merged_bbox_xyxy(group, ordered)
    members = [
        member
        for item in group
        for member in _fusion_members(item)
    ]
    proposal_sources = sorted({member["source"] for member in members})
    max_confidence = max(float(item.get("confidence", 0.0) or 0.0) for item in group)

    best["bbox"] = _from_xyxy(merged_xyxy, bbox_format)
    best["source"] = "fused"
    best["fusion_family"] = _fusion_family(str(best.get("class_name") or ""))
    boosted_confidence = _boost_confidence(max_confidence, len(proposal_sources))
    best["confidence"] = boosted_confidence
    best["consensus_sources"] = ["detector"]
    best["consensus_count"] = 1
    best["_fusion_members"] = members
    _apply_final_fusion_metadata(
        best,
        members,
        final_confidence=boosted_confidence,
    )
    return best


def _finalize_singleton(detection: Dict[str, Any]) -> Dict[str, Any]:
    det = dict(detection)
    det.setdefault("fusion_family", _fusion_family(str(det.get("class_name") or "")))
    members = _fusion_members(det)
    det["_fusion_members"] = members
    final_confidence = float(det.get("confidence", 0.0) or 0.0)
    _apply_final_fusion_metadata(
        det,
        members,
        final_confidence=final_confidence,
    )
    return det


def _apply_final_fusion_metadata(
    detection: Dict[str, Any],
    members: Sequence[Dict[str, Any]],
    *,
    final_confidence: float,
) -> None:
    """Project one internally aligned member ledger onto public metadata.

    This is deliberately called after both ordinary fusion and containment
    absorption.  It prevents the post-pass from leaving provenance arrays,
    confidence fields, or the group ID describing only the pre-absorption
    subset.
    """
    ordered = sorted(members, key=_member_sort_key)
    proposal_sources = sorted({
        str(member["source"]).strip() or "unknown"
        for member in ordered
    })
    raw_confidences = [float(member["confidence"]) for member in ordered]

    detection["_fusion_members"] = ordered
    detection["proposal_sources"] = proposal_sources
    detection["proposal_source_count"] = len(proposal_sources)
    detection["fused_group_size"] = len(ordered)
    detection["fused_member_sources"] = [str(member["source"]) for member in ordered]
    detection["fused_member_confidences"] = [
        round(confidence, 4) for confidence in raw_confidences
    ]
    detection["fused_member_classes"] = [
        str(member["class_name"]) for member in ordered
    ]
    # Preserve positional alignment even when an upstream proposal did not
    # provide an ID; an empty string is an explicit missing member ID.
    detection["fused_member_detection_ids"] = [
        str(member["detection_id"]) for member in ordered
    ]
    detection["pre_fusion_confidence"] = max(raw_confidences, default=0.0)
    detection["post_fusion_confidence"] = float(final_confidence)
    independent_sources = {
        source for source in proposal_sources
        if source.lower() not in {"fused", "unknown"}
    }
    detection["independent_corroboration"] = len(independent_sources) >= 2
    detection["consensus_group_id"] = _consensus_group_id(detection, ordered)


def _fusion_members(detection: Dict[str, Any]) -> List[Dict[str, Any]]:
    members = detection.get("_fusion_members")
    if isinstance(members, list) and members:
        return [dict(member) for member in members]
    try:
        bbox_xyxy = _to_xyxy(detection.get("bbox", []), "xywh")
    except ValueError:
        bbox_xyxy = []
    return _member_records(
        detection,
        bbox_xyxy=bbox_xyxy,
        proposal_source=_proposal_source_identity(detection),
    )


def _member_records(
    detection: Dict[str, Any],
    *,
    bbox_xyxy: Sequence[float],
    proposal_source: str,
) -> List[Dict[str, Any]]:
    """Normalize raw or previously fused input into aligned member records."""
    member_sources = [
        source.strip()
        for source in _as_member_string_list(detection.get("fused_member_sources"))
    ]
    member_confidences = _as_float_list(detection.get("fused_member_confidences"))
    member_classes = _as_member_string_list(detection.get("fused_member_classes"))
    member_ids = _as_member_string_list(detection.get("fused_member_detection_ids"))
    proposal_source_set = {
        source.strip()
        for source in _as_string_list(detection.get("proposal_sources"))
        if source.strip().lower() != "fused"
    }
    if proposal_source.lower() == "fused":
        if not proposal_source_set:
            proposal_source_set.add("unknown")
    else:
        proposal_source_set.add(proposal_source)
    proposal_sources = sorted(proposal_source_set)
    fallback_source = (
        next(
            (
                source
                for source in [*member_sources, *proposal_sources]
                if source.lower() not in {"", "fused", "unknown"}
            ),
            proposal_sources[0] if proposal_sources else "unknown",
        )
        if proposal_source.lower() == "fused"
        else proposal_source
    )
    try:
        declared_size = max(0, int(detection.get("fused_group_size") or 0))
    except (TypeError, ValueError):
        declared_size = 0
    member_count = max(
        1,
        declared_size,
        len(member_sources),
        len(member_confidences),
        len(member_classes),
        len(member_ids),
        len(proposal_sources),
    )
    raw_confidence = float(
        detection.get("pre_fusion_confidence")
        if detection.get("pre_fusion_confidence") is not None
        else detection.get("confidence", 0.0) or 0.0
    )
    class_name = str(detection.get("class_name") or "")
    detection_id = str(detection.get("detection_id") or "")
    bbox = [float(value) for value in bbox_xyxy]

    records: List[Dict[str, Any]] = []
    for index in range(member_count):
        source = (
            member_sources[index]
            if (
                index < len(member_sources)
                and member_sources[index]
                and member_sources[index].lower() != "fused"
            )
            else proposal_sources[index]
            if index < len(proposal_sources)
            else fallback_source
        )
        records.append({
            "source": source,
            "confidence": (
                member_confidences[index]
                if index < len(member_confidences)
                else raw_confidence
            ),
            "class_name": (
                member_classes[index]
                if index < len(member_classes)
                else class_name
            ),
            "detection_id": (
                member_ids[index]
                if index < len(member_ids)
                else detection_id
                if index == 0
                else ""
            ),
            "bbox_xyxy": bbox,
        })
    return records


def _member_sort_key(member: Dict[str, Any]) -> tuple[Any, ...]:
    return (
        -float(member.get("confidence", 0.0) or 0.0),
        str(member.get("source") or ""),
        str(member.get("class_name") or ""),
        tuple(round(float(value), 6) for value in member.get("bbox_xyxy", [])),
        str(member.get("detection_id") or ""),
    )


def _boost_confidence(confidence: float, proposal_source_count: int) -> float:
    if proposal_source_count >= 3:
        return max(confidence, min(0.95, confidence + 0.15))
    if proposal_source_count == 2:
        return max(confidence, min(0.90, confidence + 0.10))
    return confidence


def _merged_bbox_xyxy(
    group: Sequence[Dict[str, Any]],
    ordered_by_confidence: Sequence[Dict[str, Any]],
) -> List[float]:
    if _group_area_ratio(group) < 0.35:
        return [float(value) for value in ordered_by_confidence[0]["_bbox_xyxy"]]
    weights = [max(float(item.get("confidence", 0.0) or 0.0), 0.01) for item in group]
    total_weight = sum(weights) or 1.0
    return [
        sum(item["_bbox_xyxy"][coord] * weight for item, weight in zip(group, weights))
        / total_weight
        for coord in range(4)
    ]


def _group_area_ratio(group: Sequence[Dict[str, Any]]) -> float:
    areas = [_area_xyxy(item["_bbox_xyxy"]) for item in group]
    if not areas:
        return 1.0
    return min(areas) / max(max(areas), 1e-6)


def _proposal_source_identity(detection: Dict[str, Any]) -> str:
    source = str(detection.get("source") or "detector")
    model_id = detection.get("model_id") or detection.get("specialist_source")
    if model_id:
        return f"{source}:{model_id}"
    return source


def _family_rule(
    class_name: str,
    *,
    iou_threshold: float,
    overlap_min_threshold: float,
    containment_area_ratio_threshold: float,
) -> Dict[str, float]:
    family = _fusion_family(class_name)
    if family == "diffuse":
        return {
            "iou_threshold": max(iou_threshold, 0.65),
            "overlap_min_threshold": max(overlap_min_threshold, 0.90),
            "containment_area_ratio_threshold": max(
                containment_area_ratio_threshold,
                0.55,
            ),
        }
    if family == "elongated_structural":
        return {
            "iou_threshold": min(iou_threshold, 0.50),
            "overlap_min_threshold": max(overlap_min_threshold, 0.85),
            "containment_area_ratio_threshold": containment_area_ratio_threshold,
        }
    if family == "structural_edge":
        return {
            "iou_threshold": min(iou_threshold, 0.45),
            "overlap_min_threshold": overlap_min_threshold,
            "containment_area_ratio_threshold": min(
                containment_area_ratio_threshold,
                0.25,
            ),
        }
    return {
        "iou_threshold": iou_threshold,
        "overlap_min_threshold": overlap_min_threshold,
        "containment_area_ratio_threshold": containment_area_ratio_threshold,
    }


def _fusion_family(class_name: str) -> str:
    return fusion_family_for_class(class_name)


def _separate_elongated_defects(
    left: Sequence[float],
    right: Sequence[float],
    class_name: str,
    *,
    resolution_scale: float = 1.0,
) -> bool:
    if not is_elongated_fusion_class(class_name):
        return False

    left_shape = _shape_profile(left)
    right_shape = _shape_profile(right)
    if left_shape["aspect"] < 3.0 or right_shape["aspect"] < 3.0:
        return False
    if left_shape["orientation"] != right_shape["orientation"]:
        return True

    if left_shape["orientation"] == "vertical":
        left_center = (left[0] + left[2]) / 2.0
        right_center = (right[0] + right[2]) / 2.0
        minor_distance = abs(left_center - right_center)
        long_overlap = _axis_overlap_ratio(left[1], left[3], right[1], right[3])
    else:
        left_center = (left[1] + left[3]) / 2.0
        right_center = (right[1] + right[3]) / 2.0
        minor_distance = abs(left_center - right_center)
        long_overlap = _axis_overlap_ratio(left[0], left[2], right[0], right[2])

    avg_minor = (left_shape["minor"] + right_shape["minor"]) / 2.0
    avg_major = (left_shape["major"] + right_shape["major"]) / 2.0
    minor_distance_threshold = max(
        avg_minor * 0.50,
        avg_major * 0.01,
        _scaled_px(1.0, resolution_scale),
    )
    if minor_distance > minor_distance_threshold:
        return True
    return long_overlap < 0.55


def _same_local_defect_area(
    left: Sequence[float],
    right: Sequence[float],
    *,
    left_class: str,
    right_class: str,
    class_name: str,
    resolution_scale: float,
) -> bool:
    """Return True for duplicate same-class structural boxes around one area."""
    if str(left_class).strip().lower() != str(right_class).strip().lower():
        return False
    family = _fusion_family(class_name)
    if family not in {"elongated_structural", "structural_edge"}:
        return False
    if _area_ratio(left, right) < 0.60:
        return False
    if _overlap_over_min_area(left, right) < 0.50:
        return False

    min_area = min(_area_xyxy(left), _area_xyxy(right))
    if min_area <= 0:
        return False
    center_distance = _center_distance_xyxy(left, right)
    distance_threshold = max(
        _scaled_px(3.0, resolution_scale),
        math.sqrt(min_area) * 0.40,
    )
    return center_distance <= distance_threshold


def _resolution_scale(image_width: int | None, image_height: int | None) -> float:
    if not image_width and not image_height:
        return 1.0
    long_side = max(float(image_width or 0), float(image_height or 0))
    if not math.isfinite(long_side) or long_side <= 0:
        return 1.0
    return long_side / 1200.0


def _scaled_px(value: float, resolution_scale: float) -> float:
    try:
        scale = float(resolution_scale)
    except (TypeError, ValueError):
        scale = 1.0
    if not math.isfinite(scale) or scale <= 0:
        scale = 1.0
    return float(value) * scale


def _shape_profile(bbox: Sequence[float]) -> Dict[str, float | str]:
    width = max(0.0, float(bbox[2]) - float(bbox[0]))
    height = max(0.0, float(bbox[3]) - float(bbox[1]))
    major = max(width, height)
    minor = max(min(width, height), 1e-6)
    return {
        "orientation": "vertical" if height >= width else "horizontal",
        "major": major,
        "minor": minor,
        "aspect": major / minor,
    }


def _axis_overlap_ratio(
    a1: float,
    a2: float,
    b1: float,
    b2: float,
) -> float:
    overlap = max(0.0, min(a2, b2) - max(a1, b1))
    left_len = max(0.0, a2 - a1)
    right_len = max(0.0, b2 - b1)
    return overlap / max(min(left_len, right_len), 1e-6)


def _center_distance_xyxy(left: Sequence[float], right: Sequence[float]) -> float:
    left_center = ((left[0] + left[2]) / 2.0, (left[1] + left[3]) / 2.0)
    right_center = ((right[0] + right[2]) / 2.0, (right[1] + right[3]) / 2.0)
    return math.hypot(left_center[0] - right_center[0], left_center[1] - right_center[1])


def _consensus_group_id(
    detection: Dict[str, Any],
    members: Sequence[Dict[str, Any]],
) -> str:
    canonical_members = sorted(
        (
            {
                "source": str(member.get("source") or ""),
                "class_name": str(member.get("class_name") or ""),
                "bbox_xyxy": [
                    round(float(value), 2)
                    for value in member.get("bbox_xyxy", [])
                ],
            }
            for member in members
        ),
        key=lambda member: json.dumps(member, sort_keys=True, separators=(",", ":")),
    )
    seed = {
        "class_name": detection.get("class_name"),
        "view": detection.get("view"),
        "members": canonical_members,
    }
    payload = json.dumps(seed, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]
    view = str(seed["view"] or "view")
    class_name = str(seed["class_name"] or "defect")
    return f"{view}:{class_name}:{digest}"


def _strip_internal(detection: Dict[str, Any]) -> Dict[str, Any]:
    det = dict(detection)
    det.pop("_fusion_index", None)
    det.pop("_bbox_xyxy", None)
    det.pop("_proposal_source", None)
    det.pop("_fusion_members", None)
    return det


def _as_string_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    try:
        return [str(item) for item in value if str(item)]
    except TypeError:
        return [str(value)]


def _as_member_string_list(value: Any) -> List[str]:
    """Return a positional string list without dropping explicit blanks."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    try:
        return [str(item) if item is not None else "" for item in value]
    except TypeError:
        return [str(value)]


def _as_float_list(value: Any) -> List[float]:
    if value is None or isinstance(value, (str, bytes)):
        return []
    try:
        return [float(item) for item in value]
    except (TypeError, ValueError):
        return []


def _to_xyxy(bbox: Any, bbox_format: str) -> List[float]:
    try:
        raw_values = list(bbox)[:4]
    except TypeError as exc:
        raise ValueError("bbox must be iterable") from exc
    values = [float(value) for value in raw_values]
    if len(values) != 4:
        raise ValueError("bbox must have four values")
    if not all(math.isfinite(value) for value in values):
        raise ValueError("bbox values must be finite")
    if bbox_format == "xyxy":
        x1, y1, x2, y2 = values
        if x2 <= x1 or y2 <= y1:
            raise ValueError("bbox must have positive area")
        return [x1, y1, x2, y2]
    if bbox_format != "xywh":
        raise ValueError(f"unsupported bbox format: {bbox_format}")
    x, y, w, h = values
    if w <= 0 or h <= 0:
        raise ValueError("bbox must have positive area")
    return [x, y, x + w, y + h]


def _from_xyxy(bbox: Sequence[float], bbox_format: str) -> List[float]:
    x1, y1, x2, y2 = [float(value) for value in bbox]
    if bbox_format == "xyxy":
        return [x1, y1, x2, y2]
    return [x1, y1, max(0.0, x2 - x1), max(0.0, y2 - y1)]


def _iou_xyxy(left: Sequence[float], right: Sequence[float]) -> float:
    x1 = max(left[0], right[0])
    y1 = max(left[1], right[1])
    x2 = min(left[2], right[2])
    y2 = min(left[3], right[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    left_area = max(0.0, left[2] - left[0]) * max(0.0, left[3] - left[1])
    right_area = max(0.0, right[2] - right[0]) * max(0.0, right[3] - right[1])
    return inter / max(left_area + right_area - inter, 1e-6)


def _overlap_over_min_area(left: Sequence[float], right: Sequence[float]) -> float:
    x1 = max(left[0], right[0])
    y1 = max(left[1], right[1])
    x2 = min(left[2], right[2])
    y2 = min(left[3], right[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    left_area = max(0.0, left[2] - left[0]) * max(0.0, left[3] - left[1])
    right_area = max(0.0, right[2] - right[0]) * max(0.0, right[3] - right[1])
    return inter / max(min(left_area, right_area), 1e-6)


def _area_ratio(left: Sequence[float], right: Sequence[float]) -> float:
    left_area = _area_xyxy(left)
    right_area = _area_xyxy(right)
    return min(left_area, right_area) / max(max(left_area, right_area), 1e-6)


def _area_xyxy(bbox: Sequence[float]) -> float:
    return max(0.0, bbox[2] - bbox[0]) * max(0.0, bbox[3] - bbox[1])
