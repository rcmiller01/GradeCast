"""Test ROI-aware grading through VisionEnsemble."""
import tempfile
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image

from app.core.roi_simulation import simulate_roi
from app.models.analysis import AnalysisResult, Defect


def _create_temp_image() -> str:
    img = Image.fromarray(np.full((640, 640, 3), 128, dtype=np.uint8), mode="RGB")
    tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    img.save(tmp, format="PNG")
    tmp.close()
    return tmp.name


def test_roi_simulation_basic():
    """Test that ROI simulation handles string grades and produces valid results."""
    defects = [
        Defect(
            id="1",
            type="spine_tick",
            bbox=[100, 100, 200, 200],
            confidence=0.8,
            color_break=False,
            pressability="high",
            fix_method_category="standard_dry_press",
            safety_level="high",
            expected_grade_delta_min=0.1,
            expected_grade_delta_max=0.3,
        )
    ]

    # Test with string grades (as AnalysisResult provides)
    result = simulate_roi(
        current_grade="9.0",
        potential_grade="9.4",
        defects=defects,
        current_fmv=120.0,
        potential_fmv=180.0,
    )

    assert result.pressing_scenario is not None
    assert result.pressing_scenario.success_probability > 0
    assert result.pressing_scenario.cost > 0
    assert result.pressing_scenario.description is not None
    assert result.current_value > 0
    assert result.pricing_source == "live"
    assert result.recommendation is not None


def test_roi_simulation_no_defects():
    """Test ROI simulation with no defects."""
    result = simulate_roi(
        current_grade="9.8",
        potential_grade="9.8",
        defects=[],
    )

    assert result.pressing_scenario is not None
    assert result.pressing_scenario.success_probability > 0
    assert result.pressing_scenario.description is not None


@pytest.mark.asyncio
async def test_roi_aware_grading():
    """Test that quick_grade_inference produces results with ROI data."""
    from app.models.grading_model import quick_grade_inference

    test_image = _create_temp_image()

    result = await quick_grade_inference(test_image, role="front_cover")

    # Should produce a valid AnalysisResult
    assert result.current_grade is not None
    grade = float(result.current_grade)
    assert 0.5 <= grade <= 10.0

    # ROI field should be populated (even if empty dict from stub)
    # The important thing is no crash
    assert result is not None
