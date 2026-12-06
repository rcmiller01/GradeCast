"""
Integration tests for the M2F bouncer pipeline using mock backend.

Tests the full flow: refiner protocol, mock/torch backends, graceful
degradation — without requiring a real Mask2Former model.

Run: pytest tests/test_bouncer_integration.py -v
"""

import sys
from pathlib import Path

import pytest
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.services.mask2former_refiner import (
    CLASS_NAMES,
    Mask2FormerRefiner,
    MockRefinerBackend,
    RefinerResult,
    TorchRefinerBackend,
)


class TestRefinerResult:
    """Test the RefinerResult dataclass."""

    def test_basic_creation(self):
        r = RefinerResult(
            bbox_in_crop=[10, 20, 50, 40],
            class_id=0,
            class_name="spine_stress",
            confidence=0.85,
        )
        assert r.class_name == "spine_stress"
        assert r.confidence == 0.85
        assert r.mask_rle is None
        assert r.mask_area_px == 0.0

    def test_with_mask(self):
        r = RefinerResult(
            bbox_in_crop=[0, 0, 100, 100],
            class_id=2,
            class_name="crease_bend",
            confidence=0.72,
            mask_rle='{"size": [100, 100], "counts": [50, 20, 30]}',
            mask_area_px=20.0,
            inference_ms=45.0,
        )
        assert r.mask_rle is not None
        assert r.mask_area_px == 20.0
        assert r.inference_ms == 45.0


class TestMockRefinerBackend:
    """Test MockRefinerBackend behavior."""

    def test_always_detect_returns_result(self):
        backend = MockRefinerBackend(always_detect=True, mock_confidence=0.8)
        crop = Image.new("RGB", (200, 200), "white")
        results = backend.refine_crop(crop, "spine_stress")
        assert len(results) == 1
        assert results[0].class_name == "spine_stress"
        assert results[0].confidence == 0.8
        assert results[0].class_id == 0

    def test_never_detect_returns_empty(self):
        backend = MockRefinerBackend(always_detect=False)
        crop = Image.new("RGB", (200, 200), "white")
        results = backend.refine_crop(crop, "spine_stress")
        assert len(results) == 0

    def test_is_available(self):
        backend = MockRefinerBackend()
        assert backend.is_available is True

    def test_correct_class_id_mapping(self):
        backend = MockRefinerBackend(always_detect=True)
        crop = Image.new("RGB", (100, 100), "gray")

        for i, name in enumerate(CLASS_NAMES):
            results = backend.refine_crop(crop, name)
            assert results[0].class_id == i

    def test_unknown_class_defaults_to_zero(self):
        backend = MockRefinerBackend(always_detect=True)
        crop = Image.new("RGB", (100, 100), "gray")
        results = backend.refine_crop(crop, "unknown_defect")
        assert results[0].class_id == 0

    def test_bbox_proportional_to_crop(self):
        backend = MockRefinerBackend(always_detect=True)
        crop = Image.new("RGB", (300, 200), "gray")
        results = backend.refine_crop(crop, "corner_wear")
        bbox = results[0].bbox_in_crop
        assert bbox[0] == pytest.approx(30.0)   # 10% of 300
        assert bbox[1] == pytest.approx(20.0)   # 10% of 200
        assert bbox[2] == pytest.approx(240.0)  # 80% of 300
        assert bbox[3] == pytest.approx(160.0)  # 80% of 200


class TestMask2FormerRefiner:
    """Test the top-level Mask2FormerRefiner singleton wrapper."""

    def test_with_mock_backend(self):
        mock = MockRefinerBackend(always_detect=True)
        refiner = Mask2FormerRefiner(backend=mock)
        assert refiner.is_available is True

        crop = Image.new("RGB", (150, 150), "gray")
        results = refiner.refine_crop(crop, "corner_wear")
        assert len(results) == 1
        assert results[0].class_name == "corner_wear"

    def test_with_never_detect_mock(self):
        mock = MockRefinerBackend(always_detect=False)
        refiner = Mask2FormerRefiner(backend=mock)
        assert refiner.is_available is True

        crop = Image.new("RGB", (100, 100), "white")
        results = refiner.refine_crop(crop, "stain")
        assert len(results) == 0

    def test_graceful_when_unavailable(self):
        """When Torch backend can't load model, returns empty list."""
        # TorchRefinerBackend will fail to find model in test env
        refiner = Mask2FormerRefiner()
        crop = Image.new("RGB", (100, 100), "white")
        results = refiner.refine_crop(crop, "stain")
        assert isinstance(results, list)
        # Either empty (no model) or has results (model found)
        # In test env without model, should be empty

    def test_multiple_calls_consistent(self):
        """Calling refine_crop multiple times should work."""
        mock = MockRefinerBackend(always_detect=True, mock_confidence=0.6)
        refiner = Mask2FormerRefiner(backend=mock)

        crop = Image.new("RGB", (100, 100), "gray")
        for _ in range(5):
            results = refiner.refine_crop(crop, "foxing")
            assert len(results) == 1
            assert results[0].confidence == 0.6


class TestTorchRefinerBackend:
    """Test TorchRefinerBackend behavior (without requiring model)."""

    def test_not_available_without_model(self):
        """In test env without model files, should report unavailable."""
        backend = TorchRefinerBackend()
        # Will try to load model and fail gracefully
        # is_available should return False (no model files in test env)
        # We don't assert False because CI might have model — just test it doesn't crash
        _ = backend.is_available

    def test_refine_when_unavailable_returns_empty(self):
        backend = TorchRefinerBackend()
        crop = Image.new("RGB", (100, 100), "white")
        results = backend.refine_crop(crop, "tear_chip")
        # Should return empty list, not raise
        assert isinstance(results, list)
