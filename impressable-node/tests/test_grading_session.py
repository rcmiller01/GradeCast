import pytest

from app.core.grading_rules_loader import load_grading_rules
from app.models.analysis import AnalysisResult, Defect
from app.models.grading_model import compute_full_grade
from app.models.grading_session import FullGradeRequest, FullGradingSession


def create_stub_result(
    grade="VF (8.0)", potential="NM (9.4)", defects=None, page_quality=None
):
    return AnalysisResult(
        current_grade=grade,
        potential_grade=potential,
        defects=defects or [],
        page_quality=page_quality,
        roi={},
        mode="standard",
        model_version="0.1.0",
    )


def test_compute_full_grade_basic():
    """Test a standard clean book."""
    req = FullGradeRequest(
        front=create_stub_result(grade="VF (8.0)", potential="NM (9.4)"),
        back=create_stub_result(grade="VF (8.0)"),
        interior=create_stub_result(page_quality="white"),
        staples=create_stub_result(),
    )

    session = compute_full_grade(req)

    # With no defects, should start at base_max (10.0) and stay there?
    # Or should it respect the input grade?
    # Current logic ignores input grade string and calculates from defects.
    # Since no defects, it should be 10.0.
    assert session.final_grade == "10.0"
    assert session.page_quality == "white"
    assert session.defect_count_total == 0
    assert session.defect_count_by_view == {
        "front": 0,
        "back": 0,
        "interior": 0,
        "staples": 0,
    }
    assert session.defect_count_by_type == {}
    assert session.defect_count_by_severity == {}
    # assert "Front cover grade: VF (8.0)" in session.notes # This note is still added


def test_compute_full_grade_with_defects():
    """Test deductions from defects."""
    # v2 (points): 2 spine ticks at 1.05 pts each x view weight 1.0 = 2.1 pts.
    # Unique ids: the engine charges a band price once per DETECTION id, so
    # duplicate ids would be treated as one physical defect seen twice.
    ticks = [
        Defect(
            id=f"d{i}",
            type="spine_tick",
            color_break=True,
            pressability="high",
            fix_method_category="press",
            safety_level="low",
            expected_grade_delta_min=1.05,
            expected_grade_delta_max=3.15,
            bbox=[0, 0, 0, 0],
            confidence=0.9,
        )
        for i in range(2)
    ]

    req = FullGradeRequest(
        front=create_stub_result(defects=ticks),
        back=create_stub_result(),
        interior=create_stub_result(page_quality="white"),
        staples=create_stub_result(),
    )

    session = compute_full_grade(req)

    # 100 - 2.1 = 97.9 -> exactly the 9.8 band floor
    assert session.final_grade == "9.8"
    assert session.deduction_breakdown["surface_integrity"] == pytest.approx(2.1)
    assert session.defect_count_total == 2
    assert session.defect_count_by_view["front"] == 2
    assert session.defect_count_by_type["spine_tick"] == 2
    assert session.defect_count_by_severity["unspecified"] == 2


def test_compute_full_grade_caps_page_quality():
    """Test that brittle pages cap the grade."""
    req = FullGradeRequest(
        front=create_stub_result(),
        back=create_stub_result(),
        interior=create_stub_result(page_quality="brittle"),
        staples=create_stub_result(),
    )

    session = compute_full_grade(req)

    # Brittle cap is 6.0
    assert float(session.final_grade) <= 6.0
    assert "page_quality:brittle" in session.caps_applied


def test_compute_full_grade_caps_staple_rust():
    """Test that staple rust caps the final grade."""
    # v2: deltas are POINTS. 6.3 pts > moderate threshold (5.25) -> score cap
    # 73.75 -> grade '7.5'. (Legacy equivalent was 0.6 grade-points.)
    rust_defect = Defect(
        id="d1",
        type="staple_rust",
        color_break=True,
        pressability="none",
        fix_method_category="none",
        safety_level="high",
        expected_grade_delta_min=6.3,
        expected_grade_delta_max=10.5,
        bbox=[0, 0, 0, 0],
        confidence=0.9,
    )

    req = FullGradeRequest(
        front=create_stub_result(),
        back=create_stub_result(),
        interior=create_stub_result(page_quality="white"),
        staples=create_stub_result(defects=[rust_defect]),
    )

    session = compute_full_grade(req)

    # Cap is 7.5
    assert float(session.final_grade) <= 7.5
    assert "staple_rust" in session.caps_applied
    assert session.defect_count_by_view["staples"] == 1
    assert session.defect_count_by_type["staple_rust"] == 1
    assert session.defect_count_total == 1


def test_compute_full_grade_missing_parts():
    """Test robustness when some parts are missing."""
    req = FullGradeRequest(
        front=create_stub_result(), back=None, interior=None, staples=None
    )

    session = compute_full_grade(req)

    # No defects -> 10.0
    assert session.final_grade == "10.0"
    assert session.page_quality is None
    assert session.defect_count_by_view == {
        "front": 0,
        "back": 0,
        "interior": 0,
        "staples": 0,
    }

    # Check for warning note
    warning_note = "Grading based on incomplete scan: missing back cover, interior page, staples/centerfold."
    assert warning_note in session.notes


def test_compute_full_grade_applies_count_penalty_and_risk_tag():
    ticks = [
        Defect(
            id=f"tick_{i}",
            type="spine_tick",
            color_break=True,
            pressability="high",
            fix_method_category="press",
            safety_level="low",
            expected_grade_delta_min=0.1,
            expected_grade_delta_max=0.3,
            bbox=[0, 0, 0, 0],
            confidence=0.9,
        )
        for i in range(7)
    ]

    req = FullGradeRequest(
        front=create_stub_result(defects=ticks),
        back=create_stub_result(),
        interior=create_stub_result(page_quality="white"),
        staples=create_stub_result(),
    )

    session = compute_full_grade(req)

    assert "count_penalties" in session.deduction_breakdown
    assert session.deduction_breakdown["count_penalties"] > 0
    assert "high_defect_count" in session.defect_risk_tags
    assert session.defect_count_total == 7


def test_potential_grade_requires_pressable_majority():
    # v2: 5 non-pressable tears (crosses the min_count=4 gate for the
    # dominance ratio penalty; below that the ratio is statistical noise).
    # Deltas in points: 5.25 / 8.4 (x10.5 of the legacy 0.5 / 0.8).
    tears = [
        Defect(
            id=f"tear_{i}",
            type="cover_tear",
            color_break=True,
            pressability="none",
            fix_method_category="specialized",
            safety_level="high",
            expected_grade_delta_min=5.25,
            expected_grade_delta_max=8.4,
            bbox=[0, 0, 0, 0],
            confidence=0.9,
        )
        for i in range(5)
    ]

    req = FullGradeRequest(
        front=create_stub_result(defects=tears),
        back=create_stub_result(),
        interior=create_stub_result(),
        staples=create_stub_result(),
    )

    session = compute_full_grade(req)

    assert session.final_potential_grade == session.final_grade
    assert "non_pressable_dominant" in session.defect_risk_tags
