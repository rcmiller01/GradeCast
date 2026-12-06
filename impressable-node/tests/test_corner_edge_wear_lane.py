"""
Tests for Issue #35 — Scaffold corner_edge_wear Lane Skeleton.

Validates:
1. CornerEdgeWearLane imports and satisfies FamilyLane Protocol.
2. family_bucket returns "corner_edge_wear".
3. Stub detector: controllable via _stub_existence_proposal.
4. Stub challenger: auto-pass on not_present; controllable.
5. Severity detector loads rubric and references model version.
6. Full approved pipeline: present + pass → approved + severity.
7. Full rejected pipeline: not_present → rejected + no severity.
8. emit_family_result enriches family_scope with rubric_version_ref.
9. Rubric caching: second call returns same object.
"""

from __future__ import annotations

from app.harness.families.corner_edge_wear import CornerEdgeWearLane
from app.harness.families.lane_interface import (
    FamilyLane,
    FamilyResultEmitterInput,
)
from app.harness.families.rubric_loader import InMemoryRubricLoader


_MINIMAL_CORNER_RUBRIC = {
    "family_bucket": "corner_edge_wear",
    "version": "1",
    "family_ruleset_version": "1.0",
    "description": "Test corner/edge wear rubric",
    "impostor_patterns": ["dark_border_art", "shadow", "glare", "scanner_edge"],
    "severity_guidance": {
        "trace": {"score_range": "1-2", "description": "test"},
        "minor": {"score_range": "3-4", "description": "test"},
        "moderate": {"score_range": "5-6", "description": "test"},
        "major": {"score_range": "7-8", "description": "test"},
        "severe": {"score_range": "9-10", "description": "test"},
    },
    "note_themes": ["corner location", "wear type", "number affected"],
    "model_version_refs": {
        "detector": "corner_edge_detector_v1",
        "challenger": "corner_edge_challenger_v1",
        "severity": "corner_edge_severity_v1",
    },
}


def make_lane() -> CornerEdgeWearLane:
    loader = InMemoryRubricLoader()
    loader.register("corner_edge_wear", "1", _MINIMAL_CORNER_RUBRIC)
    return CornerEdgeWearLane(rubric_loader=loader)


# ---------------------------------------------------------------------------
# 1. Protocol conformance
# ---------------------------------------------------------------------------

def test_corner_lane_satisfies_family_lane_protocol():
    assert isinstance(make_lane(), FamilyLane)


def test_corner_lane_family_bucket():
    assert make_lane().family_bucket == "corner_edge_wear"


# ---------------------------------------------------------------------------
# 2. Detector stage (stub)
# ---------------------------------------------------------------------------

def test_detector_not_present_by_default():
    lane = make_lane()
    out = lane.run_detector({})
    assert out["existence_proposal"] == "not_present"
    assert out["confidence"] == 0.0


def test_detector_present_via_tool_bundle():
    lane = make_lane()
    out = lane.run_detector({
        "tool_access_bundle": {
            "_stub_existence_proposal": "present",
            "_stub_localization": [0.0, 0.0, 0.1, 0.1],
        }
    })
    assert out["existence_proposal"] == "present"
    assert out["localization_proposal"] == [0.0, 0.0, 0.1, 0.1]
    assert out["confidence"] == 0.7


def test_detector_maybe_present():
    lane = make_lane()
    out = lane.run_detector({
        "tool_access_bundle": {"_stub_existence_proposal": "maybe_present"}
    })
    assert out["existence_proposal"] == "maybe_present"


# ---------------------------------------------------------------------------
# 3. Challenger stage (stub)
# ---------------------------------------------------------------------------

def test_challenger_passes_on_not_present():
    lane = make_lane()
    out = lane.run_challenger({"detector_output": {"existence_proposal": "not_present"}})
    assert out["challenge_decision"] == "pass"


def test_challenger_default_pass_on_present():
    lane = make_lane()
    out = lane.run_challenger({"detector_output": {"existence_proposal": "present"}})
    assert out["challenge_decision"] == "pass"


def test_challenger_fail_via_tool_bundle():
    lane = make_lane()
    out = lane.run_challenger({
        "detector_output": {"existence_proposal": "present"},
        "tool_access_bundle": {"_stub_challenge_decision": "fail"},
    })
    assert out["challenge_decision"] == "fail"


# ---------------------------------------------------------------------------
# 4. Severity detector loads rubric model_version
# ---------------------------------------------------------------------------

def test_severity_detector_uses_rubric_model_version():
    lane = make_lane()
    gate = lane.check_existence_gate(
        {"existence_proposal": "present"},
        {"challenge_decision": "pass"},
    )
    out = lane.run_severity_detector({"existence_gate": gate, "crop_ids": []})
    assert "corner_edge_severity_v1" in (out.get("severity_model_version") or "")


def test_severity_detector_controllable_label():
    lane = make_lane()
    gate = lane.check_existence_gate(
        {"existence_proposal": "present"},
        {"challenge_decision": "pass"},
    )
    out = lane.run_severity_detector({
        "existence_gate": gate,
        "crop_ids": [],
        "tool_access_bundle": {"_stub_severity_label": "major", "_stub_severity_score": 7.0},
    })
    assert out["severity_label_proposal"] == "major"
    assert out["severity_score_proposal"] == 7.0


# ---------------------------------------------------------------------------
# 5. Full approved pipeline
# ---------------------------------------------------------------------------

def test_full_approved_pipeline():
    lane = make_lane()
    det = lane.run_detector({
        "tool_access_bundle": {
            "_stub_existence_proposal": "present",
            "_stub_localization": [0.9, 0.0, 1.0, 0.1],
        }
    })
    chal = lane.run_challenger({"detector_output": det})
    gate = lane.check_existence_gate(det, chal)
    assert gate["existence_status"] == "approved"
    assert gate["severity_eligible"] is True

    sev_det = lane.run_severity_detector({
        "existence_gate": gate,
        "detector_output": det,
        "crop_ids": [],
        "tool_access_bundle": {"_stub_severity_label": "moderate", "_stub_severity_score": 5.0},
    })
    sev_chal = lane.run_severity_challenger({
        "severity_detector_output": sev_det,
        "existence_gate": gate,
        "crop_ids": [],
    })
    assert sev_chal["final_severity_label"] == "moderate"

    emit_inputs: FamilyResultEmitterInput = {
        "job_id": "job-corner-001",
        "lane_id": "lane-corner",
        "family_bucket": "corner_edge_wear",
        "family_ruleset_version": "1.0",
        "detector_output": det,
        "refiner_output": None,
        "challenger_output": chal,
        "existence_gate": gate,
        "severity_detector_output": sev_det,
        "severity_challenger_output": sev_chal,
    }
    out = lane.emit_family_result(emit_inputs)
    rd = out["family_result_dict"]
    assert rd["existence_outcome"]["existence_status"] == "approved"
    assert rd["severity_outcome"]["severity_label"] == "moderate"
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
        "job_id": "job-corner-002",
        "lane_id": "lane-corner",
        "family_bucket": "corner_edge_wear",
        "family_ruleset_version": "1.0",
        "detector_output": det,
        "refiner_output": None,
        "challenger_output": chal,
        "existence_gate": gate,
        "severity_detector_output": None,
        "severity_challenger_output": None,
    }
    out = lane.emit_family_result(emit_inputs)
    rd = out["family_result_dict"]
    assert rd["existence_outcome"]["existence_status"] == "rejected"
    assert rd["severity_outcome"]["severity_state"] == "not_run"


# ---------------------------------------------------------------------------
# 7. Rubric caching
# ---------------------------------------------------------------------------

def test_rubric_cached():
    lane = make_lane()
    assert lane._get_rubric() is lane._get_rubric()
