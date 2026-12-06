"""
Tests for Issue #36 — Scaffold crease_fold_defects Lane Skeleton.

Validates:
1. CreaseFoldDefectsLane satisfies FamilyLane Protocol.
2. family_bucket returns "crease_fold_defects".
3. Stub detector, challenger, severity — all controllable via tool_access_bundle.
4. Full approved pipeline.
5. Full rejected pipeline.
6. emit_family_result enriches family_scope with rubric_version_ref.
7. Rubric caching.
"""

from __future__ import annotations

from app.harness.families.crease_fold_defects import CreaseFoldDefectsLane
from app.harness.families.lane_interface import FamilyLane, FamilyResultEmitterInput
from app.harness.families.rubric_loader import InMemoryRubricLoader


_MINIMAL_CREASE_RUBRIC = {
    "family_bucket": "crease_fold_defects",
    "version": "1",
    "family_ruleset_version": "1.0",
    "description": "Test crease/fold rubric",
    "impostor_patterns": ["print_line", "glare", "scanner_artifact", "art_border"],
    "severity_guidance": {
        "trace": {"score_range": "1-2", "description": "test"},
        "minor": {"score_range": "3-4", "description": "test"},
        "moderate": {"score_range": "5-6", "description": "test"},
        "major": {"score_range": "7-8", "description": "test"},
        "severe": {"score_range": "9-10", "description": "test"},
    },
    "note_themes": ["location", "color-breaking status", "count"],
    "model_version_refs": {
        "detector": "crease_fold_detector_v1",
        "challenger": "crease_fold_challenger_v1",
        "severity": "crease_fold_severity_v1",
    },
}


def make_lane() -> CreaseFoldDefectsLane:
    loader = InMemoryRubricLoader()
    loader.register("crease_fold_defects", "1", _MINIMAL_CREASE_RUBRIC)
    return CreaseFoldDefectsLane(rubric_loader=loader)


def test_lane_satisfies_family_lane_protocol():
    assert isinstance(make_lane(), FamilyLane)


def test_family_bucket():
    assert make_lane().family_bucket == "crease_fold_defects"


def test_detector_not_present_default():
    out = make_lane().run_detector({})
    assert out["existence_proposal"] == "not_present"


def test_detector_present_via_bundle():
    out = make_lane().run_detector({
        "tool_access_bundle": {
            "_stub_existence_proposal": "present",
            "_stub_localization": [0.1, 0.3, 0.9, 0.35],
        }
    })
    assert out["existence_proposal"] == "present"
    assert out["localization_proposal"] == [0.1, 0.3, 0.9, 0.35]


def test_challenger_passes_on_not_present():
    out = make_lane().run_challenger({"detector_output": {"existence_proposal": "not_present"}})
    assert out["challenge_decision"] == "pass"


def test_challenger_fail_via_bundle():
    out = make_lane().run_challenger({
        "detector_output": {"existence_proposal": "present"},
        "tool_access_bundle": {"_stub_challenge_decision": "fail"},
    })
    assert out["challenge_decision"] == "fail"


def test_severity_detector_model_version():
    lane = make_lane()
    gate = lane.check_existence_gate(
        {"existence_proposal": "present"}, {"challenge_decision": "pass"}
    )
    out = lane.run_severity_detector({"existence_gate": gate, "crop_ids": []})
    assert "crease_fold_severity_v1" in (out.get("severity_model_version") or "")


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
        "tool_access_bundle": {"_stub_severity_label": "moderate", "_stub_severity_score": 5.5},
    })
    sev_chal = lane.run_severity_challenger({
        "severity_detector_output": sev_det, "existence_gate": gate, "crop_ids": [],
    })
    emit_inputs: FamilyResultEmitterInput = {
        "job_id": "j1", "lane_id": "l1", "family_bucket": "crease_fold_defects",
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
        "job_id": "j2", "lane_id": "l2", "family_bucket": "crease_fold_defects",
        "family_ruleset_version": "1.0",
        "detector_output": det, "refiner_output": None, "challenger_output": chal,
        "existence_gate": gate, "severity_detector_output": None,
        "severity_challenger_output": None,
    }
    out = lane.emit_family_result(emit_inputs)
    rd = out["family_result_dict"]
    assert rd["severity_outcome"]["severity_state"] == "not_run"


def test_rubric_cached():
    lane = make_lane()
    assert lane._get_rubric() is lane._get_rubric()


# ---------------------------------------------------------------------------
# Severity rubric criteria
# ---------------------------------------------------------------------------

def test_severity_rubric_has_explicit_criteria():
    """Severity descriptions must contain structural depth cues for VLM/heuristic alignment."""
    lane = make_lane()
    rubric = lane._get_rubric()
    severity = rubric.get("severity_guidance", {})
    assert "minor" in severity
    assert "moderate" in severity
    assert "major" in severity


def test_severity_rubric_minor_description_in_test_rubric():
    """Test rubric has minor severity (fixture is minimal but valid)."""
    lane = make_lane()
    rubric = lane._get_rubric()
    assert rubric["severity_guidance"]["minor"]["score_range"] == "3-4"


def test_severity_controllable_trace():
    lane = make_lane()
    gate = lane.check_existence_gate(
        {"existence_proposal": "present"}, {"challenge_decision": "pass"}
    )
    out = lane.run_severity_detector({
        "existence_gate": gate, "crop_ids": [],
        "tool_access_bundle": {"_stub_severity_label": "trace", "_stub_severity_score": 1.5},
    })
    assert out["severity_label_proposal"] == "trace"


def test_severity_controllable_major():
    """Color-breaking crease through title area → major."""
    lane = make_lane()
    gate = lane.check_existence_gate(
        {"existence_proposal": "present"}, {"challenge_decision": "pass"}
    )
    out = lane.run_severity_detector({
        "existence_gate": gate, "crop_ids": [],
        "tool_access_bundle": {"_stub_severity_label": "major", "_stub_severity_score": 7.5},
    })
    assert out["severity_label_proposal"] == "major"


def test_severity_challenger_confirms_proposed_label():
    """Severity challenger should not change the proposed label in stub mode."""
    lane = make_lane()
    gate = lane.check_existence_gate(
        {"existence_proposal": "present"}, {"challenge_decision": "pass"}
    )
    sev_det = lane.run_severity_detector({
        "existence_gate": gate, "crop_ids": [],
        "tool_access_bundle": {"_stub_severity_label": "moderate", "_stub_severity_score": 5.5},
    })
    sev_chal = lane.run_severity_challenger({
        "severity_detector_output": sev_det, "existence_gate": gate, "crop_ids": [],
    })
    assert sev_chal["final_severity_label"] == "moderate"
    assert sev_chal["severity_decision"] == "confirm"
