import pytest

from app.core.bbox import (
    bbox_from_normalized,
    bbox_to_normalized,
    canvas_to_normalized,
    model_bbox_to_normalized,
    normalized_bbox_to_model,
    normalized_to_canvas,
)


def test_model_roundtrip_preserves_coordinates():
    bbox = (100.0, 50.0, 500.0, 600.0)
    normalized = model_bbox_to_normalized(bbox, model_width=1000, model_height=1000)
    restored = normalized_bbox_to_model(normalized, model_width=1000, model_height=1000)
    assert restored == pytest.approx(bbox)


def test_normalization_clamps_and_sorts():
    bbox = (700.0, 700.0, -50.0, -10.0)  # reversed + out of range
    normalized = bbox_to_normalized(bbox, width=640, height=640)
    # After sorting, x1/x2 clamp to [0,1]
    assert normalized == (0.0, 0.0, 1.0, 1.0)


def test_denormalization_clamps_input():
    normalized = (-0.5, 0.2, 2.0, 0.4)
    abs_box = bbox_from_normalized(normalized, width=200, height=100)
    assert abs_box == (0.0, 20.0, 200.0, 40.0)


def test_canvas_helpers_match_general_helpers():
    normalized = (0.1, 0.2, 0.3, 0.4)
    to_canvas = normalized_to_canvas(normalized, canvas_width=1200, canvas_height=600)
    direct = bbox_from_normalized(normalized, width=1200, height=600)
    assert to_canvas == direct

    back = canvas_to_normalized(to_canvas, canvas_width=1200, canvas_height=600)
    assert back == pytest.approx(normalized)


def test_invalid_dimensions_raise():
    with pytest.raises(ValueError):
        bbox_to_normalized((0, 0, 1, 1), width=0, height=640)
    with pytest.raises(ValueError):
        bbox_from_normalized((0, 0, 1, 1), width=640, height=0)
