from __future__ import annotations

import pytest

from app.harness.families import (
    FoxingAgingLane,
    SurfaceWearLane,
    TearChipLossLane,
    WritingMarkingsLane,
)
from app.harness.families.lane_interface import FamilyLane
from app.harness.families.rubric_loader import InMemoryRubricLoader


_RUBRICS = {
    "foxing_aging": {
        "family_bucket": "foxing_aging",
        "version": "1",
        "family_ruleset_version": "1.0",
        "description": "Test rubric",
        "impostor_patterns": ["stain", "noise", "art"],
        "severity_guidance": {k: {"score_range": "1-2", "description": "x"} for k in ("trace", "minor", "moderate", "major", "severe")},
        "note_themes": ["spots"],
        "model_version_refs": {"severity": "foxing-severity-v1"},
    },
    "surface_wear": {
        "family_bucket": "surface_wear",
        "version": "1",
        "family_ruleset_version": "1.0",
        "description": "Test rubric",
        "impostor_patterns": ["sheen", "stain", "print"],
        "severity_guidance": {k: {"score_range": "1-2", "description": "x"} for k in ("trace", "minor", "moderate", "major", "severe")},
        "note_themes": ["rub"],
        "model_version_refs": {"severity": "surface-severity-v1"},
    },
    "tear_chip_loss": {
        "family_bucket": "tear_chip_loss",
        "version": "1",
        "family_ruleset_version": "1.0",
        "description": "Test rubric",
        "impostor_patterns": ["wear", "border", "shadow"],
        "severity_guidance": {k: {"score_range": "1-2", "description": "x"} for k in ("trace", "minor", "moderate", "major", "severe")},
        "note_themes": ["loss"],
        "model_version_refs": {"severity": "tear-severity-v1"},
    },
    "writing_markings": {
        "family_bucket": "writing_markings",
        "version": "1",
        "family_ruleset_version": "1.0",
        "description": "Test rubric",
        "impostor_patterns": ["print", "dust", "streak"],
        "severity_guidance": {k: {"score_range": "1-2", "description": "x"} for k in ("trace", "minor", "moderate", "major", "severe")},
        "note_themes": ["ink"],
        "model_version_refs": {"severity": "writing-severity-v1"},
    },
}


def _make_lane(cls, family_bucket):
    loader = InMemoryRubricLoader()
    loader.register(family_bucket, "1", _RUBRICS[family_bucket])
    return cls(rubric_loader=loader)


@pytest.mark.parametrize(
    ("lane_cls", "family_bucket"),
    [
        (FoxingAgingLane, "foxing_aging"),
        (SurfaceWearLane, "surface_wear"),
        (TearChipLossLane, "tear_chip_loss"),
        (WritingMarkingsLane, "writing_markings"),
    ],
)
def test_next_family_lane_round_trip(lane_cls, family_bucket):
    lane = _make_lane(lane_cls, family_bucket)
    assert isinstance(lane, FamilyLane)
    assert lane.family_bucket == family_bucket

    det = lane.run_detector({
        "tool_access_bundle": {
            "_stub_existence_proposal": "present",
            "_stub_localization": [0.1, 0.2, 0.3, 0.4],
        }
    })
    chal = lane.run_challenger({"detector_output": det})
    gate = lane.check_existence_gate(det, chal)
    sev = lane.run_severity_detector({"existence_gate": gate, "crop_ids": []})
    sev_chal = lane.run_severity_challenger({"severity_detector_output": sev, "existence_gate": gate})
    out = lane.emit_family_result({
        "job_id": "job-1",
        "lane_id": "lane-1",
        "family_bucket": family_bucket,
        "family_ruleset_version": "1.0",
        "detector_output": det,
        "refiner_output": None,
        "challenger_output": chal,
        "existence_gate": gate,
        "severity_detector_output": sev,
        "severity_challenger_output": sev_chal,
    })

    assert out["family_result_dict"]["family_scope"]["family_bucket"] == family_bucket
    assert out["family_result_dict"]["family_scope"]["rubric_version_ref"] == "1.0"

