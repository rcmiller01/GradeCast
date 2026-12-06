"""
Tests for Issue #37 — Scaffold stain_discoloration Lane Skeleton.

Validates:
1. StainDiscolorationLane satisfies FamilyLane Protocol.
2. family_bucket returns "stain_discoloration".
3. Stub detector, challenger, severity controllable via tool_access_bundle.
4. Challenger: foxing impostor hypothesis sets foxing_family_more_plausible reason code.
5. Full approved pipeline.
6. Full rejected pipeline.
7. emit_family_result enriches family_scope with rubric_version_ref.
8. Rubric caching.
"""

from __future__ import annotations

from app.harness.families.lane_interface import FamilyLane, FamilyResultEmitterInput
from app.harness.families.rubric_loader import InMemoryRubricLoader
from app.harness.families.stain_discoloration import StainDiscolorationLane


_MINIMAL_STAIN_RUBRIC = {
    "family_bucket": "stain_discoloration",
    "version": "1",
    "family_ruleset_version": "1.0",
    "description": "Test stain/discoloration rubric",
    "impostor_patterns": [
        "halftone", "printed_gradient", "glare", "foxing_like_spots", "scanner_artifact"
    ],
    "severity_guidance": {
        "trace": {"score_range": "1-2", "description": "test"},
        "minor": {"score_range": "3-4", "description": "test"},
        "moderate": {"score_range": "5-6", "description": "test"},
        "major": {"score_range": "7-8", "description": "test"},
        "severe": {"score_range": "9-10", "description": "test"},
    },
    "note_themes": ["location", "shape impression free-form", "area", "contrast"],
    "foxing_boundary_note": "Challenger-tier judgment; do not create hard morphological rule in v1.",
    "model_version_refs": {
        "detector": "stain_disc_detector_v1",
        "challenger": "stain_disc_challenger_v1",
        "severity": "stain_disc_severity_v1",
    },
}


def make_lane() -> StainDiscolorationLane:
    loader = InMemoryRubricLoader()
    loader.register("stain_discoloration", "1", _MINIMAL_STAIN_RUBRIC)
    return StainDiscolorationLane(rubric_loader=loader)


def test_lane_satisfies_protocol():
    assert isinstance(make_lane(), FamilyLane)


def test_family_bucket():
    assert make_lane().family_bucket == "stain_discoloration"


# ---------------------------------------------------------------------------
# Detector
# ---------------------------------------------------------------------------

def test_detector_not_present_default():
    out = make_lane().run_detector({})
    assert out["existence_proposal"] == "not_present"


def test_detector_present_via_bundle():
    out = make_lane().run_detector({
        "tool_access_bundle": {"_stub_existence_proposal": "present"}
    })
    assert out["existence_proposal"] == "present"
    assert out["confidence"] == 0.7


def test_detector_maybe_present():
    out = make_lane().run_detector({
        "tool_access_bundle": {"_stub_existence_proposal": "maybe_present"}
    })
    assert out["existence_proposal"] == "maybe_present"


# ---------------------------------------------------------------------------
# Challenger — foxing boundary logic
# ---------------------------------------------------------------------------

def test_challenger_passes_on_not_present():
    out = make_lane().run_challenger({
        "detector_output": {"existence_proposal": "not_present"}
    })
    assert out["challenge_decision"] == "pass"


def test_challenger_default_pass_on_present():
    out = make_lane().run_challenger({
        "detector_output": {"existence_proposal": "present"}
    })
    assert out["challenge_decision"] == "pass"


def test_challenger_foxing_impostor_sets_veto_reason():
    """v1 design rule: foxing boundary is challenger judgment, not hard rule."""
    out = make_lane().run_challenger({
        "detector_output": {"existence_proposal": "present"},
        "tool_access_bundle": {
            "_stub_challenge_decision": "fail",
            "_stub_impostor_hypothesis": "foxing",
        },
    })
    assert out["challenge_decision"] == "fail"
    assert out["impostor_hypothesis"] == "foxing"
    assert "foxing_family_more_plausible" in out["reason_codes"]


def test_challenger_escalate_via_bundle():
    out = make_lane().run_challenger({
        "detector_output": {"existence_proposal": "present"},
        "tool_access_bundle": {"_stub_challenge_decision": "escalate_to_review"},
    })
    assert out["challenge_decision"] == "escalate_to_review"


def test_challenger_uncertain_age_toning_biases_to_review():
    out = make_lane().run_challenger({
        "detector_output": {"existence_proposal": "present"},
        "tool_access_bundle": {"_stub_impostor_hypothesis": "uncertain_age_toning"},
    })
    assert out["challenge_decision"] == "escalate_to_review"
    assert out["reason_codes"] == ["disagreement_stain_vs_foxing"]


def test_challenger_printing_halftone_triggers_veto():
    """Halftone dot grid from printing is a clear non-defect → fail (reject)."""
    out = make_lane().run_challenger({
        "detector_output": {"existence_proposal": "present"},
        "tool_access_bundle": {"_stub_impostor_hypothesis": "printing_halftone"},
    })
    assert out["challenge_decision"] == "fail"
    assert "printing_artifact_not_defect" in out["reason_codes"]
    assert out["impostor_hypothesis"] == "printing_halftone"


def test_challenger_scanner_glare_triggers_veto():
    """Scanner glare / lamp highlight is a clear non-defect → fail (reject)."""
    out = make_lane().run_challenger({
        "detector_output": {"existence_proposal": "present"},
        "tool_access_bundle": {"_stub_impostor_hypothesis": "scanner_glare"},
    })
    assert out["challenge_decision"] == "fail"
    assert "scanner_artifact_not_defect" in out["reason_codes"]
    assert out["impostor_hypothesis"] == "scanner_glare"


def test_challenger_uniform_toning_escalates_to_review():
    """Uniform toning is ambiguous (age vs stain) → escalate, not outright fail."""
    out = make_lane().run_challenger({
        "detector_output": {"existence_proposal": "present"},
        "tool_access_bundle": {"_stub_impostor_hypothesis": "uniform_toning"},
    })
    assert out["challenge_decision"] == "escalate_to_review"
    assert "uniform_toning_ambiguous" in out["reason_codes"]
    assert out["impostor_hypothesis"] == "uniform_toning"


def test_printing_halftone_veto_results_in_rejected_gate():
    """printing_halftone challenger veto → rejected existence, no severity."""
    lane = make_lane()
    det = lane.run_detector({
        "tool_access_bundle": {"_stub_existence_proposal": "present"}
    })
    chal = lane.run_challenger({
        "detector_output": det,
        "tool_access_bundle": {
            "_stub_challenge_decision": "fail",
            "_stub_impostor_hypothesis": "printing_halftone",
        },
    })
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_status"] == "rejected"
    assert gate["severity_eligible"] is False


def test_scanner_glare_veto_results_in_rejected_gate():
    """scanner_glare challenger veto → rejected existence, no severity."""
    lane = make_lane()
    det = lane.run_detector({
        "tool_access_bundle": {"_stub_existence_proposal": "present"}
    })
    chal = lane.run_challenger({
        "detector_output": det,
        "tool_access_bundle": {
            "_stub_challenge_decision": "fail",
            "_stub_impostor_hypothesis": "scanner_glare",
        },
    })
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_status"] == "rejected"
    assert gate["severity_eligible"] is False


# ---------------------------------------------------------------------------
# Severity
# ---------------------------------------------------------------------------

def test_severity_detector_model_version():
    lane = make_lane()
    gate = lane.check_existence_gate(
        {"existence_proposal": "present"}, {"challenge_decision": "pass"}
    )
    out = lane.run_severity_detector({"existence_gate": gate, "crop_ids": []})
    assert "stain_disc_severity_v1" in (out.get("severity_model_version") or "")


def test_severity_controllable():
    lane = make_lane()
    gate = lane.check_existence_gate(
        {"existence_proposal": "present"}, {"challenge_decision": "pass"}
    )
    out = lane.run_severity_detector({
        "existence_gate": gate, "crop_ids": [],
        "tool_access_bundle": {"_stub_severity_label": "severe", "_stub_severity_score": 9.5},
    })
    assert out["severity_label_proposal"] == "severe"
    assert out["severity_score_proposal"] == 9.5


# ---------------------------------------------------------------------------
# Full pipelines
# ---------------------------------------------------------------------------

def test_full_approved_pipeline():
    lane = make_lane()
    det = lane.run_detector({
        "tool_access_bundle": {"_stub_existence_proposal": "present"}
    })
    chal = lane.run_challenger({"detector_output": det})
    gate = lane.check_existence_gate(det, chal)
    assert gate["severity_eligible"] is True

    sev_det = lane.run_severity_detector({
        "existence_gate": gate, "crop_ids": [],
        "tool_access_bundle": {"_stub_severity_label": "moderate", "_stub_severity_score": 5.0},
    })
    sev_chal = lane.run_severity_challenger({
        "severity_detector_output": sev_det, "existence_gate": gate, "crop_ids": [],
    })
    emit_inputs: FamilyResultEmitterInput = {
        "job_id": "j1", "lane_id": "l1", "family_bucket": "stain_discoloration",
        "family_ruleset_version": "1.0",
        "detector_output": det, "refiner_output": None, "challenger_output": chal,
        "existence_gate": gate, "severity_detector_output": sev_det,
        "severity_challenger_output": sev_chal,
    }
    out = lane.emit_family_result(emit_inputs)
    rd = out["family_result_dict"]
    assert rd["existence_outcome"]["existence_status"] == "approved"
    assert rd["severity_outcome"]["severity_label"] == "moderate"
    assert rd["family_scope"]["rubric_version_ref"] == "1.0"


def test_full_rejected_pipeline():
    lane = make_lane()
    det = lane.run_detector({})
    chal = lane.run_challenger({"detector_output": det})
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_status"] == "rejected"

    emit_inputs: FamilyResultEmitterInput = {
        "job_id": "j2", "lane_id": "l2", "family_bucket": "stain_discoloration",
        "family_ruleset_version": "1.0",
        "detector_output": det, "refiner_output": None, "challenger_output": chal,
        "existence_gate": gate, "severity_detector_output": None,
        "severity_challenger_output": None,
    }
    out = lane.emit_family_result(emit_inputs)
    assert out["family_result_dict"]["severity_outcome"]["severity_state"] == "not_run"


def test_foxing_veto_results_in_rejected_gate():
    """Foxing challenger veto → rejected existence, no severity."""
    lane = make_lane()
    det = lane.run_detector({
        "tool_access_bundle": {"_stub_existence_proposal": "present"}
    })
    chal = lane.run_challenger({
        "detector_output": det,
        "tool_access_bundle": {
            "_stub_challenge_decision": "fail",
            "_stub_impostor_hypothesis": "foxing",
        },
    })
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_status"] == "rejected"
    assert gate["severity_eligible"] is False


# ---------------------------------------------------------------------------
# Rubric caching
# ---------------------------------------------------------------------------

def test_rubric_cached():
    lane = make_lane()
    assert lane._get_rubric() is lane._get_rubric()
