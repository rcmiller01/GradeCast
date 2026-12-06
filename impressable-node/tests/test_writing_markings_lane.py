"""
Tests for writing_markings Lane Skeleton.

Validates:
1. WritingMarkingsLane satisfies FamilyLane Protocol.
2. family_bucket returns "writing_markings".
3. Stub detector controllable via _stub_existence_proposal.
4. Stub challenger: auto-pass on not_present; printed text veto,
   scanner-noise escalation.
5. Severity detector loads rubric and references model version.
6. Full approved pipeline.
7. Full rejected pipeline.
8. emit_family_result enriches family_scope with rubric_version_ref.
9. Rubric caching.
"""

from __future__ import annotations

from app.harness.families.lane_interface import FamilyLane, FamilyResultEmitterInput
from app.harness.families.rubric_loader import InMemoryRubricLoader
from app.harness.families.writing_markings import WritingMarkingsLane


_MINIMAL_WRITING_RUBRIC = {
    "family_bucket": "writing_markings",
    "version": "1",
    "family_ruleset_version": "1.0",
    "description": "Test writing/markings rubric",
    "impostor_patterns": [
        "printed_text",
        "cover_art_text",
        "barcode",
        "upc_code",
        "printed_cover_text_or_signature_print",
        "scanner_color_noise",
    ],
    "severity_guidance": {
        "trace": {"score_range": "1-2", "description": "test"},
        "minor": {"score_range": "3-4", "description": "test"},
        "moderate": {"score_range": "5-6", "description": "test"},
        "major": {"score_range": "7-8", "description": "test"},
        "severe": {"score_range": "9-10", "description": "test"},
    },
    "note_themes": ["type", "location", "prominence", "removability"],
    "model_version_refs": {
        "detector": "writing_markings_detector_v1",
        "challenger": "writing_markings_challenger_v1",
        "severity": "writing_markings_severity_v1",
    },
}


def make_lane() -> WritingMarkingsLane:
    loader = InMemoryRubricLoader()
    loader.register("writing_markings", "1", _MINIMAL_WRITING_RUBRIC)
    return WritingMarkingsLane(rubric_loader=loader)


# ---------------------------------------------------------------------------
# 1. Protocol conformance
# ---------------------------------------------------------------------------

def test_lane_satisfies_family_lane_protocol():
    assert isinstance(make_lane(), FamilyLane)


def test_family_bucket():
    assert make_lane().family_bucket == "writing_markings"


# ---------------------------------------------------------------------------
# 2. Detector stage
# ---------------------------------------------------------------------------

def test_detector_not_present_by_default():
    out = make_lane().run_detector({})
    assert out["existence_proposal"] == "not_present"
    assert out["confidence"] == 0.0


def test_detector_present_via_tool_bundle():
    out = make_lane().run_detector({
        "tool_access_bundle": {
            "_stub_existence_proposal": "present",
            "_stub_localization": [0.3, 0.1, 0.7, 0.2],
        }
    })
    assert out["existence_proposal"] == "present"
    assert out["localization_proposal"] == [0.3, 0.1, 0.7, 0.2]
    assert out["confidence"] > 0.0


def test_detector_maybe_present():
    out = make_lane().run_detector({
        "tool_access_bundle": {"_stub_existence_proposal": "maybe_present"}
    })
    assert out["existence_proposal"] == "maybe_present"


# ---------------------------------------------------------------------------
# 3. Challenger stage — impostor boundaries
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


def test_challenger_printed_text_sets_veto_reason():
    """Printed cover text or signature print is a trust-blocking impostor."""
    out = make_lane().run_challenger({
        "detector_output": {"existence_proposal": "present"},
        "tool_access_bundle": {
            "_stub_challenge_decision": "fail",
            "_stub_impostor_hypothesis": "printed_cover_text_or_signature_print",
        },
    })
    assert out["challenge_decision"] == "fail"
    assert "printed_text_more_plausible" in out["reason_codes"]


def test_challenger_scanner_noise_escalates_to_review():
    """Scanner color noise → escalate to review (conservative boundary)."""
    out = make_lane().run_challenger({
        "detector_output": {"existence_proposal": "present"},
        "tool_access_bundle": {
            "_stub_impostor_hypothesis": "scanner_color_noise",
        },
    })
    assert out["challenge_decision"] == "escalate_to_review"
    assert "scanner_noise_ambiguous" in out["reason_codes"]


def test_challenger_fail_via_tool_bundle():
    out = make_lane().run_challenger({
        "detector_output": {"existence_proposal": "present"},
        "tool_access_bundle": {"_stub_challenge_decision": "fail"},
    })
    assert out["challenge_decision"] == "fail"


# ---------------------------------------------------------------------------
# 4. Severity stage
# ---------------------------------------------------------------------------

def test_severity_detector_uses_rubric_model_version():
    lane = make_lane()
    gate = lane.check_existence_gate(
        {"existence_proposal": "present"}, {"challenge_decision": "pass"}
    )
    out = lane.run_severity_detector({"existence_gate": gate, "crop_ids": []})
    assert "writing_markings_severity_v1" in (out.get("severity_model_version") or "")


def test_severity_detector_controllable():
    lane = make_lane()
    gate = lane.check_existence_gate(
        {"existence_proposal": "present"}, {"challenge_decision": "pass"}
    )
    out = lane.run_severity_detector({
        "existence_gate": gate, "crop_ids": [],
        "tool_access_bundle": {"_stub_severity_label": "severe", "_stub_severity_score": 9.0},
    })
    assert out["severity_label_proposal"] == "severe"
    assert out["severity_score_proposal"] == 9.0


# ---------------------------------------------------------------------------
# 5. Full approved pipeline
# ---------------------------------------------------------------------------

def test_full_approved_pipeline():
    lane = make_lane()
    det = lane.run_detector({
        "tool_access_bundle": {
            "_stub_existence_proposal": "present",
            "_stub_localization": [0.05, 0.1, 0.4, 0.15],
        }
    })
    chal = lane.run_challenger({"detector_output": det})
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_status"] == "approved"
    assert gate["severity_eligible"] is True

    sev_det = lane.run_severity_detector({
        "existence_gate": gate, "crop_ids": [],
        "tool_access_bundle": {"_stub_severity_label": "major", "_stub_severity_score": 7.0},
    })
    sev_chal = lane.run_severity_challenger({
        "severity_detector_output": sev_det, "existence_gate": gate, "crop_ids": [],
    })
    assert sev_chal["final_severity_label"] == "major"

    emit_inputs: FamilyResultEmitterInput = {
        "job_id": "j-wm-001", "lane_id": "l-wm",
        "family_bucket": "writing_markings", "family_ruleset_version": "1.0",
        "detector_output": det, "refiner_output": None, "challenger_output": chal,
        "existence_gate": gate, "severity_detector_output": sev_det,
        "severity_challenger_output": sev_chal,
    }
    out = lane.emit_family_result(emit_inputs)
    rd = out["family_result_dict"]
    assert rd["existence_outcome"]["existence_status"] == "approved"
    assert rd["severity_outcome"]["severity_label"] == "major"
    assert rd["family_scope"]["rubric_version_ref"] == "1.0"


# ---------------------------------------------------------------------------
# 6. Full rejected pipeline
# ---------------------------------------------------------------------------

def test_full_rejected_pipeline():
    lane = make_lane()
    det = lane.run_detector({})
    chal = lane.run_challenger({"detector_output": det})
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_status"] == "rejected"

    emit_inputs: FamilyResultEmitterInput = {
        "job_id": "j-wm-002", "lane_id": "l-wm",
        "family_bucket": "writing_markings", "family_ruleset_version": "1.0",
        "detector_output": det, "refiner_output": None, "challenger_output": chal,
        "existence_gate": gate, "severity_detector_output": None,
        "severity_challenger_output": None,
    }
    out = lane.emit_family_result(emit_inputs)
    rd = out["family_result_dict"]
    assert rd["existence_outcome"]["existence_status"] == "rejected"
    assert rd["severity_outcome"]["severity_state"] == "not_run"


# ---------------------------------------------------------------------------
# 7. Printed-text veto → rejected existence gate
# ---------------------------------------------------------------------------

def test_printed_text_veto_results_in_rejected_gate():
    lane = make_lane()
    det = lane.run_detector({
        "tool_access_bundle": {"_stub_existence_proposal": "present"}
    })
    chal = lane.run_challenger({
        "detector_output": det,
        "tool_access_bundle": {
            "_stub_challenge_decision": "fail",
            "_stub_impostor_hypothesis": "printed_cover_text_or_signature_print",
        },
    })
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_status"] == "rejected"
    assert gate["severity_eligible"] is False


# ---------------------------------------------------------------------------
# 8. Rubric caching
# ---------------------------------------------------------------------------

def test_rubric_cached():
    lane = make_lane()
    assert lane._get_rubric() is lane._get_rubric()
