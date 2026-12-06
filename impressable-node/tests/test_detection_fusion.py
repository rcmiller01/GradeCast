from __future__ import annotations

import pytest

from app.services.detection_fusion import ThreeWayFusion


def test_diff_only_xyxy_bbox_is_converted_to_xywh():
    fusion = ThreeWayFusion()

    fused = fusion.fuse(
        yolo_vlm_detections=[],
        diff_detections=[
            {
                "bbox": [10.0, 20.0, 40.0, 70.0],
                "label": "stain",
                "confidence": 0.85,
                "source": "clean_diff",
            }
        ],
        diff_bbox_fmt="xyxy",
    )

    assert len(fused) == 1
    assert fused[0]["bbox"] == [10.0, 20.0, 30.0, 50.0]
    assert fused[0]["consensus_sources"] == ["clean_diff"]
    assert fused[0]["consensus_count"] == 1


def test_diff_only_detection_preserves_view_and_image_dimensions():
    fusion = ThreeWayFusion()

    fused = fusion.fuse(
        yolo_vlm_detections=[],
        diff_detections=[
            {
                "bbox": [80.0, 160.0, 200.0, 280.0],
                "bbox_space": "image_xyxy",
                "label": "stain",
                "confidence": 0.85,
                "source": "clean_diff",
                "view": "front_flat",
                "img_w": 800,
                "img_h": 1200,
            }
        ],
        diff_bbox_fmt="xyxy",
    )

    assert len(fused) == 1
    assert fused[0]["bbox"] == [80.0, 160.0, 120.0, 120.0]
    assert fused[0]["view"] == "front_flat"
    assert fused[0]["img_w"] == 800
    assert fused[0]["img_h"] == 1200
    assert "source_bbox_space" not in fused[0]
    assert fused[0]["bbox_space"] == "image_xywh"


def test_malformed_diff_only_bboxes_are_skipped():
    fusion = ThreeWayFusion()

    fused = fusion.fuse(
        yolo_vlm_detections=[],
        diff_detections=[
            {
                "bbox": None,
                "label": "stain",
                "confidence": 0.95,
                "source": "clean_diff",
            },
            {
                "bbox": [float("nan"), 20.0, 40.0, 70.0],
                "label": "stain",
                "confidence": 0.94,
                "source": "clean_diff",
            },
            {
                "bbox": [10.0, 20.0, 40.0, 70.0],
                "label": "stain",
                "confidence": 0.85,
                "source": "clean_diff",
            },
        ],
        diff_bbox_fmt="xyxy",
    )

    assert len(fused) == 1
    assert fused[0]["bbox"] == [10.0, 20.0, 30.0, 50.0]


def test_malformed_detector_bbox_does_not_block_valid_diff_candidate():
    fusion = ThreeWayFusion()

    fused = fusion.fuse(
        yolo_vlm_detections=[
            {
                "bbox": None,
                "class_name": "stain",
                "confidence": 0.92,
                "source": "yolo",
            }
        ],
        diff_detections=[
            {
                "bbox": [10.0, 20.0, 40.0, 70.0],
                "label": "stain",
                "confidence": 0.85,
                "source": "clean_diff",
            }
        ],
        diff_bbox_fmt="xyxy",
    )

    assert len(fused) == 1
    assert fused[0]["source"] == "clean_diff"
    assert fused[0]["bbox"] == [10.0, 20.0, 30.0, 50.0]


def test_no_diff_path_still_filters_low_confidence_yolo_only():
    fusion = ThreeWayFusion()

    fused = fusion.fuse(
        yolo_vlm_detections=[
            {
                "bbox": [10.0, 20.0, 30.0, 40.0],
                "class_name": "spine_stress",
                "confidence": 0.40,
                "source": "yolo",
            }
        ],
        diff_detections=[],
    )

    assert fused == []


def test_no_diff_path_still_drops_weak_vlm_rejected_detection():
    fusion = ThreeWayFusion()

    fused = fusion.fuse(
        yolo_vlm_detections=[
            {
                "bbox": [10.0, 20.0, 30.0, 40.0],
                "class_name": "spine_stress",
                "confidence": 0.72,
                "yolo_confidence": 0.42,
                "source": "yolo",
                "vlm_rejected": True,
            }
        ],
        diff_detections=[],
    )

    assert fused == []


def test_clean_diff_match_records_evidence_and_consensus():
    fusion = ThreeWayFusion()

    fused = fusion.fuse(
        yolo_vlm_detections=[
            {
                "bbox": [10.0, 20.0, 30.0, 40.0],
                "class_name": "stain",
                "confidence": 0.82,
                "source": "yolo",
            }
        ],
        diff_detections=[
            {
                "bbox": [10.0, 20.0, 40.0, 60.0],
                "label": "stain",
                "confidence": 0.90,
                "source": "clean_diff",
            }
        ],
        diff_bbox_fmt="xyxy",
    )

    assert len(fused) == 1
    assert fused[0]["clean_diff_evidence"] is True
    assert fused[0]["matched_diff_iou"] == pytest.approx(1.0)
    assert set(fused[0]["consensus_sources"]) == {"yolo", "clean_diff"}
    assert fused[0]["consensus_count"] == 2


def test_clean_diff_match_retains_low_confidence_detector_for_review():
    fusion = ThreeWayFusion()

    fused = fusion.fuse(
        yolo_vlm_detections=[
            {
                "bbox": [10.0, 20.0, 30.0, 40.0],
                "class_name": "stain",
                "confidence": 0.30,
                "source": "yolo",
            }
        ],
        diff_detections=[
            {
                "bbox": [10.0, 20.0, 40.0, 60.0],
                "label": "stain",
                "confidence": 0.90,
                "source": "clean_diff",
            }
        ],
        diff_bbox_fmt="xyxy",
    )

    assert len(fused) == 1
    assert fused[0]["clean_diff_evidence"] is True
    assert set(fused[0]["consensus_sources"]) == {"yolo", "clean_diff"}
    assert fused[0]["consensus_count"] == 2


def test_clean_diff_match_suppresses_cross_family_high_iou_duplicate():
    fusion = ThreeWayFusion()

    fused = fusion.fuse(
        yolo_vlm_detections=[
            {
                "bbox": [10.0, 20.0, 30.0, 40.0],
                "class_name": "corner_wear",
                "confidence": 0.82,
                "source": "yolo",
            }
        ],
        diff_detections=[
            {
                "bbox": [10.0, 20.0, 40.0, 60.0],
                "label": "stain",
                "confidence": 0.90,
                "source": "clean_diff",
            }
        ],
        diff_bbox_fmt="xyxy",
    )

    assert len(fused) == 1
    assert fused[0]["clean_diff_evidence"] is True
    assert fused[0]["clean_diff_cross_family_match"] is True
    assert fused[0]["matched_diff_class_name"] == "stain"
    assert set(fused[0]["consensus_sources"]) == {"yolo", "clean_diff"}
