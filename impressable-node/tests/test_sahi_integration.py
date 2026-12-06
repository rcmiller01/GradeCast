#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Integration tests for SAHI pipeline with real model.

These tests load actual YOLO models and run real inference.
Tests are skipped if dependencies or models are not available.

Run with: poetry run pytest tests/test_sahi_integration.py -v
"""

import sys
from pathlib import Path

import pytest

# Add project root
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

# Check if SAHI is available
try:
    from app.services.sahi_inference import SAHIConfig, SAHIDetector, is_sahi_available

    SAHI_AVAILABLE = is_sahi_available()
except ImportError:
    SAHI_AVAILABLE = False

# Locate test resources
MODEL_PATH = PROJECT_ROOT / "runs/detect/comic_defects4/weights/best.pt"
TEST_IMAGES_DIR = PROJECT_ROOT / "data/test_images"


def get_sample_image():
    """Get a sample image for testing."""
    if TEST_IMAGES_DIR.exists():
        extensions = {".jpg", ".jpeg", ".png"}
        for img in TEST_IMAGES_DIR.iterdir():
            if img.suffix.lower() in extensions:
                return img
    return None


@pytest.mark.skipif(not SAHI_AVAILABLE, reason="SAHI dependencies not installed")
@pytest.mark.skipif(not MODEL_PATH.exists(), reason=f"Model not found: {MODEL_PATH}")
class TestSAHIIntegration:
    """Integration tests for SAHI with real model."""

    @pytest.fixture(scope="class")
    def detector(self):
        """Create detector instance (shared across tests in class)."""
        config = SAHIConfig(
            slice_width=512,
            slice_height=512,
            overlap_width_ratio=0.2,
            confidence_threshold=0.1,  # Low threshold for testing
            fallback_on_error=False,  # Fail explicitly in tests
        )
        return SAHIDetector(model_path=MODEL_PATH, config=config, device="auto")

    @pytest.fixture(scope="class")
    def sample_image(self):
        """Get a sample test image."""
        img = get_sample_image()
        if img is None:
            pytest.skip("No test images found")
        return img

    def test_model_loads(self, detector):
        """Test that the model loads successfully."""
        # Access model property to trigger loading
        model = detector.model
        assert model is not None
        assert hasattr(model, "predict")

    def test_sahi_model_loads(self, detector):
        """Test that SAHI detection model loads."""
        detection_model = detector.detection_model
        assert detection_model is not None

    def test_class_names_available(self, detector):
        """Test that class names are loaded from model."""
        class_names = detector.class_names
        assert isinstance(class_names, list)
        assert len(class_names) > 0
        print(f"Loaded {len(class_names)} classes: {class_names[:5]}...")

    def test_predict_standard(self, detector, sample_image):
        """Test standard YOLO inference."""
        result = detector.predict_standard(sample_image)

        assert result is not None
        assert result.image_path == str(sample_image)
        assert result.image_width > 0
        assert result.image_height > 0
        assert result.inference_time_ms > 0

        # Detections should be valid format
        for det in result.detections:
            assert len(det.bbox) == 4
            assert 0 <= det.confidence <= 1
            assert det.class_id >= 0
            assert det.class_name is not None

        print(
            f"Standard inference: {result.num_detections} detections in {result.inference_time_ms:.1f}ms"
        )

    def test_predict_sahi(self, detector, sample_image):
        """Test SAHI tiled inference."""
        result = detector.predict(sample_image)

        assert result is not None
        assert result.image_path == str(sample_image)
        assert result.image_width > 0
        assert result.image_height > 0
        assert result.inference_time_ms > 0
        assert result.num_slices >= 1

        # Detections should be in valid coordinate range
        for det in result.detections:
            x1, y1, x2, y2 = det.bbox
            assert 0 <= x1 < result.image_width, f"Invalid x1: {x1}"
            assert 0 <= y1 < result.image_height, f"Invalid y1: {y1}"
            assert x1 < x2 <= result.image_width, f"Invalid x2: {x2}"
            assert y1 < y2 <= result.image_height, f"Invalid y2: {y2}"
            assert 0 <= det.confidence <= 1

        print(
            f"SAHI inference: {result.num_detections} detections, {result.num_slices} slices, {result.inference_time_ms:.1f}ms"
        )

    def test_compare_predictions(self, detector, sample_image):
        """Test prediction comparison."""
        comparison = detector.compare_predictions(sample_image)

        assert "sahi" in comparison
        assert "standard" in comparison
        assert "comparison" in comparison

        # Time multiplier should be > 1 (SAHI is slower)
        assert "time_multiplier" in comparison["comparison"]
        time_mult = comparison["comparison"]["time_multiplier"]
        assert (
            time_mult >= 1.0 or time_mult == 1.0
        ), f"Time multiplier should be >= 1, got {time_mult}"

        print(
            f"Comparison: SAHI={comparison['sahi']['detections']}, "
            f"Standard={comparison['standard']['detections']}, "
            f"Time multiplier={time_mult:.2f}x"
        )

    def test_filter_by_confidence(self, detector, sample_image):
        """Test confidence filtering."""
        result = detector.predict(sample_image)

        # Filter to high confidence
        filtered = result.filter_by_confidence(0.5)

        # All filtered detections should have conf >= 0.5
        for det in filtered.detections:
            assert det.confidence >= 0.5

        # Filtered should have <= original detections
        assert filtered.num_detections <= result.num_detections

    def test_small_object_detection(self, detector, sample_image):
        """Test small object detection functionality."""
        result = detector.predict(sample_image)

        small_objects = result.get_small_object_detections(max_area_ratio=0.01)

        # Just verify it runs and returns valid format
        assert isinstance(small_objects, list)

        # If there are small objects, verify they're actually small
        image_area = result.image_width * result.image_height
        threshold = image_area * 0.01

        for det in small_objects:
            assert det.area < threshold

        print(
            f"Found {len(small_objects)} small objects out of {result.num_detections} total"
        )


@pytest.mark.skipif(not SAHI_AVAILABLE, reason="SAHI dependencies not installed")
class TestDependencyChecks:
    """Test dependency checking functionality."""

    def test_is_sahi_available(self):
        """Test availability check function."""
        from app.services.sahi_inference import is_sahi_available

        result = is_sahi_available()
        assert isinstance(result, bool)
        # If we got here, dependencies should be available
        assert result is True

    def test_verify_dependencies_passes(self):
        """Test that verify_dependencies doesn't raise when deps available."""
        from app.services.sahi_inference import verify_dependencies

        # Should not raise
        verify_dependencies()


class TestFallbackBehavior:
    """Test fallback behavior when SAHI fails."""

    @pytest.mark.skipif(not SAHI_AVAILABLE, reason="SAHI dependencies not installed")
    @pytest.mark.skipif(
        not MODEL_PATH.exists(), reason=f"Model not found: {MODEL_PATH}"
    )
    def test_fallback_on_error_enabled(self):
        """Test that fallback works when enabled."""
        from app.services.sahi_inference import SAHIConfig, SAHIDetector

        # Create detector with fallback enabled
        config = SAHIConfig(fallback_on_error=True, confidence_threshold=0.1)

        detector = SAHIDetector(model_path=MODEL_PATH, config=config)

        # Get a sample image
        img = get_sample_image()
        if img is None:
            pytest.skip("No test images found")

        # This should work (either SAHI or fallback)
        result = detector.predict(img)
        assert result is not None
        assert result.image_width > 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
