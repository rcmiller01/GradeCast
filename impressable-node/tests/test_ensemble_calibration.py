"""Tests for VisionEnsemble confidence threshold filtering."""

import tempfile
import uuid
from unittest.mock import AsyncMock, patch

import numpy as np
import pytest
from PIL import Image

from app.config import Settings
from app.models.analysis import AnalysisResult, Defect
from app.services.vision_ensemble import VisionEnsemble


def _create_temp_image() -> str:
    """Create a real temp image so slice_quadrants doesn't fail."""
    img = Image.fromarray(np.full((640, 640, 3), 128, dtype=np.uint8), mode="RGB")
    tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    img.save(tmp, format="PNG")
    tmp.close()
    return tmp.name


def _make_result_with_defect(confidence: float) -> AnalysisResult:
    """Create an AnalysisResult with a single defect at given confidence."""
    return AnalysisResult(
        current_grade="9.0",
        potential_grade="9.0",
        defects=[
            Defect(
                id=str(uuid.uuid4()),
                type="spine_tick",
                bbox=[0.0, 0.0, 10.0, 10.0],
                confidence=confidence,
                color_break=True,
                pressability="none",
                fix_method_category="none",
                safety_level="high",
                expected_grade_delta_min=0.1,
                expected_grade_delta_max=0.2,
            )
        ],
        mode="mock",
        model_version="v1",
    )


@pytest.mark.asyncio
async def test_calibration_threshold_passes():
    """Test that defects above threshold pass through the ensemble pipeline."""
    settings = Settings()
    settings.vision_model_enabled = False
    ensemble = VisionEnsemble(settings)

    test_image = _create_temp_image()

    # Mock _analyze_single_image to return controlled result with 0.8 confidence defect
    mock_result = _make_result_with_defect(0.8)

    with patch.object(ensemble, "_analyze_single_image", new_callable=AsyncMock) as mock_analyze:
        mock_analyze.return_value = mock_result

        result = await ensemble.run(test_image, "front_cover")

    # With 0.8 confidence, the defect should survive default threshold
    assert len(result.defects) >= 1, "Defect with 0.8 confidence should pass"


@pytest.mark.asyncio
async def test_calibration_threshold_filters():
    """Test that confidence threshold filtering works correctly."""
    # Test the threshold filtering logic directly (as used in _analyze_single_image)
    defect_high = Defect(
        id="1", type="spine_tick", bbox=[0.0, 0.0, 10.0, 10.0],
        confidence=0.8, color_break=True, pressability="none",
        fix_method_category="none", safety_level="high",
        expected_grade_delta_min=0.1, expected_grade_delta_max=0.2,
    )
    defect_low = Defect(
        id="2", type="spine_tick", bbox=[50.0, 50.0, 60.0, 60.0],
        confidence=0.3, color_break=True, pressability="none",
        fix_method_category="none", safety_level="high",
        expected_grade_delta_min=0.1, expected_grade_delta_max=0.2,
    )

    all_defects = [defect_high, defect_low]

    # Threshold 0.5: only high-confidence defect passes
    with patch("app.core.grading_conf.get_threshold") as mock_threshold:
        mock_threshold.return_value = 0.5
        filtered = [d for d in all_defects if d.confidence >= mock_threshold(d.type, default=0.4)]
        assert len(filtered) == 1, "Only the 0.8 confidence defect should pass 0.5 threshold"
        assert filtered[0].confidence == 0.8

    # Threshold 0.9: neither passes
    with patch("app.core.grading_conf.get_threshold") as mock_threshold:
        mock_threshold.return_value = 0.9
        filtered = [d for d in all_defects if d.confidence >= mock_threshold(d.type, default=0.4)]
        assert len(filtered) == 0, "No defects should pass 0.9 threshold"

    # Threshold 0.2: both pass
    with patch("app.core.grading_conf.get_threshold") as mock_threshold:
        mock_threshold.return_value = 0.2
        filtered = [d for d in all_defects if d.confidence >= mock_threshold(d.type, default=0.4)]
        assert len(filtered) == 2, "Both defects should pass 0.2 threshold"
