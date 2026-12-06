from __future__ import annotations

import asyncio
import json

import pytest
from PIL import Image

from app.harness.agents import (
    RFDETRDetectorAgent,
    YOLODetectorAgent,
    _record_detection_health,
)
from app.harness.lanes import ViewLaneOutcome
from app.models.premium import ViewSlot
from app.services import sahi_inference
from app.services.harness_pipeline import (
    HarnessDiagnosticRun,
    HarnessPipelineService,
    _HARNESS_DIAGNOSTIC_RUN_CONTEXT,
    _validate_detector_resolution_replay_snapshot,
)
from app.services.proposal_geometry import ProposalSnapResult


def test_harness_lowers_yolo_sahi_floor_to_lowest_class_threshold(monkeypatch):
    monkeypatch.setenv(
        "PREMIUM_PROPOSAL_CONF_THRESHOLDS",
        "default=0.18,water_damage=0.07,corner_wear=0.80",
    )

    service = HarnessPipelineService()

    assert service._detector._confidence_threshold == pytest.approx(0.07)


def test_weak_family_defaults_require_strong_confidence_before_review(monkeypatch):
    monkeypatch.delenv("PREMIUM_PROPOSAL_CONF_THRESHOLDS", raising=False)
    monkeypatch.delenv("PREMIUM_REVIEW_CANDIDATE_CONF_THRESHOLDS", raising=False)

    service = HarnessPipelineService()

    for class_name in ("water_damage", "detached_cover", "stain"):
        assert service._proposal_threshold_for_class(class_name) == pytest.approx(0.60)
        assert service._review_threshold_for_class(class_name) == pytest.approx(0.60)
        assert not service._passes_proposal_threshold(
            {"class_name": class_name, "confidence": 0.5999}
        )
        assert service._passes_proposal_threshold(
            {"class_name": class_name, "confidence": 0.60}
        )


def test_yolo_detector_passes_configured_floor_to_sahi(monkeypatch):
    captured = {}

    class FakeSAHIDetector:
        def __init__(self, model_path, config=None, **_kwargs):
            captured["model_path"] = model_path
            captured["config"] = config

    monkeypatch.setattr(sahi_inference, "SAHIDetector", FakeSAHIDetector)

    detector = YOLODetectorAgent(
        model_path="fake-model.pt",
        confidence_threshold=0.12,
    )
    detector._load_detector()

    assert captured["model_path"] == "fake-model.pt"
    assert captured["config"].confidence_threshold == pytest.approx(0.12)


def test_rfdetr_detector_skips_repeated_load_attempt_after_failure():
    detector = RFDETRDetectorAgent(
        model_path="/missing/rfdetr/checkpoint.pth",
        target_class_name="missing_piece",
        target_class_id=12,
    )
    detector._load_failed = True

    assert detector._load_model() is None


def test_detector_resolution_replay_contract_rejects_wrong_realized_scale(tmp_path):
    run = HarnessDiagnosticRun(
        run_id="resolution_replay",
        arm_id="target_2400",
        ledger_path=tmp_path / "target_2400.jsonl",
        expected_detector_target_long_side=2400,
        expected_detector_max_pixels=6_000_000,
        expected_detector_scale=0.6,
        capture_rfdetr_raw_predict=True,
    )
    snapshot = {
        "detector_target_long_side": 2400,
        "detector_max_pixels": 6_000_000,
        "detector_scale": 0.6,
        "detector_source_width": 4000,
        "detector_source_height": 3000,
        "detector_width": 2400,
        "detector_height": 1800,
    }

    _validate_detector_resolution_replay_snapshot(
        run,
        snapshot,
        view_name="front_flat",
    )
    with pytest.raises(ValueError, match="contract mismatch"):
        _validate_detector_resolution_replay_snapshot(
            run,
            {**snapshot, "detector_scale": 0.595238},
            view_name="front_flat",
        )
    with pytest.raises(ValueError, match="contract mismatch"):
        _validate_detector_resolution_replay_snapshot(
            run,
            {**snapshot, "detector_width": 4000, "detector_height": 3000},
            view_name="front_flat",
        )


def test_rfdetr_raw_capture_requires_complete_resolution_contract(tmp_path):
    with pytest.raises(ValueError, match="requires a detector resolution contract"):
        HarnessDiagnosticRun(
            run_id="resolution_replay",
            arm_id="target_2400",
            ledger_path=tmp_path / "target_2400.jsonl",
            capture_rfdetr_raw_predict=True,
        )


@pytest.mark.asyncio
async def test_rfdetr_diagnostic_capture_records_prefloor_predict_rows(monkeypatch):
    class FakeDetections:
        xyxy = [[10.0, 20.0, 30.0, 60.0], [50.0, 80.0, 90.0, 120.0]]
        confidence = [0.25, 0.75]

        def __len__(self):
            return len(self.confidence)

    detector = RFDETRDetectorAgent(
        model_path="fake.pth",
        target_class_name="water_damage",
        target_class_id=13,
        confidence_threshold=0.50,
        model_id="water_damage_v1",
    )
    thresholds = []

    monkeypatch.setattr(detector, "_load_model", lambda: object())

    def fake_predict(_model, _image, *, threshold=None):
        thresholds.append(threshold)
        return FakeDetections()

    monkeypatch.setattr(detector, "_predict_with_temp_file", fake_predict)
    image = Image.new("RGB", (200, 300), "white")

    kept, raw = await detector.detect_with_raw_predict(image, ViewSlot.FRONT_FLAT)

    assert thresholds == [0.0]
    assert [row["confidence"] for row in raw] == [0.25, 0.75]
    assert [row["confidence"] for row in kept] == [0.75]
    assert kept[0]["detection_id"] == raw[1]["detection_id"]
    assert detector.last_detection_health["raw_predict_count"] == 2

    ordinary = await detector.detect(image, ViewSlot.FRONT_FLAT)
    assert thresholds == [0.0, 0.50]
    assert [row["confidence"] for row in ordinary] == [0.75]
    assert detector.last_detection_health["raw_predict_count"] is None


@pytest.mark.asyncio
async def test_harness_writes_rfdetr_prefloor_rows_before_stage_fusion(
    monkeypatch,
    tmp_path,
):
    detector = RFDETRDetectorAgent(
        model_path="fake.pth",
        target_class_name="water_damage",
        target_class_id=13,
        confidence_threshold=0.50,
        model_id="water_damage_v1",
    )
    below = {
        "detection_id": "below",
        "class_name": "water_damage",
        "class_id": 13,
        "bbox": [10.0, 20.0, 30.0, 40.0],
        "confidence": 0.25,
        "source": "rfdetr",
        "view": "front_flat",
        "model_id": "water_damage_v1",
    }
    kept = {
        **below,
        "detection_id": "kept",
        "bbox": [80.0, 100.0, 40.0, 50.0],
        "confidence": 0.75,
    }

    async def fake_detect(_image, _slot):
        return [kept], [below, kept]

    monkeypatch.setattr(detector, "detect_with_raw_predict", fake_detect)
    service = HarnessPipelineService()
    service._proposal_detectors = {"rfdetr"}
    service._rfdetr_detectors = [detector]
    ledger = tmp_path / "proposal_stages.jsonl"
    run = HarnessDiagnosticRun(
        run_id="resolution_replay",
        arm_id="target_2400",
        ledger_path=ledger,
        expected_detector_target_long_side=2400,
        expected_detector_max_pixels=6_000_000,
        expected_detector_scale=0.6,
        capture_rfdetr_raw_predict=True,
    )
    token = _HARNESS_DIAGNOSTIC_RUN_CONTEXT.set(run)
    try:
        selected, _warnings = await service._detect_view(
            Image.new("RGB", (200, 300), "white"),
            ViewSlot.FRONT_FLAT,
        )
    finally:
        _HARNESS_DIAGNOSTIC_RUN_CONTEXT.reset(token)

    rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
    events = [row["event"] for row in rows]
    assert events[:3] == [
        "rfdetr_raw_predict_output",
        "rfdetr_raw_predict_output",
        "rfdetr_raw_predict_summary",
    ]
    assert events.index("rfdetr_raw_predict_summary") < events.index(
        "raw_proposal_lineage"
    )
    assert [row["detection_id"] for row in selected] == ["kept"]


@pytest.mark.asyncio
async def test_harness_records_partial_proposer_health_without_failing_a_healthy_empty_source():
    class FailedSpecialist:
        _model_id = "missing-piece-v1"
        last_detection_health = {"outcome": "failed", "error": "FileNotFoundError"}

        async def detect(self, _image, _slot):
            return []

    class HealthyEmptyYolo:
        last_detection_health = {"outcome": "empty", "proposal_count": 0}

        async def detect(self, _image, _slot):
            return []

    service = HarnessPipelineService()
    service._proposal_detectors = {"rfdetr", "yolo_sahi"}
    service._rfdetr_detectors = [FailedSpecialist()]
    service._detector = HealthyEmptyYolo()

    detections, _warnings = await service._detect_view(
        Image.new("RGB", (400, 600), "white"), ViewSlot.FRONT_FLAT
    )

    assert detections == []
    health = service._proposal_health_by_view["front_flat"]
    assert health["rfdetr:missing-piece-v1"] == {
        "attempted": True,
        "succeeded": False,
        "empty": False,
        "failed": True,
        "error": "FileNotFoundError",
        "proposal_count": 0,
    }
    assert health["yolo_sahi"]["empty"] is True
    assert service._unhealthy_required_proposal_views(["front_flat"]) == []


def test_harness_marks_a_required_view_unavailable_only_when_all_sources_fail():
    service = HarnessPipelineService()
    service._proposal_health_by_view = {
        "front_flat": {
            "rfdetr:corner-v1": {"failed": True},
            "yolo_sahi": {"failed": True},
        },
        "back_flat": {
            "rfdetr:corner-v1": {"failed": True},
            "yolo_sahi": {"empty": True},
        },
    }

    assert service._unhealthy_required_proposal_views(["front_flat", "back_flat"]) == [
        "front_flat"
    ]


@pytest.mark.asyncio
async def test_harness_fails_closed_when_every_configured_source_fails_for_required_view(
    tmp_path,
):
    class FailedSpecialist:
        _model_id = "broken-v1"
        last_detection_health = {"outcome": "failed", "error": "RuntimeError"}

        async def detect(self, _image, _slot):
            return []

    image_path = tmp_path / "front_flat.jpg"
    Image.new("RGB", (1000, 1000), "white").save(image_path, "JPEG")
    service = HarnessPipelineService()
    service._proposal_detectors = {"rfdetr"}
    service._rfdetr_detectors = [FailedSpecialist()]
    comic_id = "all-proposers-failed"
    session = service.get_or_create_session(comic_id)
    session["views"]["front_flat"] = {
        "path": str(image_path), "width": 1000, "height": 1000,
        "filename": image_path.name, "errors": [],
    }

    with pytest.raises(ValueError, match="No healthy configured proposal source.*front_flat"):
        await service.run_pipeline(comic_id)


@pytest.mark.asyncio
async def test_interleaved_pipeline_runs_keep_proposal_health_run_local(tmp_path):
    first_detector_started = asyncio.Event()
    allow_first_detector_to_finish = asyncio.Event()
    second_detector_finished = asyncio.Event()

    class InterleavedDetector:
        _model_id = "interleaved-specialist"

        async def detect(self, image, _slot):
            is_first = image.getpixel((0, 0)) == (255, 0, 0)
            if is_first:
                first_detector_started.set()
                await asyncio.wait_for(allow_first_detector_to_finish.wait(), timeout=2)
                _record_detection_health(
                    self, {"outcome": "failed", "error": "RuntimeError"}
                )
            else:
                await asyncio.wait_for(first_detector_started.wait(), timeout=2)
                _record_detection_health(self, {"outcome": "empty", "proposal_count": 0})
                second_detector_finished.set()
            return []

    first_path = tmp_path / "first.png"
    second_path = tmp_path / "second.png"
    Image.new("RGB", (1000, 1000), "red").save(first_path, "PNG")
    Image.new("RGB", (1000, 1000), "green").save(second_path, "PNG")
    service = HarnessPipelineService()
    service._proposal_detectors = {"rfdetr"}
    service._rfdetr_detectors = [InterleavedDetector()]
    for comic_id, image_path in (("interleaved-first", first_path), ("interleaved-second", second_path)):
        session = service.get_or_create_session(comic_id)
        session["views"]["front_flat"] = {
            "path": str(image_path),
            "width": 1000,
            "height": 1000,
            "filename": image_path.name,
            "errors": [],
        }

    first_run = asyncio.create_task(service.run_pipeline("interleaved-first"))
    await asyncio.wait_for(first_detector_started.wait(), timeout=2)
    second_result = await asyncio.wait_for(
        service.run_pipeline("interleaved-second"), timeout=5
    )
    assert second_detector_finished.is_set()
    allow_first_detector_to_finish.set()
    with pytest.raises(ValueError, match="No healthy configured proposal source.*front_flat"):
        await asyncio.wait_for(first_run, timeout=5)

    assert second_result.telemetry_snapshot["proposal_source_health_by_view"][
        "front_flat"
    ]["rfdetr:interleaved-specialist"]["empty"] is True


def test_harness_dedupe_uses_proposal_fusion_metadata():
    service = HarnessPipelineService()
    detections = [
        {
            "detection_id": "yolo-1",
            "bbox": [100.0, 100.0, 30.0, 30.0],
            "confidence": 0.42,
            "class_name": "spine_stress",
            "class_id": 0,
            "view": "front_flat",
            "source": "yolo",
        },
        {
            "detection_id": "rfdetr-1",
            "bbox": [102.0, 101.0, 30.0, 30.0],
            "confidence": 0.40,
            "class_name": "spine_stress",
            "class_id": 0,
            "view": "front_flat",
            "source": "rfdetr",
            "model_id": "spine_tick_v4",
        },
    ]

    fused = service._dedupe_detections(detections)

    assert len(fused) == 1
    assert fused[0]["source"] == "fused"
    assert fused[0]["proposal_sources"] == ["rfdetr:spine_tick_v4", "yolo"]
    assert fused[0]["consensus_sources"] == ["detector"]
    assert fused[0]["consensus_count"] == 1


def test_harness_applies_structural_geometry_snap_before_crop_refresh():
    class FakeSnapper:
        def snap(self, image, detection):
            return ProposalSnapResult(
                bbox=[104.0, 105.0, 28.0, 180.0],
                source="sam_box_prompt",
                reason="tight structural mask",
            )

    service = HarnessPipelineService()
    service._proposal_geometry_snapper = FakeSnapper()
    image = Image.new("RGB", (400, 600), "white")
    detections = [
        {
            "detection_id": "spine-1",
            "bbox": [100.0, 100.0, 32.0, 190.0],
            "confidence": 0.78,
            "class_name": "spine_stress",
            "class_id": 0,
            "view": "front_flat",
            "source": "yolo",
        }
    ]

    snapped = service._apply_structural_geometry_snaps(
        detections,
        image,
        ViewSlot.FRONT_FLAT,
    )
    service._refresh_detection_crops(snapped, image, ViewSlot.FRONT_FLAT)

    assert snapped[0]["bbox"] == [104.0, 105.0, 28.0, 180.0]
    assert snapped[0]["geometry_snap_applied"] is True
    assert snapped[0]["crop_key"]
    stats = service._geometry_snap_metrics_by_view["front_flat"]
    assert stats["attempted"] == 1
    assert stats["applied"] == 1
    assert stats["boxes_resized_after_snap"] == 1
    assert stats["requested"] is True
    assert stats["snapper_available"] is True
    assert stats["effective_enabled"] is True


def test_harness_geometry_snap_reports_requested_but_unavailable():
    service = HarnessPipelineService()
    service._proposal_geometry_snap_enabled = True
    service._proposal_geometry_snapper = None
    image = Image.new("RGB", (400, 600), "white")
    detections = [
        {
            "detection_id": "spine-1",
            "bbox": [100.0, 100.0, 32.0, 190.0],
            "confidence": 0.78,
            "class_name": "spine_stress",
            "class_id": 0,
            "view": "front_flat",
            "source": "yolo",
        }
    ]

    snapped = service._apply_structural_geometry_snaps(
        detections,
        image,
        ViewSlot.FRONT_FLAT,
    )

    assert snapped[0].get("geometry_snap_applied") is not True
    assert snapped[0]["geometry_snap_skip_reason"] == "snapper_unavailable"
    stats = service._geometry_snap_metrics_by_view["front_flat"]
    assert stats["enabled"] is True
    assert stats["requested"] is True
    assert stats["snapper_available"] is False
    assert stats["effective_enabled"] is False
    assert service._geometry_snap_effective_enabled() is False


def test_aggregate_geometry_totals_follow_effective_enabled():
    from app.services.harness_pipeline import _aggregate_geometry_snap_metrics

    aggregated = _aggregate_geometry_snap_metrics(
        {
            "front_flat": {
                "enabled": True,
                "eligible_structural": 1,
                "skipped_family": 0,
                "skipped_source": 0,
                "attempted": 0,
                "applied": 0,
                "rejected": 0,
                "no_result": 0,
                "boxes_resized_after_snap": 0,
                "requested": True,
                "snapper_available": False,
                "effective_enabled": False,
            }
        }
    )

    totals = aggregated["totals"]
    assert totals["requested"] is True
    assert totals["snapper_available"] is False
    assert totals["effective_enabled"] is False
    assert totals["enabled"] is False


def test_harness_refresh_crops_attaches_qwen_codex_reviewer_sheets(monkeypatch):
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_JUDGE_FLOW", "qwen_codex")

    service = HarnessPipelineService()
    image = Image.new("RGB", (400, 600), "white")
    detections = [
        {
            "detection_id": "surface-1",
            "bbox": [100.0, 120.0, 90.0, 70.0],
            "confidence": 0.86,
            "class_name": "surface_wear",
            "class_id": 6,
            "view": "front_flat",
            "source": "rfdetr",
        }
    ]

    service._refresh_detection_crops(detections, image, ViewSlot.FRONT_FLAT)

    detection = detections[0]
    base_crop = service._crop_service.get(detection["crop_key"])
    context_sheet = service._crop_service.get(detection["judge_context_crop_key"])
    zoom_sheet = service._crop_service.get(detection["judge_zoom_crop_key"])

    assert base_crop is not None
    assert context_sheet is not None
    assert zoom_sheet is not None
    assert context_sheet.key != base_crop.key
    assert zoom_sheet.key != base_crop.key
    assert context_sheet.image_width == 400
    assert context_sheet.image_height == 600
    assert zoom_sheet.image_width == 400
    assert zoom_sheet.image_height == 600
    assert context_sheet.crop_xyxy == [0.0, 0.0, 400.0, 600.0]
    assert zoom_sheet.crop_xyxy == base_crop.crop_xyxy
    # Packet identity hashes stamped at attach time match the artifacts'
    # pixel-level content hashes (replay verification contract).
    assert detection["vlm_packet_sha256_context"] == context_sheet.content_sha256()
    assert detection["vlm_packet_sha256_zoom"] == zoom_sheet.content_sha256()
    assert len(detection["vlm_packet_sha256_context"]) == 64
    assert detection["vlm_packet_sha256_context"] != detection["vlm_packet_sha256_zoom"]
    assert context_sheet.image.size != base_crop.image.size
    assert zoom_sheet.image.size != base_crop.image.size
    context_target_red_pixels = [
        (x, y)
        for y in range(690, min(1085, context_sheet.image.height))
        for x in range(800, min(1775, context_sheet.image.width))
        if (
            context_sheet.image.getpixel((x, y))[0] > 180
            and context_sheet.image.getpixel((x, y))[1] < 90
            and context_sheet.image.getpixel((x, y))[2] < 90
        )
    ]
    assert context_target_red_pixels
    red_pixels = [
        (x, y)
        for y in range(zoom_sheet.image.height)
        for x in range(min(560, zoom_sheet.image.width))
        if (
            zoom_sheet.image.getpixel((x, y))[0] > 180
            and zoom_sheet.image.getpixel((x, y))[1] < 90
            and zoom_sheet.image.getpixel((x, y))[2] < 90
        )
    ]
    assert red_pixels
    min_x = min(x for x, _y in red_pixels)
    min_y = min(y for _x, y in red_pixels)
    max_x = max(x for x, _y in red_pixels)
    max_y = max(y for _x, y in red_pixels)
    assert min_x > 35
    assert min_y > 70
    assert max_x < 540
    assert max_y < 575


def test_harness_refresh_crops_can_attach_compact_qwen_codex_reviewer_sheets(monkeypatch):
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_JUDGE_FLOW", "qwen_codex")
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_COMPACT_PACKET_IMAGES", "true")

    service = HarnessPipelineService()
    image = Image.new("RGB", (400, 600), "white")
    detections = [
        {
            "detection_id": "surface-compact-1",
            "bbox": [100.0, 120.0, 90.0, 70.0],
            "confidence": 0.86,
            "class_name": "surface_wear",
            "class_id": 6,
            "view": "front_flat",
            "source": "rfdetr",
        }
    ]

    service._refresh_detection_crops(detections, image, ViewSlot.FRONT_FLAT)

    detection = detections[0]
    context_sheet = service._crop_service.get(detection["judge_context_crop_key"])
    zoom_sheet = service._crop_service.get(detection["judge_zoom_crop_key"])

    assert context_sheet is not None
    assert zoom_sheet is not None
    assert context_sheet.image.size == (1350, 900)
    assert zoom_sheet.image.width <= 900
    assert zoom_sheet.image.height <= 520
    assert zoom_sheet.image.width < 1124
    assert zoom_sheet.image.height < 610
    assert any(
        context_sheet.image.getpixel((x, y))[0] > 150
        and context_sheet.image.getpixel((x, y))[1] < 130
        and context_sheet.image.getpixel((x, y))[2] < 130
        for y in range(context_sheet.image.height)
        for x in range(context_sheet.image.width)
    )
    assert any(
        zoom_sheet.image.getpixel((x, y))[0] > 150
        and zoom_sheet.image.getpixel((x, y))[1] < 130
        and zoom_sheet.image.getpixel((x, y))[2] < 130
        for y in range(zoom_sheet.image.height)
        for x in range(zoom_sheet.image.width)
    )


def test_harness_crease_zoom_sheet_uses_standard_layout_by_default(monkeypatch):
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_JUDGE_FLOW", "qwen_codex")

    service = HarnessPipelineService()
    image = Image.new("RGB", (400, 600), "white")
    detections = [
        {
            "detection_id": "crease-1",
            "bbox": [100.0, 120.0, 90.0, 70.0],
            "confidence": 0.86,
            "class_name": "crease_bend",
            "class_id": 2,
            "view": "front_flat",
            "source": "rfdetr",
        }
    ]

    service._refresh_detection_crops(detections, image, ViewSlot.FRONT_FLAT)

    zoom_sheet = service._crop_service.get(detections[0]["judge_zoom_crop_key"])

    assert zoom_sheet is not None
    assert zoom_sheet.image.size == (1124, 610)


def test_harness_crease_zoom_sheet_includes_reveal_panel(monkeypatch):
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_JUDGE_FLOW", "qwen_codex")
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_CREASE_REVEAL_PANEL", "true")

    service = HarnessPipelineService()
    image = Image.new("RGB", (400, 600), "white")
    detections = [
        {
            "detection_id": "crease-1",
            "bbox": [100.0, 120.0, 90.0, 70.0],
            "confidence": 0.86,
            "class_name": "crease_bend",
            "class_id": 2,
            "view": "front_flat",
            "source": "rfdetr",
        }
    ]

    service._refresh_detection_crops(detections, image, ViewSlot.FRONT_FLAT)

    zoom_sheet = service._crop_service.get(detections[0]["judge_zoom_crop_key"])

    assert zoom_sheet is not None
    assert zoom_sheet.image.size == (1672, 610)
    reveal_panel_red_pixels = [
        (x, y)
        for y in range(zoom_sheet.image.height)
        for x in range(1160, zoom_sheet.image.width)
        if (
            zoom_sheet.image.getpixel((x, y))[0] > 180
            and zoom_sheet.image.getpixel((x, y))[1] < 90
            and zoom_sheet.image.getpixel((x, y))[2] < 90
        )
    ]
    assert reveal_panel_red_pixels


def test_harness_attaches_qwen_codex_reference_comparator_sheet(monkeypatch, tmp_path):
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_JUDGE_FLOW", "qwen_codex")

    service = HarnessPipelineService()
    image = Image.new("RGB", (400, 600), "white")
    reference = Image.new("RGB", (400, 600), "white")
    reference_path = tmp_path / "clean_reference.jpg"
    reference.save(reference_path)
    detections = [
        {
            "detection_id": "corner-1",
            "bbox": [80.0, 90.0, 48.0, 42.0],
            "confidence": 0.86,
            "class_name": "corner_wear",
            "class_id": 1,
            "view": "front_flat",
            "source": "rfdetr",
        }
    ]

    service._refresh_detection_crops(detections, image, ViewSlot.FRONT_FLAT)
    service._attach_qwen_codex_reference_comparator_sheets(
        detections,
        image,
        ViewSlot.FRONT_FLAT,
        reference_path,
    )

    detection = detections[0]
    comparator = service._crop_service.get(detection["judge_reference_crop_key"])

    assert comparator is not None
    assert comparator.image_width == 400
    assert comparator.image_height == 600
    assert detection["clean_reference_comparator_available"] is True
    assert detection["clean_reference_path"] == str(reference_path)
    assert comparator.image.size == (1800, 1200)
    red_pixels = [
        (x, y)
        for y in range(comparator.image.height)
        for x in range(comparator.image.width)
        if (
            comparator.image.getpixel((x, y))[0] > 180
            and comparator.image.getpixel((x, y))[1] < 90
            and comparator.image.getpixel((x, y))[2] < 90
        )
    ]
    assert red_pixels


def test_harness_skips_reference_comparator_for_frame_touching_bbox(monkeypatch, tmp_path):
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_JUDGE_FLOW", "qwen_codex")

    service = HarnessPipelineService()
    image = Image.new("RGB", (400, 600), "white")
    reference = Image.new("RGB", (400, 600), "white")
    reference_path = tmp_path / "clean_reference.jpg"
    reference.save(reference_path)
    detections = [
        {
            "detection_id": "corner-1",
            "bbox": [0.0, 0.0, 48.0, 42.0],
            "confidence": 0.86,
            "class_name": "corner_wear",
            "class_id": 1,
            "view": "front_flat",
            "source": "rfdetr",
        }
    ]

    service._refresh_detection_crops(detections, image, ViewSlot.FRONT_FLAT)
    service._attach_qwen_codex_reference_comparator_sheets(
        detections,
        image,
        ViewSlot.FRONT_FLAT,
        reference_path,
    )

    detection = detections[0]

    assert "judge_reference_crop_key" not in detection
    assert detection["clean_reference_comparator_available"] is False
    assert "image frame" in detection["clean_reference_comparator_reason"]


def test_harness_reference_comparator_sheet_marks_stored_local_copy_provenance(monkeypatch, tmp_path):
    """WO-2026-07-09-E: when the resolved clean reference came from the D3
    stored local copy, the comparator sheet's clean_reference_source
    telemetry should say so instead of defaulting to
    'clean_reference_comparator'.
    """
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_JUDGE_FLOW", "qwen_codex")

    service = HarnessPipelineService()
    image = Image.new("RGB", (400, 600), "white")
    reference = Image.new("RGB", (400, 600), "white")
    reference_path = tmp_path / "clean_reference.jpg"
    reference.save(reference_path)
    detections = [
        {
            "detection_id": "corner-1",
            "bbox": [80.0, 90.0, 48.0, 42.0],
            "confidence": 0.86,
            "class_name": "corner_wear",
            "class_id": 1,
            "view": "front_flat",
            "source": "rfdetr",
        }
    ]

    service._refresh_detection_crops(detections, image, ViewSlot.FRONT_FLAT)
    service._attach_qwen_codex_reference_comparator_sheets(
        detections,
        image,
        ViewSlot.FRONT_FLAT,
        reference_path,
        clean_reference_source="stored_local_copy",
    )

    assert detections[0]["clean_reference_source"] == "stored_local_copy"


@pytest.mark.asyncio
async def test_harness_detect_view_applies_edge_border_sanity_filter_when_enabled(monkeypatch):
    monkeypatch.setenv("PREMIUM_ENABLE_EDGE_BORDER_SANITY_FILTER", "true")

    class FakeDetector:
        async def detect(self, image, slot):
            return [
                {
                    "detection_id": "corner-strip",
                    "bbox": [0.0, 5.0, 300.0, 30.0],
                    "confidence": 0.95,
                    "class_name": "corner_wear",
                    "class_id": 1,
                    "view": slot.value,
                    "source": "rfdetr",
                },
                {
                    "detection_id": "spine-good",
                    "bbox": [20.0, 120.0, 36.0, 300.0],
                    "confidence": 0.90,
                    "class_name": "spine_stress",
                    "class_id": 0,
                    "view": slot.value,
                    "source": "rfdetr",
                },
            ]

    service = HarnessPipelineService()
    service._proposal_detectors = {"rfdetr"}
    service._rfdetr_detectors = [FakeDetector()]
    image = Image.new("RGB", (1000, 1000), "white")

    selected, warnings = await service._detect_view(image, ViewSlot.FRONT_FLAT)

    assert warnings == []
    assert [item["detection_id"] for item in selected] == ["spine-good"]
    stats = service._proposal_sanity_metrics_by_view["front_flat"]
    assert stats["enabled"] is True
    assert stats["raw_detections"] == 2
    assert stats["kept_detections"] == 1
    assert stats["rejected_detections"] == 1
    assert stats["reason_counts"]["class_border_strip"] == 1


@pytest.mark.asyncio
async def test_harness_edge_border_sanity_keeps_tear_chip_border_strip(monkeypatch):
    monkeypatch.setenv("PREMIUM_ENABLE_EDGE_BORDER_SANITY_FILTER", "true")

    class FakeDetector:
        async def detect(self, image, slot):
            return [
                {
                    "detection_id": "tear-strip",
                    "bbox": [0.0, 5.0, 300.0, 30.0],
                    "confidence": 0.15,
                    "class_name": "tear_chip",
                    "class_id": 3,
                    "view": slot.value,
                    "source": "rfdetr",
                },
            ]

    service = HarnessPipelineService()
    service._proposal_detectors = {"rfdetr"}
    service._rfdetr_detectors = [FakeDetector()]
    image = Image.new("RGB", (1000, 1000), "white")

    selected, warnings = await service._detect_view(image, ViewSlot.FRONT_FLAT)

    assert warnings == []
    assert [item["detection_id"] for item in selected] == ["tear-strip"]
    stats = service._proposal_sanity_metrics_by_view["front_flat"]
    assert stats["raw_detections"] == 1
    assert stats["kept_detections"] == 1
    assert stats["rejected_detections"] == 0


@pytest.mark.asyncio
async def test_harness_records_edge_border_sanity_filter_telemetry(monkeypatch, tmp_path):
    monkeypatch.setenv("PREMIUM_ENABLE_EDGE_BORDER_SANITY_FILTER", "true")

    image_path = tmp_path / "front_angled.jpg"
    Image.new("RGB", (1000, 1000), "white").save(image_path, "JPEG")

    class FakeDetector:
        async def detect(self, image, slot):
            return [
                {
                    "detection_id": "corner-strip",
                    "bbox": [0.0, 5.0, 300.0, 30.0],
                    "confidence": 0.95,
                    "class_name": "corner_wear",
                    "class_id": 1,
                    "view": slot.value,
                    "source": "rfdetr",
                },
                {
                    "detection_id": "spine-good",
                    "bbox": [20.0, 120.0, 36.0, 300.0],
                    "confidence": 0.90,
                    "class_name": "spine_stress",
                    "class_id": 0,
                    "view": slot.value,
                    "source": "rfdetr",
                },
            ]

    async def fake_analyze_view(detections, **_kwargs):
        accepted = []
        for detection in detections:
            enriched = dict(detection)
            enriched["consensus_sources"] = list(
                detection.get("consensus_sources")
                or [detection.get("source", "detector")]
            )
            enriched["consensus_count"] = len(enriched["consensus_sources"])
            accepted.append(enriched)
        return ViewLaneOutcome(accepted_detections=accepted)

    service = HarnessPipelineService()
    service._proposal_detectors = {"rfdetr"}
    service._rfdetr_detectors = [FakeDetector()]
    monkeypatch.setattr(service._lane_runtime, "analyze_view", fake_analyze_view)

    comic_id = "edge-border-sanity-telemetry"
    session = service.get_or_create_session(comic_id)
    session["views"][ViewSlot.FRONT_ANGLED.value] = {
        "path": str(image_path),
        "width": 1000,
        "height": 1000,
        "filename": image_path.name,
        "errors": [],
    }

    result = await service.run_pipeline(comic_id)

    totals = result.telemetry_snapshot["proposal_sanity_filter"]["totals"]
    by_view = result.telemetry_snapshot["proposal_sanity_filter"]["by_view"]
    assert result.model_versions["edge_border_sanity_filter_enabled"] == "true"
    assert result.model_versions["proposal_sanity_filter_policy"] == "edge_border_sanity"
    assert result.telemetry_snapshot["proposal_sanity_rejected"] == 1
    assert totals["raw_detections"] == 2
    assert totals["kept_detections"] == 1
    assert totals["rejected_detections"] == 1
    assert totals["reason_counts"]["class_border_strip"] == 1
    assert by_view["front_angled"]["class_reason_counts"]["corner_wear"][
        "class_border_strip"
    ] == 1


def test_detector_only_grade_fallback_flag_is_named_opt_in(monkeypatch):
    from app.services.harness_pipeline import (
        eval_detector_only_grade_fallback_enabled,
    )

    monkeypatch.delenv("PREMIUM_EVAL_DETECTOR_ONLY_GRADE_FALLBACK", raising=False)
    assert eval_detector_only_grade_fallback_enabled() is False

    monkeypatch.setenv("PREMIUM_EVAL_DETECTOR_ONLY_GRADE_FALLBACK", "eval")
    assert eval_detector_only_grade_fallback_enabled() is True
    monkeypatch.setenv("PREMIUM_EVAL_DETECTOR_ONLY_GRADE_FALLBACK", "diagnostic")
    assert eval_detector_only_grade_fallback_enabled() is True
    monkeypatch.setenv("PREMIUM_EVAL_DETECTOR_ONLY_GRADE_FALLBACK", "false")
    assert eval_detector_only_grade_fallback_enabled() is False
    monkeypatch.setenv("PREMIUM_EVAL_DETECTOR_ONLY_GRADE_FALLBACK", "maybe")
    assert eval_detector_only_grade_fallback_enabled() is False
