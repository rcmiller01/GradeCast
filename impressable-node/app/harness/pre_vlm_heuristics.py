"""Conservative, auditable pre-VLM heuristic annotations.

The pass never deletes a proposal.  Observe mode records candidate actions;
active suppression additionally requires an explicitly promoted rule ID.
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Any, Mapping, MutableMapping, Sequence

from app.harness.family_pruning import (
    EXCLUDED_FAMILIES,
    OBSERVE_ONLY_FAMILIES,
    TEAR_CHIP_HORIZONTAL_SINGLE_HIT_RULE,
    _edge_anchor,
    canonical_family,
    is_authenticated_mark,
    overlap_metrics,
)


SCHEMA_VERSION = "pre_vlm_heuristic_plan.v1"
STRICT_DUPLICATE_RULE = "strict_near_duplicate_same_family_v1"
HEAVY_OVERLAP_RULE = "heavy_overlap_same_family_packet_v1"
CROSS_FAMILY_RULE = "cross_family_overlap_packet_v1"
INVALID_GEOMETRY_RULE = "impossible_geometry_v1"
OUTSIDE_IMAGE_RULE = "outside_image_bounds_v1"
ZERO_YIELD_SHADOW_RULE = "source_family_zero_yield_discovery_shadow_v1"

TEAR_CHIP_HORIZONTAL_SINGLE_HIT_PROMPT_NOTE = (
    "Pre-VLM tear/chip routing note: this is a single-hit RF-DETR proposal "
    "anchored to the top or bottom cover edge. The flag is not rejection "
    "evidence. Confirm only when the images show torn, missing, lifted, or "
    "physically disrupted paper at the edge; reclassify a real condition from "
    "another family; reject an intact straight edge, printing, scan boundary, "
    "or background artifact."
)

# These discovery buckets are telemetry only. REV37 is not a promotion slice,
# and several members overlap real defects under another class.
ZERO_YIELD_DISCOVERY_KEYS = {
    ("color_fading", "fused"),
    ("color_fading", "yolo"),
    ("crease_bend", "yolo"),
    ("writing_marking", "yolo"),
}

# Protected/high-impact families and corner geometry cannot be automatically
# compacted by this rule. They may still share an enumerated packet call.
STRICT_DUPLICATE_ACTIVE_FAMILIES = {
    "crease_bend",
    "foxing",
    "stain",
    "writing_marking",
}


def _bbox_xyxy(
    row: Mapping[str, Any],
) -> tuple[float, float, float, float] | None:
    raw = row.get("bbox") or []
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


def _outside_image(
    box: tuple[float, float, float, float], image_width: int, image_height: int
) -> bool:
    return (
        box[2] <= 0.0
        or box[3] <= 0.0
        or box[0] >= max(float(image_width), 1.0)
        or box[1] >= max(float(image_height), 1.0)
    )


def _strict_duplicate(
    first: Mapping[str, Any], second: Mapping[str, Any]
) -> bool:
    if canonical_family(first.get("class_name")) != canonical_family(
        second.get("class_name")
    ):
        return False
    first_box = _bbox_xyxy(first)
    second_box = _bbox_xyxy(second)
    if first_box is None or second_box is None:
        return False
    iou, over_smaller = overlap_metrics(first_box, second_box)
    area_ratio = min(_area(first_box), _area(second_box)) / max(
        _area(first_box), _area(second_box), 1.0
    )
    return iou >= 0.85 or (over_smaller >= 0.95 and area_ratio >= 0.80)


def _canonical_member(
    rows: Sequence[MutableMapping[str, Any]],
) -> MutableMapping[str, Any]:
    return max(
        rows,
        key=lambda row: (
            int(row.get("fused_group_size") or 1),
            int(row.get("proposal_source_count") or 0),
            len(row.get("consensus_sources") or []),
            float(row.get("confidence") or 0.0),
            -(_area(_bbox_xyxy(row)) if _bbox_xyxy(row) else 0.0),
            str(row.get("detection_id") or ""),
        ),
    )


def _append_observation(
    row: MutableMapping[str, Any], rule_id: str, action: str
) -> None:
    rule_ids = list(row.get("pre_vlm_heuristic_rule_ids") or [])
    if rule_id not in rule_ids:
        rule_ids.append(rule_id)
    actions = list(row.get("pre_vlm_heuristic_observed_actions") or [])
    observation = {"rule_id": rule_id, "action": action}
    if observation not in actions:
        actions.append(observation)
    row["pre_vlm_heuristic_rule_ids"] = rule_ids
    row["pre_vlm_heuristic_observed_actions"] = actions


def pre_vlm_prompt_note(row: Mapping[str, Any]) -> str:
    rule_ids = {
        str(value) for value in (row.get("pre_vlm_heuristic_rule_ids") or [])
    }
    if TEAR_CHIP_HORIZONTAL_SINGLE_HIT_RULE in rule_ids:
        return TEAR_CHIP_HORIZONTAL_SINGLE_HIT_PROMPT_NOTE
    return ""


def annotate_pre_vlm_heuristics(
    detections: Sequence[MutableMapping[str, Any]],
    *,
    image_width: int,
    image_height: int,
    mode: str = "observe",
    promoted_rules: Sequence[str] = (),
) -> dict[str, Any]:
    normalized_mode = str(mode or "observe").strip().lower()
    if normalized_mode not in {"off", "observe", "active"}:
        normalized_mode = "observe"
    promoted = {str(value).strip() for value in promoted_rules if str(value).strip()}
    for row in detections:
        for key in (
            "pre_vlm_heuristic_rule_ids",
            "pre_vlm_heuristic_observed_actions",
            "pre_vlm_heuristic_active_suppressed",
            "pre_vlm_heuristic_active_rule",
            "pre_vlm_heuristic_canonical_candidate_id",
            "pre_vlm_heuristic_protected_reason",
        ):
            row.pop(key, None)
        row["pre_vlm_heuristic_mode"] = normalized_mode

    if normalized_mode == "off":
        return {
            "schema_version": SCHEMA_VERSION,
            "mode": normalized_mode,
            "candidate_count": len(detections),
            "observed_candidate_count": 0,
            "active_suppressed_count": 0,
            "rule_counts": {},
        }

    in_scope: list[MutableMapping[str, Any]] = []
    by_family: dict[str, list[MutableMapping[str, Any]]] = {}
    for row in detections:
        family = canonical_family(row.get("class_name"))
        if family in EXCLUDED_FAMILIES:
            row["pre_vlm_heuristic_protected_reason"] = "excluded_family_unchanged"
            continue
        box = _bbox_xyxy(row)
        if box is None:
            _append_observation(row, INVALID_GEOMETRY_RULE, "reject_impossible_geometry")
            if normalized_mode == "active" and INVALID_GEOMETRY_RULE in promoted:
                row["pre_vlm_heuristic_active_suppressed"] = True
                row["pre_vlm_heuristic_active_rule"] = INVALID_GEOMETRY_RULE
            continue
        if _outside_image(box, image_width, image_height):
            _append_observation(row, OUTSIDE_IMAGE_RULE, "reject_outside_image")
            if normalized_mode == "active" and OUTSIDE_IMAGE_RULE in promoted:
                row["pre_vlm_heuristic_active_suppressed"] = True
                row["pre_vlm_heuristic_active_rule"] = OUTSIDE_IMAGE_RULE
            continue
        in_scope.append(row)
        by_family.setdefault(family, []).append(row)
        if (
            family == "tear_chip"
            and str(row.get("source") or "").strip().lower() == "rfdetr"
            and int(row.get("fused_group_size") or 1) == 1
            and _edge_anchor(box, image_width, image_height) in {"top", "bottom"}
        ):
            _append_observation(
                row,
                TEAR_CHIP_HORIZONTAL_SINGLE_HIT_RULE,
                "require_visible_paper_integrity_evidence",
            )
            row.setdefault(
                "pre_vlm_heuristic_protected_reason",
                "tear_chip_risk_flag_never_suppresses",
            )
        source_key = (family, str(row.get("source") or "").strip().lower())
        if source_key in ZERO_YIELD_DISCOVERY_KEYS:
            _append_observation(row, ZERO_YIELD_SHADOW_RULE, "shadow_only")

    strict_groups = 0
    for family, rows in by_family.items():
        if len(rows) < 2:
            continue
        parent = list(range(len(rows)))

        def find(index: int) -> int:
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        for left in range(len(rows)):
            for right in range(left + 1, len(rows)):
                if _strict_duplicate(rows[left], rows[right]):
                    left_root = find(left)
                    right_root = find(right)
                    if left_root != right_root:
                        parent[right_root] = left_root
        groups: dict[int, list[MutableMapping[str, Any]]] = {}
        for index, row in enumerate(rows):
            groups.setdefault(find(index), []).append(row)
        for members in groups.values():
            if len(members) < 2:
                continue
            strict_groups += 1
            canonical = _canonical_member(members)
            canonical_id = str(canonical.get("detection_id") or "")
            for row in members:
                _append_observation(
                    row,
                    STRICT_DUPLICATE_RULE,
                    "keep_canonical" if row is canonical else "suppress_near_duplicate",
                )
                row["pre_vlm_heuristic_canonical_candidate_id"] = canonical_id
                active_allowed = (
                    family in STRICT_DUPLICATE_ACTIVE_FAMILIES
                    and family not in OBSERVE_ONLY_FAMILIES
                    and not is_authenticated_mark(row)
                )
                if not active_allowed:
                    row["pre_vlm_heuristic_protected_reason"] = (
                        "family_or_attestation_requires_packet_verdict"
                    )
                if (
                    row is not canonical
                    and active_allowed
                    and normalized_mode == "active"
                    and STRICT_DUPLICATE_RULE in promoted
                ):
                    row["pre_vlm_heuristic_active_suppressed"] = True
                    row["pre_vlm_heuristic_active_rule"] = STRICT_DUPLICATE_RULE

    for row in in_scope:
        if row.get("same_family_cluster_id"):
            _append_observation(row, HEAVY_OVERLAP_RULE, "packet_every_member")
        if row.get("cross_family_region_id"):
            _append_observation(row, CROSS_FAMILY_RULE, "packet_every_member")

    rule_counts: Counter[str] = Counter()
    for row in detections:
        rule_counts.update(str(value) for value in (row.get("pre_vlm_heuristic_rule_ids") or []))
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": normalized_mode,
        "candidate_count": len(detections),
        "in_scope_candidate_count": len(in_scope),
        "observed_candidate_count": sum(
            bool(row.get("pre_vlm_heuristic_rule_ids")) for row in detections
        ),
        "active_suppressed_count": sum(
            bool(row.get("pre_vlm_heuristic_active_suppressed")) for row in detections
        ),
        "strict_duplicate_group_count": strict_groups,
        "tear_chip_horizontal_single_hit_risk_count": int(
            rule_counts.get(TEAR_CHIP_HORIZONTAL_SINGLE_HIT_RULE, 0)
        ),
        "promoted_rules": sorted(promoted),
        "rule_counts": dict(sorted(rule_counts.items())),
    }
