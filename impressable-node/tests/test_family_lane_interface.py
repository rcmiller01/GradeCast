"""
Tests for Issue #33 — Scaffold Family Lane Interface and Shared Lane Contract.

Validates:
1. All TypedDicts are importable from lane_interface.
2. FamilyLane Protocol is @runtime_checkable.
3. BaseFamilyLane satisfies FamilyLane Protocol via isinstance().
4. Stage no-op outputs match the defined defaults.
5. check_existence_gate invariants: approved/rejected/caution/escalate paths.
6. severity_eligible gating: False when existence rejected or failed.
7. emit_family_result builds a family_result_dict with required keys.
8. Custom subclass only overriding run_detector still satisfies Protocol.
"""

from __future__ import annotations

import pytest

from app.harness.families.lane_interface import (
    BaseFamilyLane,
    ChallengerInput,
    ChallengerOutput,
    DetectorInput,
    DetectorOutput,
    ExistenceGateResult,
    FamilyLane,
    FamilyResultEmitterInput,
    FamilyResultEmitterOutput,
    RefinerInput,
    RefinerOutput,
    SeverityChallengerInput,
    SeverityChallengerOutput,
    SeverityDetectorInput,
    SeverityDetectorOutput,
)


# ---------------------------------------------------------------------------
# 1. All TypedDicts are importable
# ---------------------------------------------------------------------------

def test_all_typeddicts_importable():
    for cls in [
        DetectorInput, DetectorOutput,
        RefinerInput, RefinerOutput,
        ChallengerInput, ChallengerOutput,
        ExistenceGateResult,
        SeverityDetectorInput, SeverityDetectorOutput,
        SeverityChallengerInput, SeverityChallengerOutput,
        FamilyResultEmitterInput, FamilyResultEmitterOutput,
    ]:
        assert cls is not None


# ---------------------------------------------------------------------------
# 2. FamilyLane Protocol is @runtime_checkable
# ---------------------------------------------------------------------------

def test_family_lane_is_runtime_checkable():
    lane = BaseFamilyLane()
    assert isinstance(lane, FamilyLane)


def test_plain_non_conforming_object_fails_protocol():
    class NotALane:
        pass
    assert not isinstance(NotALane(), FamilyLane)


# ---------------------------------------------------------------------------
# 3. BaseFamilyLane — property and default no-ops
# ---------------------------------------------------------------------------

def test_base_lane_family_bucket_default():
    lane = BaseFamilyLane()
    assert lane.family_bucket == "unspecified"


def test_base_lane_run_detector_returns_not_present():
    lane = BaseFamilyLane()
    out = lane.run_detector({})
    assert out["existence_proposal"] == "not_present"
    assert out["localization_proposal"] is None
    assert out["reason_codes"] == []


def test_base_lane_run_refiner_passthrough():
    lane = BaseFamilyLane()
    det_out: DetectorOutput = {"localization_proposal": [0.1, 0.2, 0.8, 0.9]}
    out = lane.run_refiner({"detector_output": det_out, "original_crop_ids": []})
    assert out["refined_box"] == [0.1, 0.2, 0.8, 0.9]
    assert out["refined_crop_ids"] == []


def test_base_lane_run_challenger_returns_pass():
    lane = BaseFamilyLane()
    out = lane.run_challenger({})
    assert out["challenge_decision"] == "pass"
    assert out["reason_codes"] == []
    assert out["impostor_hypothesis"] is None


def test_base_lane_severity_detector_returns_none_labels():
    lane = BaseFamilyLane()
    out = lane.run_severity_detector({})
    assert out["severity_label_proposal"] is None
    assert out["severity_score_proposal"] is None
    assert out["reason_codes"] == []


def test_base_lane_severity_challenger_confirms_detector():
    lane = BaseFamilyLane()
    inputs: SeverityChallengerInput = {
        "severity_detector_output": {
            "severity_label_proposal": "minor",
            "severity_score_proposal": 3.5,
        },
        "existence_gate": {},
        "crop_ids": [],
    }
    out = lane.run_severity_challenger(inputs)
    assert out["severity_decision"] == "confirm"
    assert out["final_severity_label"] == "minor"
    assert out["final_severity_score"] == 3.5


# ---------------------------------------------------------------------------
# 4. check_existence_gate invariants
# ---------------------------------------------------------------------------

def test_gate_present_pass_gives_approved():
    lane = BaseFamilyLane()
    det: DetectorOutput = {"existence_proposal": "present", "confidence": 0.9}
    chal: ChallengerOutput = {"challenge_decision": "pass"}
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_status"] == "approved"
    assert gate["severity_eligible"] is True
    assert gate["trust_tier"] == "tier_a"


def test_gate_maybe_present_pass_gives_approved_with_caution():
    lane = BaseFamilyLane()
    det: DetectorOutput = {"existence_proposal": "maybe_present"}
    chal: ChallengerOutput = {"challenge_decision": "pass"}
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_status"] == "approved_with_caution"
    assert gate["severity_eligible"] is True
    assert gate["trust_tier"] == "tier_b"


def test_gate_present_pass_with_caution_gives_approved_with_caution():
    lane = BaseFamilyLane()
    det: DetectorOutput = {"existence_proposal": "present"}
    chal: ChallengerOutput = {"challenge_decision": "pass_with_caution"}
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_status"] == "approved_with_caution"
    assert gate["severity_eligible"] is True


def test_gate_not_present_gives_rejected():
    lane = BaseFamilyLane()
    det: DetectorOutput = {"existence_proposal": "not_present"}
    chal: ChallengerOutput = {"challenge_decision": "pass"}
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_status"] == "rejected"
    assert gate["severity_eligible"] is False
    assert gate["trust_tier"] == "tier_d"


def test_gate_present_fail_gives_rejected():
    lane = BaseFamilyLane()
    det: DetectorOutput = {"existence_proposal": "present"}
    chal: ChallengerOutput = {"challenge_decision": "fail"}
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_status"] == "rejected"
    assert gate["severity_eligible"] is False


def test_gate_escalate_gives_ambiguous_review_required():
    lane = BaseFamilyLane()
    det: DetectorOutput = {"existence_proposal": "present"}
    chal: ChallengerOutput = {"challenge_decision": "escalate_to_review"}
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_status"] == "ambiguous_review_required"
    assert gate["severity_eligible"] is False
    assert gate["trust_tier"] == "tier_c"


def test_gate_confidence_propagated():
    lane = BaseFamilyLane()
    det: DetectorOutput = {"existence_proposal": "present", "confidence": 0.77}
    chal: ChallengerOutput = {"challenge_decision": "pass"}
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_confidence"] == 0.77


# ---------------------------------------------------------------------------
# 5. emit_family_result — required keys
# ---------------------------------------------------------------------------

REQUIRED_RESULT_KEYS = {
    "result_identity", "job_context", "family_scope",
    "existence_outcome", "localization", "challenge_outcome",
    "severity_outcome", "trust_review",
}


def test_emit_family_result_required_top_level_keys():
    lane = BaseFamilyLane()
    det: DetectorOutput = {"existence_proposal": "present", "localization_proposal": [0.1, 0.1, 0.9, 0.9]}
    chal: ChallengerOutput = {"challenge_decision": "pass", "reason_codes": [], "impostor_hypothesis": None}
    gate = lane.check_existence_gate(det, chal)
    inputs: FamilyResultEmitterInput = {
        "job_id": "job-001",
        "lane_id": "lane-spine",
        "family_bucket": "spine_defects",
        "family_ruleset_version": "1.0",
        "detector_output": det,
        "refiner_output": None,
        "challenger_output": chal,
        "existence_gate": gate,
        "severity_detector_output": None,
        "severity_challenger_output": None,
    }
    out = lane.emit_family_result(inputs)
    assert isinstance(out, dict)
    assert "family_result_dict" in out
    result_dict = out["family_result_dict"]
    for key in REQUIRED_RESULT_KEYS:
        assert key in result_dict, f"Missing top-level key: {key!r}"


def test_emit_family_result_existence_outcome_propagated():
    lane = BaseFamilyLane()
    det: DetectorOutput = {"existence_proposal": "present", "confidence": 0.9}
    chal: ChallengerOutput = {"challenge_decision": "pass", "reason_codes": []}
    gate = lane.check_existence_gate(det, chal)
    inputs: FamilyResultEmitterInput = {
        "job_id": "j1", "lane_id": "l1", "family_bucket": "spine_defects",
        "family_ruleset_version": "1.0",
        "detector_output": det, "refiner_output": None, "challenger_output": chal,
        "existence_gate": gate, "severity_detector_output": None,
        "severity_challenger_output": None,
    }
    out = lane.emit_family_result(inputs)
    eo = out["family_result_dict"]["existence_outcome"]
    assert eo["existence_status"] == "approved"
    assert eo["existence_confidence"] == 0.9


def test_emit_family_result_severity_not_run_when_rejected():
    lane = BaseFamilyLane()
    det: DetectorOutput = {"existence_proposal": "not_present"}
    chal: ChallengerOutput = {"challenge_decision": "pass"}
    gate = lane.check_existence_gate(det, chal)
    assert gate["severity_eligible"] is False
    inputs: FamilyResultEmitterInput = {
        "job_id": "j2", "lane_id": "l2", "family_bucket": "spine_defects",
        "family_ruleset_version": "1.0",
        "detector_output": det, "refiner_output": None, "challenger_output": chal,
        "existence_gate": gate, "severity_detector_output": None,
        "severity_challenger_output": None,
    }
    out = lane.emit_family_result(inputs)
    assert out["family_result_dict"]["severity_outcome"]["severity_state"] == "not_run"


# ---------------------------------------------------------------------------
# 6. Custom subclass still satisfies Protocol
# ---------------------------------------------------------------------------

def test_custom_subclass_satisfies_protocol():
    class SpineDetectorOnlyLane(BaseFamilyLane):
        @property
        def family_bucket(self) -> str:
            return "spine_defects"

        def run_detector(self, inputs: DetectorInput) -> DetectorOutput:
            return {
                "existence_proposal": "present",
                "localization_proposal": [0.0, 0.4, 0.05, 0.6],
                "confidence": 0.85,
                "rationale": "spine roll detected",
                "reason_codes": ["spine_roll"],
                "detector_artifact_ids": [],
            }

    lane = SpineDetectorOnlyLane()
    assert isinstance(lane, FamilyLane)
    assert lane.family_bucket == "spine_defects"
    out = lane.run_detector({})
    assert out["existence_proposal"] == "present"
    # Inherited challenger still works
    chal_out = lane.run_challenger({})
    assert chal_out["challenge_decision"] == "pass"
