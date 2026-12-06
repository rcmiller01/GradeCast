"""
Tests for Issue #34 — Scaffold spine_defects Lane Skeleton.

Validates:
1. SpineDefectsLane imports and satisfies FamilyLane Protocol.
2. family_bucket returns "spine_defects".
3. Stub detector: controllable via _stub_existence_proposal in tool_access_bundle.
4. Stub challenger: auto-pass on not_present; controllable via _stub_challenge_decision.
5. Rubric loads and is accessible inside severity detector stage.
6. Full approved pipeline: present + pass → approved + severity path.
7. Full rejected pipeline: not_present → rejected + no severity.
8. emit_family_result enriches family_scope with rubric_version_ref.
9. Lane works with InMemoryRubricLoader (no filesystem dependency).
"""

from __future__ import annotations

import pytest

from app.harness.families.lane_interface import (
    ChallengerOutput,
    DetectorOutput,
    FamilyLane,
    FamilyResultEmitterInput,
    SeverityChallengerOutput,
    SeverityDetectorInput,
    SeverityDetectorOutput,
)
from app.harness.families.rubric_loader import InMemoryRubricLoader
from app.harness.families.spine_defects import SpineDefectsLane


# ---------------------------------------------------------------------------
# Minimal in-memory spine rubric for test isolation
# ---------------------------------------------------------------------------

_MINIMAL_SPINE_RUBRIC = {
    "family_bucket": "spine_defects",
    "version": "1",
    "family_ruleset_version": "1.0",
    "description": "Test spine rubric",
    "impostor_patterns": ["glare", "printed_art_line", "scanner_streak"],
    "severity_guidance": {
        "trace": {"score_range": "1-2", "description": "test"},
        "minor": {"score_range": "3-4", "description": "test"},
        "moderate": {"score_range": "5-6", "description": "test"},
        "major": {"score_range": "7-8", "description": "test"},
        "severe": {"score_range": "9-10", "description": "test"},
    },
    "note_themes": ["color-breaking status", "count"],
    "model_version_refs": {
        "detector": "spine_detector_v1",
        "challenger": "spine_challenger_v1",
        "severity": "spine_severity_v1",
    },
}


def make_lane() -> SpineDefectsLane:
    loader = InMemoryRubricLoader()
    loader.register("spine_defects", "1", _MINIMAL_SPINE_RUBRIC)
    return SpineDefectsLane(rubric_loader=loader)


# ---------------------------------------------------------------------------
# 1. Import and Protocol conformance
# ---------------------------------------------------------------------------

def test_spine_lane_importable():
    assert SpineDefectsLane is not None


def test_spine_lane_satisfies_family_lane_protocol():
    assert isinstance(make_lane(), FamilyLane)


def test_spine_lane_family_bucket():
    assert make_lane().family_bucket == "spine_defects"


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
            "_stub_localization": [0.0, 0.3, 0.05, 0.7],
        }
    })
    assert out["existence_proposal"] == "present"
    assert out["localization_proposal"] == [0.0, 0.3, 0.05, 0.7]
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
    det: DetectorOutput = {"existence_proposal": "not_present"}
    out = lane.run_challenger({"detector_output": det})
    assert out["challenge_decision"] == "pass"
    assert "not_present" in str(out.get("reason_codes", [])).lower() or \
           "not_present" in (out.get("challenge_notes") or "").lower()


def test_challenger_pass_on_present_default():
    lane = make_lane()
    det: DetectorOutput = {"existence_proposal": "present"}
    out = lane.run_challenger({"detector_output": det})
    assert out["challenge_decision"] == "pass"


def test_challenger_fail_via_tool_bundle():
    lane = make_lane()
    det: DetectorOutput = {"existence_proposal": "present"}
    out = lane.run_challenger({
        "detector_output": det,
        "tool_access_bundle": {"_stub_challenge_decision": "fail"},
    })
    assert out["challenge_decision"] == "fail"


# ---------------------------------------------------------------------------
# 4. Severity detector stage (stub, loads rubric)
# ---------------------------------------------------------------------------

def test_severity_detector_default_label():
    lane = make_lane()
    gate = lane.check_existence_gate(
        {"existence_proposal": "present"},
        {"challenge_decision": "pass"},
    )
    assert gate["severity_eligible"] is True
    out = lane.run_severity_detector({"existence_gate": gate, "crop_ids": []})
    assert out["severity_label_proposal"] == "minor"
    assert out["severity_score_proposal"] == 3.0


def test_severity_detector_uses_rubric_model_version():
    lane = make_lane()
    gate = lane.check_existence_gate(
        {"existence_proposal": "present"},
        {"challenge_decision": "pass"},
    )
    out = lane.run_severity_detector({"existence_gate": gate, "crop_ids": []})
    assert "spine_severity_v1" in (out.get("severity_model_version") or "")


def test_severity_detector_controllable_label():
    lane = make_lane()
    gate = lane.check_existence_gate(
        {"existence_proposal": "present"},
        {"challenge_decision": "pass"},
    )
    out = lane.run_severity_detector({
        "existence_gate": gate,
        "crop_ids": [],
        "tool_access_bundle": {
            "_stub_severity_label": "major",
            "_stub_severity_score": 7.5,
        },
    })
    assert out["severity_label_proposal"] == "major"
    assert out["severity_score_proposal"] == 7.5


# ---------------------------------------------------------------------------
# 5. Full approved pipeline path
# ---------------------------------------------------------------------------

def test_full_approved_pipeline():
    lane = make_lane()

    det = lane.run_detector({
        "tool_access_bundle": {
            "_stub_existence_proposal": "present",
            "_stub_localization": [0.0, 0.2, 0.04, 0.8],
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
        "tool_access_bundle": {"_stub_severity_label": "moderate", "_stub_severity_score": 5.5},
    })
    sev_chal = lane.run_severity_challenger({
        "severity_detector_output": sev_det,
        "existence_gate": gate,
        "crop_ids": [],
    })
    assert sev_chal["final_severity_label"] == "moderate"

    emit_inputs: FamilyResultEmitterInput = {
        "job_id": "job-spine-001",
        "lane_id": "lane-spine",
        "family_bucket": "spine_defects",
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
# 6. Full rejected pipeline path
# ---------------------------------------------------------------------------

def test_full_rejected_pipeline():
    lane = make_lane()

    det = lane.run_detector({})  # default: not_present
    chal = lane.run_challenger({"detector_output": det})
    gate = lane.check_existence_gate(det, chal)

    assert gate["existence_status"] == "rejected"
    assert gate["severity_eligible"] is False

    emit_inputs: FamilyResultEmitterInput = {
        "job_id": "job-spine-002",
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
    out = lane.emit_family_result(emit_inputs)
    rd = out["family_result_dict"]
    assert rd["existence_outcome"]["existence_status"] == "rejected"
    assert rd["severity_outcome"]["severity_state"] == "not_run"
    assert rd["severity_outcome"]["severity_label"] is None


# ---------------------------------------------------------------------------
# 7. Rubric access
# ---------------------------------------------------------------------------

def test_rubric_accessible_via_get_rubric():
    lane = make_lane()
    rubric = lane._get_rubric()
    assert rubric["family_bucket"] == "spine_defects"
    assert "severity_guidance" in rubric


def test_rubric_cached_on_second_access():
    lane = make_lane()
    r1 = lane._get_rubric()
    r2 = lane._get_rubric()
    assert r1 is r2  # same object — cached
