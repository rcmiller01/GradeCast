import uuid

import pytest

from app.models.grading_model import (
    AnalysisResult,
    Defect,
    aggregate_results,
    calculate_iou,
)


def create_mock_result(grade, defects, page_quality="white"):
    return AnalysisResult(
        current_grade=str(grade),
        potential_grade=str(grade + 0.4),
        defects=defects,
        page_quality=page_quality,
        roi={},
        mode="mock",
        model_version="mock-v1",
    )


def create_defect(type, bbox, pressable=False, fix_method="none"):
    return Defect(
        id=str(uuid.uuid4()),
        type=type,
        color_break=True,
        pressability="high" if pressable else "none",
        fix_method_category=fix_method,
        safety_level="high",
        expected_grade_delta_min=0.1,
        expected_grade_delta_max=0.2,
        bbox=bbox,
        confidence=0.9,
    )


@pytest.mark.asyncio
async def test_iou_calculation():
    # Perfect overlap
    box1 = [0, 0, 10, 10]
    assert calculate_iou(box1, box1) == 1.0

    # No overlap
    box2 = [20, 20, 30, 30]
    assert calculate_iou(box1, box2) == 0.0

    # Partial overlap (50%)
    # Box1: 0,0 to 10,10 (Area 100)
    # Box3: 0,5 to 10,15 (Area 100)
    # Inter: 0,5 to 10,10 (Area 50)
    # Union: 100 + 100 - 50 = 150
    # IoU: 50/150 = 0.333
    box3 = [0, 5, 10, 15]
    assert abs(calculate_iou(box1, box3) - 0.333) < 0.01


@pytest.mark.asyncio
async def test_ensemble_aggregation():
    # Scenario: 3 runs
    # Run 1: Spine tick (confirmed), Grade 9.0
    # Run 2: Spine tick (confirmed), Grade 9.2
    # Run 3: Phantom stain (rejected), Grade 9.0

    d1 = create_defect(
        "spine_tick",
        [100.0, 100.0, 120.0, 120.0],
        pressable=True,
        fix_method="standard_dry_press",
    )
    r1 = create_mock_result(9.0, [d1])

    d2 = create_defect(
        "spine_tick",
        [105.0, 105.0, 125.0, 125.0],
        pressable=True,
        fix_method="standard_dry_press",
    )
    r2 = create_mock_result(9.2, [d2])

    d3 = create_defect("phantom_stain", [500.0, 500.0, 550.0, 550.0])
    r3 = create_mock_result(9.0, [d3])

    results = [r1, r2, r3]
    aggregated = aggregate_results(results)

    # 1. Grade is computed via grading rules (not simple average)
    # Accept any reasonable grade >= 9.0 (the input grades)
    grade_val = float(aggregated.current_grade)
    assert 9.0 <= grade_val <= 10.0

    # 2. Defect Voting
    # Spine tick has 2 votes (Run 1 & 2) -> Keep
    # Phantom stain has 1 vote (Run 3) -> Discard
    assert len(aggregated.defects) == 1
    assert aggregated.defects[0].type == "spine_tick"

    # 3. BBox Averaging
    # x1: (100 + 105) / 2 = 102.5
    assert aggregated.defects[0].bbox[0] == 102.5

    # 4. Attribute Merging
    assert aggregated.defects[0].pressability == "high"


@pytest.mark.asyncio
async def test_ensemble_cleanable_priority():
    # Scenario: Disagreement on cleanability
    # Run 1: "dirt" (cleanable)
    # Run 2: "dirt" (cleanable)
    # Run 3: "dirt" (not cleanable - maybe misclassified)

    d1 = create_defect("dirt", [100, 100, 200, 200], fix_method="cleaning")
    r1 = create_mock_result(8.0, [d1])

    d2 = create_defect("dirt", [100, 100, 200, 200], fix_method="cleaning")
    r2 = create_mock_result(8.0, [d2])

    d3 = create_defect("dirt", [100, 100, 200, 200], fix_method="none")
    r3 = create_mock_result(8.0, [d3])

    aggregated = aggregate_results([r1, r2, r3])

    # Should prioritize "cleaning" if any vote says so (or majority? Implementation says "any")
    # Let's check implementation: "is_cleanable = any(...)"
    assert aggregated.defects[0].fix_method_category == "cleaning"
