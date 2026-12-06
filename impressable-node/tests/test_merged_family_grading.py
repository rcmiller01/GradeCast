"""Severity-banded grading/pressing keys for the merged spine/staple families.

After the taxonomy folds (spine_stress/spine_tick/spine_split -> spine_issue,
staple_detached -> staple_issue), severity carries the tick-vs-structural and
attachment-failure distinctions. These tests pin the invariants:

- non-structural spine_issue (bands <= moderate) grades under the spine_stress
  condition-mapping key and stays pressable without color break;
- MAJOR/SEVERE spine_issue keeps the structural spine_issue key and is not
  pressable;
- MAJOR/SEVERE staple_issue grades under the staple_detached key;
- unrelated classes pass through unchanged.
"""

from app.models.premium import DefectEvidence, SeverityLevel, ViewSlot
from app.services.premium_pipeline import (
    _defect_evidence_to_defect,
    _defect_evidence_to_sahi,
    merged_family_grading_type,
    score_pressing_likelihood,
)


def _evidence(defect_type: str, severity: SeverityLevel, *, color_break: bool = False, defect_id: str = "d1") -> DefectEvidence:
    return DefectEvidence(
        id=defect_id,
        defect_type=defect_type,
        class_id=0,
        view=ViewSlot.FRONT_FLAT,
        bbox=[100.0, 100.0, 40.0, 30.0],
        confidence=0.9,
        severity=severity,
        color_break=color_break,
        proximity_zones=[],
        normalized_center=[0.5, 0.5],
        evidence_images={},
        detection_source="fused",
    )


def test_minor_spine_issue_grades_as_spine_stress():
    assert merged_family_grading_type("spine_issue", SeverityLevel.MINOR) == "spine_stress"
    sahi = _defect_evidence_to_sahi(_evidence("spine_issue", SeverityLevel.MINOR))
    assert sahi.defect_type == "spine_stress"


def test_deprecated_defect_adapter_uses_merged_grading_type():
    defect = _defect_evidence_to_defect(_evidence("spine_issue", SeverityLevel.MINOR))
    assert defect.type == "spine_stress"
    assert defect.pressability == "high"


def test_moderate_spine_issue_grades_as_spine_stress():
    assert merged_family_grading_type("spine_issue", SeverityLevel.MODERATE) == "spine_stress"


def test_severe_spine_issue_keeps_structural_key():
    assert merged_family_grading_type("spine_issue", SeverityLevel.SEVERE) == "spine_issue"
    sahi = _defect_evidence_to_sahi(_evidence("spine_issue", SeverityLevel.SEVERE))
    assert sahi.defect_type == "spine_issue"


def test_severe_staple_issue_grades_as_staple_detached():
    assert merged_family_grading_type("staple_issue", SeverityLevel.MAJOR) == "staple_detached"
    assert merged_family_grading_type("staple_issue", SeverityLevel.MINOR) == "staple_issue"


def test_unrelated_class_passes_through():
    assert merged_family_grading_type("tear_chip", SeverityLevel.SEVERE) == "tear_chip"
    assert merged_family_grading_type("corner_wear", SeverityLevel.MINOR) == "corner_wear"


def test_minor_spine_issue_without_color_break_is_pressable():
    analysis = score_pressing_likelihood(
        [_evidence("spine_issue", SeverityLevel.MINOR)]
    )
    assert analysis.pressable_defects == ["d1"]
    assert analysis.non_pressable_defects == []


def test_severe_spine_issue_is_not_pressable():
    analysis = score_pressing_likelihood(
        [_evidence("spine_issue", SeverityLevel.SEVERE)]
    )
    assert analysis.non_pressable_defects == ["d1"]


def test_minor_spine_issue_with_color_break_is_not_pressable():
    analysis = score_pressing_likelihood(
        [_evidence("spine_issue", SeverityLevel.MINOR, color_break=True)]
    )
    assert analysis.non_pressable_defects == ["d1"]
