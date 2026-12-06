from __future__ import annotations

import pytest

from app.services.proposal_fusion import _separate_elongated_defects, fuse_same_view_proposals


def _det(
    *,
    bbox: list[float],
    confidence: float,
    class_name: str = "spine_stress",
    view: str = "front_flat",
    source: str = "yolo",
    model_id: str | None = None,
) -> dict:
    detection = {
        "detection_id": f"{source}-{confidence}",
        "bbox": bbox,
        "confidence": confidence,
        "class_name": class_name,
        "class_id": 0,
        "view": view,
        "source": source,
    }
    if model_id:
        detection["model_id"] = model_id
    return detection


def test_overlapping_cross_source_proposals_fuse_without_grading_consensus():
    fused = fuse_same_view_proposals(
        [
            _det(bbox=[100, 100, 30, 30], confidence=0.42, source="yolo"),
            _det(
                bbox=[102, 101, 30, 30],
                confidence=0.40,
                source="rfdetr",
                model_id="spine_tick_v4",
            ),
        ]
    )

    assert len(fused) == 1
    detection = fused[0]
    assert detection["source"] == "fused"
    assert detection["proposal_sources"] == ["rfdetr:spine_tick_v4", "yolo"]
    assert detection["proposal_source_count"] == 2
    assert detection["fused_group_size"] == 2
    assert detection["confidence"] > 0.42
    assert detection["consensus_sources"] == ["detector"]
    assert detection["consensus_count"] == 1
    assert detection["consensus_group_id"].startswith("front_flat:spine_stress:")
    assert detection["fusion_family"] == "elongated_structural"
    assert detection["fused_member_sources"] == ["yolo", "rfdetr:spine_tick_v4"]
    assert detection["fused_member_classes"] == ["spine_stress", "spine_stress"]
    assert detection["fused_member_detection_ids"] == ["yolo-0.42", "rfdetr-0.4"]
    assert detection["pre_fusion_confidence"] == 0.42
    assert detection["post_fusion_confidence"] == detection["confidence"]
    assert detection["independent_corroboration"] is True


def test_same_source_duplicates_fuse_without_independent_corroboration():
    fused = fuse_same_view_proposals(
        [
            _det(bbox=[100, 100, 30, 30], confidence=0.42, source="yolo"),
            _det(bbox=[102, 101, 30, 30], confidence=0.40, source="yolo"),
        ]
    )

    assert len(fused) == 1
    detection = fused[0]
    assert detection["source"] == "fused"
    assert detection["proposal_sources"] == ["yolo"]
    assert detection["proposal_source_count"] == 1
    assert detection["fused_group_size"] == 2
    assert detection["fused_member_sources"] == ["yolo", "yolo"]
    assert detection["fused_member_confidences"] == [0.42, 0.4]
    assert detection["fused_member_detection_ids"] == ["yolo-0.42", "yolo-0.4"]
    assert detection["pre_fusion_confidence"] == 0.42
    assert detection["post_fusion_confidence"] == 0.42
    assert detection["confidence"] == 0.42
    assert detection["independent_corroboration"] is False


def test_consensus_group_id_does_not_depend_on_ephemeral_detection_ids():
    first_inputs = [
        _det(bbox=[100, 100, 30, 30], confidence=0.42, source="yolo"),
        _det(bbox=[102, 101, 30, 30], confidence=0.40, source="rfdetr"),
    ]
    second_inputs = [
        {**first_inputs[0], "detection_id": "new-yolo-id"},
        {**first_inputs[1], "detection_id": "new-rfdetr-id"},
    ]

    first = fuse_same_view_proposals(first_inputs)[0]
    second = fuse_same_view_proposals(second_inputs)[0]

    assert first["consensus_group_id"] == second["consensus_group_id"]


def test_incomplete_legacy_fused_group_cannot_manufacture_corroboration():
    legacy = _det(
        bbox=[100, 100, 30, 30],
        confidence=0.63,
        source="fused",
    )
    legacy.update({
        "proposal_sources": ["yolo"],
        "proposal_source_count": 1,
        "fused_group_size": 2,
    })

    detection = fuse_same_view_proposals([legacy])[0]

    assert detection["proposal_sources"] == ["yolo"]
    assert detection["proposal_source_count"] == 1
    assert detection["fused_group_size"] == 2
    assert detection["fused_member_sources"] == ["yolo", "yolo"]
    assert "fused" not in detection["fused_member_sources"]
    assert detection["independent_corroboration"] is False


def test_legacy_structural_source_metadata_is_sanitized_fail_closed():
    legacy = _det(
        bbox=[100, 100, 30, 30],
        confidence=0.63,
        source="fused",
    )
    legacy.update({
        "proposal_sources": ["fused", "yolo"],
        "fused_member_sources": ["fused", "yolo"],
        "fused_group_size": 2,
    })

    detection = fuse_same_view_proposals([legacy])[0]

    assert detection["proposal_sources"] == ["yolo"]
    assert detection["fused_member_sources"] == ["yolo", "yolo"]
    assert detection["independent_corroboration"] is False


def test_singleton_has_complete_explicit_fusion_metadata():
    fused = fuse_same_view_proposals(
        [_det(bbox=[20, 30, 10, 12], confidence=0.77, source="yolo")]
    )

    assert len(fused) == 1
    detection = fused[0]
    assert detection["proposal_sources"] == ["yolo"]
    assert detection["proposal_source_count"] == 1
    assert detection["fused_group_size"] == 1
    assert detection["fused_member_sources"] == ["yolo"]
    assert detection["fused_member_confidences"] == [0.77]
    assert detection["fused_member_classes"] == ["spine_stress"]
    assert detection["fused_member_detection_ids"] == ["yolo-0.77"]
    assert detection["pre_fusion_confidence"] == 0.77
    assert detection["post_fusion_confidence"] == 0.77
    assert detection["independent_corroboration"] is False


def test_adjacent_elongated_classes_fuse_as_one_proposal():
    fused = fuse_same_view_proposals(
        [
            _det(
                bbox=[40, 100, 20, 160],
                confidence=0.72,
                class_name="spine_stress",
                source="yolo",
            ),
            _det(
                bbox=[42, 102, 22, 158],
                confidence=0.69,
                class_name="crease_bend",
                source="rfdetr",
                model_id="crease_bend_v3",
            ),
        ]
    )

    assert len(fused) == 1
    detection = fused[0]
    assert detection["class_name"] == "spine_stress"
    assert detection["fusion_family"] == "elongated_structural"
    assert detection["fused_member_classes"] == ["spine_stress", "crease_bend"]
    assert detection["proposal_sources"] == ["rfdetr:crease_bend_v3", "yolo"]
    assert detection["consensus_count"] == 1


def test_adjacent_but_different_fusion_families_do_not_fuse():
    fused = fuse_same_view_proposals(
        [
            _det(
                bbox=[100, 100, 40, 40],
                confidence=0.72,
                class_name="corner_wear",
                source="yolo",
            ),
            _det(
                bbox=[102, 102, 40, 40],
                confidence=0.69,
                class_name="surface_wear",
                source="rfdetr",
            ),
        ]
    )

    assert len(fused) == 2
    assert sorted(detection["class_name"] for detection in fused) == [
        "corner_wear",
        "surface_wear",
    ]


def test_jittered_spine_tick_from_three_sources_fuses_once():
    fused = fuse_same_view_proposals(
        [
            _det(
                bbox=[40, 100, 10, 18],
                confidence=0.48,
                source="yolo",
                model_id="main",
            ),
            _det(
                bbox=[41, 101, 11, 18],
                confidence=0.46,
                source="rfdetr",
                model_id="spine_tick_v4",
            ),
            _det(
                bbox=[39, 99, 10, 18],
                confidence=0.44,
                source="yolo",
                model_id="spine_stress_v1",
            ),
        ]
    )

    assert len(fused) == 1
    assert fused[0]["fused_group_size"] == 3
    assert fused[0]["proposal_source_count"] == 3
    assert fused[0]["proposal_sources"] == [
        "rfdetr:spine_tick_v4",
        "yolo:main",
        "yolo:spine_stress_v1",
    ]
    assert fused[0]["confidence"] > 0.48


def test_structural_edge_contained_main_specialist_boxes_fuse():
    fused = fuse_same_view_proposals(
        [
            _det(
                bbox=[100, 100, 100, 100],
                confidence=0.52,
                class_name="tear_chip",
                source="yolo",
            ),
            _det(
                bbox=[120, 120, 55, 55],
                confidence=0.49,
                class_name="tear_chip",
                source="rfdetr",
                model_id="tear_chip_v3",
            ),
        ]
    )

    assert len(fused) == 1
    assert fused[0]["fusion_family"] == "structural_edge"
    assert fused[0]["fused_group_size"] == 2


def test_same_local_structural_boxes_fuse_below_old_iou_cutoff():
    fused = fuse_same_view_proposals(
        [
            _det(
                bbox=[100, 100, 30, 30],
                confidence=0.72,
                class_name="corner_wear",
                source="yolo",
            ),
            _det(
                bbox=[110, 104, 30, 30],
                confidence=0.68,
                class_name="corner_wear",
                source="rfdetr",
                model_id="corner_wear_v2",
            ),
        ]
    )

    assert len(fused) == 1
    assert fused[0]["fused_group_size"] == 2
    assert fused[0]["proposal_sources"] == ["rfdetr:corner_wear_v2", "yolo"]


def test_legitimate_merge_records_weighted_bbox_position():
    fused = fuse_same_view_proposals(
        [
            _det(
                bbox=[100.0, 100.0, 40.0, 40.0],
                confidence=0.80,
                class_name="tear_chip",
                source="yolo",
            ),
            _det(
                bbox=[110.0, 104.0, 40.0, 40.0],
                confidence=0.60,
                class_name="tear_chip",
                source="rfdetr",
            ),
        ]
    )

    assert len(fused) == 1
    assert fused[0]["bbox"] == pytest.approx(
        [104.285714, 101.714286, 40.0, 40.0]
    )
    assert fused[0]["fused_group_size"] == 2


def test_malformed_proposal_bboxes_are_ignored_without_poisoning_valid_boxes():
    fused = fuse_same_view_proposals(
        [
            _det(
                bbox=[50.0, 60.0, 20.0, 30.0],
                confidence=0.88,
                class_name="stain",
            ),
            {
                "detection_id": "none-bbox",
                "bbox": None,
                "confidence": 0.99,
                "class_name": "stain",
                "class_id": 4,
                "view": "front_flat",
                "source": "rfdetr",
            },
            {
                "detection_id": "nan-bbox",
                "bbox": [float("nan"), 60.0, 20.0, 30.0],
                "confidence": 0.97,
                "class_name": "stain",
                "class_id": 4,
                "view": "front_flat",
                "source": "yolo",
            },
            {
                "detection_id": "short-bbox",
                "bbox": [1.0, 2.0, 3.0],
                "confidence": 0.96,
                "class_name": "stain",
                "class_id": 4,
                "view": "front_flat",
                "source": "yolo",
            },
            _det(
                bbox=[10.0, 20.0, 0.0, 30.0],
                confidence=0.95,
                class_name="stain",
                source="zero_width",
            ),
            _det(
                bbox=[10.0, 20.0, -5.0, 30.0],
                confidence=0.94,
                class_name="stain",
                source="negative_width",
            ),
        ]
    )

    assert len(fused) == 1
    assert fused[0]["detection_id"] == "yolo-0.88"
    assert fused[0]["bbox"] == [50.0, 60.0, 20.0, 30.0]


def test_diffuse_contained_regions_do_not_fuse_on_containment_alone():
    fused = fuse_same_view_proposals(
        [
            _det(
                bbox=[100, 100, 100, 100],
                confidence=0.62,
                class_name="water_damage",
                source="yolo",
            ),
            _det(
                bbox=[120, 120, 60, 60],
                confidence=0.59,
                class_name="water_damage",
                source="rfdetr",
            ),
        ]
    )

    assert len(fused) == 2
    assert [detection["fusion_family"] for detection in fused] == [
        "diffuse",
        "diffuse",
    ]


def test_same_view_fusion_does_not_cross_views():
    fused = fuse_same_view_proposals(
        [
            _det(bbox=[100, 100, 30, 30], confidence=0.80, view="front_flat"),
            _det(bbox=[102, 101, 30, 30], confidence=0.79, view="back_flat"),
        ]
    )

    assert len(fused) == 2
    assert [detection["fused_group_size"] for detection in fused] == [1, 1]


def test_adjacent_elongated_boxes_are_not_over_suppressed():
    fused = fuse_same_view_proposals(
        [
            _det(
                bbox=[100, 100, 20, 220],
                confidence=0.75,
                class_name="crease_bend",
            ),
            _det(
                bbox=[135, 100, 20, 220],
                confidence=0.73,
                class_name="crease_bend",
                source="rfdetr",
                model_id="crease_bend_v3",
            ),
        ]
    )

    assert len(fused) == 2
    assert all(detection["class_name"] == "crease_bend" for detection in fused)


def test_contained_spine_ticks_do_not_merge_into_long_spine_box():
    fused = fuse_same_view_proposals(
        [
            _det(
                bbox=[40, 20, 20, 320],
                confidence=0.55,
                class_name="spine_stress",
            ),
            _det(
                bbox=[43, 45, 8, 18],
                confidence=0.82,
                class_name="spine_stress",
                source="rfdetr",
                model_id="spine_tick_v4",
            ),
            _det(
                bbox=[43, 270, 8, 18],
                confidence=0.80,
                class_name="spine_stress",
                source="rfdetr",
                model_id="spine_tick_v4",
            ),
        ]
    )

    assert len(fused) == 3
    assert sorted(detection["fused_group_size"] for detection in fused) == [1, 1, 1]


def test_same_class_fusion_does_not_chain_merge_through_middle_box():
    fused = fuse_same_view_proposals(
        [
            _det(bbox=[0, 0, 10, 10], confidence=0.80),
            _det(bbox=[2.5, 0, 10, 10], confidence=0.79, source="rfdetr"),
            _det(bbox=[5, 0, 10, 10], confidence=0.78, source="detector2"),
        ]
    )

    assert len(fused) == 2
    assert [detection["fused_group_size"] for detection in fused] == [2, 1]


def test_fusion_boost_never_lowers_high_confidence_detection():
    fused = fuse_same_view_proposals(
        [
            _det(bbox=[100, 100, 30, 30], confidence=0.93, source="yolo"),
            _det(bbox=[102, 101, 30, 30], confidence=0.40, source="rfdetr"),
        ]
    )

    assert len(fused) == 1
    assert fused[0]["confidence"] == 0.93


def test_elongated_line_separation_tolerance_scales_with_coordinates():
    base_left = [40.0, 100.0, 44.0, 500.0]
    base_right = [43.0, 100.0, 47.0, 500.0]
    native_left = [value * 2.0 for value in base_left]
    native_right = [value * 2.0 for value in base_right]

    assert _separate_elongated_defects(base_left, base_right, "spine_stress") is False
    assert _separate_elongated_defects(
        native_left,
        native_right,
        "spine_stress",
        resolution_scale=2.0,
    ) is False

    far_base_right = [50.0, 100.0, 54.0, 500.0]
    far_native_right = [value * 2.0 for value in far_base_right]

    assert _separate_elongated_defects(base_left, far_base_right, "spine_stress") is True
    assert _separate_elongated_defects(
        native_left,
        far_native_right,
        "spine_stress",
        resolution_scale=2.0,
    ) is True


def test_elongated_fusion_decisions_match_at_reference_and_doubled_resolution():
    def scaled_detection(detection: dict, scale: float) -> dict:
        return {
            **detection,
            "bbox": [value * scale for value in detection["bbox"]],
        }

    close_pair = [
        _det(bbox=[40.0, 100.0, 4.0, 400.0], confidence=0.82, source="yolo"),
        _det(bbox=[41.0, 100.0, 4.0, 400.0], confidence=0.80, source="rfdetr"),
    ]
    far_pair = [
        _det(bbox=[40.0, 100.0, 4.0, 400.0], confidence=0.82, source="yolo"),
        _det(bbox=[50.0, 100.0, 4.0, 400.0], confidence=0.80, source="rfdetr"),
    ]

    for detections, expected_group_sizes in ((close_pair, [2]), (far_pair, [1, 1])):
        reference = fuse_same_view_proposals(
            detections,
            image_width=800,
            image_height=1200,
        )
        doubled = fuse_same_view_proposals(
            [scaled_detection(detection, 2.0) for detection in detections],
            image_width=1600,
            image_height=2400,
        )

        assert [detection["fused_group_size"] for detection in reference] == expected_group_sizes
        assert [detection["fused_group_size"] for detection in doubled] == expected_group_sizes
        assert [detection["proposal_sources"] for detection in doubled] == [
            detection["proposal_sources"] for detection in reference
        ]


# --- WO-2026-07-29-A step 3b: containment-absorb post-pass ---


def test_nested_same_class_duplicate_is_absorbed():
    """A same-class box sitting almost entirely inside a bigger sibling is
    the duplicate Robert flagged; the grouping pass could never fuse it
    because the area-ratio guard vetoes exactly this geometry."""
    fused = fuse_same_view_proposals(
        [
            _det(bbox=[100, 100, 80, 80], confidence=0.70,
                 class_name="tear_chip", source="yolo"),
            _det(bbox=[110, 110, 20, 20], confidence=0.85,
                 class_name="tear_chip", source="rfdetr"),
        ]
    )
    assert len(fused) == 1
    keeper = fused[0]
    assert keeper["bbox"] == [100, 100, 80, 80]          # bbox NEVER grows
    assert keeper["confidence"] == 0.85                   # best evidence kept
    assert keeper["fused_group_size"] == 2
    assert len(keeper["absorbed_duplicates"]) == 1
    assert set(keeper["proposal_sources"]) == {"yolo", "rfdetr:"} or \
           len(keeper["proposal_sources"]) == 2
    assert keeper["fused_member_sources"] == ["rfdetr", "yolo"]
    assert keeper["fused_member_confidences"] == [0.85, 0.7]
    assert keeper["fused_member_detection_ids"] == ["rfdetr-0.85", "yolo-0.7"]
    assert keeper["pre_fusion_confidence"] == 0.85
    assert keeper["post_fusion_confidence"] == 0.85
    assert keeper["independent_corroboration"] is True


def test_same_source_absorption_rebuilds_complete_metadata_without_corroboration():
    detections = [
        _det(bbox=[100, 100, 80, 80], confidence=0.70,
             class_name="tear_chip", source="yolo"),
        _det(bbox=[101, 101, 80, 80], confidence=0.68,
             class_name="tear_chip", source="yolo"),
        _det(bbox=[110, 110, 20, 20], confidence=0.85,
             class_name="tear_chip", source="yolo"),
    ]

    forward = fuse_same_view_proposals(detections)
    reverse = fuse_same_view_proposals(list(reversed(detections)))

    assert len(forward) == len(reverse) == 1
    keeper = forward[0]
    assert keeper["bbox"] == pytest.approx([100.492754, 100.492754, 80.0, 80.0])
    assert keeper["proposal_sources"] == ["yolo"]
    assert keeper["proposal_source_count"] == 1
    assert keeper["fused_group_size"] == 3
    assert keeper["fused_member_sources"] == ["yolo", "yolo", "yolo"]
    assert keeper["fused_member_confidences"] == [0.85, 0.7, 0.68]
    assert keeper["fused_member_detection_ids"] == [
        "yolo-0.85",
        "yolo-0.7",
        "yolo-0.68",
    ]
    assert keeper["pre_fusion_confidence"] == 0.85
    assert keeper["post_fusion_confidence"] == 0.85
    assert keeper["confidence"] == 0.85
    assert keeper["independent_corroboration"] is False
    assert keeper["consensus_group_id"] == reverse[0]["consensus_group_id"]


def test_absorption_skips_diffuse_nested_regions():
    fused = fuse_same_view_proposals(
        [
            _det(bbox=[100, 100, 100, 100], confidence=0.62,
                 class_name="stain", source="yolo"),
            _det(bbox=[130, 130, 30, 30], confidence=0.80,
                 class_name="stain", source="rfdetr"),
        ]
    )
    assert len(fused) == 2


def test_absorption_respects_parallel_strip_separation():
    """Two parallel spine strips heavily overlapping in the long axis but
    offset in the minor axis are distinct defects, not duplicates."""
    fused = fuse_same_view_proposals(
        [
            _det(bbox=[40, 20, 10, 300], confidence=0.70,
                 class_name="edge_damage", source="yolo"),
            _det(bbox=[58, 20, 10, 300], confidence=0.72,
                 class_name="edge_damage", source="rfdetr"),
        ]
    )
    assert len(fused) == 2


def test_nested_strip_duplicate_absorbs_same_orientation():
    """A thin strip fully inside a wider same-orientation strip: IoU is too
    low for the grouping pass (0.25) and the area-ratio guard vetoes its
    overlap path, so only the absorb pass can remove it."""
    fused = fuse_same_view_proposals(
        [
            _det(bbox=[40, 20, 12, 300], confidence=0.70,
                 class_name="edge_damage", source="yolo"),
            _det(bbox=[42, 80, 6, 150], confidence=0.66,
                 class_name="edge_damage", source="rfdetr"),
        ]
    )
    assert len(fused) == 1
    assert fused[0]["bbox"] == [40, 20, 12, 300]


def test_edge_damage_maps_into_fusion_policy():
    from app.services.defect_class_relationships import (
        fusion_family_for_class,
        classes_can_fuse_for_proposal,
        class_consensus_credit,
    )
    assert fusion_family_for_class("edge_damage") == "elongated_structural"
    assert classes_can_fuse_for_proposal("edge_damage", "edge_damage")
    # transition-period consensus credit across the old names
    assert class_consensus_credit("edge_damage", "tear_chip") == 0.75
    assert class_consensus_credit("edge_damage", "spine_issue") == 0.75


def test_absorption_cannot_chain_grow():
    """Three staggered boxes: absorption deletes but never grows, so the
    middle box cannot bridge its neighbours into one giant region."""
    fused = fuse_same_view_proposals(
        [
            _det(bbox=[0, 0, 10, 10], confidence=0.80),
            _det(bbox=[2.5, 0, 10, 10], confidence=0.79, source="rfdetr"),
            _det(bbox=[5, 0, 10, 10], confidence=0.78, source="detector2"),
        ]
    )
    assert len(fused) == 2
