"""Comprehensive tests for the per-family existence gate.

Coverage:
  - FamilyGatePolicy dataclass construction
  - Policy YAML loading and class→family mapping
  - Fallback / default policy when YAML is absent
  - FamilyExistenceGate.evaluate_with_policy() — all four check paths:
      1. Trust-blocking impostor
      2. Localization stability (IoU)
      3. Severity disagreement
      4. Escalation impostor
  - Tier assignment logic (HIGH / CONFIRMED / REVIEW / REJECTED)
  - Interaction of multiple failing checks
  - Per-family specific impostor vocabulary
  - SpineLane, CornerLane, StainFoxingLane, TearCreaseLane, GenericLane
  - get_lane_for_class() routing for all 16 production classes
  - Unknown class falls back to GenericLane
  - ExistenceGateResult str representation
  - YAML → policy round-trip via the real config file
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List

import pytest

# Ensure project root is on path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.family_existence_gate import (
    ColorPrintingLane,
    CornerLane,
    DefectLane,
    ExistenceGateInput,
    ExistenceGateResult,
    ExistenceTier,
    FamilyExistenceGate,
    FamilyGatePolicy,
    GenericLane,
    SpineLane,
    StainFoxingLane,
    SurfaceWearLane,
    TapeRestorationLane,
    TearCreaseLane,
    WritingMarkingsLane,
    _build_class_map,
    _default_policies,
    _reset_policy_cache,
    get_all_lanes,
    get_lane_for_class,
    get_policy_for_class,
)

# ---------------------------------------------------------------------------
# Fixtures & helpers
# ---------------------------------------------------------------------------

YAML_PATH = PROJECT_ROOT / "app" / "config" / "family_gate_policies.yaml"


def _make_spine_policy(**overrides) -> FamilyGatePolicy:
    """Minimal spine policy for unit tests (no YAML dependency)."""
    defaults = dict(
        family_name="spine",
        classes=["spine_stress", "spine_issue"],
        iou_stability_min=0.20,
        trust_blocking_impostors=["binding_shadow", "fold_line", "scanner_artifact"],
        severity_disagreement_max=2,
        escalation_impostors=[
            "binding_shadow", "fold_line", "scanner_artifact",
            "vertical_art_line", "barcode_line",
        ],
        high_tier_min_confidence=0.55,
        confirmed_tier_min_confidence=0.35,
    )
    defaults.update(overrides)
    return FamilyGatePolicy(**defaults)


def _make_stain_policy(**overrides) -> FamilyGatePolicy:
    defaults = dict(
        family_name="stain_foxing",
        classes=["stain", "foxing", "water_damage", "color_fading"],
        iou_stability_min=0.35,
        trust_blocking_impostors=[
            "printing_artifact", "paper_aging", "lighting_artifact", "halftone_pattern"
        ],
        severity_disagreement_max=1,
        escalation_impostors=[
            "printing_artifact", "paper_aging", "lighting_artifact",
            "halftone_pattern", "artwork_shading", "ink_bleed",
        ],
        high_tier_min_confidence=0.55,
        confirmed_tier_min_confidence=0.38,
    )
    defaults.update(overrides)
    return FamilyGatePolicy(**defaults)


def _make_corner_policy(**overrides) -> FamilyGatePolicy:
    defaults = dict(
        family_name="corner",
        classes=["corner_wear"],
        iou_stability_min=0.30,
        trust_blocking_impostors=["page_edge", "shadow_artifact", "scanner_vignette", "fold_corner"],
        severity_disagreement_max=1,
        escalation_impostors=[
            "page_edge", "shadow_artifact", "scanner_vignette",
            "fold_corner", "lighting_gradient",
        ],
        high_tier_min_confidence=0.55,
        confirmed_tier_min_confidence=0.35,
    )
    defaults.update(overrides)
    return FamilyGatePolicy(**defaults)


def _make_tear_policy(**overrides) -> FamilyGatePolicy:
    defaults = dict(
        family_name="tear_crease",
        classes=["tear_chip", "crease_bend", "missing_piece"],
        iou_stability_min=0.30,
        trust_blocking_impostors=["fold_line", "page_boundary", "art_line", "cover_art_crease"],
        severity_disagreement_max=1,
        escalation_impostors=[
            "fold_line", "page_boundary", "art_line", "cover_art_crease",
            "binding_impression", "print_registration_line",
        ],
        high_tier_min_confidence=0.55,
        confirmed_tier_min_confidence=0.35,
    )
    defaults.update(overrides)
    return FamilyGatePolicy(**defaults)


def _make_generic_policy(**overrides) -> FamilyGatePolicy:
    defaults = dict(
        family_name="generic",
        classes=["surface_wear", "writing_marking", "tape",
                 "staple_detached", "staple_issue", "detached_cover"],
        iou_stability_min=0.25,
        trust_blocking_impostors=["scan_artifact", "lighting_glare"],
        severity_disagreement_max=2,
        escalation_impostors=["scan_artifact", "lighting_glare", "artwork_element"],
        high_tier_min_confidence=0.55,
        confirmed_tier_min_confidence=0.32,
    )
    defaults.update(overrides)
    return FamilyGatePolicy(**defaults)


@pytest.fixture(autouse=True)
def reset_cache():
    """Reset policy cache before each test for isolation."""
    _reset_policy_cache()
    yield
    _reset_policy_cache()


# ---------------------------------------------------------------------------
# FamilyGatePolicy construction
# ---------------------------------------------------------------------------

class TestFamilyGatePolicyConstruction:

    def test_basic_fields(self):
        p = _make_spine_policy()
        assert p.family_name == "spine"
        assert "spine_stress" in p.classes
        assert "spine_issue" in p.classes
        assert p.iou_stability_min == 0.20
        assert "binding_shadow" in p.trust_blocking_impostors
        assert p.severity_disagreement_max == 2
        assert "vertical_art_line" in p.escalation_impostors
        assert p.high_tier_min_confidence == 0.55
        assert p.confirmed_tier_min_confidence == 0.35

    def test_empty_impostor_lists(self):
        p = FamilyGatePolicy(
            family_name="minimal",
            classes=["surface_wear"],
            iou_stability_min=0.25,
            trust_blocking_impostors=[],
            severity_disagreement_max=2,
            escalation_impostors=[],
            high_tier_min_confidence=0.55,
            confirmed_tier_min_confidence=0.32,
        )
        assert p.trust_blocking_impostors == []
        assert p.escalation_impostors == []


# ---------------------------------------------------------------------------
# Policy loading and class→family mapping
# ---------------------------------------------------------------------------

class TestPolicyLoading:

    def test_yaml_file_loads_all_five_families(self):
        policies = {}
        from app.services.family_existence_gate import _load_policies
        policies = _load_policies(YAML_PATH)
        assert "spine" in policies
        assert "corner" in policies
        assert "stain_foxing" in policies
        assert "tear_crease" in policies
        assert "generic" in policies

    def test_spine_policy_from_yaml(self):
        from app.services.family_existence_gate import _load_policies
        policies = _load_policies(YAML_PATH)
        spine = policies["spine"]
        assert "spine_stress" in spine.classes
        assert "spine_issue" in spine.classes
        assert spine.iou_stability_min == pytest.approx(0.20)
        assert "binding_shadow" in spine.trust_blocking_impostors
        assert "fold_line" in spine.trust_blocking_impostors
        assert spine.severity_disagreement_max == 2

    def test_stain_foxing_policy_has_higher_iou_min(self):
        from app.services.family_existence_gate import _load_policies
        policies = _load_policies(YAML_PATH)
        sf = policies["stain_foxing"]
        assert sf.iou_stability_min >= 0.30  # blobs should be higher

    def test_corner_severity_disagreement_tighter_than_spine(self):
        from app.services.family_existence_gate import _load_policies
        policies = _load_policies(YAML_PATH)
        corner = policies["corner"]
        spine = policies["spine"]
        assert corner.severity_disagreement_max <= spine.severity_disagreement_max

    def test_class_map_all_16_classes(self):
        all_classes = [
            "spine_stress", "spine_issue",
            "corner_wear",
            "stain", "foxing", "water_damage", "color_fading",
            "tear_chip", "crease_bend", "missing_piece",
            "surface_wear", "writing_marking", "tape",
            "staple_detached", "staple_issue", "detached_cover",
        ]
        from app.services.family_existence_gate import _load_policies
        policies = _load_policies(YAML_PATH)
        cls_map = _build_class_map(policies)
        for cls in all_classes:
            assert cls in cls_map, f"Class '{cls}' missing from class map"

    def test_default_policies_cover_all_classes(self):
        policies = _default_policies()
        cls_map = _build_class_map(policies)
        for cls in [
            "spine_stress", "corner_wear", "stain", "foxing",
            "tear_chip", "surface_wear", "water_damage",
        ]:
            assert cls in cls_map

    def test_missing_yaml_returns_default_policies(self, tmp_path):
        from app.services.family_existence_gate import _load_policies
        absent = tmp_path / "no_such_file.yaml"
        policies = _load_policies(absent)
        assert "generic" in policies

    def test_get_policy_for_class_spine_stress(self):
        p = get_policy_for_class("spine_stress", YAML_PATH)
        assert p.family_name == "spine"

    def test_get_policy_for_class_unknown_falls_back_to_generic(self):
        p = get_policy_for_class("mystery_defect", YAML_PATH)
        assert p.family_name == "generic"


# ---------------------------------------------------------------------------
# Clean pass — no blocks, no impostors
# ---------------------------------------------------------------------------

class TestCleanPass:
    """Detections with no blocks should reach HIGH or CONFIRMED."""

    def test_high_confidence_clean_spine_gets_high(self):
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.75,
            iou_with_reference=0.50,
            challenger_label=None,
            vlm_confirmed=True,
            vlm_severity="moderate",
            heuristic_severity="moderate",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.HIGH
        assert result.passes is True
        assert result.impostor_match is None
        assert result.block_reason is None
        assert result.iou_stable is True
        assert result.severity_disagreement == 0

    def test_medium_confidence_clean_gets_confirmed(self):
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.40,   # below high_min=0.55, above confirmed_min=0.35
            iou_with_reference=0.50,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.CONFIRMED
        assert result.passes is True

    def test_no_vlm_no_heuristic_gets_high_at_high_conf(self):
        """VLM and heuristic absent — no severity disagreement check."""
        gate = FamilyExistenceGate()
        policy = _make_stain_policy()
        inp = ExistenceGateInput(
            class_name="stain",
            yolo_confidence=0.80,
            iou_with_reference=0.60,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.HIGH
        assert result.passes is True
        assert result.severity_disagreement == 0

    def test_vlm_confirmed_false_alone_does_not_reject_if_conf_ok(self):
        """VLM rejected but confidence is above confirmed_min and no impostor."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.60,
            iou_with_reference=0.50,
            vlm_confirmed=False,    # VLM says no
            challenger_label=None,  # but didn't name an impostor
        )
        result = gate.evaluate_with_policy(inp, policy)
        # REJECTED requires vlm_rejected + low_conf + impostor
        # Here conf is fine and no impostor → routes to REVIEW (vlm rejected → not HIGH/CONFIRMED)
        assert result.tier == ExistenceTier.REVIEW
        assert result.passes is False


# ---------------------------------------------------------------------------
# Check 1: Trust-blocking impostors
# ---------------------------------------------------------------------------

class TestTrustBlockingImpostors:

    def test_binding_shadow_blocks_spine(self):
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.90,   # very high — would be HIGH without impostor
            iou_with_reference=0.80,
            challenger_label="binding_shadow",
            vlm_confirmed=False,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW
        assert result.passes is False
        assert result.impostor_match == "binding_shadow"
        assert "trust_blocking_impostor" in (result.block_reason or "")

    def test_fold_line_blocks_spine_to_review(self):
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_issue",
            yolo_confidence=0.85,
            challenger_label="fold_line",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW
        assert result.passes is False

    def test_scanner_artifact_blocks_spine(self):
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            challenger_label="scanner_artifact",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW
        assert result.passes is False

    def test_printing_artifact_blocks_stain(self):
        gate = FamilyExistenceGate()
        policy = _make_stain_policy()
        inp = ExistenceGateInput(
            class_name="stain",
            yolo_confidence=0.90,
            challenger_label="printing_artifact",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW
        assert result.passes is False
        assert "printing_artifact" in (result.block_reason or "")

    def test_paper_aging_blocks_stain_not_spine(self):
        """paper_aging blocks stain_foxing but is NOT in spine's catalog."""
        gate = FamilyExistenceGate()
        spine_policy = _make_spine_policy()
        stain_policy = _make_stain_policy()

        inp = ExistenceGateInput(
            class_name="stain",
            yolo_confidence=0.80,
            challenger_label="paper_aging",
        )
        # Should block stain
        stain_result = gate.evaluate_with_policy(inp, stain_policy)
        assert stain_result.tier == ExistenceTier.REVIEW

        # Should NOT block spine (paper_aging not in spine's trust_blocking list)
        spine_inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            challenger_label="paper_aging",
        )
        spine_result = gate.evaluate_with_policy(spine_inp, spine_policy)
        # paper_aging is also not in spine's escalation_impostors, so clean HIGH
        assert spine_result.tier == ExistenceTier.HIGH
        assert spine_result.passes is True

    def test_page_edge_blocks_corner(self):
        gate = FamilyExistenceGate()
        policy = _make_corner_policy()
        inp = ExistenceGateInput(
            class_name="corner_wear",
            yolo_confidence=0.95,
            challenger_label="page_edge",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW
        assert result.passes is False

    def test_fold_line_blocks_tear_crease(self):
        gate = FamilyExistenceGate()
        policy = _make_tear_policy()
        inp = ExistenceGateInput(
            class_name="crease_bend",
            yolo_confidence=0.88,
            challenger_label="fold_line",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW
        assert result.passes is False

    def test_art_line_blocks_tear(self):
        gate = FamilyExistenceGate()
        policy = _make_tear_policy()
        inp = ExistenceGateInput(
            class_name="tear_chip",
            yolo_confidence=0.75,
            challenger_label="art_line",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW

    def test_scan_artifact_blocks_generic(self):
        gate = FamilyExistenceGate()
        policy = _make_generic_policy()
        inp = ExistenceGateInput(
            class_name="surface_wear",
            yolo_confidence=0.70,
            challenger_label="scan_artifact",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW

    def test_trust_block_overrides_high_confidence(self):
        """Even with very high confidence, a trust-blocking impostor caps at REVIEW."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.99,
            iou_with_reference=0.95,
            challenger_label="binding_shadow",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW
        assert result.passes is False

    def test_impostor_case_insensitive(self):
        """Impostor matching should be case-insensitive."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            challenger_label="Binding_Shadow",   # mixed case
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW

    def test_no_challenger_no_block(self):
        """None challenger should not trigger any impostor check."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            challenger_label=None,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.HIGH
        assert result.impostor_match is None

    def test_empty_string_challenger_no_block(self):
        """Empty string challenger should not trigger blocking."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            challenger_label="",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.passes is True


# ---------------------------------------------------------------------------
# Check 2: Localization stability (IoU)
# ---------------------------------------------------------------------------

class TestLocalizationStability:

    def test_unstable_iou_caps_at_confirmed(self):
        """IoU below floor → tier capped at CONFIRMED if confidence ok."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()   # iou_stability_min=0.20
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,   # would be HIGH with stable IoU
            iou_with_reference=0.10,  # below 0.20
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.CONFIRMED
        assert result.passes is True
        assert result.iou_stable is False
        assert "iou_unstable" in (result.block_reason or "")

    def test_unstable_iou_routes_to_review_if_low_conf(self):
        """Unstable IoU + low confidence → REVIEW."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.25,   # below confirmed_min=0.35
            iou_with_reference=0.10,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW
        assert result.passes is False
        assert result.iou_stable is False

    def test_spine_iou_lower_threshold_than_stain(self):
        """Spine requires lower IoU stability (0.20) than stain (0.35)."""
        gate = FamilyExistenceGate()
        spine_policy = _make_spine_policy()
        stain_policy = _make_stain_policy()

        iou = 0.28   # above spine floor, below stain floor

        spine_inp = ExistenceGateInput("spine_stress", 0.80, iou_with_reference=iou)
        stain_inp = ExistenceGateInput("stain", 0.80, iou_with_reference=iou)

        spine_result = gate.evaluate_with_policy(spine_inp, spine_policy)
        stain_result = gate.evaluate_with_policy(stain_inp, stain_policy)

        assert spine_result.iou_stable is True          # 0.28 >= 0.20 ✓
        assert spine_result.tier == ExistenceTier.HIGH

        assert stain_result.iou_stable is False         # 0.28 < 0.35 ✗
        assert stain_result.tier == ExistenceTier.CONFIRMED   # capped

    def test_self_agreement_iou_1_always_stable(self):
        """Default iou_with_reference=1.0 always passes stability."""
        gate = FamilyExistenceGate()
        policy = _make_stain_policy()  # strictest: 0.35
        inp = ExistenceGateInput(
            class_name="stain",
            yolo_confidence=0.80,
            # iou_with_reference defaults to 1.0
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.iou_stable is True

    def test_iou_exactly_at_threshold_is_stable(self):
        """IoU exactly equal to the floor should be considered stable."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()   # iou_stability_min=0.20
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            iou_with_reference=0.20,   # exactly equal
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.iou_stable is True
        assert result.tier == ExistenceTier.HIGH


# ---------------------------------------------------------------------------
# Check 3: Severity disagreement
# ---------------------------------------------------------------------------

class TestSeverityDisagreement:

    def test_spine_allows_two_level_disagreement(self):
        """Spine disagreement_max=2 — disagreement of 2 is ok."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()   # max=2
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            vlm_severity="severe",      # 4
            heuristic_severity="moderate",   # 2  → gap=2
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.severity_disagreement == 2
        assert result.tier == ExistenceTier.HIGH    # gap exactly at limit

    def test_spine_rejects_three_level_disagreement(self):
        """Disagreement of 3 exceeds spine's max=2 → REVIEW."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            vlm_severity="severe",      # 4
            heuristic_severity="minor", # 1  → gap=3
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.severity_disagreement == 3
        assert result.tier == ExistenceTier.REVIEW
        assert result.passes is False
        assert "severity_disagreement" in (result.block_reason or "")

    def test_corner_blocks_on_two_level_disagreement(self):
        """Corner has tighter max=1 — disagreement of 2 triggers REVIEW."""
        gate = FamilyExistenceGate()
        policy = _make_corner_policy()  # max=1
        inp = ExistenceGateInput(
            class_name="corner_wear",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            vlm_severity="major",    # 3
            heuristic_severity="minor",  # 1  → gap=2
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.severity_disagreement == 2
        assert result.tier == ExistenceTier.REVIEW

    def test_stain_blocks_on_two_level_disagreement(self):
        """StainFoxing max=1 — disagreement of 2 triggers REVIEW."""
        gate = FamilyExistenceGate()
        policy = _make_stain_policy()
        inp = ExistenceGateInput(
            class_name="stain",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            vlm_severity="severe",      # 4
            heuristic_severity="moderate",  # 2  → gap=2
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW

    def test_stain_allows_one_level_disagreement(self):
        """Disagreement of exactly 1 is fine for stain (max=1)."""
        gate = FamilyExistenceGate()
        policy = _make_stain_policy()
        inp = ExistenceGateInput(
            class_name="stain",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            vlm_severity="moderate",    # 2
            heuristic_severity="minor", # 1  → gap=1
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.severity_disagreement == 1
        assert result.tier == ExistenceTier.HIGH    # exactly at limit, passes

    def test_zero_disagreement_never_blocks(self):
        """Equal severity → disagreement=0 never triggers severity block."""
        gate = FamilyExistenceGate()
        for policy_fn in [_make_spine_policy, _make_corner_policy, _make_stain_policy]:
            policy = policy_fn()
            inp = ExistenceGateInput(
                class_name=policy.classes[0],
                yolo_confidence=0.80,
                iou_with_reference=0.50,
                vlm_severity="moderate",
                heuristic_severity="moderate",
            )
            result = gate.evaluate_with_policy(inp, policy)
            assert result.severity_disagreement == 0
            assert result.tier == ExistenceTier.HIGH

    def test_missing_vlm_severity_skips_disagreement_check(self):
        """No VLM severity → check skipped, no block from severity."""
        gate = FamilyExistenceGate()
        policy = _make_corner_policy()  # tight max=1
        inp = ExistenceGateInput(
            class_name="corner_wear",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            vlm_severity=None,          # VLM didn't run
            heuristic_severity="severe",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.severity_disagreement == 0
        assert result.tier == ExistenceTier.HIGH

    def test_missing_heuristic_severity_skips_disagreement_check(self):
        gate = FamilyExistenceGate()
        policy = _make_stain_policy()
        inp = ExistenceGateInput(
            class_name="stain",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            vlm_severity="severe",
            heuristic_severity=None,    # heuristics didn't run
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.severity_disagreement == 0

    def test_uppercase_severity_labels_work(self):
        """SEVERITY_SCALE accepts uppercase labels from SeverityLevel enum."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            vlm_severity="SEVERE",      # uppercase from enum
            heuristic_severity="MINOR", # uppercase
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.severity_disagreement == 3   # 4 - 1
        assert result.tier == ExistenceTier.REVIEW


# ---------------------------------------------------------------------------
# Check 4: Escalation impostors
# ---------------------------------------------------------------------------

class TestEscalationImpostors:

    def test_escalation_impostor_with_high_conf_stable_iou_gets_high(self):
        """Escalation impostor + strong evidence → HIGH allowed."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,   # >= high_min=0.55
            iou_with_reference=0.50,
            challenger_label="vertical_art_line",   # escalation, not blocking
            vlm_confirmed=True,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.HIGH
        assert result.passes is True
        assert result.impostor_match == "vertical_art_line"

    def test_escalation_impostor_with_low_conf_gets_review(self):
        """Escalation impostor + low confidence → REVIEW."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.40,   # below high_min=0.55
            iou_with_reference=0.50,
            challenger_label="vertical_art_line",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW
        assert result.passes is False

    def test_escalation_impostor_with_unstable_iou_gets_review(self):
        """Escalation impostor + unstable IoU → REVIEW (not HIGH)."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            iou_with_reference=0.05,  # below iou_stability_min=0.20
            challenger_label="barcode_line",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW

    def test_escalation_impostor_with_vlm_rejected_gets_review(self):
        """Escalation impostor + VLM rejected → REVIEW."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            challenger_label="barcode_line",
            vlm_confirmed=False,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW

    def test_escalation_does_not_fire_if_trust_blocked(self):
        """If trust_blocking already fired, escalation check is skipped."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        # "binding_shadow" is in BOTH trust_blocking and escalation_impostors
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            challenger_label="binding_shadow",
        )
        result = gate.evaluate_with_policy(inp, policy)
        # Should be trust-blocked, not escalation-triggered
        assert "trust_blocking_impostor" in (result.block_reason or "")
        assert result.details.get("check4_escalation") is False

    def test_artwork_shading_escalates_stain(self):
        """artwork_shading is in stain's escalation list → HIGH if strong."""
        gate = FamilyExistenceGate()
        policy = _make_stain_policy()
        inp = ExistenceGateInput(
            class_name="stain",
            yolo_confidence=0.80,
            iou_with_reference=0.60,
            challenger_label="artwork_shading",
            vlm_confirmed=True,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.HIGH
        assert result.passes is True

    def test_stain_escalation_impostor_not_in_spine_escalation(self):
        """ink_bleed is in stain's escalation list but not spine's."""
        gate = FamilyExistenceGate()
        spine_policy = _make_spine_policy()
        stain_policy = _make_stain_policy()

        inp = ExistenceGateInput(
            class_name="stain",
            yolo_confidence=0.40,   # low → will REVIEW if escalation triggered
            iou_with_reference=0.50,
            challenger_label="ink_bleed",
        )
        stain_result = gate.evaluate_with_policy(inp, stain_policy)
        assert stain_result.tier == ExistenceTier.REVIEW  # escalation triggered, low conf

        spine_inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.40,
            iou_with_reference=0.50,
            challenger_label="ink_bleed",
        )
        spine_result = gate.evaluate_with_policy(spine_inp, spine_policy)
        # ink_bleed not in spine's escalation → CONFIRMED (not HIGH due to low conf)
        assert spine_result.tier == ExistenceTier.CONFIRMED

    def test_lighting_gradient_escalates_corner(self):
        """lighting_gradient is in corner's escalation list."""
        gate = FamilyExistenceGate()
        policy = _make_corner_policy()
        # High confidence → HIGH despite escalation
        inp = ExistenceGateInput(
            class_name="corner_wear",
            yolo_confidence=0.70,
            iou_with_reference=0.50,
            challenger_label="lighting_gradient",
            vlm_confirmed=True,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.HIGH

    def test_cover_art_crease_escalates_tear(self):
        """cover_art_crease is in both trust_blocking AND escalation for tear_crease."""
        gate = FamilyExistenceGate()
        policy = _make_tear_policy()
        # trust_blocking takes precedence → REVIEW
        inp = ExistenceGateInput(
            class_name="crease_bend",
            yolo_confidence=0.90,
            iou_with_reference=0.60,
            challenger_label="cover_art_crease",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW
        assert "trust_blocking_impostor" in (result.block_reason or "")


# ---------------------------------------------------------------------------
# REJECTED tier
# ---------------------------------------------------------------------------

class TestRejectedTier:

    def test_vlm_rejected_plus_low_conf_plus_impostor_gives_rejected(self):
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.20,   # below confirmed_min=0.35
            iou_with_reference=0.50,
            challenger_label="vertical_art_line",   # escalation impostor
            vlm_confirmed=False,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REJECTED
        assert result.passes is False

    def test_vlm_rejected_without_impostor_is_not_rejected(self):
        """VLM rejected but no impostor → REVIEW (not REJECTED)."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.20,
            challenger_label=None,
            vlm_confirmed=False,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW

    def test_vlm_rejected_high_conf_impostor_not_rejected(self):
        """VLM rejected but confidence is above confirmed_min → REVIEW, not REJECTED."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.40,   # above confirmed_min=0.35
            iou_with_reference=0.50,
            challenger_label="vertical_art_line",
            vlm_confirmed=False,
        )
        result = gate.evaluate_with_policy(inp, policy)
        # Trust_blocking escalation fires, routes to REVIEW (not REJECTED because conf ok)
        assert result.tier == ExistenceTier.REVIEW

    def test_rejected_tier_does_not_pass(self):
        gate = FamilyExistenceGate()
        policy = _make_stain_policy()
        inp = ExistenceGateInput(
            class_name="stain",
            yolo_confidence=0.10,   # very low — below confirmed_min=0.38
            iou_with_reference=0.50,
            challenger_label="artwork_shading",   # escalation impostor
            vlm_confirmed=False,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REJECTED
        assert result.passes is False


# ---------------------------------------------------------------------------
# Multiple concurrent failures
# ---------------------------------------------------------------------------

class TestMultipleFailures:

    def test_trust_block_takes_priority_over_iou_instability(self):
        """trust_blocking block_reason wins over iou_unstable message."""
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            iou_with_reference=0.05,   # unstable
            challenger_label="fold_line",   # blocking
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW
        # trust_blocking sets block_reason first
        assert "trust_blocking_impostor" in (result.block_reason or "")
        assert result.iou_stable is False   # still reported

    def test_trust_block_and_severity_disagreement_both_block(self):
        gate = FamilyExistenceGate()
        policy = _make_corner_policy()
        inp = ExistenceGateInput(
            class_name="corner_wear",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            challenger_label="page_edge",   # trust_blocking
            vlm_severity="severe",
            heuristic_severity="minor",     # gap=3 > max=1
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW
        # Both checks should be recorded in details
        assert result.details.get("check1_trust_block") is True
        assert result.details.get("check3_severity_gap", 0) == 3

    def test_iou_instability_plus_low_conf_still_review_not_rejected(self):
        """Unstable IoU + low confidence is REVIEW, not REJECTED (no impostor)."""
        gate = FamilyExistenceGate()
        policy = _make_stain_policy()
        inp = ExistenceGateInput(
            class_name="stain",
            yolo_confidence=0.15,   # below confirmed_min
            iou_with_reference=0.10,   # unstable
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW
        assert result.iou_stable is False


# ---------------------------------------------------------------------------
# Confidence boundary conditions
# ---------------------------------------------------------------------------

class TestConfidenceBoundaries:

    def test_exactly_at_high_min_gets_high(self):
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()  # high_min=0.55
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.55,   # exactly at threshold
            iou_with_reference=0.50,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.HIGH

    def test_just_below_high_min_gets_confirmed(self):
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()  # high_min=0.55, confirmed_min=0.35
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.549,
            iou_with_reference=0.50,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.CONFIRMED

    def test_exactly_at_confirmed_min_gets_confirmed(self):
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()  # confirmed_min=0.35
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.35,
            iou_with_reference=0.50,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.CONFIRMED

    def test_just_below_confirmed_min_gets_review(self):
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()  # confirmed_min=0.35
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.349,
            iou_with_reference=0.50,
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.tier == ExistenceTier.REVIEW
        assert "low_confidence" in (result.block_reason or "")

    def test_stain_has_higher_confirmed_min_than_spine(self):
        """Stain confirmed_min=0.38 > spine confirmed_min=0.35."""
        gate = FamilyExistenceGate()
        spine_policy = _make_spine_policy()
        stain_policy = _make_stain_policy()
        # conf=0.36: passes spine (>0.35) but not stain (0.36 < 0.38)
        inp = ExistenceGateInput("spine_stress", 0.36, iou_with_reference=0.50)
        assert gate.evaluate_with_policy(inp, spine_policy).tier == ExistenceTier.CONFIRMED
        stain_inp = ExistenceGateInput("stain", 0.36, iou_with_reference=0.50)
        assert gate.evaluate_with_policy(stain_inp, stain_policy).tier == ExistenceTier.REVIEW


# ---------------------------------------------------------------------------
# Lane classes
# ---------------------------------------------------------------------------

class TestLaneClasses:

    def test_spine_lane_owns_correct_classes(self):
        lane = SpineLane(YAML_PATH)
        assert lane.owns("spine_stress")
        assert lane.owns("spine_issue")
        assert not lane.owns("corner_wear")
        assert not lane.owns("stain")

    def test_corner_lane_owns_corner_wear(self):
        lane = CornerLane(YAML_PATH)
        assert lane.owns("corner_wear")
        assert not lane.owns("spine_stress")

    def test_stain_foxing_lane_owns_three_classes(self):
        lane = StainFoxingLane(YAML_PATH)
        for cls in ["stain", "foxing", "water_damage"]:
            assert lane.owns(cls), f"StainFoxingLane should own {cls}"
        assert not lane.owns("color_fading")
        assert not lane.owns("spine_stress")

    def test_tear_crease_lane_owns_three_classes(self):
        lane = TearCreaseLane(YAML_PATH)
        for cls in ["tear_chip", "crease_bend", "missing_piece"]:
            assert lane.owns(cls)
        assert not lane.owns("stain")

    def test_generic_lane_owns_detached_cover(self):
        lane = GenericLane(YAML_PATH)
        assert lane.owns("detached_cover")
        for cls in ["surface_wear", "writing_marking", "tape",
                    "staple_detached", "staple_issue"]:
            assert not lane.owns(cls)

    def test_lane_member_classes_matches_yaml(self):
        spine = SpineLane(YAML_PATH)
        assert set(spine.member_classes) == {"spine_stress", "spine_issue"}

    def test_lane_evaluate_returns_gate_result(self):
        lane = SpineLane(YAML_PATH)
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
        )
        result = lane.evaluate(inp)
        assert isinstance(result, ExistenceGateResult)
        assert result.policy_name == "spine"

    def test_spine_lane_apply_binding_shadow_block(self):
        lane = SpineLane(YAML_PATH)
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.90,
            challenger_label="binding_shadow",
        )
        result = lane.evaluate(inp)
        assert result.tier == ExistenceTier.REVIEW

    def test_stain_lane_apply_printing_artifact_block(self):
        lane = StainFoxingLane(YAML_PATH)
        inp = ExistenceGateInput(
            class_name="foxing",
            yolo_confidence=0.90,
            challenger_label="printing_artifact",
        )
        result = lane.evaluate(inp)
        assert result.tier == ExistenceTier.REVIEW

    def test_corner_lane_tight_severity_disagreement(self):
        lane = CornerLane(YAML_PATH)
        inp = ExistenceGateInput(
            class_name="corner_wear",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            vlm_severity="severe",     # 4
            heuristic_severity="minor", # 1 → gap=3 > max=1
        )
        result = lane.evaluate(inp)
        assert result.tier == ExistenceTier.REVIEW

    def test_tear_lane_fold_line_blocks(self):
        lane = TearCreaseLane(YAML_PATH)
        inp = ExistenceGateInput(
            class_name="crease_bend",
            yolo_confidence=0.85,
            challenger_label="fold_line",
        )
        result = lane.evaluate(inp)
        assert result.tier == ExistenceTier.REVIEW


# ---------------------------------------------------------------------------
# get_lane_for_class routing
# ---------------------------------------------------------------------------

class TestGetLaneForClass:
    """All 16 production classes should route to the correct lane."""

    EXPECTED_ROUTING = {
        "spine_stress":   SpineLane,
        "spine_issue":    SpineLane,
        "corner_wear":    CornerLane,
        "stain":          StainFoxingLane,
        "foxing":         StainFoxingLane,
        "water_damage":   StainFoxingLane,
        "color_fading":   ColorPrintingLane,
        "tear_chip":      TearCreaseLane,
        "crease_bend":    TearCreaseLane,
        "missing_piece":  TearCreaseLane,
        "surface_wear":   SurfaceWearLane,
        "writing_marking": WritingMarkingsLane,
        "tape":           TapeRestorationLane,
        "staple_detached": TapeRestorationLane,
        "staple_issue":   TapeRestorationLane,
        "detached_cover": GenericLane,
    }

    def test_all_16_classes_route_correctly(self):
        for cls, expected_type in self.EXPECTED_ROUTING.items():
            lane = get_lane_for_class(cls, YAML_PATH)
            assert isinstance(lane, expected_type), (
                f"Class '{cls}': expected {expected_type.__name__}, "
                f"got {type(lane).__name__}"
            )

    def test_unknown_class_routes_to_generic(self):
        lane = get_lane_for_class("completely_unknown_defect", YAML_PATH)
        assert isinstance(lane, GenericLane)

    def test_get_all_lanes_returns_nine_lanes(self):
        lanes = get_all_lanes(YAML_PATH)
        assert len(lanes) == 9
        types = [type(l) for l in lanes]
        assert SpineLane in types
        assert CornerLane in types
        assert StainFoxingLane in types
        assert TearCreaseLane in types
        assert SurfaceWearLane in types
        assert WritingMarkingsLane in types
        assert TapeRestorationLane in types
        assert ColorPrintingLane in types
        assert GenericLane in types


# ---------------------------------------------------------------------------
# ExistenceGateResult metadata
# ---------------------------------------------------------------------------

class TestExistenceGateResultMetadata:

    def test_result_str_pass(self):
        result = ExistenceGateResult(
            passes=True,
            tier=ExistenceTier.HIGH,
            policy_name="spine",
            block_reason=None,
            impostor_match=None,
            severity_disagreement=0,
            iou_stable=True,
        )
        s = str(result)
        assert "PASS" in s
        assert "HIGH" in s
        assert "spine" in s

    def test_result_str_block(self):
        result = ExistenceGateResult(
            passes=False,
            tier=ExistenceTier.REVIEW,
            policy_name="stain_foxing",
            block_reason="trust_blocking_impostor:printing_artifact",
            impostor_match="printing_artifact",
            severity_disagreement=0,
            iou_stable=True,
        )
        s = str(result)
        assert "BLOCK" in s
        assert "REVIEW" in s

    def test_details_dict_populated(self):
        gate = FamilyExistenceGate()
        policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            vlm_severity="moderate",
            heuristic_severity="moderate",
        )
        result = gate.evaluate_with_policy(inp, policy)
        assert result.details["policy"] == "spine"
        assert result.details["class"] == "spine_stress"
        assert "check1_trust_block" in result.details
        assert "check2_iou_stable" in result.details
        assert "check3_severity_gap" in result.details
        assert "check4_escalation" in result.details
        assert "tier" in result.details

    def test_gate_via_evaluate_routes_correctly(self):
        """FamilyExistenceGate.evaluate() should use the class's family policy."""
        gate = FamilyExistenceGate(YAML_PATH)
        inp = ExistenceGateInput(
            class_name="foxing",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
        )
        result = gate.evaluate(inp)
        assert result.policy_name == "stain_foxing"

    def test_gate_via_evaluate_with_binding_shadow_on_spine(self):
        gate = FamilyExistenceGate(YAML_PATH)
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.90,
            challenger_label="binding_shadow",
        )
        result = gate.evaluate(inp)
        assert result.tier == ExistenceTier.REVIEW
        assert result.policy_name == "spine"


# ---------------------------------------------------------------------------
# Per-family impostor vocabulary isolation
# ---------------------------------------------------------------------------

class TestImpostorVocabularyIsolation:
    """Each family's impostors should not bleed into other families."""

    def test_spine_impostor_barcode_line_does_not_affect_stain(self):
        """barcode_line is in spine's escalation list only."""
        gate = FamilyExistenceGate()
        stain_policy = _make_stain_policy()
        # barcode_line is not in stain's impostor lists
        inp = ExistenceGateInput(
            class_name="stain",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            challenger_label="barcode_line",
        )
        result = gate.evaluate_with_policy(inp, stain_policy)
        assert result.tier == ExistenceTier.HIGH

    def test_stain_impostor_toning_gradient_does_not_affect_spine(self):
        gate = FamilyExistenceGate()
        spine_policy = _make_spine_policy()
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            challenger_label="toning_gradient",
        )
        result = gate.evaluate_with_policy(inp, spine_policy)
        assert result.tier == ExistenceTier.HIGH  # toning_gradient not in spine lists

    def test_corner_impostor_cover_curl_shadow_does_not_affect_tear(self):
        gate = FamilyExistenceGate()
        tear_policy = _make_tear_policy()
        inp = ExistenceGateInput(
            class_name="crease_bend",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            challenger_label="cover_curl_shadow",
        )
        result = gate.evaluate_with_policy(inp, tear_policy)
        assert result.tier == ExistenceTier.HIGH  # not in tear's lists

    def test_tear_impostor_staple_hole_does_not_affect_generic(self):
        gate = FamilyExistenceGate()
        generic_policy = _make_generic_policy()
        inp = ExistenceGateInput(
            class_name="surface_wear",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            challenger_label="staple_hole",
        )
        result = gate.evaluate_with_policy(inp, generic_policy)
        assert result.tier == ExistenceTier.HIGH


# ---------------------------------------------------------------------------
# YAML round-trip (integration)
# ---------------------------------------------------------------------------

class TestYamlRoundTrip:
    """Verify that policies loaded from the real YAML behave as specified."""

    def test_spine_binding_shadow_blocks_via_yaml(self):
        gate = FamilyExistenceGate(YAML_PATH)
        inp = ExistenceGateInput(
            class_name="spine_stress",
            yolo_confidence=0.90,
            challenger_label="binding_shadow",
        )
        result = gate.evaluate(inp)
        assert result.tier == ExistenceTier.REVIEW

    def test_stain_printing_artifact_blocks_via_yaml(self):
        gate = FamilyExistenceGate(YAML_PATH)
        inp = ExistenceGateInput(
            class_name="stain",
            yolo_confidence=0.90,
            challenger_label="printing_artifact",
        )
        result = gate.evaluate(inp)
        assert result.tier == ExistenceTier.REVIEW

    def test_water_damage_halftone_pattern_blocks_via_yaml(self):
        gate = FamilyExistenceGate(YAML_PATH)
        inp = ExistenceGateInput(
            class_name="water_damage",
            yolo_confidence=0.85,
            challenger_label="halftone_pattern",
        )
        result = gate.evaluate(inp)
        assert result.tier == ExistenceTier.REVIEW

    def test_crease_bend_clean_high_confidence_via_yaml(self):
        gate = FamilyExistenceGate(YAML_PATH)
        inp = ExistenceGateInput(
            class_name="crease_bend",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
        )
        result = gate.evaluate(inp)
        assert result.tier == ExistenceTier.HIGH
        assert result.passes is True

    def test_stain_foxing_iou_floor_enforced_via_yaml(self):
        """Stain family enforces higher IoU floor (0.35) from YAML."""
        gate = FamilyExistenceGate(YAML_PATH)
        inp = ExistenceGateInput(
            class_name="foxing",
            yolo_confidence=0.80,
            iou_with_reference=0.28,   # below stain floor 0.35 but above spine 0.20
        )
        result = gate.evaluate(inp)
        assert result.iou_stable is False
        assert result.tier == ExistenceTier.CONFIRMED  # capped

    def test_corner_tight_severity_disagreement_via_yaml(self):
        gate = FamilyExistenceGate(YAML_PATH)
        inp = ExistenceGateInput(
            class_name="corner_wear",
            yolo_confidence=0.80,
            iou_with_reference=0.50,
            vlm_severity="severe",    # 4
            heuristic_severity="minor",  # 1 → gap=3
        )
        result = gate.evaluate(inp)
        assert result.tier == ExistenceTier.REVIEW

    def test_tape_restoration_original_staple_blocks_via_yaml(self):
        gate = FamilyExistenceGate(YAML_PATH)
        inp = ExistenceGateInput(
            class_name="tape",
            yolo_confidence=0.80,
            challenger_label="original_staple",
        )
        result = gate.evaluate(inp)
        assert result.tier == ExistenceTier.REVIEW
