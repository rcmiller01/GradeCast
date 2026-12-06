from __future__ import annotations

from typing import Any

import pytest
from PIL import Image, ImageDraw

from app.models.premium import CoverFootprintEvidence, ViewSlot
from app.services.cover_footprint import (
    CoverFootprintService,
    aggregate_cover_footprint_metrics,
    apply_cover_footprint_gate,
    footprint_from_reference_alignment,
    merge_cover_footprint_stats,
    polygon_bbox_relation,
)


def _resolved_footprint() -> CoverFootprintEvidence:
    return CoverFootprintEvidence(
        state="resolved",
        source="explicit_polygon",
        polygon_xy=[[20.0, 20.0], [80.0, 20.0], [80.0, 80.0], [20.0, 80.0]],
        image_width=100,
        image_height=100,
    )


def test_polygon_bbox_relation_is_topological() -> None:
    footprint = _resolved_footprint()

    assert polygon_bbox_relation(footprint, [30.0, 30.0, 10.0, 10.0]) == "inside"
    assert polygon_bbox_relation(footprint, [15.0, 30.0, 10.0, 10.0]) == "boundary"
    assert polygon_bbox_relation(footprint, [1.0, 1.0, 10.0, 10.0]) == "outside"


def test_gate_ignores_confidence_and_preserves_boundary_boxes() -> None:
    detections = [
        {
            "detection_id": "outside-high",
            "class_name": "corner_wear",
            "bbox": [1.0, 1.0, 10.0, 10.0],
            "confidence": 0.999,
            "source": "yolo",
        },
        {
            "detection_id": "inside-low",
            "class_name": "corner_wear",
            "bbox": [30.0, 30.0, 10.0, 10.0],
            "confidence": 0.001,
            "source": "yolo",
        },
        {
            "detection_id": "edge-crossing",
            "class_name": "tear_chip",
            "bbox": [15.0, 45.0, 10.0, 10.0],
            "confidence": 0.2,
            "source": "rfdetr",
        },
    ]

    kept, stats = apply_cover_footprint_gate(
        detections,
        footprint=_resolved_footprint(),
    )

    assert [item["detection_id"] for item in kept] == [
        "inside-low",
        "edge-crossing",
    ]
    assert [item["cover_footprint_relation"] for item in kept] == [
        "inside",
        "boundary",
    ]
    assert stats.rejected == 1
    assert stats.rejected_proposals[0]["confidence"] == 0.999
    assert stats.rejected_proposals[0]["reason"] == "off_cover_geometry"


@pytest.mark.parametrize("source_key", ["source", "proposal_sources", "consensus_sources"])
def test_gold_and_human_sources_bypass_outside_rejection(source_key: str) -> None:
    value: Any = "gold_roi" if source_key == "source" else ["human_added"]
    detection = {
        "detection_id": "protected",
        "class_name": "corner_wear",
        "bbox": [1.0, 1.0, 10.0, 10.0],
        source_key: value,
    }

    kept, stats = apply_cover_footprint_gate(
        [detection],
        footprint=_resolved_footprint(),
    )

    assert len(kept) == 1
    assert kept[0]["cover_footprint_relation"] == "outside"
    assert kept[0]["cover_footprint_gate_bypassed"] is True
    assert stats.protected_bypass == 1
    assert stats.rejected == 0


def test_unresolved_footprint_fails_open() -> None:
    footprint = CoverFootprintEvidence(
        state="ambiguous",
        source="none",
        image_width=100,
        image_height=100,
    )
    kept, stats = apply_cover_footprint_gate(
        [{"bbox": [1.0, 1.0, 10.0, 10.0], "class_name": "corner_wear"}],
        footprint=footprint,
    )

    assert len(kept) == 1
    assert kept[0]["cover_footprint_relation"] == "unknown"
    assert stats.rejected == 0


def test_reference_homography_projects_clean_cover_rectangle() -> None:
    alignment = {
        "status": "homography",
        "clean_size": [100, 200],
        "homography_clean_to_scan": [
            [2.0, 0.0, 30.0],
            [0.0, 2.0, 40.0],
            [0.0, 0.0, 1.0],
        ],
        "homography_scan_to_clean": [
            [0.5, 0.0, -15.0],
            [0.0, 0.5, -20.0],
            [0.0, 0.0, 1.0],
        ],
    }

    footprint = footprint_from_reference_alignment(alignment, image_size=(300, 500))

    assert footprint.state == "resolved"
    assert footprint.source == "reference_homography"
    assert footprint.polygon_xy == [
        [30.0, 40.0],
        [230.0, 40.0],
        [230.0, 440.0],
        [30.0, 440.0],
    ]


def test_reference_homography_projects_cover_quad_inside_reference_frame() -> None:
    alignment = {
        "status": "homography",
        "clean_size": [100, 200],
        "homography_clean_to_scan": [
            [2.0, 0.0, 30.0],
            [0.0, 2.0, 40.0],
            [0.0, 0.0, 1.0],
        ],
        "homography_scan_to_clean": [
            [0.5, 0.0, -15.0],
            [0.0, 0.5, -20.0],
            [0.0, 0.0, 1.0],
        ],
    }

    footprint = footprint_from_reference_alignment(
        alignment,
        image_size=(300, 500),
        clean_cover_polygon=[
            [10.0, 20.0],
            [90.0, 20.0],
            [90.0, 180.0],
            [10.0, 180.0],
        ],
    )

    assert footprint.polygon_xy == [
        [50.0, 80.0],
        [210.0, 80.0],
        [210.0, 400.0],
        [50.0, 400.0],
    ]
    assert footprint.reason == (
        "validated_reference_homography:reference_cover_quadrilateral"
    )


class _FakeAligner:
    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result
        self.calls: list[tuple[str, str]] = []

    async def align_cover(self, scan_path: str, clean_path: str) -> dict[str, Any]:
        self.calls.append((scan_path, clean_path))
        return self.result


@pytest.mark.asyncio
async def test_resolver_prefers_reference_homography() -> None:
    aligner = _FakeAligner(
        {
            "status": "homography",
            "clean_size": [100, 100],
            "homography_clean_to_scan": [
                [0.6, 0.0, 20.0],
                [0.0, 0.6, 20.0],
                [0.0, 0.0, 1.0],
            ],
            "homography_scan_to_clean": [
                [1.6666667, 0.0, -33.333334],
                [0.0, 1.6666667, -33.333334],
                [0.0, 0.0, 1.0],
            ],
        }
    )
    service = CoverFootprintService(reference_aligner=aligner)

    footprint = await service.resolve(
        image=Image.new("RGB", (100, 100), "white"),
        image_path="scan.jpg",
        clean_reference_path="clean.jpg",
        view=ViewSlot.FRONT_FLAT,
    )

    assert footprint.state == "resolved"
    assert footprint.source == "reference_homography"
    assert aligner.calls == [("scan.jpg", "clean.jpg")]


@pytest.mark.asyncio
async def test_raw_cover_uses_dominant_outer_quadrilateral() -> None:
    image = Image.new("RGB", (200, 300), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 20, 180, 280), fill="black")

    footprint = await CoverFootprintService().resolve(
        image=image,
        image_path=None,
        view=ViewSlot.BACK_FLAT,
    )

    assert footprint.state == "resolved"
    assert footprint.source == "image_quadrilateral"
    assert polygon_bbox_relation(footprint, [1.0, 1.0, 8.0, 8.0]) == "outside"
    assert polygon_bbox_relation(footprint, [50.0, 50.0, 10.0, 10.0]) == "inside"


@pytest.mark.asyncio
async def test_slab_without_reference_or_book_window_fails_open() -> None:
    image = Image.new("RGB", (200, 300), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 10, 190, 290), fill="black")

    footprint = await CoverFootprintService().resolve(
        image=image,
        image_path=None,
        view=ViewSlot.FRONT_FLAT,
        is_slabbed=True,
    )

    assert footprint.state == "ambiguous"
    assert footprint.source == "none"
    assert footprint.polygon_xy == []
    assert "slab_book_window_unavailable" in (footprint.reason or "")


def test_stats_merge_and_aggregate_preserve_per_view_polygon() -> None:
    first_kept, first = apply_cover_footprint_gate(
        [{"bbox": [30.0, 30.0, 5.0, 5.0], "class_name": "stain"}],
        footprint=_resolved_footprint(),
    )
    assert first_kept
    _second_kept, second = apply_cover_footprint_gate(
        [{"bbox": [1.0, 1.0, 5.0, 5.0], "class_name": "corner_wear"}],
        footprint=_resolved_footprint(),
    )
    merged = merge_cover_footprint_stats(first.as_dict(), second)
    aggregate = aggregate_cover_footprint_metrics({"front_flat": merged})

    assert aggregate["totals"]["examined"] == 2
    assert aggregate["totals"]["rejected"] == 1
    assert aggregate["totals"]["relation_counts"] == {
        "inside": 1,
        "boundary": 0,
        "outside": 1,
        "unknown": 0,
    }
    assert aggregate["by_view"]["front_flat"]["footprint"]["polygon_xy"]


def test_book_window_polygon_scales_to_a_native_detector_image() -> None:
    from app.services.harness_pipeline import HarnessPipelineService

    polygon = HarnessPipelineService._explicit_cover_polygon(
        {
            "cover_footprint_polygon": [
                [0.0, 0.0],
                [1000.0, 0.0],
                [1000.0, 1500.0],
                [0.0, 1500.0],
            ],
            "cover_footprint_polygon_image_size": [1000, 1500],
        },
        detector_size=(2000, 3000),
    )

    assert polygon == [
        [0.0, 0.0],
        [2000.0, 0.0],
        [2000.0, 3000.0],
        [0.0, 3000.0],
    ]
    footprint = CoverFootprintEvidence(
        state="resolved",
        source="slab_book_window",
        polygon_xy=polygon or [],
        image_width=2000,
        image_height=3000,
    )
    assert polygon_bbox_relation(footprint, [1750.0, 2650.0, 80.0, 80.0]) == "inside"


@pytest.mark.asyncio
async def test_harness_filters_outside_box_before_crop_registration(monkeypatch) -> None:
    from app.services.harness_pipeline import HarnessPipelineService
    from app.services.proposal_sanity_filter import current_harness_sanity_filter_config

    class _Detector:
        async def detect(self, _image: Image.Image, _view: ViewSlot) -> list[dict[str, Any]]:
            return [
                {
                    "detection_id": "outside",
                    "class_name": "corner_wear",
                    "class_id": 1,
                    "bbox": [1.0, 1.0, 5.0, 5.0],
                    "confidence": 0.99,
                    "source": "yolo",
                },
                {
                    "detection_id": "inside",
                    "class_name": "corner_wear",
                    "class_id": 1,
                    "bbox": [30.0, 30.0, 5.0, 5.0],
                    "confidence": 0.99,
                    "source": "yolo",
                },
                {
                    "detection_id": "boundary",
                    "class_name": "tear_chip",
                    "class_id": 3,
                    "bbox": [15.0, 45.0, 10.0, 10.0],
                    "confidence": 0.99,
                    "source": "yolo",
                },
            ]

    service = HarnessPipelineService()
    service._proposal_detectors = {"yolo"}
    service._rfdetr_detectors = []
    service._detector = _Detector()
    service._proposal_geometry_snap_enabled = False
    service._proposal_sanity_filter_config = current_harness_sanity_filter_config(
        enabled=False
    )
    registered: list[str] = []

    def _record_crops(
        detections: list[dict[str, Any]],
        _image: Image.Image,
        _slot: ViewSlot,
    ) -> None:
        for detection in detections:
            registered.append(str(detection["detection_id"]))
            detection["crop_key"] = f"crop:{detection['detection_id']}"

    monkeypatch.setattr(service, "_refresh_detection_crops", _record_crops)
    metrics: dict[str, dict[str, Any]] = {}

    detections, warnings = await service._detect_view(
        Image.new("RGB", (100, 100), "white"),
        ViewSlot.FRONT_FLAT,
        cover_footprint=_resolved_footprint(),
        footprint_metrics_by_view=metrics,
    )

    assert warnings == []
    assert {item["detection_id"] for item in detections} == {"inside", "boundary"}
    assert all(item.get("crop_key") for item in detections)
    assert set(registered) == {"inside", "boundary"}
    assert metrics["front_flat"]["rejected"] == 1
