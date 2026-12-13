"""Family-aware spatial packet planning for premium defect proposals.

The planner is deliberately pure: it annotates proposal dictionaries but does
not call a model and never deletes a proposal.  The runtime can therefore emit
the complete before/after ledger in observe mode before active packet judging
is approved.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from typing import Any, Iterable, Mapping, MutableMapping, Sequence


PACKET_SCHEMA_VERSION_V1 = "family_defect_packet.v1"
PACKET_SCHEMA_VERSION = "family_defect_packet.v2"
PACKET_PLAN_SCHEMA_VERSION = "family_defect_packet_plan.v3"
COLOR_FADING_REVIEW_POLICY_VERSION = "color_fading_unconditional_human_review.v1"
COLOR_FADING_REVIEW_REASON = "color_fading_unconditional_human_review"
TEAR_CHIP_HORIZONTAL_SINGLE_HIT_RULE = "tear_chip_horizontal_single_hit_risk_v1"
TEAR_CHIP_HALF_EDGE_PACKET_RULE = "tear_chip_half_edge_singletons_v1"
PACKET_RELATIONSHIPS = {
    "same_continuous_defect",
    "co_located_distinct",
    "separate",
}
PACKET_VERDICTS = {"confirm", "reject", "review_rebox_reclass", "uncertain"}
PACKET_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "schema_version": {"type": "string", "enum": [PACKET_SCHEMA_VERSION]},
        "packet_id": {"type": "string"},
        "members": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "candidate_id": {"type": "string"},
                    "verdict": {"type": "string", "enum": sorted(PACKET_VERDICTS)},
                    "adjusted_severity": {"type": "integer", "minimum": 1, "maximum": 4},
                    "adjusted_confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "corrected_class": {"type": "string"},
                    "relationship": {
                        "type": "string",
                        "enum": sorted(PACKET_RELATIONSHIPS),
                    },
                    "canonical_candidate_id": {
                        "type": ["string", "null"],
                    },
                    "visual_evidence": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": [
                    "candidate_id",
                    "verdict",
                    "corrected_class",
                    "relationship",
                ],
                "additionalProperties": True,
            },
        },
    },
    "required": ["schema_version", "packet_id", "members"],
    "additionalProperties": True,
}

EXCLUDED_FAMILIES = {"surface_wear", "spine_issue", "spine_stress"}
MODERATE_GATE_FAMILIES = {
    "corner_wear",
    "crease_bend",
    "foxing",
    "stain",
    "tear_chip",
    "writing_marking",
}
ZERO_LOSS_FAMILIES = {
    "color_fading",
    "detached_cover",
    "missing_piece",
    "staple_issue",
    "tape",
    "water_damage",
}
OBSERVE_ONLY_FAMILIES = {"color_fading", "detached_cover", "tape"}
ACTIVATABLE_FAMILIES = MODERATE_GATE_FAMILIES | (
    ZERO_LOSS_FAMILIES - OBSERVE_ONLY_FAMILIES
)
PACKET_CALL_FAMILIES = MODERATE_GATE_FAMILIES | ZERO_LOSS_FAMILIES
CANONICAL_PACKET_FAMILIES = PACKET_CALL_FAMILIES | EXCLUDED_FAMILIES

_AUTHENTICATED_MARK_KEYS = {
    "authenticated_mark",
    "authenticated_mark_visible",
    "human_attested_authenticated_mark",
    "signature_attested",
    "witnessed_signature_attested",
}


def canonical_family(value: Any) -> str:
    family = str(value or "").strip().lower()
    if family in {"spine_split", "spine_tick", "spine_ticks"}:
        return "spine_issue"
    if family == "staple_detached":
        return "staple_issue"
    return family


def requires_color_fading_human_review(detection: Mapping[str, Any]) -> bool:
    """Return whether a proposal is covered by the fail-closed fading policy.

    The detector family is the immutable family of record for this policy.  We
    also inspect the effective class so a proposal reclassified *to*
    color_fading cannot enter automated grading.  A proposal reclassified away
    from color_fading remains covered: the judge result is audit evidence, not
    permission to bypass the signed disposition.
    """

    detector_family = canonical_family(
        detection.get("family_of_record")
        or detection.get("detector_class_name")
        or detection.get("family")
        or detection.get("class_name")
    )
    effective_family = canonical_family(detection.get("class_name"))
    return "color_fading" in {detector_family, effective_family}


def apply_color_fading_scoring_disposition(
    row: Mapping[str, Any],
) -> dict[str, Any]:
    """Project a P4/P5 member into the symmetric color-fading score contract.

    Raw judge output is copied to an audit-only field.  The family-of-record is
    frozen before either model arm runs, so both arms receive the same
    abstention and grade-exclusion treatment regardless of their verdict.
    """

    projected = dict(row)
    if not requires_color_fading_human_review(projected):
        return projected
    raw_verdict = next(
        (
            projected.get(key)
            for key in ("judge_verdict", "vlm_verdict", "verdict")
            if projected.get(key) is not None
        ),
        None,
    )
    projected.update(
        {
            "judge_verdict_audit_only": raw_verdict,
            "scoring_prediction": "unresolved",
            "scoring_disposition": "abstention",
            "scoring_abstention_reason": COLOR_FADING_REVIEW_REASON,
            "automated_grade_eligible": False,
            "color_fading_review_policy_version": (
                COLOR_FADING_REVIEW_POLICY_VERSION
            ),
        }
    )
    return projected


def is_authenticated_mark(detection: Mapping[str, Any]) -> bool:
    if canonical_family(detection.get("class_name")) != "writing_marking":
        return False
    return any(bool(detection.get(key)) for key in _AUTHENTICATED_MARK_KEYS)


def _bbox_xyxy(detection: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    raw = detection.get("bbox") or []
    if not isinstance(raw, (list, tuple)) or len(raw) < 4:
        return None
    try:
        x, y, width, height = (float(value) for value in raw[:4])
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (x, y, width, height)):
        return None
    if width <= 0.0 or height <= 0.0:
        return None
    return x, y, x + width, y + height


def _area(box: tuple[float, float, float, float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def overlap_metrics(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> tuple[float, float]:
    width = max(0.0, min(first[2], second[2]) - max(first[0], second[0]))
    height = max(0.0, min(first[3], second[3]) - max(first[1], second[1]))
    intersection = width * height
    first_area = _area(first)
    second_area = _area(second)
    union = first_area + second_area - intersection
    smaller = min(first_area, second_area)
    return (
        intersection / union if union > 0.0 else 0.0,
        intersection / smaller if smaller > 0.0 else 0.0,
    )


def _gap(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> tuple[float, float]:
    horizontal = max(0.0, max(first[0], second[0]) - min(first[2], second[2]))
    vertical = max(0.0, max(first[1], second[1]) - min(first[3], second[3]))
    return horizontal, vertical


def _edge_anchor(
    box: tuple[float, float, float, float],
    image_width: int,
    image_height: int,
    *,
    edge_band: float = 0.08,
) -> str:
    width = max(float(image_width), 1.0)
    height = max(float(image_height), 1.0)
    distances = {
        "left": box[0] / width,
        "top": box[1] / height,
        "right": (width - box[2]) / width,
        "bottom": (height - box[3]) / height,
    }
    edge, distance = min(distances.items(), key=lambda item: (item[1], item[0]))
    return edge if distance <= edge_band else "interior"


def _half_edge_bucket(
    box: tuple[float, float, float, float],
    image_width: int,
    image_height: int,
) -> str:
    """Return a conservative half-edge routing bucket for an edge proposal."""

    edge = _edge_anchor(box, image_width, image_height)
    if edge == "interior":
        return ""
    if edge in {"top", "bottom"}:
        center = (box[0] + box[2]) / 2.0 / max(float(image_width), 1.0)
        half = "left" if center < 0.5 else "right"
    else:
        center = (box[1] + box[3]) / 2.0 / max(float(image_height), 1.0)
        half = "top" if center < 0.5 else "bottom"
    return f"{edge}_{half}"


def _corner_anchor(
    box: tuple[float, float, float, float],
    image_width: int,
    image_height: int,
) -> str:
    cx = (box[0] + box[2]) / 2.0
    cy = (box[1] + box[3]) / 2.0
    horizontal = "left" if cx <= max(image_width, 1) / 2.0 else "right"
    vertical = "top" if cy <= max(image_height, 1) / 2.0 else "bottom"
    return f"{vertical}_{horizontal}"


def _staple_anchor(
    box: tuple[float, float, float, float],
    image_height: int,
) -> str:
    cy = (box[1] + box[3]) / 2.0 / max(float(image_height), 1.0)
    if cy < 0.40:
        return "top"
    if cy > 0.60:
        return "bottom"
    return "middle"


def _overlaps(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
    *,
    iou_threshold: float,
    ios_threshold: float,
) -> bool:
    iou, over_smaller = overlap_metrics(first, second)
    return iou >= iou_threshold or over_smaller >= ios_threshold


def _nearby_edge_chain(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
    image_width: int,
    image_height: int,
) -> bool:
    first_edge = _edge_anchor(first, image_width, image_height)
    second_edge = _edge_anchor(second, image_width, image_height)
    if first_edge == "interior" or first_edge != second_edge:
        return False
    horizontal_gap, vertical_gap = _gap(first, second)
    if first_edge in {"top", "bottom"}:
        return horizontal_gap <= max(image_width, 1) * 0.012 and vertical_gap <= max(
            first[3] - first[1], second[3] - second[1]
        )
    return vertical_gap <= max(image_height, 1) * 0.012 and horizontal_gap <= max(
        first[2] - first[0], second[2] - second[0]
    )


def _nearby_collinear_crease(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
    image_width: int,
    image_height: int,
) -> bool:
    first_w, first_h = first[2] - first[0], first[3] - first[1]
    second_w, second_h = second[2] - second[0], second[3] - second[1]
    first_horizontal = first_w >= first_h * 2.0
    second_horizontal = second_w >= second_h * 2.0
    first_vertical = first_h >= first_w * 2.0
    second_vertical = second_h >= second_w * 2.0
    horizontal_gap, vertical_gap = _gap(first, second)
    if first_horizontal and second_horizontal:
        first_cy = (first[1] + first[3]) / 2.0
        second_cy = (second[1] + second[3]) / 2.0
        return (
            abs(first_cy - second_cy) <= max(first_h, second_h)
            and horizontal_gap <= max(image_width, 1) * 0.015
        )
    if first_vertical and second_vertical:
        first_cx = (first[0] + first[2]) / 2.0
        second_cx = (second[0] + second[2]) / 2.0
        return (
            abs(first_cx - second_cx) <= max(first_w, second_w)
            and vertical_gap <= max(image_height, 1) * 0.015
        )
    return False


def same_family_connected(
    first: Mapping[str, Any],
    second: Mapping[str, Any],
    *,
    image_width: int,
    image_height: int,
    iou_threshold: float = 0.50,
    ios_threshold: float = 0.80,
) -> bool:
    family = canonical_family(first.get("class_name"))
    if not family or family != canonical_family(second.get("class_name")):
        return False
    if family in EXCLUDED_FAMILIES:
        return False
    first_box = _bbox_xyxy(first)
    second_box = _bbox_xyxy(second)
    if first_box is None or second_box is None:
        return False
    base_overlap = _overlaps(
        first_box,
        second_box,
        iou_threshold=iou_threshold,
        ios_threshold=ios_threshold,
    )
    if family == "corner_wear":
        return base_overlap and _corner_anchor(
            first_box, image_width, image_height
        ) == _corner_anchor(second_box, image_width, image_height)
    if family == "staple_issue":
        return base_overlap and _staple_anchor(first_box, image_height) == _staple_anchor(
            second_box, image_height
        )
    if family in {"tear_chip", "missing_piece"}:
        return base_overlap or _nearby_edge_chain(
            first_box, second_box, image_width, image_height
        )
    if family == "crease_bend":
        return base_overlap or _nearby_collinear_crease(
            first_box, second_box, image_width, image_height
        )
    return base_overlap


def cross_family_connected(
    first: Mapping[str, Any],
    second: Mapping[str, Any],
    *,
    iou_threshold: float = 0.50,
    ios_threshold: float = 0.80,
) -> bool:
    first_family = canonical_family(first.get("class_name"))
    second_family = canonical_family(second.get("class_name"))
    if (
        not first_family
        or first_family == second_family
        or first_family in EXCLUDED_FAMILIES
        or second_family in EXCLUDED_FAMILIES
    ):
        return False
    first_box = _bbox_xyxy(first)
    second_box = _bbox_xyxy(second)
    return bool(
        first_box
        and second_box
        and _overlaps(
            first_box,
            second_box,
            iou_threshold=iou_threshold,
            ios_threshold=ios_threshold,
        )
    )


def _stable_id(prefix: str, parts: Iterable[Any]) -> str:
    raw = json.dumps([str(part) for part in parts], separators=(",", ":"), sort_keys=False)
    return f"{prefix}_{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]}"


def packet_split_child_id(
    parent_packet_id: str,
    *,
    depth: int,
    child_index: int,
    member_ids: Sequence[str],
) -> str:
    return _stable_id(
        "fdps",
        [parent_packet_id, depth, child_index, *sorted(str(value) for value in member_ids)],
    )


def packet_call_id(packet_id: str, *, depth: int, ordinal: int) -> str:
    return _stable_id("fpc", [packet_id, depth, ordinal])


def _components(
    items: Sequence[MutableMapping[str, Any]],
    predicate: Any,
) -> list[list[MutableMapping[str, Any]]]:
    if len(items) < 2:
        return []
    parent = list(range(len(items)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    for left in range(len(items)):
        for right in range(left + 1, len(items)):
            if predicate(items[left], items[right]):
                union(left, right)
    groups: dict[int, list[MutableMapping[str, Any]]] = {}
    for index, item in enumerate(items):
        groups.setdefault(find(index), []).append(item)
    return [group for group in groups.values() if len(group) > 1]


def _canonical_member(group: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    return max(
        group,
        key=lambda row: (
            float(row.get("confidence") or 0.0),
            -(_area(_bbox_xyxy(row)) if _bbox_xyxy(row) is not None else 0.0),
            str(row.get("detection_id") or ""),
        ),
    )


def _annotate_group(
    group: Sequence[MutableMapping[str, Any]],
    *,
    id_key: str,
    prefix: str,
    view: str,
) -> str:
    member_ids = sorted(str(row.get("detection_id") or "") for row in group)
    group_id = _stable_id(prefix, [view, *member_ids])
    class_names = sorted({canonical_family(row.get("class_name")) for row in group})
    canonical = _canonical_member(group)
    canonical_id = str(canonical.get("detection_id") or "")
    boxes = [box for row in group if (box := _bbox_xyxy(row)) is not None]
    union_bbox = []
    if boxes:
        x1 = min(box[0] for box in boxes)
        y1 = min(box[1] for box in boxes)
        x2 = max(box[2] for box in boxes)
        y2 = max(box[3] for box in boxes)
        union_bbox = [x1, y1, x2 - x1, y2 - y1]
    for row in group:
        row[id_key] = group_id
        row[f"{id_key}_size"] = len(group)
        row[f"{id_key}_member_ids"] = member_ids
        row[f"{id_key}_class_names"] = class_names
        row[f"{id_key}_canonical_candidate_id"] = canonical_id
        row[f"{id_key}_bbox_xywh"] = [round(value, 4) for value in union_bbox]
    return group_id


def annotate_family_packets(
    detections: Sequence[MutableMapping[str, Any]],
    *,
    view: str,
    image_width: int,
    image_height: int,
    mode: str = "observe",
    max_members: int = 0,
    mixed_max_members: int | None = None,
) -> dict[str, Any]:
    """Annotate same-family clusters, cross-family regions, and judge packets.

    ``mode=active`` marks moderate and supported zero-loss packets eligible.
    Observe-only, authenticated-mark, and excluded families are never activated
    by this planner. The runtime default remains observe-only; promotion still
    requires the external family gate.
    """

    normalized_mode = str(mode or "observe").strip().lower()
    if normalized_mode not in {"off", "observe", "active"}:
        normalized_mode = "observe"
    for row in detections:
        # Flat-view packet work is explicitly out of scope for these families.
        # Do not even add telemetry fields: the frozen replay contract requires
        # the detection dictionaries to remain byte-for-byte unchanged.
        if canonical_family(row.get("class_name")) in EXCLUDED_FAMILIES:
            continue
        for key in (
            "same_family_cluster_id",
            "same_family_cluster_id_size",
            "same_family_cluster_id_member_ids",
            "same_family_cluster_id_class_names",
            "same_family_cluster_id_canonical_candidate_id",
            "same_family_cluster_id_bbox_xywh",
            "cross_family_region_id",
            "cross_family_region_id_size",
            "cross_family_region_id_member_ids",
            "cross_family_region_id_class_names",
            "cross_family_region_id_canonical_candidate_id",
            "cross_family_region_id_bbox_xywh",
            "family_packet_id",
            "family_packet_member_ids",
            "family_packet_member_count",
            "family_packet_families",
            "family_packet_cross_family",
            "family_packet_canonical_candidate_id",
            "family_packet_continuous_group_id",
            "family_packet_active_eligible",
            "family_packet_consolidation_eligible",
            "family_packet_authenticated_mark_bypass",
            "family_packet_grouping_rule",
            "family_packet_routing_only",
            "tear_chip_half_edge_bucket",
        ):
            row.pop(key, None)
        row["family_packet_mode"] = normalized_mode
        row["family_packet_schema_version"] = PACKET_SCHEMA_VERSION
        row["family_packet_excluded"] = False

    in_scope = [
        row
        for row in detections
        if canonical_family(row.get("class_name")) not in EXCLUDED_FAMILIES
        and not row.get("pre_vlm_heuristic_active_suppressed")
        and _bbox_xyxy(row) is not None
    ]
    same_groups: list[list[MutableMapping[str, Any]]] = []
    by_family: dict[str, list[MutableMapping[str, Any]]] = {}
    for row in in_scope:
        by_family.setdefault(canonical_family(row.get("class_name")), []).append(row)
    for family, rows in sorted(by_family.items()):
        groups = _components(
            rows,
            lambda left, right: same_family_connected(
                left,
                right,
                image_width=image_width,
                image_height=image_height,
            ),
        )
        for group in groups:
            _annotate_group(
                group,
                id_key="same_family_cluster_id",
                prefix="sfc",
                view=view,
            )
        same_groups.extend(groups)

    cross_groups = _components(in_scope, cross_family_connected)
    cross_groups = [
        group
        for group in cross_groups
        if len({canonical_family(row.get("class_name")) for row in group}) > 1
    ]
    for group in cross_groups:
        _annotate_group(
            group,
            id_key="cross_family_region_id",
            prefix="cfr",
            view=view,
        )

    packet_members: dict[str, list[MutableMapping[str, Any]]] = {}
    packet_grouping_rules: dict[str, str] = {}
    for row in in_scope:
        cross_region_id = str(row.get("cross_family_region_id") or "")
        same_cluster_id = str(row.get("same_family_cluster_id") or "")
        source_id = cross_region_id or same_cluster_id
        if not source_id:
            continue
        packet_members.setdefault(source_id, []).append(row)
        packet_grouping_rules[source_id] = (
            "cross_family_overlap_v1"
            if cross_region_id
            else "same_family_continuous_v1"
        )

    # This routing-only pass groups tear/chip candidates that otherwise consume
    # individual judge calls. Same half-edge membership does not prove physical
    # continuity, so these packets can never automatically consolidate findings.
    tear_half_edge_groups: dict[str, list[MutableMapping[str, Any]]] = {}
    for row in in_scope:
        if row.get("cross_family_region_id") or row.get("same_family_cluster_id"):
            continue
        if canonical_family(row.get("class_name")) != "tear_chip":
            continue
        box = _bbox_xyxy(row)
        if box is None:
            continue
        bucket = _half_edge_bucket(box, image_width, image_height)
        if not bucket:
            continue
        row["tear_chip_half_edge_bucket"] = bucket
        tear_half_edge_groups.setdefault(bucket, []).append(row)
    tear_half_edge_packet_count = 0
    tear_half_edge_member_count = 0
    for bucket, members in sorted(tear_half_edge_groups.items()):
        if len(members) < 2:
            continue
        source_id = _stable_id("tch", [view, bucket])
        packet_members[source_id] = members
        packet_grouping_rules[source_id] = TEAR_CHIP_HALF_EDGE_PACKET_RULE
        tear_half_edge_packet_count += 1
        tear_half_edge_member_count += len(members)

    packets: list[dict[str, Any]] = []
    positive_limit = max(0, int(max_members or 0))
    mixed_positive_limit = (
        positive_limit
        if mixed_max_members is None
        else max(0, int(mixed_max_members or 0))
    )
    for source_id, members in sorted(packet_members.items()):
        grouping_rule = packet_grouping_rules.get(
            source_id, "same_family_continuous_v1"
        )
        routing_only = grouping_rule == TEAR_CHIP_HALF_EDGE_PACKET_RULE
        ordered = sorted(members, key=lambda row: str(row.get("detection_id") or ""))
        source_families = {
            canonical_family(row.get("class_name")) for row in ordered
        }
        member_limit = (
            mixed_positive_limit if len(source_families) > 1 else positive_limit
        )
        chunks = (
            [ordered[index : index + member_limit] for index in range(0, len(ordered), member_limit)]
            if member_limit > 0
            else [ordered]
        )
        for chunk_index, chunk in enumerate(chunks, start=1):
            member_ids = [str(row.get("detection_id") or "") for row in chunk]
            families = sorted({canonical_family(row.get("class_name")) for row in chunk})
            packet_id = _stable_id("fdp", [view, source_id, chunk_index, *member_ids])
            authenticated_mark = any(is_authenticated_mark(row) for row in chunk)
            active_eligible = (
                normalized_mode == "active"
                and len(chunk) > 1
                and not authenticated_mark
                and set(families) <= PACKET_CALL_FAMILIES
            )
            automatic_consolidation_eligible = (
                not routing_only
                and not authenticated_mark
                and set(families) <= ACTIVATABLE_FAMILIES
            )
            canonical = _canonical_member(chunk)
            canonical_id = str(canonical.get("detection_id") or "")
            packet = {
                "packet_id": packet_id,
                "source_region_id": source_id,
                "member_ids": member_ids,
                "member_count": len(chunk),
                "families": families,
                "canonical_candidate_id": canonical_id,
                "cross_family": len(families) > 1,
                "active_eligible": active_eligible,
                "automatic_consolidation_eligible": automatic_consolidation_eligible,
                "authenticated_mark_bypass": authenticated_mark,
                "grouping_rule": grouping_rule,
                "routing_only": routing_only,
                "mode": normalized_mode,
            }
            packets.append(packet)
            for row in chunk:
                row["family_packet_id"] = packet_id
                row["family_packet_member_ids"] = member_ids
                row["family_packet_member_count"] = len(chunk)
                row["family_packet_families"] = families
                row["family_packet_cross_family"] = len(families) > 1
                row["family_packet_canonical_candidate_id"] = canonical_id
                row["family_packet_active_eligible"] = active_eligible
                row["family_packet_consolidation_eligible"] = (
                    not routing_only
                    and not authenticated_mark
                    and canonical_family(row.get("class_name")) in ACTIVATABLE_FAMILIES
                )
                row["family_packet_authenticated_mark_bypass"] = authenticated_mark
                row["family_packet_grouping_rule"] = grouping_rule
                row["family_packet_routing_only"] = routing_only

    family_counts = Counter(canonical_family(row.get("class_name")) for row in detections)
    packet_member_ids = {
        member_id for packet in packets for member_id in packet["member_ids"]
    }
    active_packets = [packet for packet in packets if packet["active_eligible"]]
    active_member_ids = {
        member_id for packet in active_packets for member_id in packet["member_ids"]
    }
    return {
        "schema_version": PACKET_PLAN_SCHEMA_VERSION,
        "mode": normalized_mode,
        "max_members": positive_limit,
        "mixed_max_members": mixed_positive_limit,
        "candidate_count": len(detections),
        "in_scope_candidate_count": len(in_scope),
        "excluded_candidate_count": len(detections) - len(in_scope),
        "heuristic_suppressed_candidate_count": sum(
            bool(row.get("pre_vlm_heuristic_active_suppressed"))
            for row in detections
        ),
        "same_family_cluster_count": len(same_groups),
        "cross_family_region_count": len(cross_groups),
        "tear_chip_half_edge_packet_count": tear_half_edge_packet_count,
        "tear_chip_half_edge_packet_member_count": tear_half_edge_member_count,
        "packet_count": len(packets),
        "packet_member_count": len(packet_member_ids),
        "active_packet_count": len(active_packets),
        "active_packet_member_count": len(active_member_ids),
        "projected_judge_units_before": len(in_scope),
        "projected_judge_units_after": (
            len(in_scope) - len(active_member_ids) + len(active_packets)
            if normalized_mode == "active"
            else len(in_scope)
        ),
        "family_counts": dict(sorted(family_counts.items())),
        "packets": packets,
    }


def active_packet_groups(
    detections: Sequence[MutableMapping[str, Any]],
    selected_ids: set[str],
) -> dict[str, list[MutableMapping[str, Any]]]:
    groups: dict[str, list[MutableMapping[str, Any]]] = {}
    for row in detections:
        detection_id = str(row.get("detection_id") or "")
        packet_id = str(row.get("family_packet_id") or "")
        if (
            packet_id
            and detection_id in selected_ids
            and bool(row.get("family_packet_active_eligible"))
        ):
            groups.setdefault(packet_id, []).append(row)
    return {
        packet_id: sorted(rows, key=lambda row: str(row.get("detection_id") or ""))
        for packet_id, rows in groups.items()
        if len(rows) > 1
        and {str(row.get("detection_id") or "") for row in rows}
        == set(rows[0].get("family_packet_member_ids") or [])
    }


def _packet_members_by_id(
    payload: Any,
    expected_ids: Sequence[str],
) -> tuple[dict[str, dict[str, Any]] | None, str]:
    if not isinstance(payload, Mapping):
        return None, "packet_response_not_object"
    members = payload.get("members")
    if not isinstance(members, list):
        return None, "packet_members_not_array"
    by_id: dict[str, dict[str, Any]] = {}
    for raw in members:
        if not isinstance(raw, Mapping):
            return None, "packet_member_not_object"
        candidate_id = str(raw.get("candidate_id") or "")
        if not candidate_id:
            return None, "packet_member_missing_candidate_id"
        if candidate_id in by_id:
            return None, "packet_member_duplicate_candidate_id"
        by_id[candidate_id] = dict(raw)
    expected = [str(value) for value in expected_ids]
    if set(by_id) != set(expected) or len(by_id) != len(expected):
        return None, "packet_member_coverage_mismatch"
    return by_id, ""


def _validate_packet_response_v1(
    payload: Any,
    expected_ids: Sequence[str],
) -> tuple[dict[str, dict[str, Any]] | None, str]:
    """Read the frozen v1 archive contract without weakening the live v2 path."""

    by_id, error = _packet_members_by_id(payload, expected_ids)
    if by_id is None:
        return None, error
    legacy_relationships = PACKET_RELATIONSHIPS | {"reclassify"}
    for row in by_id.values():
        relationship = str(row.get("relationship") or "")
        if relationship not in legacy_relationships:
            return None, "packet_member_invalid_relationship"
        verdict = str(row.get("verdict") or "").strip().lower()
        if verdict not in PACKET_VERDICTS:
            return None, "packet_member_invalid_verdict"
        if relationship == "reclassify" and str(
            row.get("corrected_class") or ""
        ).strip().lower() in {"", "same", "none", "null"}:
            return None, "packet_reclassify_missing_corrected_class"
        canonical_id = str(row.get("canonical_candidate_id") or "")
        if not canonical_id or canonical_id not in by_id:
            return None, "packet_member_invalid_canonical_candidate_id"
        if relationship == "same_continuous_defect" and not str(
            row.get("continuous_defect_id") or ""
        ):
            return None, "packet_member_missing_continuous_defect_id"
        if relationship != "same_continuous_defect":
            row.setdefault("continuous_defect_id", str(row["candidate_id"]))
    same_groups: dict[str, list[dict[str, Any]]] = {}
    for row in by_id.values():
        if row["relationship"] == "same_continuous_defect":
            same_groups.setdefault(str(row["continuous_defect_id"]), []).append(row)
    for rows in same_groups.values():
        canonical_ids = {str(row["canonical_candidate_id"]) for row in rows}
        if len(canonical_ids) != 1:
            return None, "packet_continuous_group_canonical_mismatch"
        group_member_ids = {str(row["candidate_id"]) for row in rows}
        if next(iter(canonical_ids)) not in group_member_ids:
            return None, "packet_continuous_group_canonical_outside_group"
    return by_id, ""


def _normalized_packet_corrected_class(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw == "same":
        return "same"
    normalized = canonical_family(raw)
    return normalized if normalized in CANONICAL_PACKET_FAMILIES else ""


def validate_packet_response(
    payload: Any,
    expected_ids: Sequence[str],
    *,
    schema_version: str = PACKET_SCHEMA_VERSION,
    packet_id: str = "",
    view: str = "",
) -> tuple[dict[str, dict[str, Any]] | None, str]:
    """Validate a packet response under an explicitly selected contract.

    Live callers use v2 and fail closed on missing/mismatched version stamps.
    Frozen archive readers may explicitly request v1.
    """

    if schema_version == PACKET_SCHEMA_VERSION_V1:
        return _validate_packet_response_v1(payload, expected_ids)
    if schema_version != PACKET_SCHEMA_VERSION:
        return None, "packet_response_unknown_schema_version"
    if not isinstance(payload, Mapping):
        return None, "packet_response_not_object"
    declared_version = str(payload.get("schema_version") or "")
    if not declared_version:
        return None, "packet_response_missing_schema_version"
    if declared_version != schema_version:
        return None, "packet_response_schema_version_mismatch"
    declared_packet_id = str(payload.get("packet_id") or "")
    if packet_id and declared_packet_id != packet_id:
        return None, "packet_response_packet_id_mismatch"

    by_id, error = _packet_members_by_id(payload, expected_ids)
    if by_id is None:
        return None, error
    for candidate_id, row in by_id.items():
        relationship = str(row.get("relationship") or "").strip().lower()
        if relationship not in PACKET_RELATIONSHIPS:
            return None, "packet_member_invalid_relationship"
        verdict = str(row.get("verdict") or "").strip().lower()
        if verdict not in PACKET_VERDICTS:
            return None, "packet_member_invalid_verdict"
        corrected_class = _normalized_packet_corrected_class(
            row.get("corrected_class")
        )
        if verdict == "reject":
            corrected_class = "same"
        elif not corrected_class:
            return None, "packet_member_invalid_corrected_class"
        canonical_id = str(row.get("canonical_candidate_id") or "").strip()
        if relationship == "same_continuous_defect":
            if not canonical_id or canonical_id not in by_id:
                return None, "packet_member_invalid_canonical_candidate_id"
        elif canonical_id:
            return None, "packet_member_canonical_on_non_continuous"
        row["verdict"] = verdict
        row["relationship"] = relationship
        row["corrected_class"] = corrected_class
        row["canonical_candidate_id"] = canonical_id or None
        row.pop("continuous_defect_id", None)

    same_groups: dict[str, list[dict[str, Any]]] = {}
    for row in by_id.values():
        if row["relationship"] != "same_continuous_defect":
            continue
        canonical_id = str(row["canonical_candidate_id"])
        canonical = by_id[canonical_id]
        if canonical.get("relationship") != "same_continuous_defect":
            return None, "packet_continuous_group_canonical_not_continuous"
        if str(canonical.get("canonical_candidate_id") or "") != canonical_id:
            return None, "packet_continuous_group_canonical_chain"
        if canonical.get("verdict") == "reject":
            return None, "packet_continuous_group_canonical_rejected"
        same_groups.setdefault(canonical_id, []).append(row)

    resolved_packet_id = packet_id or declared_packet_id
    for canonical_id, rows in same_groups.items():
        member_ids = sorted(str(row["candidate_id"]) for row in rows)
        group_id = _stable_id(
            "cdg",
            [view, resolved_packet_id, *member_ids],
        )
        for row in rows:
            row["family_packet_continuous_group_id"] = group_id
            row["family_packet_group_canonical_candidate_id"] = canonical_id
    return by_id, ""


def annotate_packet_consolidation_eligibility(
    members: Mapping[str, MutableMapping[str, Any]],
    detections: Sequence[Mapping[str, Any]],
) -> None:
    """Annotate validated v2 members without conflating audit and merge ids."""

    detections_by_id = {
        str(row.get("detection_id") or ""): row for row in detections
    }
    groups: dict[str, list[MutableMapping[str, Any]]] = {}
    for candidate_id, member in members.items():
        detection = detections_by_id.get(candidate_id, {})
        original_family = canonical_family(detection.get("class_name"))
        corrected = str(member.get("corrected_class") or "same")
        effective_family = (
            corrected
            if member.get("verdict") != "reject" and corrected != "same"
            else original_family
        )
        member["effective_family"] = effective_family
        member["family_packet_consolidation_eligible"] = False
        if effective_family in EXCLUDED_FAMILIES and effective_family != original_family:
            member["family_packet_excluded_reclassification"] = True
        group_id = str(member.get("family_packet_continuous_group_id") or "")
        if group_id:
            groups.setdefault(group_id, []).append(member)

    for group_id, group in groups.items():
        confirmed = [row for row in group if row.get("verdict") == "confirm"]
        canonical_id = str(
            group[0].get("family_packet_group_canonical_candidate_id") or ""
        )
        canonical = members.get(canonical_id)
        confirmed_families = {
            str(row.get("effective_family") or "") for row in confirmed
        }
        protected = any(
            bool(detections_by_id.get(str(row.get("candidate_id") or ""), {}).get(key))
            for row in group
            for key in (
                "family_packet_routing_only",
                "family_packet_authenticated_mark_bypass",
            )
        )
        eligible = (
            len(confirmed) >= 2
            and canonical is not None
            and canonical.get("verdict") == "confirm"
            and len(confirmed_families) == 1
            and next(iter(confirmed_families), "") in ACTIVATABLE_FAMILIES
            and not protected
        )
        for row in group:
            row["family_packet_group_effective_families"] = sorted(
                confirmed_families
            )
            row["family_packet_group_consolidation_eligible"] = eligible
            row["family_packet_consolidation_eligible"] = bool(
                eligible and row.get("verdict") == "confirm"
            )
            if eligible and row.get("verdict") == "confirm":
                row["final_continuous_defect_id"] = group_id
            else:
                row["final_continuous_defect_id"] = str(
                    row.get("candidate_id") or ""
                )


def packet_response_has_recoverable_verdicts(
    payload: Any,
    expected_ids: Sequence[str],
) -> bool:
    """Return true only when text repair can preserve every witnessed verdict."""

    by_id, _ = _packet_members_by_id(payload, expected_ids)
    if by_id is None:
        return False
    return all(
        str(row.get("verdict") or "").strip().lower() in PACKET_VERDICTS
        for row in by_id.values()
    )


def packet_text_has_recoverable_verdicts(
    raw_response: str,
    expected_ids: Sequence[str],
) -> bool:
    """Conservatively recognize every id/verdict pair in malformed JSON text."""

    matches = re.findall(
        r'"candidate_id"\s*:\s*"([^"]+)"(?:(?!"candidate_id").)*?'
        r'"verdict"\s*:\s*"([^"]+)"',
        str(raw_response or ""),
        flags=re.DOTALL,
    )
    witnessed: dict[str, str] = {}
    for candidate_id, verdict in matches:
        if candidate_id in witnessed:
            return False
        witnessed[candidate_id] = verdict.strip().lower()
    expected = {str(value) for value in expected_ids}
    return set(witnessed) == expected and all(
        verdict in PACKET_VERDICTS for verdict in witnessed.values()
    )


def packet_semantic_repair_prompt(
    *,
    original_prompt: str,
    raw_response: str,
    validation_error: str,
) -> str:
    """Build the single text-only semantic repair request for packet v2."""

    clipped = str(raw_response or "").strip()[:12000]
    raw_sha256 = hashlib.sha256(
        str(raw_response or "").encode("utf-8")
    ).hexdigest()
    return (
        "Repair exactly one family_defect_packet.v2 JSON response. No images are "
        "attached, so preserve every candidate verdict and every visual claim. "
        f"Validator error: {validation_error}. Invalid response SHA-256: "
        f"{raw_sha256}. Preserve relationships and canonical "
        "fields except the field or link implicated by that validator error; correct "
        "only the inconsistent contract structure. Do not add, remove, combine, or "
        "invent candidates. Return one JSON object with no markdown.\n"
        f"Original contract:\n{original_prompt}\n"
        f"Invalid response:\n{clipped}"
    )


def packet_max_tokens(member_count: int, *, configured_floor: int = 260) -> int:
    """Return a response budget sized for complete per-member packet JSON.

    Packet members require substantially more output than the legacy single-box
    judge.  The prior ``400 + 180/member`` budget truncated otherwise useful
    three-member answers, so reserve fixed contract overhead plus enough room
    for concise evidence and relationships for every member.
    """

    return max(int(configured_floor), min(16000, 1000 + 500 * max(1, member_count)))


def packet_publication_context(
    detections: Sequence[Mapping[str, Any]],
) -> str:
    """Return bounded publication-era context for packet judging.

    Identity is proposal metadata, never judge truth.  Conflicting, missing, or
    implausible years intentionally collapse to ``unknown`` so an uncertain OCR
    read cannot manufacture defect evidence.
    """

    years: set[int] = set()
    for detection in detections:
        raw = detection.get("publication_year", detection.get("year"))
        try:
            year = int(str(raw).strip())
        except (TypeError, ValueError):
            continue
        if 1800 <= year <= 2100:
            years.add(year)
    if len(years) != 1:
        return "publication_year=unknown; paper_age_prior=unknown"
    year = next(iter(years))
    if year < 1960:
        era = "historical_pre_1960"
    elif year < 1980:
        era = "silver_bronze_1960_1979"
    elif year < 2000:
        era = "modern_1980_1999"
    else:
        era = "contemporary_2000_plus"
    return f"publication_year={year}; paper_age_prior={era}"


def packet_prompt(
    packet_id: str,
    detections: Sequence[Mapping[str, Any]],
    *,
    family_guidance: Mapping[str, str] | None = None,
    image_counts: Sequence[int] | None = None,
) -> str:
    rows = []
    if image_counts is None:
        image_counts = [2] * len(detections)
    if len(image_counts) != len(detections) or any(count not in (1, 2) for count in image_counts):
        raise ValueError("one local crop or two sheets required for every packet member")
    first_image = 1
    has_horizontal_single_hit_risk = False
    routing_only = any(
        bool(detection.get("family_packet_routing_only"))
        for detection in detections
    )
    for index, detection in enumerate(detections, start=1):
        rule_ids = {
            str(value)
            for value in (detection.get("pre_vlm_heuristic_rule_ids") or [])
        }
        risk_note = ""
        if TEAR_CHIP_HORIZONTAL_SINGLE_HIT_RULE in rule_ids:
            has_horizontal_single_hit_risk = True
            risk_note = " risk=horizontal_single_hit_require_paper_integrity_evidence;"
        count = image_counts[index - 1]
        role = (
            f"Images {first_image} and {first_image + 1} are its context and zoom sheets."
            if count == 2 else f"Image {first_image} is its local crop."
        )
        first_image += count
        rows.append(
            f"M{index}: candidate_id={detection.get('detection_id')} "
            f"class={canonical_family(detection.get('class_name'))} "
            f"bbox_xywh={list(detection.get('bbox') or [])[:4]};{risk_note} "
            f"{role}"
        )
    risk_instruction = ""
    if has_horizontal_single_hit_risk:
        risk_instruction = (
            " A horizontal_single_hit risk flag is routing context, not rejection "
            "evidence. For each flagged tear/chip member, require visible torn, "
            "missing, lifted, or disrupted paper at the cover edge. Reclassify a "
            "real condition from another family; reject an intact straight edge, "
            "printing, scan boundary, or background artifact."
        )
    routing_instruction = ""
    if routing_only:
        routing_instruction = (
            " This is a routing-only half-edge packet. Its members may be "
            "spatially distinct; packet membership is not evidence that they are "
            "one defect. Preserve a separate accepted finding for each distinct "
            "physical region."
        )
    guidance_rows: list[str] = []
    if family_guidance:
        for family in dict.fromkeys(
            canonical_family(detection.get("class_name")) for detection in detections
        ):
            guidance = str(family_guidance.get(family) or "").strip()
            if guidance:
                guidance_rows.append(f"{family}: {guidance}")
    guidance_instruction = (
        "\nFamily-specific existence rules:\n" + "\n".join(guidance_rows)
        if guidance_rows
        else ""
    )
    publication_context = packet_publication_context(detections)
    return (
        "Review every numbered comic-cover defect candidate in this spatial packet. "
        "The candidates share relevant spatial routing context, but packet membership "
        "alone never proves they are duplicates. Preserve spatially distinct defects. "
        "Classification and spatial relationship are independent: corrected_class says "
        "what the defect is, while relationship says how its physical region relates to "
        "the other candidates. A reclassified member may therefore also be part of one "
        "continuous condition. For same_continuous_defect, select the member with the "
        "tightest correct box as canonical; every member in that group points directly "
        "to it, and the canonical points to itself. "
        "Use co_located_distinct when two real defect types coexist in the same area, "
        "and separate for different regions. Omit canonical_candidate_id for separate "
        "or co_located_distinct. Do not output a continuous_defect_id; the runtime "
        "derives audit group ids after validation. Use corrected_class='same' when the "
        "proposal class is correct, or one canonical family name when it is not. For a "
        "rejected non-defect use corrected_class='same'. Return a verdict for every "
        "candidate. Return JSON "
        "immediately without analysis or preamble; keep visual_evidence and reason "
        "to one short sentence each."
        f"{routing_instruction}{risk_instruction}{guidance_instruction}\n"
        "Publication context (a paper-age prior only; it never overrides visible "
        "physical evidence and is not grade or truth information): "
        f"{publication_context}.\n"
        f"packet_id={packet_id}\n"
        + "\n".join(rows)
        + "\nReturn exactly one JSON object with no markdown:\n"
        f'{{"schema_version":"{PACKET_SCHEMA_VERSION}","packet_id":"...","members":[{{'
        '"candidate_id":"...",'
        '"verdict":"confirm|reject|review_rebox_reclass|uncertain",'
        '"adjusted_severity":1,'
        '"adjusted_confidence":0.0,'
        '"corrected_class":"same|one canonical family",'
        '"relationship":"same_continuous_defect|co_located_distinct|separate",'
        '"canonical_candidate_id":"candidate id for continuous groups, otherwise null",'
        '"visual_evidence":"specific visible evidence",'
        '"reason":"concise reason"}}]}} '
        "Do not omit, combine, or invent candidate IDs."
    )
