from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.harness.crop_service import CropService
from app.harness.family_pruning import (
    COLOR_FADING_REVIEW_POLICY_VERSION,
    COLOR_FADING_REVIEW_REASON,
    PACKET_SCHEMA_VERSION,
    PACKET_SCHEMA_VERSION_V1,
    TEAR_CHIP_HALF_EDGE_PACKET_RULE,
    TEAR_CHIP_HORIZONTAL_SINGLE_HIT_RULE,
    active_packet_groups,
    annotate_family_packets,
    apply_color_fading_scoring_disposition,
    packet_max_tokens,
    packet_publication_context,
    packet_prompt,
    validate_packet_response,
)
from app.harness.lanes import FamilyLaneRuntime, ViewLaneOutcome
from app.harness.pre_vlm_heuristics import (
    HEAVY_OVERLAP_RULE,
    INVALID_GEOMETRY_RULE,
    STRICT_DUPLICATE_RULE,
    ZERO_YIELD_SHADOW_RULE,
    annotate_pre_vlm_heuristics,
    pre_vlm_prompt_note,
)
from app.models.premium import ViewSlot
from app.services.proposal_stage_ledger import build_stage_ledger_rows


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ({"family": "color_fading", "class_name": "crease_bend"}, True),
        (
            {
                "family_of_record": "color_fading",
                "detector_class_name": "tear_chip",
                "class_name": "crease_bend",
            },
            True,
        ),
        (
            {"detector_class_name": "tear_chip", "class_name": "color_fading"},
            True,
        ),
        ({"family": "stain", "class_name": "stain"}, False),
    ],
)
def test_color_fading_scoring_disposition_uses_frozen_and_effective_family(
    row, expected
):
    row = {**row, "judge_verdict": "confirm"}
    result = apply_color_fading_scoring_disposition(row)

    if not expected:
        assert result == row
        return
    assert result["judge_verdict"] == "confirm"
    assert result["judge_verdict_audit_only"] == "confirm"
    assert result["scoring_prediction"] == "unresolved"
    assert result["scoring_disposition"] == "abstention"
    assert result["scoring_abstention_reason"] == COLOR_FADING_REVIEW_REASON
    assert result["automated_grade_eligible"] is False
    assert (
        result["color_fading_review_policy_version"]
        == COLOR_FADING_REVIEW_POLICY_VERSION
    )


def _detection(
    detection_id: str,
    family: str,
    bbox: list[float],
    *,
    confidence: float = 0.80,
    **extra,
) -> dict:
    return {
        "detection_id": detection_id,
        "class_name": family,
        "class_id": 0,
        "bbox": bbox,
        "confidence": confidence,
        "source": "rfdetr",
        "view": ViewSlot.FRONT_FLAT.value,
        **extra,
    }


def _plan(rows: list[dict], *, mode: str = "active", max_members: int = 0) -> dict:
    return annotate_family_packets(
        rows,
        view=ViewSlot.FRONT_FLAT.value,
        image_width=1000,
        image_height=1500,
        mode=mode,
        max_members=max_members,
    )


@pytest.mark.parametrize("family", ["foxing", "stain"])
def test_nested_broad_field_forms_one_packet_without_deleting_members(family):
    rows = [
        _detection("broad", family, [100, 120, 500, 600], confidence=0.75),
        _detection("nested", family, [180, 240, 120, 160], confidence=0.91),
    ]

    plan = _plan(rows)

    assert plan["candidate_count"] == 2
    assert plan["same_family_cluster_count"] == 1
    assert plan["active_packet_count"] == 1
    assert {row["detection_id"] for row in rows} == {"broad", "nested"}
    assert rows[0]["family_packet_id"] == rows[1]["family_packet_id"]


def test_distinct_large_cover_and_lower_corner_creases_stay_separate():
    rows = [
        _detection("large", "crease_bend", [180, 100, 520, 660]),
        _detection("lower-corner", "crease_bend", [760, 1230, 180, 180]),
    ]

    plan = _plan(rows)

    assert plan["same_family_cluster_count"] == 0
    assert plan["packet_count"] == 0
    assert all("family_packet_id" not in row for row in rows)


def test_contiguous_collinear_crease_sections_form_one_packet():
    rows = [
        _detection("left", "crease_bend", [100, 400, 300, 24]),
        _detection("right", "crease_bend", [408, 402, 260, 22]),
    ]

    plan = _plan(rows)

    assert plan["active_packet_count"] == 1
    assert rows[0]["same_family_cluster_id"] == rows[1]["same_family_cluster_id"]


def test_different_corners_and_staples_never_share_same_family_packets():
    corner_rows = [
        _detection("tl", "corner_wear", [0, 0, 90, 90]),
        _detection("br", "corner_wear", [910, 1410, 90, 90]),
    ]
    staple_rows = [
        _detection("top", "staple_issue", [0, 180, 70, 80]),
        _detection("bottom", "staple_issue", [0, 1220, 70, 80]),
    ]

    assert _plan(corner_rows)["packet_count"] == 0
    assert _plan(staple_rows)["packet_count"] == 0


def test_cross_family_overlap_is_packeted_without_spatial_deletion():
    rows = [
        _detection("tear", "tear_chip", [0, 100, 120, 160]),
        _detection("corner", "corner_wear", [0, 110, 105, 145]),
    ]

    plan = _plan(rows)

    assert plan["cross_family_region_count"] == 1
    assert plan["active_packet_count"] == 1
    assert rows[0]["cross_family_region_id"] == rows[1]["cross_family_region_id"]
    assert rows[0]["family_packet_cross_family"] is True


def test_distinct_tear_chip_singletons_share_routing_only_half_edge_packet():
    rows = [
        _detection("left", "tear_chip", [50, 0, 80, 40]),
        _detection("right", "tear_chip", [400, 0, 80, 40]),
    ]

    plan = _plan(rows)

    assert plan["same_family_cluster_count"] == 0
    assert plan["tear_chip_half_edge_packet_count"] == 1
    assert plan["tear_chip_half_edge_packet_member_count"] == 2
    assert plan["projected_judge_units_after"] == 1
    assert rows[0]["family_packet_id"] == rows[1]["family_packet_id"]
    assert all(
        row["family_packet_grouping_rule"] == TEAR_CHIP_HALF_EDGE_PACKET_RULE
        for row in rows
    )
    assert all(row["family_packet_routing_only"] for row in rows)
    assert not any(row["family_packet_consolidation_eligible"] for row in rows)
    assert plan["packets"][0]["automatic_consolidation_eligible"] is False


def test_distinct_tear_chip_singletons_on_different_half_edges_stay_separate():
    rows = [
        _detection("left", "tear_chip", [50, 0, 80, 40]),
        _detection("right", "tear_chip", [700, 0, 80, 40]),
    ]

    plan = _plan(rows)

    assert plan["packet_count"] == 0
    assert plan["tear_chip_half_edge_packet_count"] == 0
    assert all("family_packet_id" not in row for row in rows)


def test_horizontal_single_hit_tear_chip_is_a_non_suppressing_judge_risk():
    rows = [
        _detection(
            "single-top",
            "tear_chip",
            [100, 0, 200, 50],
            fused_group_size=1,
        ),
        _detection(
            "repeat-top",
            "tear_chip",
            [500, 0, 200, 50],
            source="fused",
            fused_group_size=2,
        ),
        _detection(
            "single-left",
            "tear_chip",
            [0, 300, 50, 200],
            fused_group_size=1,
        ),
    ]

    plan = annotate_pre_vlm_heuristics(
        rows,
        image_width=1000,
        image_height=1500,
        mode="active",
        promoted_rules=[TEAR_CHIP_HORIZONTAL_SINGLE_HIT_RULE],
    )

    flagged = rows[0]
    assert plan["tear_chip_horizontal_single_hit_risk_count"] == 1
    assert TEAR_CHIP_HORIZONTAL_SINGLE_HIT_RULE in flagged["pre_vlm_heuristic_rule_ids"]
    assert flagged["pre_vlm_heuristic_protected_reason"] == (
        "tear_chip_risk_flag_never_suppresses"
    )
    assert not flagged.get("pre_vlm_heuristic_active_suppressed")
    assert not rows[1].get("pre_vlm_heuristic_rule_ids")
    assert not rows[2].get("pre_vlm_heuristic_rule_ids")
    assert "not rejection evidence" in pre_vlm_prompt_note(flagged)
    assert "horizontal_single_hit" in packet_prompt("packet", [flagged])


def test_strict_duplicate_heuristic_requires_explicit_rule_promotion():
    observe_rows = [
        _detection("one", "stain", [100, 100, 300, 300], confidence=0.90),
        _detection("two", "stain", [102, 102, 296, 296], confidence=0.80),
    ]
    active_rows = [dict(row) for row in observe_rows]

    observe = annotate_pre_vlm_heuristics(
        observe_rows,
        image_width=1000,
        image_height=1500,
        mode="observe",
    )
    active = annotate_pre_vlm_heuristics(
        active_rows,
        image_width=1000,
        image_height=1500,
        mode="active",
        promoted_rules=[STRICT_DUPLICATE_RULE],
    )

    assert observe["strict_duplicate_group_count"] == 1
    assert observe["active_suppressed_count"] == 0
    assert active["active_suppressed_count"] == 1
    suppressed = next(
        row for row in active_rows if row.get("pre_vlm_heuristic_active_suppressed")
    )
    assert suppressed["pre_vlm_heuristic_active_rule"] == STRICT_DUPLICATE_RULE


def test_broad_overlap_and_discovery_source_rules_are_shadow_only():
    rows = [
        _detection("broad", "crease_bend", [100, 100, 500, 500], source="yolo"),
        _detection("nested", "crease_bend", [160, 160, 120, 120], source="rfdetr"),
    ]
    annotate_family_packets(
        rows,
        view="front",
        image_width=1000,
        image_height=1500,
        mode="active",
    )

    plan = annotate_pre_vlm_heuristics(
        rows,
        image_width=1000,
        image_height=1500,
        mode="active",
        promoted_rules=[HEAVY_OVERLAP_RULE, ZERO_YIELD_SHADOW_RULE],
    )

    assert plan["active_suppressed_count"] == 0
    assert HEAVY_OVERLAP_RULE in rows[0]["pre_vlm_heuristic_rule_ids"]
    assert ZERO_YIELD_SHADOW_RULE in rows[0]["pre_vlm_heuristic_rule_ids"]


def test_impossible_geometry_rule_preserves_excluded_families():
    rows = [
        _detection("stain", "stain", [10, 10, -2, 20]),
        _detection("surface", "surface_wear", [10, 10, -2, 20]),
    ]

    plan = annotate_pre_vlm_heuristics(
        rows,
        image_width=1000,
        image_height=1500,
        mode="active",
        promoted_rules=[INVALID_GEOMETRY_RULE],
    )

    assert plan["active_suppressed_count"] == 1
    assert rows[0]["pre_vlm_heuristic_active_suppressed"] is True
    assert rows[1]["pre_vlm_heuristic_protected_reason"] == "excluded_family_unchanged"
    assert not rows[1].get("pre_vlm_heuristic_active_suppressed")


@pytest.mark.parametrize("family", ["surface_wear", "spine_issue", "spine_stress"])
def test_excluded_family_is_invariant_even_in_active_mode(family):
    rows = [
        _detection("one", family, [20, 40, 100, 120]),
        _detection("two", family, [25, 45, 90, 110]),
    ]

    before = json.loads(json.dumps(rows, sort_keys=True))
    plan = _plan(rows)

    assert plan["excluded_candidate_count"] == 2
    assert plan["packet_count"] == 0
    assert rows == before


def test_authenticated_writing_mark_bypasses_active_packet_pruning():
    rows = [
        _detection(
            "signature-a",
            "writing_marking",
            [200, 300, 250, 90],
            witnessed_signature_attested=True,
        ),
        _detection("signature-b", "writing_marking", [210, 310, 230, 80]),
    ]

    plan = _plan(rows)

    assert plan["packet_count"] == 1
    assert plan["active_packet_count"] == 0
    assert all(row["family_packet_authenticated_mark_bypass"] for row in rows)


@pytest.mark.parametrize("family", ["tape", "color_fading", "detached_cover"])
def test_sparse_observe_only_families_share_packet_call_but_cannot_consolidate(family):
    rows = [
        _detection("one", family, [100, 100, 300, 300]),
        _detection("two", family, [120, 120, 260, 260]),
    ]

    plan = _plan(rows)

    assert plan["packet_count"] == 1
    assert plan["active_packet_count"] == 1
    assert all(row["family_packet_active_eligible"] for row in rows)
    assert not any(row["family_packet_consolidation_eligible"] for row in rows)
    assert plan["packets"][0]["automatic_consolidation_eligible"] is False


def test_observe_only_member_does_not_block_mixed_family_packet_call():
    rows = [
        _detection("color", "color_fading", [100, 100, 300, 300]),
        _detection("stain", "stain", [120, 120, 260, 260]),
    ]

    plan = _plan(rows)

    assert plan["active_packet_count"] == 1
    assert all(row["family_packet_active_eligible"] for row in rows)
    assert rows[0]["family_packet_consolidation_eligible"] is False
    assert rows[1]["family_packet_consolidation_eligible"] is True


@pytest.mark.parametrize("family", ["water_damage", "staple_issue", "missing_piece"])
def test_zero_loss_supported_families_are_only_eligible_in_explicit_active_mode(family):
    active_rows = [
        _detection("one", family, [100, 100, 300, 300]),
        _detection("two", family, [120, 120, 260, 260]),
    ]
    observe_rows = [dict(row) for row in active_rows]

    active_plan = _plan(active_rows, mode="active")
    observe_plan = _plan(observe_rows, mode="observe")

    assert active_plan["active_packet_count"] == 1
    assert observe_plan["active_packet_count"] == 0


def test_more_than_twelve_candidates_are_not_truncated():
    rows = [
        _detection(f"tear-{index:02d}", "tear_chip", [0, 100 + index, 120, 80])
        for index in range(13)
    ]

    plan = _plan(rows)
    selected = {row["detection_id"] for row in rows}
    groups = active_packet_groups(rows, selected)

    assert plan["candidate_count"] == 13
    assert plan["active_packet_member_count"] == 13
    assert len(groups) == 1
    assert len(next(iter(groups.values()))) == 13


def test_runtime_has_no_legacy_twelve_candidate_cap(monkeypatch):
    monkeypatch.delenv("PREMIUM_MAX_VLM_CALLS_PER_VIEW", raising=False)
    monkeypatch.delenv("PREMIUM_EMERGENCY_MAX_VLM_CALLS_PER_VIEW", raising=False)
    monkeypatch.setenv("PREMIUM_FAMILY_PACKET_PRUNING", "active")
    runtime = FamilyLaneRuntime(CropService())
    rows = [
        _detection(f"tear-{index:02d}", "tear_chip", [0, 100 + index, 120, 80])
        for index in range(13)
    ]
    _plan(rows, mode="active")

    selected = runtime._select_judge_ids(rows)

    assert runtime.judge_call_cap_per_view() is None
    assert selected == {row["detection_id"] for row in rows}
    assert not any(row.get("vlm_judge_skipped_by_call_cap") for row in rows)


def test_packet_response_requires_exact_member_coverage():
    payload = {
        "schema_version": PACKET_SCHEMA_VERSION,
        "packet_id": "packet",
        "members": [
            {
                "candidate_id": "a",
                "verdict": "confirm",
                "corrected_class": "same",
                "relationship": "same_continuous_defect",
                "canonical_candidate_id": "a",
            }
        ]
    }

    members, reason = validate_packet_response(
        payload, ["a", "b"], packet_id="packet", view="front_flat"
    )

    assert members is None
    assert reason == "packet_member_coverage_mismatch"


def test_packet_prompt_includes_family_rules_and_explicit_canonical_contract():
    prompt = packet_prompt(
        "packet",
        [
            _detection("tear", "tear_chip", [0, 100, 20, 30]),
            _detection("fade", "color_fading", [0, 80, 40, 300]),
        ],
        family_guidance={
            "tear_chip": "Confirm torn paper; reject clean printed edges.",
            "color_fading": "Reject edge-only strips and scanner color shifts.",
        },
    )

    assert "Family-specific existence rules" in prompt
    assert "Reject edge-only strips" in prompt
    assert "canonical points to itself" in prompt
    assert "Do not output a continuous_defect_id" in prompt
    assert "without analysis or preamble" in prompt
    assert "publication_year=unknown; paper_age_prior=unknown" in prompt


def test_packet_publication_context_is_bounded_and_conflicts_fail_unknown():
    rows = [_detection("a", "water_damage", [0, 0, 10, 10])]
    rows[0]["publication_year"] = "1941"
    assert packet_publication_context(rows) == (
        "publication_year=1941; paper_age_prior=historical_pre_1960"
    )

    conflicting = [dict(rows[0]), dict(rows[0], publication_year=1987)]
    assert packet_publication_context(conflicting) == (
        "publication_year=unknown; paper_age_prior=unknown"
    )


def test_packet_response_budget_scales_per_member_without_exceeding_guard():
    assert packet_max_tokens(1) == 1500
    assert packet_max_tokens(3) == 2500
    assert packet_max_tokens(40) == 16000
    assert packet_max_tokens(1, configured_floor=3000) == 3000


def test_packet_response_accepts_per_member_relationships():
    payload = {
        "schema_version": PACKET_SCHEMA_VERSION,
        "packet_id": "packet",
        "members": [
            {
                "candidate_id": "a",
                "verdict": "confirm",
                "corrected_class": "same",
                "relationship": "co_located_distinct",
                "canonical_candidate_id": None,
            },
            {
                "candidate_id": "b",
                "verdict": "review_rebox_reclass",
                "relationship": "separate",
                "canonical_candidate_id": None,
                "corrected_class": "stain",
            },
        ]
    }

    members, reason = validate_packet_response(
        payload, ["a", "b"], packet_id="packet", view="front_flat"
    )

    assert reason == ""
    assert set(members or {}) == {"a", "b"}
    assert members["a"]["corrected_class"] == "same"
    assert members["b"]["corrected_class"] == "stain"


def test_packet_response_missing_verdict_fails_closed():
    payload = {
        "schema_version": PACKET_SCHEMA_VERSION,
        "packet_id": "packet",
        "members": [
            {
                "candidate_id": "a",
                "corrected_class": "same",
                "relationship": "separate",
                "canonical_candidate_id": None,
            }
        ]
    }

    members, reason = validate_packet_response(
        payload, ["a"], packet_id="packet", view="front_flat"
    )

    assert members is None
    assert reason == "packet_member_invalid_verdict"


def test_final_consolidation_requires_explicit_same_continuous_relationship(monkeypatch):
    monkeypatch.setenv("PREMIUM_FAMILY_PACKET_PRUNING", "active")
    runtime = FamilyLaneRuntime(CropService())
    canonical = _detection("a", "stain", [100, 100, 300, 300])
    duplicate = _detection("b", "stain", [120, 120, 200, 200])
    for row in (canonical, duplicate):
        row.update(
            {
                "family_packet_id": "packet-1",
                "family_packet_relationship": "same_continuous_defect",
                "family_packet_canonical_candidate_id": "a",
                "family_packet_continuous_group_id": "condition-1",
                "family_packet_consolidation_eligible": True,
                "final_continuous_defect_id": "condition-1",
            }
        )
    outcome = ViewLaneOutcome(accepted_detections=[canonical, duplicate])

    runtime._consolidate_family_packet_outcome(outcome)

    assert [row["detection_id"] for row in outcome.accepted_detections] == ["a"]
    assert duplicate in outcome.review_detections
    assert duplicate["family_packet_final_report_merged"] is True
    assert canonical["final_continuous_defect_member_ids"] == ["a", "b"]


def test_observe_only_packet_members_are_never_automatically_consolidated(monkeypatch):
    monkeypatch.setenv("PREMIUM_FAMILY_PACKET_PRUNING", "active")
    runtime = FamilyLaneRuntime(CropService())
    rows = [
        _detection("a", "color_fading", [100, 100, 300, 300]),
        _detection("b", "color_fading", [120, 120, 200, 200]),
    ]
    for row in rows:
        row.update(
            {
                "family_packet_id": "packet-protected",
                "family_packet_relationship": "same_continuous_defect",
                "family_packet_canonical_candidate_id": "a",
                "family_packet_consolidation_eligible": False,
                "final_continuous_defect_id": "condition-1",
            }
        )
    outcome = ViewLaneOutcome(accepted_detections=rows)

    runtime._consolidate_family_packet_outcome(outcome)

    assert [row["detection_id"] for row in outcome.accepted_detections] == ["a", "b"]
    assert outcome.review_detections == []


@pytest.mark.asyncio
async def test_invalid_packet_json_fails_closed_to_per_box_judging(monkeypatch):
    monkeypatch.setenv("PREMIUM_FAMILY_PACKET_PRUNING", "active")
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_REVIEWER_SHEETS", "false")
    crop_service = CropService()
    image = Image.new("RGB", (1000, 1500), (128, 128, 128))
    rows = [
        _detection("a", "stain", [100, 100, 300, 300]),
        _detection("b", "stain", [120, 120, 240, 240]),
    ]
    for row in rows:
        row["crop_key"] = crop_service.extract(
            image, row["bbox"], ViewSlot.FRONT_FLAT
        ).key
    runtime = FamilyLaneRuntime(crop_service)
    runtime._invoke_judge_vlm = AsyncMock(
        return_value=(
            json.dumps(
                {
                    "members": [
                        {
                            "candidate_id": "a",
                            "verdict": "confirm",
                            "relationship": "same_continuous_defect",
                            "continuous_defect_id": "condition-1",
                            "canonical_candidate_id": "a",
                        }
                    ]
                }
            ),
            {},
            "packet-test",
        )
    )
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock(
        side_effect=[
            {
                "verdict": "confirm",
                "adjusted_confidence": 0.90,
                "adjusted_severity": 1,
                "corrected_class": None,
                "reason": "per-box fallback a",
                "judge_call_count": 1,
            },
            {
                "verdict": "confirm",
                "adjusted_confidence": 0.88,
                "adjusted_severity": 1,
                "corrected_class": None,
                "reason": "per-box fallback b",
                "judge_call_count": 1,
            },
        ]
    )

    outcome = await runtime.analyze_view(
        rows,
        ViewSlot.FRONT_FLAT,
        1000,
        1500,
        "packet-fallback-test",
    )

    assert runtime._invoke_judge_vlm.await_count == 1
    assert runtime._judge_detection.await_count == 2
    assert len(outcome.accepted_detections) + len(outcome.review_detections) == 2
    assert outcome.vlm_calls == 3
    assert all(row["family_packet_fallback_reason"] for row in rows)


@pytest.mark.asyncio
async def test_valid_packet_judges_every_member_with_one_shared_call(monkeypatch):
    monkeypatch.setenv("PREMIUM_FAMILY_PACKET_PRUNING", "active")
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_REVIEWER_SHEETS", "false")
    crop_service = CropService()
    image = Image.new("RGB", (1000, 1500), (128, 128, 128))
    rows = [
        _detection("a", "foxing", [100, 100, 300, 300], confidence=0.91),
        _detection("b", "foxing", [120, 120, 240, 240], confidence=0.86),
    ]
    for row in rows:
        row["crop_key"] = crop_service.extract(
            image, row["bbox"], ViewSlot.FRONT_FLAT
        ).key
    packet_id = _plan(rows)["packets"][0]["packet_id"]
    runtime = FamilyLaneRuntime(crop_service)
    packet_payload = {
        "schema_version": PACKET_SCHEMA_VERSION,
        "packet_id": packet_id,
        "members": [
            {
                "candidate_id": detection_id,
                "verdict": "confirm",
                "adjusted_confidence": 0.92,
                "adjusted_severity": 1,
                "corrected_class": "same",
                "relationship": "same_continuous_defect",
                "canonical_candidate_id": "a",
                "visual_evidence": "one continuous foxing field",
                "reason": "same condition",
            }
            for detection_id in ("a", "b")
        ],
    }
    runtime._invoke_judge_vlm = AsyncMock(
        return_value=(json.dumps(packet_payload), {}, "packet-test")
    )
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    outcome = await runtime.analyze_view(
        rows,
        ViewSlot.FRONT_FLAT,
        1000,
        1500,
        "packet-success-test",
    )

    assert runtime._invoke_judge_vlm.await_count == 1
    packet_call = runtime._invoke_judge_vlm.await_args.kwargs
    assert len(packet_call["visual_crops"]) == 2
    assert "Image 1 is its local crop" in packet_call["prompt"]
    assert "Image 2 is its local crop" in packet_call["prompt"]
    assert "context and zoom sheets" not in packet_call["prompt"]
    assert packet_call["json_schema"]["properties"]["members"]["type"] == "array"
    assert "Review every numbered" in packet_call["packet_repair_prompt"]
    assert packet_call["call_counter"] == {"count": 0}
    assert runtime._describe_agent.describe.await_count == 0
    assert outcome.vlm_calls == 1
    assert [row["detection_id"] for row in outcome.accepted_detections] == ["a"]
    merged = next(
        row for row in outcome.review_detections if row["detection_id"] == "b"
    )
    assert merged["family_packet_final_report_merged"] is True
    assert outcome.accepted_detections[0]["final_continuous_defect_member_ids"] == [
        "a",
        "b",
    ]


@pytest.mark.asyncio
async def test_routing_only_tear_packet_shares_call_but_preserves_distinct_findings(
    monkeypatch,
):
    monkeypatch.setenv("PREMIUM_FAMILY_PACKET_PRUNING", "active")
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_REVIEWER_SHEETS", "false")
    crop_service = CropService()
    image = Image.new("RGB", (1000, 1500), (128, 128, 128))
    rows = [
        _detection("a", "tear_chip", [50, 0, 80, 40], confidence=0.20),
        _detection("b", "tear_chip", [400, 0, 80, 40], confidence=0.18),
    ]
    for row in rows:
        row["fused_group_size"] = 1
        row["crop_key"] = crop_service.extract(
            image, row["bbox"], ViewSlot.FRONT_FLAT
        ).key
    packet_id = _plan(rows)["packets"][0]["packet_id"]
    runtime = FamilyLaneRuntime(crop_service)
    packet_payload = {
        "schema_version": PACKET_SCHEMA_VERSION,
        "packet_id": packet_id,
        "members": [
            {
                "candidate_id": detection_id,
                "verdict": "confirm",
                "adjusted_confidence": 0.90,
                "adjusted_severity": 1,
                "corrected_class": "same",
                "relationship": "same_continuous_defect",
                "canonical_candidate_id": "a",
                "visual_evidence": "visible paper disruption",
                "reason": "model claimed one condition",
            }
            for detection_id in ("a", "b")
        ]
    }
    runtime._invoke_judge_vlm = AsyncMock(
        return_value=(json.dumps(packet_payload), {}, "packet-test")
    )
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    outcome = await runtime.analyze_view(
        rows,
        ViewSlot.FRONT_FLAT,
        1000,
        1500,
        "routing-only-tear-packet-test",
    )

    assert runtime._invoke_judge_vlm.await_count == 1
    prompt = runtime._invoke_judge_vlm.await_args.kwargs["prompt"]
    assert "routing-only half-edge packet" in prompt
    assert "horizontal_single_hit" in prompt
    assert outcome.vlm_calls == 1
    assert [row["detection_id"] for row in outcome.accepted_detections] == ["a", "b"]
    assert not outcome.review_detections
    assert all(row["family_packet_routing_only"] for row in outcome.accepted_detections)
    assert not any(
        row.get("family_packet_final_report_merged")
        for row in outcome.accepted_detections
    )


@pytest.mark.asyncio
async def test_color_fading_packet_shares_call_but_fails_closed_to_review(monkeypatch):
    monkeypatch.setenv("PREMIUM_FAMILY_PACKET_PRUNING", "active")
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_REVIEWER_SHEETS", "false")
    crop_service = CropService()
    image = Image.new("RGB", (1000, 1500), (128, 128, 128))
    rows = [
        _detection("a", "color_fading", [100, 100, 300, 300], confidence=0.91),
        _detection("b", "color_fading", [120, 120, 240, 240], confidence=0.86),
    ]
    for row in rows:
        row["crop_key"] = crop_service.extract(
            image, row["bbox"], ViewSlot.FRONT_FLAT
        ).key
    packet_id = _plan(rows)["packets"][0]["packet_id"]
    runtime = FamilyLaneRuntime(crop_service)
    runtime._invoke_judge_vlm = AsyncMock(
        return_value=(
            json.dumps(
                    {
                        "schema_version": PACKET_SCHEMA_VERSION,
                        "packet_id": packet_id,
                        "members": [
                        {
                            "candidate_id": detection_id,
                            "verdict": "confirm",
                            "adjusted_confidence": 0.90,
                            "adjusted_severity": 1,
                                "corrected_class": "same",
                                "relationship": "same_continuous_defect",
                                "canonical_candidate_id": "a",
                            "visual_evidence": "one tonal field",
                            "reason": "same field",
                        }
                        for detection_id in ("a", "b")
                    ],
                }
            ),
            {},
            "packet-test",
        )
    )
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    outcome = await runtime.analyze_view(
        rows,
        ViewSlot.FRONT_FLAT,
        1000,
        1500,
        "protected-packet-test",
    )

    assert runtime._invoke_judge_vlm.await_count == 1
    assert outcome.vlm_calls == 1
    assert outcome.accepted_detections == []
    assert [row["detection_id"] for row in outcome.review_detections] == ["a", "b"]
    assert all(
        row["vlm_color_fading_human_audit_required"]
        and row["vlm_color_fading_automated_grade_excluded"]
        and row["vlm_color_fading_judge_verdict_audit_only"] == "confirm"
        and not row.get("family_packet_final_report_merged", False)
        for row in outcome.review_detections
    )


@pytest.mark.asyncio
async def test_promoted_strict_duplicate_heuristic_skips_only_noncanonical_member(
    monkeypatch,
):
    monkeypatch.setenv("PREMIUM_FAMILY_PACKET_PRUNING", "active")
    monkeypatch.setenv("PREMIUM_PRE_VLM_HEURISTICS", "active")
    monkeypatch.setenv(
        "PREMIUM_PRE_VLM_HEURISTIC_PROMOTED_RULES",
        STRICT_DUPLICATE_RULE,
    )
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_REVIEWER_SHEETS", "false")
    crop_service = CropService()
    image = Image.new("RGB", (1000, 1500), (128, 128, 128))
    rows = [
        _detection("canonical", "stain", [100, 100, 300, 300], confidence=0.91),
        _detection("duplicate", "stain", [102, 102, 296, 296], confidence=0.80),
    ]
    for row in rows:
        row["crop_key"] = crop_service.extract(
            image, row["bbox"], ViewSlot.FRONT_FLAT
        ).key
    runtime = FamilyLaneRuntime(crop_service)
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock(
        return_value={
            "verdict": "confirm",
            "adjusted_confidence": 0.93,
            "adjusted_severity": 1,
            "corrected_class": None,
            "reason": "one visible stain",
            "judge_call_count": 1,
        }
    )

    outcome = await runtime.analyze_view(
        rows,
        ViewSlot.FRONT_FLAT,
        1000,
        1500,
        "strict-heuristic-test",
    )

    assert runtime._judge_detection.await_count == 1
    assert [row["detection_id"] for row in outcome.accepted_detections] == [
        "canonical"
    ]
    assert outcome.review_detections[0]["detection_id"] == "duplicate"
    assert outcome.review_detections[0]["vlm_merged_duplicate"] is True


def test_stage_ledger_preserves_raw_proposal_lineage_and_counts():
    image = Image.new("RGB", (20, 30), (100, 110, 120))
    raw = [_detection("raw-a", "stain", [1, 2, 5, 6])]
    fused = [
        {
            **_detection("fused-a", "stain", [1, 2, 5, 6]),
            "fused_member_detection_ids": ["raw-a"],
        }
    ]

    rows = build_stage_ledger_rows(
        view=ViewSlot.FRONT_FLAT.value,
        image=image,
        raw=raw,
        thresholded=raw,
        sanity_kept=raw,
        fused_once=fused,
        geometry_snapped=fused,
        fused_final=fused,
    )

    assert len(rows) == 2
    assert rows[0]["detection_id"] == "raw-a"
    assert rows[0]["final_fusion_candidate_id"] == "fused-a"
    assert rows[0]["stage_dispositions"]["threshold"] == "kept"
    assert rows[1]["counts"]["raw"] == 1
    assert len(rows[0]["image_pixel_sha256"]) == 64
