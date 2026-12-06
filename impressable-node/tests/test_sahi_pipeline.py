#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tests for SAHI pipeline components.

Run with: poetry run pytest tests/test_sahi_pipeline.py -v
"""

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Add project root
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))


class TestSAHIConfig:
    """Test SAHI configuration classes."""

    def test_sahi_config_defaults(self):
        from app.services.sahi_inference import SAHIConfig

        config = SAHIConfig()
        assert config.slice_width == 512
        assert config.slice_height == 512
        assert config.overlap_width_ratio == 0.2
        assert config.confidence_threshold == 0.25

    def test_sahi_config_custom(self):
        from app.services.sahi_inference import SAHIConfig

        config = SAHIConfig(
            slice_width=384,
            slice_height=384,
            overlap_width_ratio=0.3,
            confidence_threshold=0.15,
        )
        assert config.slice_width == 384
        assert config.overlap_width_ratio == 0.3


class TestDetectionResult:
    """Test DetectionResult dataclass."""

    def test_detection_result_properties(self):
        from app.services.sahi_inference import DetectionResult

        det = DetectionResult(
            bbox=[100, 100, 200, 200],
            confidence=0.85,
            class_id=0,
            class_name="corner_crease",
        )

        assert det.area == 10000  # 100 * 100
        assert det.center == (150.0, 150.0)

    def test_detection_result_to_dict(self):
        from app.services.sahi_inference import DetectionResult

        det = DetectionResult(
            bbox=[10, 20, 30, 40],
            confidence=0.75,
            class_id=1,
            class_name="spine_stress",
        )

        d = det.to_dict()
        assert d["bbox"] == [10, 20, 30, 40]
        assert d["confidence"] == 0.75
        assert d["class_name"] == "spine_stress"


class TestSAHIPredictionResult:
    """Test SAHIPredictionResult."""

    def test_prediction_result_filtering(self):
        from app.services.sahi_inference import DetectionResult, SAHIPredictionResult

        detections = [
            DetectionResult(
                bbox=[0, 0, 100, 100],
                confidence=0.9,
                class_id=0,
                class_name="corner_crease",
            ),
            DetectionResult(
                bbox=[0, 0, 50, 50],
                confidence=0.5,
                class_id=1,
                class_name="spine_stress",
            ),
            DetectionResult(
                bbox=[0, 0, 200, 200],
                confidence=0.3,
                class_id=0,
                class_name="corner_crease",
            ),
        ]

        result = SAHIPredictionResult(
            image_path="test.jpg",
            image_width=1000,
            image_height=1000,
            detections=detections,
        )

        # Filter by confidence
        filtered = result.filter_by_confidence(0.6)
        assert len(filtered.detections) == 1
        assert filtered.detections[0].confidence == 0.9

        # Filter by class
        filtered = result.filter_by_class(["spine_stress"])
        assert len(filtered.detections) == 1
        assert filtered.detections[0].class_name == "spine_stress"

    def test_small_object_detection(self):
        from app.services.sahi_inference import DetectionResult, SAHIPredictionResult

        # Image is 1000x1000 = 1,000,000 pixels
        # Small objects are < 1% = 10,000 pixels
        detections = [
            DetectionResult(
                bbox=[0, 0, 50, 50], confidence=0.9, class_id=0, class_name="small"
            ),  # 2500 px - small
            DetectionResult(
                bbox=[0, 0, 200, 200], confidence=0.9, class_id=1, class_name="large"
            ),  # 40000 px - not small
        ]

        result = SAHIPredictionResult(
            image_path="test.jpg",
            image_width=1000,
            image_height=1000,
            detections=detections,
        )

        small = result.get_small_object_detections(max_area_ratio=0.01)
        assert len(small) == 1
        assert small[0].class_name == "small"


class TestCropGeneration:
    """Test defect crop generation utilities."""

    def test_calculate_crop_region(self):
        from scripts.generate_defect_crops import CropConfig, calculate_crop_region

        config = CropConfig(padding_factor=2.0, min_crop_size=64, max_crop_size=640)

        # Test normal case
        bbox = [100, 100, 50, 50]  # COCO format [x, y, w, h]
        region = calculate_crop_region(bbox, 500, 500, config)

        assert region is not None
        x1, y1, x2, y2 = region
        assert x2 - x1 >= config.min_crop_size
        assert y2 - y1 >= config.min_crop_size

    def test_transform_bbox_to_crop(self):
        from scripts.generate_defect_crops import transform_bbox_to_crop

        # Original bbox in COCO format
        bbox = [100, 100, 50, 50]
        crop_region = (75, 75, 175, 175)  # 100x100 crop

        transformed = transform_bbox_to_crop(bbox, crop_region)

        # New x = 100 - 75 = 25
        assert transformed[0] == 25
        assert transformed[1] == 25
        assert transformed[2] == 50  # width unchanged
        assert transformed[3] == 50  # height unchanged


class TestEvaluationMetrics:
    """Test evaluation metric calculations."""

    def test_calculate_iou(self):
        from scripts.evaluate_sahi import calculate_iou

        # Perfect overlap
        box1 = [0, 0, 100, 100]
        iou = calculate_iou(box1, box1)
        assert iou == 1.0

        # No overlap
        box2 = [200, 200, 300, 300]
        iou = calculate_iou(box1, box2)
        assert iou == 0.0

        # Partial overlap (50% overlap)
        box3 = [50, 0, 150, 100]  # Shifted 50px right
        iou = calculate_iou(box1, box3)
        # Intersection: 50x100 = 5000, Union: 100x100 + 100x100 - 5000 = 15000
        assert abs(iou - 5000 / 15000) < 0.01

    def test_coco_to_xyxy(self):
        from scripts.evaluate_sahi import coco_to_xyxy

        bbox = [10, 20, 30, 40]  # COCO: x, y, w, h
        xyxy = coco_to_xyxy(bbox)

        assert xyxy == [10, 20, 40, 60]  # x1, y1, x2, y2


class TestPresetConfigs:
    """Test preset SAHI configurations."""

    def test_preset_configs_exist(self):
        from app.services.sahi_inference import (
            SAHI_CONFIG_BALANCED,
            SAHI_CONFIG_FAST,
            SAHI_CONFIG_HIGH_ACCURACY,
        )

        # High accuracy should have smaller slices
        assert SAHI_CONFIG_HIGH_ACCURACY.slice_width < SAHI_CONFIG_BALANCED.slice_width

        # Fast should have larger slices
        assert SAHI_CONFIG_FAST.slice_width > SAHI_CONFIG_BALANCED.slice_width

        # High accuracy should have lower confidence threshold
        assert (
            SAHI_CONFIG_HIGH_ACCURACY.confidence_threshold
            < SAHI_CONFIG_BALANCED.confidence_threshold
        )


class TestFactoryFunction:
    """Test convenience factory functions."""

    def test_create_sahi_detector_factory(self):
        from app.services.sahi_inference import create_sahi_detector

        # This should work without loading model (lazy loading)
        with patch("app.services.sahi_inference.SAHIDetector") as mock_detector:
            mock_detector.return_value = MagicMock()

            detector = create_sahi_detector(
                model_path="test.pt", slice_size=384, overlap_ratio=0.3, confidence=0.15
            )

            # Verify config was passed correctly
            mock_detector.assert_called_once()
            call_kwargs = mock_detector.call_args
            config = call_kwargs.kwargs.get("config") or call_kwargs[1].get("config")

            assert config.slice_width == 384
            assert config.overlap_width_ratio == 0.3
            assert config.confidence_threshold == 0.15


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
