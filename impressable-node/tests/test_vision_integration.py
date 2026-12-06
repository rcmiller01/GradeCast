import json
import tempfile
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest
from PIL import Image

from app.models.analysis import AnalysisResult, Defect
from app.models.grading_model import quick_grade_inference


def _create_temp_image() -> str:
    """Create a real temp image for inference."""
    img = Image.fromarray(np.full((640, 640, 3), 128, dtype=np.uint8), mode="RGB")
    tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    img.save(tmp, format="PNG")
    tmp.close()
    return tmp.name


def _make_mock_ensemble(vlm_response: dict | None = None, enabled: bool = True):
    """Create a mock VisionEnsemble that returns a controlled result.

    When *enabled* is True the mock ensemble returns a VLM-style result.
    When *enabled* is False the mock ensemble returns a stub-style result
    (simulating vision_model_enabled=False — no VLM backend).
    """
    mock_ensemble = AsyncMock()

    if enabled and vlm_response is not None:
        result = AnalysisResult(
            current_grade=vlm_response.get("current_grade", "9.2"),
            potential_grade=vlm_response.get("potential_grade", "9.6"),
            page_quality=vlm_response.get("page_quality"),
            defects=[
                Defect(
                    id=f"mock-{i}",
                    type=d.get("type", "spine_stress"),
                    severity=d.get("severity", "minor"),
                    description=d.get("description", ""),
                    bbox=d.get("bbox", [0, 0, 100, 100]),
                    confidence=d.get("confidence", 0.8),
                    pressability=d.get("pressability", "medium"),
                    expected_grade_delta_min=d.get("expected_grade_delta_min", 0.1),
                    expected_grade_delta_max=d.get("expected_grade_delta_max", 0.3),
                )
                for i, d in enumerate(vlm_response.get("defects", []))
            ],
            mode="vlm",
            model_version="mock-model",
        )
    else:
        # Stub-like fallback (no VLM)
        result = AnalysisResult(
            current_grade="8.5",
            potential_grade="9.0",
            defects=[
                Defect(
                    id="mock-stub-0",
                    type="corner_wear",
                    severity="minor",
                    description="Simulated defect",
                    bbox=[10, 10, 50, 50],
                    confidence=0.7,
                    pressability="medium",
                    expected_grade_delta_min=0.1,
                    expected_grade_delta_max=0.3,
                )
            ],
            mode="yolo" if enabled else "stub",
            model_version="mock-stub",
        )

    mock_ensemble.run = AsyncMock(return_value=result)
    return mock_ensemble


@pytest.mark.asyncio
async def test_vision_model_integration_success():
    """Test that quick_grade_inference returns VLM results when ensemble is available."""
    test_image = _create_temp_image()

    vlm_response = {
        "current_grade": "9.2",
        "potential_grade": "9.6",
        "page_quality": "white",
        "defects": [
            {
                "type": "spine_stress",
                "severity": "minor",
                "description": "Small tick",
                "bbox": [100, 200, 150, 250],
                "confidence": 0.85,
            },
        ],
    }

    mock_ensemble = _make_mock_ensemble(vlm_response, enabled=True)

    with patch("app.services.vision_ensemble.get_ensemble", return_value=mock_ensemble):
        result = await quick_grade_inference(test_image, role="front_cover")

    # Should produce a valid result (not error fallback)
    assert result.current_grade is not None
    grade = float(result.current_grade)
    assert grade >= 0.5
    assert result.mode != "error"


@pytest.mark.asyncio
async def test_vision_model_disabled_fallback():
    """Test that quick_grade_inference falls back gracefully when VLM is disabled."""
    test_image = _create_temp_image()

    mock_ensemble = _make_mock_ensemble(enabled=False)

    with patch("app.services.vision_ensemble.get_ensemble", return_value=mock_ensemble):
        result = await quick_grade_inference(test_image, role="front_cover")

    # Should not be the error fallback
    assert result.mode != "error"
    assert result.current_grade is not None
    grade = float(result.current_grade)
    assert grade >= 0.5
