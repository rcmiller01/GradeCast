from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.harness import agents as agents_mod
from app.harness.crop_service import CropService
from app.harness.lanes import FamilyLaneRuntime
from app.harness.schemas.enums import ExistenceStatus, FamilyBucket, TrustTier
from app.models.premium import SeverityLevel, ViewSlot
from app.services.auto_accept_calibration import AuditAutoAcceptCalibrator
from app.services.experience_memory import ExperienceMemoryStore, JudgeExperienceRecord
from app.services.premium_pipeline import build_defect_evidence


@pytest.fixture(autouse=True)
def _default_family_lane_test_provider(monkeypatch):
    monkeypatch.setattr(
        "app.harness.lanes.app_settings.PREMIUM_VLM_PROVIDER",
        "ollama",
    )
    monkeypatch.setenv("PREMIUM_SURFACE_WEAR_HUMAN_AUDIT_REQUIRED", "false")


def _image() -> Image.Image:
    return Image.new("RGB", (600, 900), (140, 140, 140))


def _detection(
    crop_key: str,
    class_name: str = "water_damage",
    confidence: float = 0.82,
) -> dict:
    return {
        "detection_id": "det-1",
        "class_name": class_name,
        "class_id": 13,
        "bbox": [40.0, 60.0, 160.0, 180.0],
        "confidence": confidence,
        "source": "yolo",
        "view": ViewSlot.FRONT_FLAT.value,
        "crop_key": crop_key,
    }


@pytest.mark.asyncio
async def test_openrouter_judge_vlm_receives_all_visual_crops(monkeypatch):
    captured = {}

    async def fake_openrouter_call(**kwargs):
        captured.update(kwargs)
        return '{"verdict":"reject","adjusted_confidence":0.1,"adjusted_severity":1,"corrected_class":"none","visual_evidence":"none","reason":"test"}'

    monkeypatch.setattr("app.harness.lanes._openrouter_call", fake_openrouter_call)

    crop_service = CropService()
    context_crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    zoom_crop = crop_service.register_image(
        Image.new("RGB", (320, 320), (180, 180, 180)),
        ViewSlot.FRONT_FLAT,
        image_width=600,
        image_height=900,
        crop_xyxy=context_crop.crop_xyxy,
        context_ratio=context_crop.context_ratio,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "openrouter"
    runtime._openrouter_api_key = "test-key"
    runtime._qwen_model = "qwen/test"
    runtime._judge_max_tokens = 120

    raw, parse_failures, model_used = await runtime._invoke_judge_vlm(
        detection=_detection(context_crop.key),
        crop=context_crop,
        prompt="Use image 1 and image 2.",
        visual_crops=[context_crop, zoom_crop],
    )

    assert '"verdict":"reject"' in raw
    assert parse_failures == {}
    assert model_used == "qwen/test"
    assert captured["image_b64"] == ""
    assert len(captured["image_b64s"]) == 2
    assert all(captured["image_b64s"])


def test_openrouter_primary_model_router_defaults_spine_to_grok(monkeypatch):
    monkeypatch.setattr(
        "app.harness.lanes.app_settings.PREMIUM_VLM_PROVIDER",
        "openrouter",
    )
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_PRIMARY_MODEL_ROUTER_ENABLED", "true")
    monkeypatch.delenv("PREMIUM_QWEN_CODEX_PRIMARY_MODEL_BY_CLASS", raising=False)

    runtime = FamilyLaneRuntime(CropService())
    runtime._qwen_model = "qwen/qwen3-vl-32b-instruct"

    spine_models = runtime._qwen_codex_primary_model_candidates({"class_name": "spine_issue"})
    folded_spine_models = runtime._qwen_codex_primary_model_candidates({"class_name": "spine_stress"})
    surface_models = runtime._qwen_codex_primary_model_candidates({"class_name": "surface_wear"})

    assert spine_models[:2] == ["x-ai/grok-4.3", "qwen/qwen3-vl-32b-instruct"]
    assert folded_spine_models[:2] == ["x-ai/grok-4.3", "qwen/qwen3-vl-32b-instruct"]
    assert surface_models[0] == "qwen/qwen3-vl-32b-instruct"


def test_writing_marking_review_guard_demotes_confirm_when_enabled(monkeypatch):
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_WRITING_MARKING_REVIEW_GUARD", "true")
    runtime = FamilyLaneRuntime(CropService())
    judge = {
        "verdict": "confirm",
        "reason": "model sees a non-print mark",
    }

    runtime._qwen_codex_apply_family_safety_guards(
        judge,
        {"class_name": "writing_marking"},
    )

    assert judge["verdict"] == "review_rebox_reclass"
    assert judge["review_recommended"] is True
    assert judge["qwen_codex_writing_marking_review_guard_enabled"] is True
    assert judge["qwen_codex_writing_marking_review_guard_applied"] is True
    assert judge["qwen_codex_writing_marking_review_guard_original_verdict"] == "confirm"
    assert "writing_marking_canary_false_accept_guard" in judge["review_reasons"]


@pytest.mark.asyncio
async def test_openrouter_primary_model_router_routes_spine_primary_call(monkeypatch):
    monkeypatch.setattr(
        "app.harness.lanes.app_settings.PREMIUM_VLM_PROVIDER",
        "openrouter",
    )
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_PRIMARY_MODEL_ROUTER_ENABLED", "true")
    monkeypatch.delenv("PREMIUM_QWEN_CODEX_PRIMARY_MODEL_BY_CLASS", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "spine_stress")
    context_crop = crop_service.get(detection["judge_context_crop_key"])
    zoom_crop = crop_service.get(detection["judge_zoom_crop_key"])
    runtime = FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "openrouter"
    runtime._openrouter_api_key = "test-key"
    runtime._qwen_model = "qwen/qwen3-vl-32b-instruct"
    runtime._qwen_fallback_models = []

    calls: list[dict] = []

    async def fake_openrouter_call(**kwargs):
        calls.append(kwargs)
        return json.dumps(
            {
                "verdict": "confirm",
                "adjusted_severity": 1,
                "adjusted_confidence": 0.88,
                "corrected_class": "same",
                "visual_evidence": "Grok sees a visible spine stress tick.",
            }
        )

    monkeypatch.setattr("app.harness.lanes._openrouter_call", fake_openrouter_call)

    judge = await runtime._judge_detection_single(
        detection,
        context_crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
        visual_pass="combined_primary",
        run_shadow_memory=False,
        visual_crops=[context_crop, zoom_crop],
        prompt_override="Return one JSON verdict.",
        compact_critic_prompt=True,
    )

    assert len(calls) == 1
    assert calls[0]["model"] == "x-ai/grok-4.3"
    assert judge["judge_model"] == "x-ai/grok-4.3"
    assert judge["qwen_codex_primary_model_router_class"] == "spine_issue"
    assert judge["qwen_codex_primary_model_router_default_model"] == "qwen/qwen3-vl-32b-instruct"
    assert judge["qwen_codex_primary_model_router_selected_model"] == "x-ai/grok-4.3"
    assert judge["qwen_codex_primary_model_router_model_used"] == "x-ai/grok-4.3"
    assert judge["qwen_codex_primary_model_router_routed"] is True


@pytest.mark.asyncio
async def test_openrouter_primary_model_router_falls_back_to_default_after_bad_json(monkeypatch):
    monkeypatch.setattr(
        "app.harness.lanes.app_settings.PREMIUM_VLM_PROVIDER",
        "openrouter",
    )
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_PRIMARY_MODEL_ROUTER_ENABLED", "true")
    monkeypatch.delenv("PREMIUM_QWEN_CODEX_PRIMARY_MODEL_BY_CLASS", raising=False)

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "openrouter"
    runtime._openrouter_api_key = "test-key"
    runtime._qwen_model = "qwen/qwen3-vl-32b-instruct"
    runtime._qwen_fallback_models = []

    calls: list[str] = []

    async def fake_openrouter_call(**kwargs):
        calls.append(kwargs["model"])
        if kwargs["model"] == "x-ai/grok-4.3":
            return "not json"
        return '{"verdict":"reject","adjusted_confidence":0.1,"adjusted_severity":1,"corrected_class":"none","visual_evidence":"none","reason":"test"}'

    monkeypatch.setattr("app.harness.lanes._openrouter_call", fake_openrouter_call)

    raw, parse_failures, model_used = await runtime._invoke_judge_vlm(
        detection=_detection(crop.key, class_name="spine_issue"),
        crop=crop,
        prompt="Return one JSON verdict.",
    )

    assert calls == [
        "x-ai/grok-4.3",
        "x-ai/grok-4.3",
        "x-ai/grok-4.3",
        "qwen/qwen3-vl-32b-instruct",
    ]
    assert '"verdict":"reject"' in raw
    assert parse_failures == {"x-ai/grok-4.3": 3}
    assert model_used == "qwen/qwen3-vl-32b-instruct"


def _detection_with_qwen_codex_sheets(
    crop_service: CropService,
    class_name: str,
    confidence: float = 0.86,
) -> dict:
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    context_sheet = crop_service.register_image(
        Image.new("RGB", (420, 520), (118, 118, 118)),
        ViewSlot.FRONT_FLAT,
        image_width=600,
        image_height=900,
        crop_xyxy=[0.0, 0.0, 600.0, 900.0],
    )
    zoom_sheet = crop_service.register_image(
        Image.new("RGB", (320, 320), (176, 176, 176)),
        ViewSlot.FRONT_FLAT,
        image_width=600,
        image_height=900,
        crop_xyxy=crop.crop_xyxy,
        context_ratio=crop.context_ratio,
    )
    detection = _detection(crop.key, class_name=class_name, confidence=confidence)
    detection["judge_context_crop_key"] = context_sheet.key
    detection["judge_zoom_crop_key"] = zoom_sheet.key
    return detection


def test_openrouter_retry_after_parses_seconds_and_http_dates(monkeypatch):
    monkeypatch.setenv("PREMIUM_OPENROUTER_RETRY_AFTER_MAX_DELAY_SEC", "10")
    now = datetime(2026, 6, 30, 12, 0, tzinfo=timezone.utc)
    retry_at = now + timedelta(seconds=4)

    assert agents_mod._openrouter_retry_after_seconds({"Retry-After": "2"}, now=now.timestamp()) == 2
    assert agents_mod._openrouter_retry_after_seconds(
        {"Retry-After": format_datetime(retry_at, usegmt=True)},
        now=now.timestamp(),
    ) == 4
    assert agents_mod._openrouter_retry_after_seconds(
        {"Retry-After": "99"},
        now=now.timestamp(),
    ) == 10
    assert agents_mod._openrouter_retry_after_seconds({"Retry-After": "not-a-date"}) is None


@pytest.mark.asyncio
async def test_family_lane_candidate_progress_writes_completed_rows(monkeypatch, tmp_path):
    progress_path = tmp_path / "candidate_progress.jsonl"
    monkeypatch.setenv("PREMIUM_CANDIDATE_PROGRESS_JSONL", str(progress_path))

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    detection = _detection(crop.key, class_name="corner_wear", confidence=0.82)
    runtime = FamilyLaneRuntime(crop_service)
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock(
        return_value={
            "verdict": "confirm",
            "adjusted_confidence": 0.90,
            "adjusted_severity": 1,
            "reason": "Physical corner wear visible.",
            "visual_evidence": "Rounded paper corner with fiber softening.",
            "latency_ms": 12.3,
            "judge_call_count": 1,
            "judge_role": "cloud_vlm",
            "judge_role_label": "cloud-vlm",
            "judge_stage": "second_pass",
            "judge_timing_by_role": {"cloud_vlm": 12.3},
            "judge_calls_by_role": {"cloud_vlm": 1},
            "judge_timing": {
                "schema_version": "judge_timing.v1",
                "total_ms": 12.3,
                "total_calls": 1,
                "by_role": {"cloud_vlm": 12.3},
                "calls_by_role": {"cloud_vlm": 1},
                "passes": [
                    {
                        "pass": "cloud_vlm_context_second_pass",
                        "role": "cloud_vlm",
                        "latency_ms": 12.3,
                        "call_count": 1,
                    }
                ],
            },
            "visual_packet_paths": {"context": str(tmp_path / "context.jpg")},
        }
    )

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="progress-cover",
        max_judge_calls=1,
    )

    assert len(outcome.accepted_detections) == 1
    rows = [json.loads(line) for line in progress_path.read_text().splitlines()]
    events = [row["event"] for row in rows]
    assert events == [
        "view_started",
        "candidate_started",
        "candidate_completed",
        "view_completed",
    ]
    completed = rows[2]
    assert completed["detection_id"] == "det-1"
    assert completed["status"] == "accepted"
    assert completed["vlm_verdict"] == "confirm"
    assert completed["judge_role"] == "cloud_vlm"


@pytest.mark.asyncio
async def test_parallel_family_lanes_overlap_and_preserve_output_order(monkeypatch, tmp_path):
    progress_path = tmp_path / "candidate_progress.jsonl"
    monkeypatch.setenv("PREMIUM_CANDIDATE_PROGRESS_JSONL", str(progress_path))
    monkeypatch.setenv("PREMIUM_VLM_PARALLEL_LANES_ENABLED", "true")
    monkeypatch.setenv("PREMIUM_VLM_MAX_PARALLEL_QWEN", "2")
    monkeypatch.setenv("PREMIUM_VLM_MAX_PARALLEL_HIGH_HIT", "1")
    monkeypatch.setenv("PREMIUM_VLM_MAX_PARALLEL_DEFAULT", "1")
    monkeypatch.setenv("PREMIUM_VLM_MAX_PARALLEL_RARE", "1")

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    high_1 = _detection(crop.key, class_name="tear_chip", confidence=0.82)
    high_1["detection_id"] = "det-high-1"
    rare = _detection(crop.key, class_name="water_damage", confidence=0.83)
    rare["detection_id"] = "det-rare"
    high_2 = _detection(crop.key, class_name="spine_stress", confidence=0.84)
    high_2["detection_id"] = "det-high-2"

    runtime = FamilyLaneRuntime(crop_service)
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    active = 0
    max_active = 0
    active_high_hit = 0
    max_active_high_hit = 0

    async def fake_judge(detection, *_args, **_kwargs):
        nonlocal active, max_active, active_high_hit, max_active_high_hit
        is_high_hit = detection["class_name"] in {"tear_chip", "spine_stress"}
        active += 1
        max_active = max(max_active, active)
        if is_high_hit:
            active_high_hit += 1
            max_active_high_hit = max(max_active_high_hit, active_high_hit)
        try:
            await asyncio.sleep(0.03 if is_high_hit else 0.01)
            return {
                "verdict": "confirm",
                "adjusted_confidence": 0.90,
                "adjusted_severity": 1,
                "reason": "Physical defect visible.",
                "visual_evidence": "Visible physical evidence.",
                "latency_ms": 10.0,
                "judge_call_count": 1,
                "judge_calls_by_role": {"local_vlm": 1},
                "judge_timing_by_role": {"local_vlm": 10.0},
            }
        finally:
            if is_high_hit:
                active_high_hit -= 1
            active -= 1

    runtime._judge_detection = fake_judge

    outcome = await runtime.analyze_view(
        detections=[high_1, rare, high_2],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="parallel-lanes-cover",
        max_judge_calls=3,
    )

    assert max_active == 2
    assert max_active_high_hit == 1
    assert [item["detection_id"] for item in outcome.accepted_detections] == [
        "det-high-1",
        "det-rare",
        "det-high-2",
    ]
    rows = [json.loads(line) for line in progress_path.read_text().splitlines()]
    completed = [row for row in rows if row.get("event") == "candidate_completed"]
    assert {row["vlm_lane"] for row in completed} == {"high_hit", "rare"}
    task_files = sorted((tmp_path / "candidate_tasks").glob("*.json"))
    assert len(task_files) == 3


@pytest.mark.asyncio
async def test_pre_vlm_duplicate_compactor_skips_noncanonical_judge(monkeypatch, tmp_path):
    progress_path = tmp_path / "candidate_progress.jsonl"
    monkeypatch.setenv("PREMIUM_CANDIDATE_PROGRESS_JSONL", str(progress_path))
    monkeypatch.setenv("PREMIUM_PRE_VLM_DUPLICATE_COMPACTOR", "true")

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    lower_conf = _detection(crop.key, class_name="crease_bend", confidence=0.82)
    lower_conf["detection_id"] = "det-low"
    lower_conf["bbox"] = [40.0, 60.0, 160.0, 180.0]
    higher_conf = _detection(crop.key, class_name="crease_bend", confidence=0.91)
    higher_conf["detection_id"] = "det-high"
    higher_conf["bbox"] = [42.0, 62.0, 160.0, 180.0]

    runtime = FamilyLaneRuntime(crop_service)
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock(
        return_value={
            "verdict": "confirm",
            "adjusted_confidence": 0.93,
            "adjusted_severity": 1,
            "reason": "Physical crease visible.",
            "visual_evidence": "Visible crease line.",
            "latency_ms": 10.0,
            "judge_call_count": 1,
            "judge_calls_by_role": {"local_vlm": 1},
            "judge_timing_by_role": {"local_vlm": 10.0},
        }
    )

    outcome = await runtime.analyze_view(
        detections=[lower_conf, higher_conf],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="duplicate-compactor-cover",
    )

    assert runtime._judge_detection.await_count == 1
    assert [item["detection_id"] for item in outcome.accepted_detections] == ["det-high"]
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["detection_id"] == "det-low"
    assert review["vlm_merged_duplicate"] is True
    assert review.get("vlm_rejected") is not True
    assert review["duplicate_action"] == "merged_duplicate"
    assert review["duplicate_route"] == "merged_duplicate"
    assert review["vlm_prejudge_filter_reason"] == "same_view_duplicate_compactor"

    completed = [
        json.loads(line)
        for line in progress_path.read_text().splitlines()
        if json.loads(line).get("event") == "candidate_completed"
    ]
    by_id = {row["detection_id"]: row for row in completed}
    assert by_id["det-low"]["status"] == "merged_duplicate"
    assert by_id["det-low"]["should_judge"] is False
    assert by_id["det-low"]["judge_call_count"] == 0
    assert by_id["det-low"]["duplicate_action"] == "merged_duplicate"
    assert by_id["det-low"]["duplicate_route"] == "merged_duplicate"
    assert by_id["det-low"]["prejudge_filter_reason"] == "same_view_duplicate_compactor"
    assert by_id["det-high"]["status"] == "accepted"


@pytest.mark.asyncio
async def test_pre_vlm_duplicate_compactor_holds_water_damage_cluster_member(
    monkeypatch,
    tmp_path,
):
    progress_path = tmp_path / "candidate_progress.jsonl"
    monkeypatch.setenv("PREMIUM_CANDIDATE_PROGRESS_JSONL", str(progress_path))
    monkeypatch.setenv("PREMIUM_PRE_VLM_DUPLICATE_COMPACTOR", "true")

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    lower_conf = _detection(crop.key, class_name="water_damage", confidence=0.61)
    lower_conf["detection_id"] = "water-low"
    lower_conf["bbox"] = [40.0, 60.0, 160.0, 180.0]
    higher_conf = _detection(crop.key, class_name="water_damage", confidence=0.88)
    higher_conf["detection_id"] = "water-high"
    higher_conf["bbox"] = [42.0, 62.0, 160.0, 180.0]

    runtime = FamilyLaneRuntime(crop_service)
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock(
        return_value={
            "verdict": "confirm",
            "adjusted_confidence": 0.90,
            "adjusted_severity": 2,
            "reason": "Water tide line visible.",
            "visual_evidence": "Irregular tide line crosses the cover.",
            "latency_ms": 10.0,
            "judge_call_count": 1,
            "judge_calls_by_role": {"local_vlm": 1},
            "judge_timing_by_role": {"local_vlm": 10.0},
        }
    )

    outcome = await runtime.analyze_view(
        detections=[lower_conf, higher_conf],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="protected-duplicate-cover",
    )

    assert runtime._judge_detection.await_count == 1
    assert [item["detection_id"] for item in outcome.accepted_detections] == ["water-high"]
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["detection_id"] == "water-low"
    assert review["duplicate_action"] == "cluster_member_held"
    assert review["duplicate_route"] == "special_inspection_required"
    assert review["duplicate_route_reason"] == "protected_family_duplicate_cluster"
    assert review["cluster_member_held"] is True
    assert review["special_inspection_required"] is True
    assert review["vlm_prejudge_human_audit_required"] is True
    assert review.get("vlm_rejected") is not True

    completed = [
        json.loads(line)
        for line in progress_path.read_text().splitlines()
        if json.loads(line).get("event") == "candidate_completed"
    ]
    by_id = {row["detection_id"]: row for row in completed}
    assert by_id["water-low"]["status"] == "human_audit_required"
    assert by_id["water-low"]["should_judge"] is False
    assert by_id["water-low"]["duplicate_action"] == "cluster_member_held"
    assert by_id["water-low"]["duplicate_route"] == "special_inspection_required"
    assert by_id["water-low"]["special_inspection_required"] is True

    view_completed = [
        json.loads(line)
        for line in progress_path.read_text().splitlines()
        if json.loads(line).get("event") == "view_completed"
    ][0]
    assert view_completed["duplicate_route_summary"]["special_inspection_required"] == 1
    assert view_completed["duplicate_route_summary"]["protected_family_cluster"] == 1


@pytest.mark.asyncio
async def test_pre_vlm_duplicate_compactor_holds_edge_sensitive_corner_cluster_member(
    monkeypatch,
):
    monkeypatch.setenv("PREMIUM_PRE_VLM_DUPLICATE_COMPACTOR", "true")

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [2.0, 820.0, 48.0, 58.0],
        ViewSlot.FRONT_FLAT,
    )
    lower_conf = _detection(crop.key, class_name="corner_wear", confidence=0.70)
    lower_conf["detection_id"] = "corner-low"
    lower_conf["bbox"] = [2.0, 820.0, 48.0, 58.0]
    higher_conf = _detection(crop.key, class_name="corner_wear", confidence=0.92)
    higher_conf["detection_id"] = "corner-high"
    higher_conf["bbox"] = [4.0, 822.0, 48.0, 58.0]

    runtime = FamilyLaneRuntime(crop_service)
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock(
        return_value={
            "verdict": "confirm",
            "adjusted_confidence": 0.94,
            "adjusted_severity": 1,
            "reason": "Corner wear visible.",
            "visual_evidence": "Rounded lower-left corner.",
            "latency_ms": 8.0,
            "judge_call_count": 1,
        }
    )

    outcome = await runtime.analyze_view(
        detections=[lower_conf, higher_conf],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="edge-duplicate-cover",
    )

    assert runtime._judge_detection.await_count == 1
    assert [item["detection_id"] for item in outcome.accepted_detections] == ["corner-high"]
    review = outcome.review_detections[0]
    assert review["detection_id"] == "corner-low"
    assert review["duplicate_action"] == "cluster_member_held"
    assert review["duplicate_route"] == "special_inspection_required"
    assert review["duplicate_route_reason"] == "edge_sensitive_duplicate_cluster"
    assert review["edge_sensitive_cluster"] is True
    assert review["vlm_prejudge_human_audit_required"] is True
    assert review.get("vlm_rejected") is not True


@pytest.mark.asyncio
async def test_pre_vlm_duplicate_compactor_holds_tear_chip_edge_cluster_member(
    monkeypatch,
):
    monkeypatch.setenv("PREMIUM_PRE_VLM_DUPLICATE_COMPACTOR", "true")

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [0.0, 820.0, 42.0, 48.0],
        ViewSlot.FRONT_FLAT,
    )
    lower_conf = _detection(crop.key, class_name="tear_chip", confidence=0.72)
    lower_conf["detection_id"] = "tear-low"
    lower_conf["bbox"] = [0.0, 820.0, 42.0, 48.0]
    higher_conf = _detection(crop.key, class_name="tear_chip", confidence=0.91)
    higher_conf["detection_id"] = "tear-high"
    higher_conf["bbox"] = [1.0, 821.0, 42.0, 48.0]

    runtime = FamilyLaneRuntime(crop_service)
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock(
        return_value={
            "verdict": "confirm",
            "adjusted_confidence": 0.93,
            "adjusted_severity": 1,
            "reason": "Small edge chip visible.",
            "visual_evidence": "Tiny missing paper at lower-left edge.",
            "latency_ms": 8.0,
            "judge_call_count": 1,
        }
    )

    outcome = await runtime.analyze_view(
        detections=[lower_conf, higher_conf],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="tear-edge-duplicate-cover",
    )

    assert runtime._judge_detection.await_count == 1
    assert [item["detection_id"] for item in outcome.accepted_detections] == ["tear-high"]
    review = outcome.review_detections[0]
    assert review["detection_id"] == "tear-low"
    assert review["duplicate_action"] == "cluster_member_held"
    assert review["duplicate_route"] == "special_inspection_required"
    assert review["duplicate_route_reason"] == "protected_family_duplicate_cluster"
    assert review["protected_family_cluster"] is True
    assert review["edge_sensitive_cluster"] is True
    assert review["vlm_prejudge_human_audit_required"] is True


@pytest.mark.asyncio
async def test_tear_chip_pre_vlm_prefilter_holds_single_source_interior_candidate(monkeypatch):
    monkeypatch.setenv("PREMIUM_TEAR_CHIP_PRE_VLM_PREFILTER", "true")

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [260.0, 400.0, 60.0, 60.0],
        ViewSlot.FRONT_FLAT,
    )
    detection = _detection(crop.key, class_name="tear_chip", confidence=0.92)
    detection["bbox"] = [260.0, 400.0, 60.0, 60.0]

    runtime = FamilyLaneRuntime(crop_service)
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock()

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="tear-prefilter-cover",
    )

    runtime._judge_detection.assert_not_called()
    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_required_missing"] is True
    assert review["vlm_prejudge_filter_action"] == "hold_for_human_qa"
    assert review["vlm_prejudge_filter_reason"] == "tear_chip_not_near_cover_edge"


@pytest.mark.asyncio
async def test_learned_pruning_observes_low_confidence_tear_chip_without_holding(
    monkeypatch,
):
    monkeypatch.setenv("PREMIUM_PRE_VLM_LEARNED_PRUNING", "active")

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [4.0, 360.0, 42.0, 24.0],
        ViewSlot.FRONT_FLAT,
    )
    detection = _detection(crop.key, class_name="tear_chip", confidence=0.28)
    detection["bbox"] = [4.0, 360.0, 42.0, 24.0]
    detection["source"] = "rfdetr"
    detection["consensus_sources"] = ["rfdetr"]

    runtime = FamilyLaneRuntime(crop_service)
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock(
        return_value={
            "verdict": "confirm",
            "adjusted_confidence": 0.88,
            "adjusted_severity": 1,
            "reason": "Small edge tear visible.",
            "visual_evidence": "Edge paper loss visible.",
            "latency_ms": 10.0,
            "judge_call_count": 1,
            "judge_calls_by_role": {"local_vlm": 1},
            "judge_timing_by_role": {"local_vlm": 10.0},
        }
    )

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="learned-pruning-cover",
    )

    runtime._judge_detection.assert_called_once()
    assert len(outcome.accepted_detections) == 1
    accepted = outcome.accepted_detections[0]
    assert accepted["learned_pruning_active_allowed"] is False
    assert (
        accepted["learned_pruning_observed_reason"]
        == "learned_low_yield_tear_chip_single_source_lt040"
    )
    assert accepted.get("vlm_prejudge_filter_action") in (None, "")


@pytest.mark.asyncio
async def test_learned_pruning_defers_low_yield_yolo_spine_stress(monkeypatch):
    monkeypatch.setenv("PREMIUM_PRE_VLM_LEARNED_PRUNING", "active")

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [12.0, 250.0, 34.0, 120.0],
        ViewSlot.FRONT_FLAT,
    )
    detection = _detection(crop.key, class_name="spine_stress", confidence=0.52)
    detection["bbox"] = [12.0, 250.0, 34.0, 120.0]
    detection["source"] = "yolo"
    detection["consensus_sources"] = ["yolo"]

    runtime = FamilyLaneRuntime(crop_service)
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock()

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="learned-pruning-spine-cover",
    )

    runtime._judge_detection.assert_not_called()
    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["learned_pruning_active_allowed"] is True
    assert review.get("vlm_prejudge_human_audit_required") in (None, False)
    assert review["vlm_prejudge_filter_action"] == "defer_low_yield"
    assert review["vlm_low_yield_deferred"] is True
    assert (
        review["vlm_prejudge_filter_reason"]
        == "learned_low_yield_spine_stress_yolo_single_040_069"
    )


@pytest.mark.asyncio
async def test_high_impact_missing_policy_marks_water_damage_for_human_qa(monkeypatch):
    monkeypatch.setenv("PREMIUM_HIGH_IMPACT_MISSING_QA_ENABLED", "true")
    monkeypatch.setenv("PREMIUM_HIGH_IMPACT_MISSING_QA_CLASSES", "water_damage,staple_issue")

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    detection = _detection(crop.key, class_name="water_damage", confidence=0.82)

    runtime = FamilyLaneRuntime(crop_service)
    runtime._describe_agent.describe = AsyncMock(return_value=None)
    runtime._judge_detection = AsyncMock()

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="high-impact-missing-cover",
        max_judge_calls=0,
    )

    runtime._judge_detection.assert_not_called()
    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_required_missing"] is True
    assert review["vlm_high_impact_missing_human_audit_required"] is True
    assert "water_damage_class_specific_evidence_required" in review["vlm_review_reasons"]


def test_family_lane_candidate_progress_persists_visual_packet_images(monkeypatch, tmp_path):
    progress_path = tmp_path / "candidate_progress.jsonl"
    monkeypatch.setenv("PREMIUM_CANDIDATE_PROGRESS_JSONL", str(progress_path))

    crop_service = CropService()
    context_packet = crop_service.register_image(
        Image.new("RGB", (48, 48), (32, 64, 96)),
        ViewSlot.FRONT_FLAT,
        image_width=600,
        image_height=900,
    )
    runtime = FamilyLaneRuntime(crop_service)

    paths = runtime._persist_candidate_visual_packets(
        detection={"detection_id": "det/1", "class_name": "corner_wear"},
        visual_packet_artifacts={"context": context_packet},
    )

    assert set(paths) == {"context"}
    assert paths["context"].endswith(".jpg")
    assert (tmp_path / "visual_packets").is_dir()
    assert Image.open(paths["context"]).size == (48, 48)


@pytest.mark.asyncio
async def test_family_lane_candidate_progress_resume_skips_completed_judge(monkeypatch, tmp_path):
    progress_path = tmp_path / "candidate_progress.jsonl"
    monkeypatch.setenv("PREMIUM_CANDIDATE_PROGRESS_JSONL", str(progress_path))

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    detection = _detection(crop.key, class_name="corner_wear", confidence=0.82)
    first_runtime = FamilyLaneRuntime(crop_service)
    first_runtime._describe_agent.describe = AsyncMock(return_value=None)
    first_runtime._judge_detection = AsyncMock(
        return_value={
            "verdict": "confirm",
            "adjusted_confidence": 0.90,
            "adjusted_severity": 1,
            "reason": "Physical corner wear visible.",
            "visual_evidence": "Rounded paper corner with fiber softening.",
            "latency_ms": 12.3,
            "judge_call_count": 1,
        }
    )
    await first_runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="batch-smoke:20260701_171336:01:progress-cover:front_flat:front_flat",
        max_judge_calls=1,
    )

    monkeypatch.setenv("PREMIUM_CANDIDATE_PROGRESS_RESUME", "true")
    resume_runtime = FamilyLaneRuntime(crop_service)
    resume_runtime._describe_agent.describe = AsyncMock(side_effect=AssertionError("describe should not run"))
    resume_runtime._judge_detection = AsyncMock(side_effect=AssertionError("judge should not run"))

    outcome = await resume_runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="batch-smoke:20260701_180000:01:progress-cover:front_flat:front_flat",
        max_judge_calls=1,
    )

    assert len(outcome.accepted_detections) == 1
    assert outcome.vlm_calls == 1
    resume_runtime._judge_detection.assert_not_awaited()
    rows = [json.loads(line) for line in progress_path.read_text().splitlines()]
    assert rows[-2]["event"] == "candidate_resumed"
    assert rows[-2]["detection_id"] == "det-1"


@pytest.mark.asyncio
async def test_qwen_codex_parallel_primary_passes_overlap_when_enabled(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)
    # A local .env loaded by app.main in an earlier test can switch to one primary pass.
    monkeypatch.delenv("PREMIUM_QWEN_CODEX_SINGLE_PRIMARY_PASS", raising=False)
    monkeypatch.delenv("PREMIUM_JUDGE_SINGLE_CALL", raising=False)
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_PARALLEL_PRIMARY_PASSES", "true")

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "surface_wear")
    crop = crop_service.get(detection["crop_key"])
    runtime = FamilyLaneRuntime(crop_service)

    active = 0
    max_active = 0
    visual_passes: list[str] = []

    async def fake_judge_detection_single(
        _detection,
        _crop,
        _describe_result,
        _view_slot=None,
        *,
        visual_pass="single",
        **_kwargs,
    ):
        nonlocal active, max_active
        visual_passes.append(visual_pass)
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.01)
        active -= 1
        return {
            "verdict": "confirm",
            "adjusted_confidence": 0.86,
            "adjusted_severity": 1,
            "visual_evidence": f"{visual_pass} physical abrasion cue",
            "reason": f"{visual_pass} pass confirmed",
            "latency_ms": 10.0,
            "judge_visual_pass": visual_pass,
            "judge_call_count": 1,
        }

    runtime._judge_detection_single = fake_judge_detection_single

    final = await runtime._judge_detection_qwen_codex(
        detection,
        crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
    )

    assert max_active == 2
    assert set(visual_passes) == {"context", "zoom"}
    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "context_zoom_agreement"


@pytest.mark.asyncio
async def test_qwen_codex_single_primary_pass_uses_both_packets_when_enabled(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_SINGLE_PRIMARY_PASS", "true")

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "surface_wear")
    crop = crop_service.get(detection["crop_key"])
    runtime = FamilyLaneRuntime(crop_service)

    calls: list[dict] = []

    async def fake_judge_detection_single(
        _detection,
        _crop,
        _describe_result,
        _view_slot=None,
        *,
        visual_pass="single",
        visual_crops=None,
        prompt_override="",
        compact_critic_prompt=False,
        **_kwargs,
    ):
        calls.append(
            {
                "visual_pass": visual_pass,
                "visual_crop_keys": [visual_crop.key for visual_crop in (visual_crops or [])],
                "prompt_override": prompt_override,
                "compact_critic_prompt": compact_critic_prompt,
            }
        )
        return {
            "verdict": "confirm",
            "adjusted_confidence": 0.86,
            "adjusted_severity": 1,
            "visual_evidence": "combined pass sees physical surface abrasion in context and zoom",
            "reason": "combined pass confirmed",
            "latency_ms": 10.0,
            "judge_visual_pass": visual_pass,
            "judge_call_count": 1,
        }

    runtime._judge_detection_single = fake_judge_detection_single

    final = await runtime._judge_detection_qwen_codex(
        detection,
        crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
    )

    assert len(calls) == 1
    assert calls[0]["visual_pass"] == "combined_primary"
    assert calls[0]["visual_crop_keys"] == [
        detection["judge_context_crop_key"],
        detection["judge_zoom_crop_key"],
    ]
    assert "Image 1 is the context-first sheet" in calls[0]["prompt_override"]
    assert calls[0]["compact_critic_prompt"] is True
    assert final["verdict"] == "confirm"
    assert final["judge_call_count"] == 1
    assert final["qwen_codex_single_primary_pass"] is True
    assert final["single_primary_verdict"] == "confirm"
    assert final["final_judge_source"] == "single_primary"
    assert not final.get("zoom_verdict")


@pytest.mark.asyncio
async def test_qwen_codex_single_primary_pass_attaches_exemplar_cards(monkeypatch, tmp_path):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_SINGLE_PRIMARY_PASS", "true")
    monkeypatch.setenv("PREMIUM_JUDGE_EXEMPLAR_CARDS_PER_CLASS", "2")

    cards_dir = tmp_path / "cards"
    cards_dir.mkdir()
    card_paths = []
    for index, color in enumerate(((220, 110, 110), (110, 160, 220), (120, 220, 150)), start=1):
        card_path = cards_dir / f"card-{index}.jpg"
        Image.new("RGB", (240, 120), color).save(card_path)
        card_paths.append(card_path)
    manifest_path = tmp_path / "selected_pairs_manifest.jsonl"
    manifest_path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "truth_class": "surface_wear",
                        "pair_id": "surface-card-1",
                        "cue_text": "Real wear interrupts print; impostor is printed texture.",
                        "card_path": str(card_paths[0]),
                    }
                ),
                json.dumps(
                    {
                        "truth_class": "surface_wear",
                        "pair_id": "surface-card-2",
                        "cue_text": "Real scuffing sits on top of ink.",
                        "card_path": str(card_paths[1]),
                    }
                ),
                json.dumps(
                    {
                        "truth_class": "surface_wear",
                        "pair_id": "surface-card-3",
                        "cue_text": "The cap should exclude this third card.",
                        "card_path": str(card_paths[2]),
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PREMIUM_JUDGE_EXEMPLAR_CARDS_MANIFEST", str(manifest_path))

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "surface_wear")
    crop = crop_service.get(detection["crop_key"])
    runtime = FamilyLaneRuntime(crop_service)

    calls: list[dict] = []

    async def fake_judge_detection_single(
        _detection,
        _crop,
        _describe_result,
        _view_slot=None,
        *,
        visual_pass="single",
        visual_crops=None,
        prompt_override="",
        **_kwargs,
    ):
        calls.append(
            {
                "visual_pass": visual_pass,
                "visual_crop_keys": [visual_crop.key for visual_crop in (visual_crops or [])],
                "visual_crop_sizes": [visual_crop.image.size for visual_crop in (visual_crops or [])],
                "prompt_override": prompt_override,
            }
        )
        return {
            "verdict": "confirm",
            "adjusted_confidence": 0.86,
            "adjusted_severity": 1,
            "visual_evidence": "combined pass sees physical surface abrasion in context and zoom",
            "reason": "combined pass confirmed",
            "latency_ms": 10.0,
            "judge_visual_pass": visual_pass,
            "judge_call_count": 1,
        }

    runtime._judge_detection_single = fake_judge_detection_single

    final = await runtime._judge_detection_qwen_codex(
        detection,
        crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
    )

    assert len(calls) == 1
    assert calls[0]["visual_pass"] == "combined_primary"
    assert calls[0]["visual_crop_keys"][:2] == [
        detection["judge_context_crop_key"],
        detection["judge_zoom_crop_key"],
    ]
    assert len(calls[0]["visual_crop_keys"]) == 4
    assert calls[0]["visual_crop_sizes"][2:] == [(240, 120), (240, 120)]
    assert "Image 3 is advisory exemplar card surface-card-1" in calls[0]["prompt_override"]
    assert "Image 4 is advisory exemplar card surface-card-2" in calls[0]["prompt_override"]
    assert "surface-card-3" not in calls[0]["prompt_override"]
    assert final["qwen_codex_exemplar_cards_enabled"] is True
    assert final["qwen_codex_exemplar_card_count"] == 2
    assert final["qwen_codex_exemplar_pair_ids"] == ["surface-card-1", "surface-card-2"]


def test_qwen_codex_combined_primary_prompt_is_recall_aware(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    runtime = FamilyLaneRuntime(crop_service)
    detection = _detection_with_qwen_codex_sheets(crop_service, "corner_wear")

    prompt = runtime._qwen_codex_compact_combined_primary_prompt(
        detection=detection,
        active_memory=None,
    )

    assert "This first pass should be recall-aware" in prompt
    assert "do not require dramatic damage" in prompt
    assert "slightly mislocalized" in prompt
    assert "use review_rebox_reclass" in prompt
    assert "Reject blunting or rounding visible only under zoom" in prompt
    assert "crease line through it, fraying, layer separation" in prompt


def test_qwen_codex_combined_primary_prompt_has_spine_issue_geometry_hint(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    runtime = FamilyLaneRuntime(crop_service)
    detection = _detection_with_qwen_codex_sheets(crop_service, "spine_issue")

    prompt = runtime._qwen_codex_compact_combined_primary_prompt(
        detection=detection,
        active_memory=None,
    )

    assert "spine geometry or continuity defects" in prompt
    assert "spine split, roll, fray" in prompt
    assert "Reject normal visible staples" in prompt


@pytest.mark.asyncio
async def test_lmstudio_provider_invokes_raw_chat_with_multiple_images(monkeypatch):
    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "surface_wear")
    context_crop = crop_service.get(detection["judge_context_crop_key"])
    zoom_crop = crop_service.get(detection["judge_zoom_crop_key"])
    runtime = FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "lmstudio"
    runtime._qwen_model = "fake-lmstudio-qwen"
    runtime._qwen_fallback_models = []
    runtime._lmstudio_base_url = "http://lmstudio.test"
    runtime._judge_json_repair_retries = 0

    calls: list[dict] = []

    async def fake_lmstudio_call(**kwargs):
        calls.append(kwargs)
        return json.dumps(
            {
                "verdict": "confirm",
                "adjusted_severity": 1,
                "adjusted_confidence": 0.87,
                "corrected_class": "same",
                "visual_evidence": "raw LM Studio sees physical abrasion in both packets",
            }
        )

    monkeypatch.setattr("app.harness.lanes._lmstudio_call", fake_lmstudio_call)

    judge = await runtime._judge_detection_single(
        detection,
        context_crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
        visual_pass="combined_primary",
        run_shadow_memory=False,
        visual_crops=[context_crop, zoom_crop],
        prompt_override="Return one JSON verdict.",
        compact_critic_prompt=True,
    )

    assert len(calls) == 1
    assert calls[0]["base_url"] == "http://lmstudio.test"
    assert calls[0]["model"] == "fake-lmstudio-qwen"
    assert len(calls[0]["image_b64s"]) == 2
    assert calls[0]["json_schema"]["properties"]["verdict"]["enum"] == [
        "confirm",
        "reject",
        "review_rebox_reclass",
        "uncertain",
    ]
    assert detection["vlm_model_used"] == "fake-lmstudio-qwen"
    assert judge["verdict"] == "confirm"
    assert judge["judge_visual_pass"] == "combined_primary"


@pytest.mark.asyncio
async def test_openrouter_provider_sends_context_and_zoom_images(monkeypatch):
    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "surface_wear")
    context_crop = crop_service.get(detection["judge_context_crop_key"])
    zoom_crop = crop_service.get(detection["judge_zoom_crop_key"])
    runtime = FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "openrouter"
    runtime._openrouter_api_key = "test-key"
    runtime._qwen_model = "fake-openrouter-qwen"
    runtime._qwen_fallback_models = []

    calls: list[dict] = []

    async def fake_openrouter_call(**kwargs):
        calls.append(kwargs)
        return json.dumps(
            {
                "verdict": "confirm",
                "adjusted_severity": 1,
                "adjusted_confidence": 0.87,
                "corrected_class": "same",
                "visual_evidence": "OpenRouter sees physical abrasion in both packets",
            }
        )

    monkeypatch.setattr("app.harness.lanes._openrouter_call", fake_openrouter_call)

    judge = await runtime._judge_detection_single(
        detection,
        context_crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
        visual_pass="combined_primary",
        run_shadow_memory=False,
        visual_crops=[context_crop, zoom_crop],
        prompt_override="Return one JSON verdict.",
        compact_critic_prompt=True,
    )

    assert len(calls) == 1
    assert calls[0]["model"] == "fake-openrouter-qwen"
    assert calls[0]["image_b64"] == ""
    assert len(calls[0]["image_b64s"]) == 2
    assert judge["verdict"] == "confirm"
    assert judge["judge_visual_pass"] == "combined_primary"


@pytest.mark.asyncio
async def test_openrouter_provider_defaults_to_primary_crop_without_visual_crops(monkeypatch):
    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "surface_wear")
    context_crop = crop_service.get(detection["judge_context_crop_key"])
    runtime = FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "openrouter"
    runtime._openrouter_api_key = "test-key"
    runtime._qwen_model = "fake-openrouter-qwen"
    runtime._qwen_fallback_models = []

    calls: list[dict] = []

    async def fake_openrouter_call(**kwargs):
        calls.append(kwargs)
        return json.dumps(
            {
                "verdict": "reject",
                "adjusted_severity": 1,
                "adjusted_confidence": 0.2,
                "corrected_class": "none",
                "visual_evidence": "printed texture only",
            }
        )

    monkeypatch.setattr("app.harness.lanes._openrouter_call", fake_openrouter_call)

    judge = await runtime._judge_detection_single(
        detection,
        context_crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
        run_shadow_memory=False,
    )

    assert len(calls) == 1
    assert len(calls[0]["image_b64s"]) == 1
    assert judge["verdict"] == "reject"


@pytest.mark.asyncio
async def test_qwen_codex_single_primary_kimi_policy_calls_on_nonconfirm(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "surface_wear")
    crop = crop_service.get(detection["crop_key"])
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_single_primary_pass = True
    runtime._qwen_codex_second_pass_provider = "kimi"
    runtime._qwen_codex_kimi_second_pass_policy = "qwen_nonconfirm"

    qwen_passes: list[str] = []
    kimi_calls: list[tuple[str, str, str]] = []

    async def fake_judge_detection_single(
        _detection,
        _crop,
        _describe_result,
        _view_slot=None,
        *,
        visual_pass="single",
        **_kwargs,
    ):
        qwen_passes.append(visual_pass)
        return {
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "adjusted_severity": 1,
            "visual_evidence": "Qwen raw primary does not see physical surface wear",
            "reason": "Qwen rejected the candidate",
            "latency_ms": 10.0,
            "judge_visual_pass": visual_pass,
            "judge_call_count": 1,
        }

    async def fake_kimi_second_pass(
        *,
        detection,
        context_crop,
        zoom_crop,
        context_judge,
    ):
        kimi_calls.append((context_crop.key, zoom_crop.key, context_judge["verdict"]))
        return {
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "adjusted_severity": 1,
            "visual_evidence": "Kimi also sees printed texture rather than damage",
            "reason": "Kimi rejected the candidate",
            "latency_ms": 4.0,
            "judge_visual_pass": "kimi_context_second_pass",
            "judge_call_count": 1,
            "qwen_codex_second_pass_provider": "kimi",
            "qwen_codex_second_pass_role": "cloud_vlm",
            "qwen_codex_second_pass_label": "cloud-vlm",
            "qwen_codex_second_pass_model": "kimi-k2.7-code:cloud",
        }

    runtime._judge_detection_single = fake_judge_detection_single
    runtime._judge_detection_kimi_context_second_pass = fake_kimi_second_pass

    final = await runtime._judge_detection_qwen_codex(
        detection,
        crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
    )

    assert qwen_passes == ["combined_primary"]
    assert kimi_calls == [
        (
            detection["judge_context_crop_key"],
            detection["judge_zoom_crop_key"],
            "reject",
        )
    ]
    assert final["verdict"] == "reject"
    assert final["judge_call_count"] == 2
    assert final["qwen_codex_single_primary_pass"] is True
    assert final["qwen_codex_second_pass_provider"] == "kimi"
    assert final["qwen_codex_second_pass_role"] == "cloud_vlm"
    assert final["qwen_codex_second_pass_label"] == "cloud-vlm"
    assert final["judge_timing_by_role"] == {"cloud_vlm": 4.0, "local_vlm": 10.0}
    assert final["judge_calls_by_role"] == {"cloud_vlm": 1, "local_vlm": 1}
    assert final["context_verdict"] == "reject"
    assert final["zoom_verdict"] == "reject"


def test_product_latency_profile_defaults_to_selective_gemini(monkeypatch):
    monkeypatch.setattr(
        "app.harness.lanes.app_settings.PREMIUM_VLM_PROVIDER",
        "lmstudio",
    )
    monkeypatch.setenv("PREMIUM_PIPELINE_PROFILE", "product_latency_guarded")
    monkeypatch.delenv("PREMIUM_QWEN_CODEX_KIMI_SECOND_PASS_POLICY", raising=False)

    runtime = FamilyLaneRuntime(CropService())

    assert runtime._qwen_codex_kimi_second_pass_policy == "qwen_nonconfirm"


def test_qwen235b_profile_defaults_to_gemini_rare_defect_verifier(monkeypatch):
    monkeypatch.setattr(
        "app.harness.lanes.app_settings.PREMIUM_VLM_PROVIDER",
        "openrouter",
    )
    monkeypatch.setenv("PREMIUM_PIPELINE_PROFILE", "qwen235b_sonnet_guarded")
    monkeypatch.delenv("PREMIUM_QWEN_CODEX_KIMI_SECOND_PASS_POLICY", raising=False)

    runtime = FamilyLaneRuntime(CropService())

    assert runtime._qwen_codex_kimi_second_pass_policy == "rare_defect_verifier"


@pytest.mark.asyncio
async def test_product_latency_profile_skips_gemini_after_qwen_confirm(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_QWEN_CODEX_KIMI_SECOND_PASS_POLICY", raising=False)
    monkeypatch.setattr(
        "app.harness.lanes.app_settings.PREMIUM_VLM_PROVIDER",
        "lmstudio",
    )
    monkeypatch.setenv("PREMIUM_PIPELINE_PROFILE", "product_latency_guarded")
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_SINGLE_PRIMARY_PASS", "true")
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_SECOND_PASS_PROVIDER", "kimi")

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "corner_wear")
    crop = crop_service.get(detection["crop_key"])
    runtime = FamilyLaneRuntime(crop_service)

    qwen_passes: list[str] = []

    async def fake_judge_detection_single(
        _detection,
        _crop,
        _describe_result,
        _view_slot=None,
        *,
        visual_pass="single",
        **_kwargs,
    ):
        qwen_passes.append(visual_pass)
        return {
            "verdict": "confirm",
            "adjusted_confidence": 0.88,
            "adjusted_severity": 1,
            "visual_evidence": "Qwen sees physical corner rounding.",
            "reason": "Qwen confirmed physical wear.",
            "latency_ms": 10.0,
            "judge_visual_pass": visual_pass,
            "judge_call_count": 1,
        }

    runtime._judge_detection_single = fake_judge_detection_single
    runtime._judge_detection_kimi_context_second_pass = AsyncMock()

    final = await runtime._judge_detection_qwen_codex(
        detection,
        crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
    )

    assert qwen_passes == ["combined_primary"]
    runtime._judge_detection_kimi_context_second_pass.assert_not_called()
    assert final["verdict"] == "confirm"
    assert final["pipeline_profile"] == "product_latency_guarded"
    assert final["qwen_codex_second_pass_policy"] == "qwen_nonconfirm"
    assert final["qwen_codex_second_pass_skipped"] is True
    assert (
        final["qwen_codex_second_pass_skip_reason"]
        == "policy_qwen_nonconfirm_primary_physical"
    )
    assert final["judge_call_count"] == 1
    assert final["judge_calls_by_role"] == {"local_vlm": 1}


@pytest.mark.asyncio
async def test_qwen235b_rare_defect_verifier_calls_gemini_for_rare_family(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "tape")
    crop = crop_service.get(detection["crop_key"])
    runtime = FamilyLaneRuntime(crop_service)
    runtime._pipeline_profile = "qwen235b_sonnet_guarded"
    runtime._qwen_codex_single_primary_pass = True
    runtime._qwen_codex_second_pass_provider = "kimi"
    runtime._qwen_codex_kimi_second_pass_policy = "rare_defect_verifier"

    qwen_passes: list[str] = []
    gemini_calls: list[str] = []

    async def fake_judge_detection_single(
        _detection,
        _crop,
        _describe_result,
        _view_slot=None,
        *,
        visual_pass="single",
        **_kwargs,
    ):
        qwen_passes.append(visual_pass)
        return {
            "verdict": "confirm",
            "adjusted_confidence": 0.82,
            "adjusted_severity": 1,
            "visual_evidence": "Qwen sees possible tape residue at the spine.",
            "reason": "Qwen confirmed a rare-family cue.",
            "latency_ms": 10.0,
            "judge_visual_pass": visual_pass,
            "judge_call_count": 1,
        }

    async def fake_gemini_second_pass(
        *,
        detection,
        context_crop,
        zoom_crop,
        context_judge,
    ):
        gemini_calls.append(detection["class_name"])
        return {
            "verdict": "confirm",
            "adjusted_confidence": 0.80,
            "adjusted_severity": 1,
            "visual_evidence": "Gemini verifies tape-like residue crossing the spine.",
            "reason": "Rare verifier confirmed the physical cue.",
            "latency_ms": 4.0,
            "judge_visual_pass": "cloud_vlm_context_second_pass",
            "judge_call_count": 1,
            "qwen_codex_second_pass_provider": "kimi",
            "qwen_codex_second_pass_role": "cloud_vlm",
            "qwen_codex_second_pass_label": "cloud-vlm",
            "qwen_codex_second_pass_model": "google/gemini-3.1-pro-preview",
            "qwen_codex_second_pass_backend": "openrouter",
        }

    runtime._judge_detection_single = fake_judge_detection_single
    runtime._judge_detection_kimi_context_second_pass = fake_gemini_second_pass

    final = await runtime._judge_detection_qwen_codex(
        detection,
        crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
    )

    assert qwen_passes == ["combined_primary"]
    assert gemini_calls == ["tape"]
    assert final["verdict"] == "confirm"
    assert final["qwen_codex_second_pass_policy"] == "rare_defect_verifier"
    assert final["qwen_codex_second_pass_route"] == "rare_defect_verifier"
    assert final["qwen_codex_second_pass_provider"] == "kimi"
    assert final["judge_call_count"] == 2


@pytest.mark.asyncio
async def test_qwen235b_rare_defect_verifier_skips_non_rare_family(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "corner_wear")
    crop = crop_service.get(detection["crop_key"])
    runtime = FamilyLaneRuntime(crop_service)
    runtime._pipeline_profile = "qwen235b_sonnet_guarded"
    runtime._qwen_codex_single_primary_pass = True
    runtime._qwen_codex_second_pass_provider = "kimi"
    runtime._qwen_codex_kimi_second_pass_policy = "rare_defect_verifier"

    async def fake_judge_detection_single(
        _detection,
        _crop,
        _describe_result,
        _view_slot=None,
        *,
        visual_pass="single",
        **_kwargs,
    ):
        return {
            "verdict": "confirm",
            "adjusted_confidence": 0.90,
            "adjusted_severity": 1,
            "visual_evidence": "Qwen sees corner wear.",
            "reason": "Qwen confirmed common-family wear.",
            "latency_ms": 10.0,
            "judge_visual_pass": visual_pass,
            "judge_call_count": 1,
        }

    runtime._judge_detection_single = fake_judge_detection_single
    runtime._judge_detection_kimi_context_second_pass = AsyncMock()

    final = await runtime._judge_detection_qwen_codex(
        detection,
        crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
    )

    runtime._judge_detection_kimi_context_second_pass.assert_not_called()
    assert final["verdict"] == "confirm"
    assert final["qwen_codex_second_pass_policy"] == "rare_defect_verifier"
    assert final["qwen_codex_second_pass_route"] == ""
    assert final["qwen_codex_second_pass_skipped"] is True
    assert (
        final["qwen_codex_second_pass_skip_reason"]
        == "policy_rare_defect_verifier_non_rare_corner_wear"
    )
    assert final["judge_call_count"] == 1


@pytest.mark.asyncio
async def test_qwen_codex_kimi_second_pass_replaces_qwen_zoom_when_enabled(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_SINGLE_PRIMARY_PASS", "false")
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_SECOND_PASS_PROVIDER", "kimi")

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "surface_wear")
    crop = crop_service.get(detection["crop_key"])
    runtime = FamilyLaneRuntime(crop_service)

    qwen_passes: list[str] = []
    kimi_calls: list[tuple[str, str]] = []

    async def fake_judge_detection_single(
        _detection,
        _crop,
        _describe_result,
        _view_slot=None,
        *,
        visual_pass="single",
        **_kwargs,
    ):
        qwen_passes.append(visual_pass)
        return {
            "verdict": "confirm",
            "adjusted_confidence": 0.86,
            "adjusted_severity": 1,
            "visual_evidence": "context pass sees physical surface abrasion",
            "reason": "context pass confirmed",
            "latency_ms": 10.0,
            "judge_visual_pass": visual_pass,
            "judge_call_count": 1,
        }

    async def fake_kimi_second_pass(
        *,
        detection,
        context_crop,
        zoom_crop,
        context_judge,
    ):
        kimi_calls.append((context_crop.key, zoom_crop.key))
        return {
            "verdict": "confirm",
            "adjusted_confidence": 0.82,
            "adjusted_severity": 1,
            "visual_evidence": "Kimi sees the same abrasion in context and zoom",
            "reason": "Kimi context second pass confirmed",
            "latency_ms": 4.0,
            "judge_visual_pass": "kimi_context_second_pass",
            "judge_call_count": 1,
            "qwen_codex_second_pass_provider": "kimi",
            "qwen_codex_second_pass_role": "cloud_vlm",
            "qwen_codex_second_pass_label": "cloud-vlm",
            "qwen_codex_second_pass_model": "kimi-k2.7-code:cloud",
        }

    runtime._judge_detection_single = fake_judge_detection_single
    runtime._judge_detection_kimi_context_second_pass = fake_kimi_second_pass

    final = await runtime._judge_detection_qwen_codex(
        detection,
        crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
    )

    assert qwen_passes == ["context"]
    assert kimi_calls == [
        (
            detection["judge_context_crop_key"],
            detection["judge_zoom_crop_key"],
        )
    ]
    assert final["verdict"] == "confirm"
    assert final["judge_call_count"] == 2
    assert final["qwen_codex_second_pass_provider"] == "kimi"
    assert final["qwen_codex_second_pass_role"] == "cloud_vlm"
    assert final["qwen_codex_second_pass_label"] == "cloud-vlm"
    assert final["qwen_codex_second_pass_model"] == "kimi-k2.7-code:cloud"
    assert final["judge_timing_by_role"] == {"cloud_vlm": 4.0, "local_vlm": 10.0}
    assert final["judge_calls_by_role"] == {"cloud_vlm": 1, "local_vlm": 1}
    assert final["context_verdict"] == "confirm"
    assert final["zoom_verdict"] == "confirm"


@pytest.mark.asyncio
async def test_qwen_codex_openrouter_second_pass_uses_both_packets(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "corner_wear")
    context_crop = crop_service.get(detection["judge_context_crop_key"])
    zoom_crop = crop_service.get(detection["judge_zoom_crop_key"])
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_second_pass_model = "google/gemini-3.1-pro-preview"
    runtime._qwen_codex_second_pass_backend = "openrouter"
    runtime._openrouter_api_key = "test-key"

    captured: dict = {}

    async def fake_openrouter_call(**kwargs):
        captured.update(kwargs)
        return json.dumps(
            {
                "verdict": "review_rebox_reclass",
                "adjusted_severity": 1,
                "adjusted_confidence": 0.80,
                "corrected_class": "same",
                "visual_evidence": "Gemini sees physical corner wear adjacent to the box.",
                "reason": "The context and zoom packets both show a reboxable corner cue.",
            }
        )

    monkeypatch.setattr("app.harness.lanes._openrouter_call", fake_openrouter_call)

    judge = await runtime._judge_detection_kimi_context_second_pass(
        detection=detection,
        context_crop=context_crop,
        zoom_crop=zoom_crop,
        context_judge={
            "verdict": "reject",
            "visual_evidence": "Qwen thought the box was background.",
            "reason": "Qwen rejected the original box.",
        },
    )

    assert captured["model"] == "google/gemini-3.1-pro-preview"
    assert captured["api_key"] == "test-key"
    assert captured["image_b64"] == ""
    assert len(captured["image_b64s"]) == 2
    assert captured["max_tokens"] == 3000
    assert judge["verdict"] == "review_rebox_reclass"
    assert judge["judge_provider"] == "openrouter"
    assert judge["judge_visual_pass"] == "cloud_vlm_context_second_pass"
    assert judge["judge_role"] == "cloud_vlm"
    assert judge["judge_role_label"] == "cloud-vlm"
    assert judge["judge_stage"] == "second_pass"
    assert judge["qwen_codex_second_pass_backend"] == "openrouter"
    assert judge["qwen_codex_second_pass_role"] == "cloud_vlm"
    assert judge["qwen_codex_second_pass_label"] == "cloud-vlm"
    assert judge["qwen_codex_second_pass_model"] == "google/gemini-3.1-pro-preview"


@pytest.mark.asyncio
async def test_surface_wear_confirm_routes_to_human_audit(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._surface_wear_human_audit_required = True
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    async def fake_judge_detection(*_args, **_kwargs):
        return {
            "verdict": "confirm",
            "adjusted_confidence": 0.88,
            "adjusted_severity": 1,
            "visual_evidence": "Visible rubbed ink and dull abrasion.",
            "reason": "Surface wear is visible in the target crop.",
            "judge_call_count": 1,
            "latency_ms": 5.0,
        }

    runtime._judge_detection = fake_judge_detection

    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key, class_name="surface_wear", confidence=0.86)],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="surface-wear-human-audit",
        max_judge_calls=1,
    )

    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_verdict"] == "confirm"
    assert review["vlm_surface_wear_human_audit_required"] is True
    assert review["vlm_review_recommended"] is True
    assert "surface_wear_human_audit_required" in review["vlm_review_reasons"]
    assert "surface_wear_human_audit_required" in (
        outcome.family_results[0].trust_review.review_reason_codes
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", ["confirm", "reject", "review_rebox_reclass"])
async def test_color_fading_always_routes_to_human_audit(monkeypatch, verdict):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    async def fake_judge_detection(*_args, **_kwargs):
        return {
            "verdict": verdict,
            "adjusted_confidence": 0.88,
            "adjusted_severity": 1,
            "visual_evidence": "A tonal difference is visible.",
            "reason": "Judge result retained for audit only.",
            "judge_call_count": 1,
            "latency_ms": 5.0,
        }

    runtime._judge_detection = fake_judge_detection
    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key, class_name="color_fading", confidence=0.86)],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id=f"color-fading-review-{verdict}",
        max_judge_calls=1,
    )

    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_verdict"] == verdict
    assert review["vlm_color_fading_judge_verdict_audit_only"] == verdict
    assert review["vlm_color_fading_human_audit_required"] is True
    assert review["vlm_color_fading_automated_grade_excluded"] is True
    assert "color_fading_unconditional_human_review" in review["vlm_review_reasons"]
    assert "color_fading_unconditional_human_review" in (
        outcome.family_results[0].trust_review.review_reason_codes
    )


@pytest.mark.asyncio
async def test_judge_prompt_includes_gemma_suggestion_and_parses_corrected_class(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []

    captured = {}

    async def fake_ollama_call(**kwargs):
        captured["prompt"] = kwargs["user_text"]
        return json.dumps(
            {
                "verdict": "confirm",
                "adjusted_severity": 2,
                "adjusted_confidence": 0.91,
                "corrected_class": "tape",
                "reason": "Rectangular adhesive residue, not liquid staining.",
            }
        )

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    gemma_result = SimpleNamespace(
        success=True,
        description="A rectangular adhesive-looking strip is visible.",
        likely_defect=True,
        suggested_class="tape",
        severity_estimate=4,
        location_in_crop="left edge",
    )

    judge = await runtime._judge_detection(
        _detection(crop.key),
        crop,
        gemma_result,
        view_slot=ViewSlot.FRONT_FLAT,
    )

    assert 'Describe model suggested class: "tape"' in captured["prompt"]
    assert '"corrected_class":"same|one canonical class|none"' in captured["prompt"]
    assert '"corrected_bbox_xywh":[x,y,w,h]|null' in captured["prompt"]
    assert "Current bbox_xywh full-image pixels:" in captured["prompt"]
    assert judge["verdict"] == "confirm"
    assert judge["corrected_class"] == "tape"


@pytest.mark.asyncio
async def test_judge_prompt_uses_locked_family_card_and_card_native_response(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []

    captured = {}

    async def fake_ollama_call(**kwargs):
        captured["prompt"] = kwargs["user_text"]
        return json.dumps(
            {
                "confirmed": True,
                "family_id": "spine_defects",
                "canonical_class": "spine_stress",
                "subtype": "spine_tick",
                "severity_label": "moderate",
                "severity_score_1_to_10": 6,
                "severity_confidence": 0.74,
                "severity_rationale": "Color-breaking spine tick is short but visible.",
                "deduction_points_suggested": -35,
                "pressability": "sometimes",
                "color_break": True,
                "paper_integrity_risk": False,
                "impostor_hypothesis": "none",
                "review_recommended": False,
                "review_reasons": [],
                "visual_evidence": "Short white tick along the left spine edge.",
                "reason": "Color-breaking tick anchored to the spine band.",
            }
        )

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    judge = await runtime._judge_detection(
        _detection(crop.key, class_name="spine_stress"),
        crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
    )

    assert "Family knowledge card: spine_defects" in captured["prompt"]
    assert '"severity_confidence":0.0-1.0' in captured["prompt"]
    assert '"severity_rationale":"short visual basis for severity level"' in captured["prompt"]
    assert "Definition: Damage anchored to the spine band" in captured["prompt"]
    assert "spine_stress, spine_tick, and spine_split as spine_issue" in captured["prompt"]
    assert "Allowed corrected_class values: same, none, spine_issue" in captured["prompt"]
    assert "Allowed subtypes:" in captured["prompt"]
    assert "spine_tick" in captured["prompt"]
    assert judge["verdict"] == "confirm"
    assert judge["adjusted_severity"] == 2
    assert judge["corrected_class"] == "spine_issue"
    assert judge["canonical_class"] == "spine_issue"
    assert judge["raw_canonical_class"] == "spine_stress"
    assert judge["subtype"] == "spine_tick"
    assert judge["severity_label"] == "moderate"
    assert judge["severity_score_1_to_10"] == 6
    assert judge["severity_confidence"] == 0.74
    assert judge["severity_rationale"] == "Color-breaking spine tick is short but visible."
    assert judge["deduction_points_suggested"] == -35
    assert "subtype=spine_tick" in judge["reason"]
    assert judge["judge_packet_id"].startswith("judgepkt_")
    assert judge["judge_packet_schema_version"] == "judge_packet.v1"
    assert judge["judge_prompt_policy_version"] == "family_judge_prompt.v5_tonal_existence"
    assert judge["judge_memory_mode"] == "disabled"
    assert judge["judge_critic_mode"] == "observe"
    assert judge["judge_critic_severity"] == "pass"


@pytest.mark.asyncio
async def test_judge_falls_back_from_qwen25_to_local_qwen3(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "qwen2.5vl:32b"
    runtime._qwen_fallback_models = ["qwen3-vl:32b"]
    runtime._judge_max_tokens = 1200

    models_seen = []
    tokens_seen = []

    async def fake_ollama_call(**kwargs):
        models_seen.append(kwargs["model"])
        tokens_seen.append(kwargs["max_tokens"])
        if kwargs["model"] == "qwen2.5vl:32b":
            raise RuntimeError("local qwen2.5 CLIP load failed")
        return json.dumps(
            {
                "verdict": "confirm",
                "adjusted_severity": 1,
                "adjusted_confidence": 0.88,
                "corrected_class": "same",
                "reason": "Fallback model confirmed visible wear.",
            }
        )

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    judge = await runtime._judge_detection(
        _detection(crop.key),
        crop,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
    )

    assert models_seen == ["qwen2.5vl:32b", "qwen3-vl:32b"]
    assert tokens_seen == [1200, 1200]
    assert judge["verdict"] == "confirm"
    assert judge["adjusted_confidence"] == 0.88


@pytest.mark.asyncio
async def test_malformed_judge_json_routes_to_review_and_counts_parse_failures(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "nemotron3:33b"
    runtime._qwen_fallback_models = ["qwen3-vl:32b"]
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    models_seen = []

    async def fake_ollama_call(**kwargs):
        models_seen.append(kwargs["model"])
        return "This looks like printed artwork, not damage."

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key, class_name="water_damage", confidence=0.88)],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="malformed-judge-json",
        max_judge_calls=1,
    )

    assert models_seen == [
        "nemotron3:33b",
        "nemotron3:33b",
        "nemotron3:33b",
        "qwen3-vl:32b",
        "qwen3-vl:32b",
        "qwen3-vl:32b",
    ]
    assert outcome.vlm_calls == 1
    assert outcome.vlm_successes == 0
    assert outcome.vlm_failures == 1
    assert outcome.vlm_parse_failures_by_model == {
        "nemotron3:33b": 3,
        "qwen3-vl:32b": 3,
    }
    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_uncertain"] is True
    assert review["vlm_required_missing"] is True
    assert "judge_json_parse_failed" in review["vlm_description"]


def test_select_judge_ids_defaults_to_all_and_allows_env_caps(monkeypatch):
    monkeypatch.delenv("PREMIUM_EMERGENCY_MAX_VLM_CALLS_PER_VIEW", raising=False)
    monkeypatch.delenv("PREMIUM_MAX_VLM_CALLS_PER_VIEW", raising=False)
    monkeypatch.delenv("PREMIUM_VLM_JUDGE_CONF_THRESHOLDS", raising=False)
    monkeypatch.delenv("PREMIUM_VLM_JUDGE_MIN_CONFIDENCE", raising=False)
    runtime = FamilyLaneRuntime(CropService())
    detections = [
        {
            "detection_id": f"det-{idx}",
            "class_name": class_name,
            "confidence": 0.90 - (idx * 0.05),
        }
        for idx, class_name in enumerate(
            ["spine_stress", "corner_wear", "stain", "crease_bend"]
        )
    ]

    assert len(runtime._select_judge_ids(detections)) == 4
    monkeypatch.setenv("PREMIUM_MAX_VLM_CALLS_PER_VIEW", "3")
    assert runtime.judge_call_cap_config() == (
        3,
        "PREMIUM_MAX_VLM_CALLS_PER_VIEW",
    )
    assert len(runtime._select_judge_ids(detections)) == 3
    monkeypatch.setenv("PREMIUM_EMERGENCY_MAX_VLM_CALLS_PER_VIEW", "")
    assert len(runtime._select_judge_ids(detections)) == 3
    monkeypatch.setenv("PREMIUM_EMERGENCY_MAX_VLM_CALLS_PER_VIEW", "1")
    assert runtime.judge_call_cap_config() == (
        1,
        "PREMIUM_EMERGENCY_MAX_VLM_CALLS_PER_VIEW",
    )
    assert len(runtime._select_judge_ids(detections)) == 1
    monkeypatch.setenv("PREMIUM_EMERGENCY_MAX_VLM_CALLS_PER_VIEW", "")
    monkeypatch.setenv("PREMIUM_MAX_VLM_CALLS_PER_VIEW", "")
    assert runtime.judge_call_cap_config() == (None, None)
    assert len(runtime._select_judge_ids(detections)) == 4
    assert len(runtime._select_judge_ids(detections, max_calls=3)) == 3


def test_select_judge_ids_reserves_budget_for_grade_cap_classes(monkeypatch):
    monkeypatch.setenv("PREMIUM_GRADE_CAP_RESERVED_VLM_CALLS_PER_VIEW", "2")
    runtime = FamilyLaneRuntime(CropService())
    detections = [
        {
            "detection_id": "ordinary-1",
            "class_name": "surface_wear",
            "confidence": 0.99,
        },
        {
            "detection_id": "ordinary-2",
            "class_name": "corner_wear",
            "confidence": 0.98,
        },
        {
            "detection_id": "cap-1",
            "class_name": "detached_cover",
            "confidence": 0.60,
        },
        {
            "detection_id": "cap-2",
            "class_name": "spine_issue",
            "confidence": 0.58,
        },
    ]

    selected = set(runtime._select_judge_ids(detections, max_calls=1))

    assert {"cap-1", "cap-2"} <= selected
    assert len(selected) == 3


@pytest.mark.asyncio
async def test_ollama_call_bounds_context_by_default(monkeypatch):
    from app.harness import agents as agents_mod

    captured = {}

    class FakeResponse:
        text = '{"message":{"content":"{}"}}'

        def raise_for_status(self):
            return None

        def json(self):
            return {"message": {"content": "{}"}}

    class FakeAsyncClient:
        def __init__(self, timeout):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, json):
            captured["url"] = url
            captured["payload"] = json
            return FakeResponse()

    monkeypatch.delenv("PREMIUM_OLLAMA_NUM_CTX", raising=False)
    monkeypatch.delenv("PREMIUM_OLLAMA_NUM_BATCH", raising=False)
    monkeypatch.setattr(agents_mod.httpx, "AsyncClient", FakeAsyncClient)

    raw = await agents_mod._ollama_call(
        base_url="http://ollama.local",
        model="qwen3-vl:32b",
        system="Return JSON.",
        user_text="{}",
        image_b64="abc123",
        max_tokens=260,
        temperature=0.1,
    )

    assert raw == "{}"
    assert captured["url"] == "http://ollama.local/api/chat"
    assert captured["payload"]["options"]["num_ctx"] == 4096
    assert captured["payload"]["options"]["num_batch"] == 128
    assert captured["payload"]["options"]["num_predict"] == 260
    assert captured["payload"]["messages"][1]["content"] == "/no_think\n{}"
    assert captured["payload"]["messages"][1]["images"] == ["abc123"]


@pytest.mark.asyncio
async def test_confirmed_corrected_class_rewrites_detection_and_family(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)

    async def fake_judge(detection, crop, gemma_result, view_slot=None):
        return {
            "verdict": "confirm",
            "adjusted_severity": 2,
            "adjusted_confidence": 0.90,
            "corrected_class": "tape",
            "reason": "Rectangular adhesive residue.",
            "latency_ms": 12.0,
        }

    monkeypatch.setattr(runtime, "_judge_detection", fake_judge)

    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key)],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="class-correction-smoke",
    )

    assert len(outcome.accepted_detections) == 1
    corrected = outcome.accepted_detections[0]
    assert corrected["class_name"] == "tape"
    assert corrected["class_id"] == 8
    assert corrected["detector_class_name"] == "water_damage"
    assert corrected["original_class_name"] == "water_damage"
    assert corrected["original_class_id"] == 13
    assert corrected["vlm_corrected_from"] == "water_damage"
    assert corrected["vlm_corrected_class"] == "tape"
    assert "VLM corrected class from water_damage to tape" in corrected["vlm_description"]
    assert "vlm" in corrected["consensus_sources"]

    family_result = outcome.family_results[0]
    assert family_result.family_scope.family_bucket == FamilyBucket.TAPE_RESTORATION
    assert family_result.family_scope.family_subtype_hint == "tape"

    evidence = build_defect_evidence(corrected, ViewSlot.FRONT_FLAT, 600, 900)
    assert evidence.defect_type == "tape"
    assert evidence.class_id == 8
    assert evidence.vlm_corrected_from == "water_damage"
    assert evidence.vlm_corrected_class == "tape"
    assert evidence.vlm_class_correction_reason == "Rectangular adhesive residue."


@pytest.mark.asyncio
async def test_confirmed_tape_reclass_is_ignored_and_preserved(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)

    async def fake_judge(detection, crop, gemma_result, view_slot=None):
        return {
            "verdict": "confirm",
            "adjusted_severity": 2,
            "adjusted_confidence": 0.90,
            "corrected_class": "spine_stress",
            "reason": "Model thinks this is spine wear rather than tape.",
            "latency_ms": 12.0,
        }

    detection = _detection(crop.key, class_name="tape", confidence=0.82)
    detection["class_id"] = 8
    detection["consensus_sources"] = ["human_added"]
    monkeypatch.setattr(runtime, "_judge_detection", fake_judge)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="tape-reclass-protected",
    )

    assert len(outcome.accepted_detections) == 1
    accepted = outcome.accepted_detections[0]
    assert accepted["class_name"] == "tape"
    assert accepted["class_id"] == 8
    assert "vlm_corrected_class" not in accepted
    assert accepted["vlm_class_correction_ignored"] is True
    assert accepted["vlm_ignored_corrected_from"] == "tape"
    assert accepted["vlm_ignored_corrected_class"] == "spine_issue"
    assert accepted["vlm_rejected_model_claim"] == "spine_issue"
    assert accepted["vlm_reclass_protection_reason"] == "human_grounded_tape_reclass_protected"
    assert "human_grounded_tape_reclass_protected" in accepted["vlm_review_reasons"]
    assert "VLM attempted to reclass tape to spine_issue" in accepted["vlm_description"]
    assert accepted["consensus_sources"] == ["human_added", "vlm"]

    family_result = outcome.family_results[0]
    assert family_result.family_scope.family_bucket == FamilyBucket.TAPE_RESTORATION

    evidence = build_defect_evidence(accepted, ViewSlot.FRONT_FLAT, 600, 900)
    assert evidence.defect_type == "tape"
    assert evidence.class_id == 8
    assert evidence.vlm_corrected_class is None
    assert evidence.vlm_class_correction_ignored is True
    assert evidence.vlm_ignored_corrected_from == "tape"
    assert evidence.vlm_ignored_corrected_class == "spine_issue"
    assert evidence.vlm_rejected_model_claim == "spine_issue"
    assert evidence.vlm_reclass_protection_reason == "human_grounded_tape_reclass_protected"


def test_build_defect_evidence_preserves_structured_vlm_severity_assessment():
    detection = {
        "detection_id": "severity-vlm-1",
        "class_name": "spine_stress",
        "class_id": 0,
        "bbox": [12.0, 250.0, 34.0, 120.0],
        "confidence": 0.82,
        "source": "yolo",
        "view": ViewSlot.FRONT_FLAT.value,
        "color_break": True,
        "vlm_severity_label": "major",
        "vlm_severity_score_1_to_10": 8,
        "vlm_severity_confidence": 0.72,
        "vlm_severity_rationale": "Long color-breaking spine stress with visible paper disruption.",
        "vlm_deduction_points_suggested": -35,
        "vlm_judge_model": "qwen/qwen3-vl-235b-a22b-instruct",
        "dino_reference_evidence": True,
        "geometry_snap_source": "sam_box_prompt",
    }

    evidence = build_defect_evidence(detection, ViewSlot.FRONT_FLAT, 600, 900)

    assert evidence.severity == SeverityLevel.MAJOR
    assert evidence.severity_assessment.level == SeverityLevel.MAJOR
    assert evidence.severity_assessment.source == "vlm"
    assert evidence.severity_assessment.method == "visual_judge"
    assert evidence.severity_assessment.score_1_to_10 == 8
    assert evidence.severity_assessment.confidence == 0.72
    assert evidence.severity_assessment.model == "qwen/qwen3-vl-235b-a22b-instruct"
    assert "Long color-breaking spine stress" in evidence.severity_assessment.rationale
    assert evidence.severity_assessment.color_break is True
    assert evidence.severity_assessment.deduction_points_suggested == -35
    assert evidence.severity_assessment.evidence_sources == [
        "geometry",
        "color_break",
        "vlm",
        "dino_reference",
        "sam3_geometry",
    ]


def test_build_defect_evidence_marks_hybrid_cv_severity_without_vlm():
    detection = {
        "detection_id": "severity-cv-1",
        "class_name": "corner_wear",
        "class_id": 1,
        "bbox": [20.0, 20.0, 120.0, 120.0],
        "confidence": 0.79,
        "source": "clean_diff",
        "view": ViewSlot.FRONT_FLAT.value,
        "clean_diff_evidence": True,
        "matched_diff_iou": 0.44,
        "dino_anomaly_score": 0.91,
    }

    evidence = build_defect_evidence(detection, ViewSlot.FRONT_FLAT, 600, 900)

    assert evidence.severity_assessment.level == evidence.severity
    assert evidence.severity_assessment.source == "hybrid_cv"
    assert evidence.severity_assessment.method == "cv_geometry_heuristic"
    assert evidence.severity_assessment.score_1_to_10 is not None
    assert evidence.severity_assessment.evidence_sources == [
        "geometry",
        "clean_diff",
        "dino_reference",
    ]


def test_build_defect_evidence_maps_trace_judge_severity_to_negligible():
    detection = {
        "detection_id": "severity-trace-1",
        "class_name": "surface_wear",
        "class_id": 6,
        "bbox": [200.0, 200.0, 14.0, 14.0],
        "confidence": 0.64,
        "source": "yolo",
        "view": ViewSlot.FRONT_FLAT.value,
        "severity_label": "trace",
        "severity_confidence": 0.61,
        "severity_rationale": "Tiny scuff visible only in the zoom crop.",
    }

    evidence = build_defect_evidence(detection, ViewSlot.FRONT_FLAT, 600, 900)

    assert evidence.severity == SeverityLevel.NEGLIGIBLE
    assert evidence.severity_assessment.level == SeverityLevel.NEGLIGIBLE
    assert evidence.severity_assessment.source == "vlm"
    assert evidence.severity_assessment.confidence == 0.61
    assert evidence.severity_assessment.rationale == (
        "Tiny scuff visible only in the zoom crop."
    )


@pytest.mark.asyncio
async def test_small_vlm_box_edit_applies_inline(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)

    async def fake_judge(detection, crop, gemma_result, view_slot=None):
        return {
            "verdict": "confirm",
            "adjusted_severity": 2,
            "adjusted_confidence": 0.90,
            "corrected_class": None,
            "box_fit": "too_large",
            "box_edit_hint": "shrink",
            "box_edit_recommended": True,
            "corrected_bbox_xywh": [42.0, 62.0, 150.0, 170.0],
            "box_edit_reason": "Box includes extra margin around the visible stain.",
            "reason": "Localized paper discoloration is visible.",
            "latency_ms": 12.0,
        }

    async def fail_verifier(*args, **kwargs):
        raise AssertionError("small edit should not require a verification call")

    monkeypatch.setattr(runtime, "_judge_detection", fake_judge)
    monkeypatch.setattr(runtime, "_verify_box_correction", fail_verifier)

    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key)],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="small-box-edit",
    )

    assert len(outcome.accepted_detections) == 1
    accepted = outcome.accepted_detections[0]
    assert accepted["bbox"] == [42.0, 62.0, 150.0, 170.0]
    assert accepted["vlm_original_bbox"] == [40.0, 60.0, 160.0, 180.0]
    assert accepted["vlm_corrected_bbox_xywh"] == [42.0, 62.0, 150.0, 170.0]
    assert accepted["vlm_bbox_edit_applied"] is True
    assert accepted["vlm_bbox_edit_source"] == "family_judge_inline"
    assert accepted["vlm_bbox_edit_verified"] is False

    evidence = build_defect_evidence(accepted, ViewSlot.FRONT_FLAT, 600, 900)
    assert evidence.bbox == [42.0, 62.0, 150.0, 170.0]
    assert evidence.vlm_bbox_edit_applied is True
    assert evidence.vlm_original_bbox == [40.0, 60.0, 160.0, 180.0]


@pytest.mark.asyncio
async def test_large_vlm_rebox_requires_second_verification(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)

    async def fake_judge(detection, crop, gemma_result, view_slot=None):
        return {
            "verdict": "confirm",
            "adjusted_severity": 2,
            "adjusted_confidence": 0.90,
            "corrected_class": None,
            "box_fit": "wrong_target",
            "box_edit_hint": "rebox",
            "box_edit_recommended": True,
            "corrected_bbox_xywh": [120.0, 160.0, 70.0, 80.0],
            "box_edit_reason": "The real defect is lower-right in the crop.",
            "reason": "Physical staining is visible.",
            "latency_ms": 12.0,
        }

    async def fake_verifier(detection, parent_crop, corrected_bbox, judge):
        return {
            "verified": True,
            "verdict": "confirm",
            "confidence": 0.87,
            "reason": "Corrected box contains the localized stain.",
            "latency_ms": 10.0,
        }

    monkeypatch.setattr(runtime, "_judge_detection", fake_judge)
    monkeypatch.setattr(runtime, "_verify_box_correction", fake_verifier)

    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key)],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="verified-rebox",
    )

    assert len(outcome.accepted_detections) == 1
    accepted = outcome.accepted_detections[0]
    assert accepted["bbox"] == [120.0, 160.0, 70.0, 80.0]
    assert accepted["vlm_bbox_edit_verification_required"] is True
    assert accepted["vlm_bbox_edit_verified"] is True
    assert accepted["vlm_bbox_edit_source"] == "family_judge_verified"
    assert accepted["vlm_bbox_edit_verification_reason"] == (
        "Corrected box contains the localized stain."
    )


@pytest.mark.asyncio
async def test_large_vlm_rebox_rejected_by_verifier_keeps_original_bbox(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)

    async def fake_judge(detection, crop, gemma_result, view_slot=None):
        return {
            "verdict": "confirm",
            "adjusted_severity": 2,
            "adjusted_confidence": 0.90,
            "corrected_class": None,
            "box_fit": "wrong_target",
            "box_edit_hint": "rebox",
            "box_edit_recommended": True,
            "corrected_bbox_xywh": [120.0, 160.0, 70.0, 80.0],
            "box_edit_reason": "Possible better target.",
            "reason": "Physical staining is visible.",
            "latency_ms": 12.0,
        }

    async def fake_verifier(detection, parent_crop, corrected_bbox, judge):
        return {
            "verified": False,
            "verdict": "reject",
            "confidence": 0.20,
            "reason": "Corrected crop does not contain a clearer defect.",
            "latency_ms": 10.0,
        }

    monkeypatch.setattr(runtime, "_judge_detection", fake_judge)
    monkeypatch.setattr(runtime, "_verify_box_correction", fake_verifier)

    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key)],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="rejected-rebox",
    )

    assert len(outcome.accepted_detections) == 1
    accepted = outcome.accepted_detections[0]
    assert accepted["bbox"] == [40.0, 60.0, 160.0, 180.0]
    assert accepted["vlm_corrected_bbox_xywh"] == [120.0, 160.0, 70.0, 80.0]
    assert accepted["vlm_bbox_edit_applied"] is False
    assert accepted["vlm_bbox_edit_verification_required"] is True
    assert accepted["vlm_bbox_edit_ignored_reason"] == (
        "Corrected crop does not contain a clearer defect."
    )


@pytest.mark.asyncio
async def test_confirmed_dino_proposal_with_corrected_class_is_verified(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)

    async def fake_judge(detection, crop, gemma_result, view_slot=None):
        return {
            "verdict": "confirm",
            "adjusted_severity": 2,
            "adjusted_confidence": 0.88,
            "corrected_class": "corner_wear",
            "raw_corrected_class": "corner_wear",
            "reason": "Rounded physical corner wear is visible.",
            "latency_ms": 12.0,
        }

    detection = _detection(crop.key, class_name="dino_reference_anomaly")
    detection.update(
        {
            "class_id": -1,
            "source": "dino_reference_delta",
            "proposal_only": True,
            "consensus_sources": ["dino_reference_delta"],
        }
    )
    monkeypatch.setattr(runtime, "_judge_detection", fake_judge)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="dino-proposal-confirmed",
    )

    assert outcome.review_detections == []
    assert len(outcome.accepted_detections) == 1
    accepted = outcome.accepted_detections[0]
    assert accepted["class_name"] == "corner_wear"
    assert accepted["class_id"] == 1
    assert accepted["proposal_only"] is True
    assert accepted["proposal_verified"] is True
    assert accepted["proposal_verified_by"] == "vlm"
    assert accepted["proposal_verified_class"] == "corner_wear"
    assert accepted["proposal_verification_class_source"] == "corner_wear"
    assert accepted["consensus_sources"] == ["dino_reference_delta", "vlm"]
    assert accepted["consensus_count"] == 2


@pytest.mark.asyncio
async def test_rejected_dino_proposal_remains_review_only(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)

    async def fake_judge(detection, crop, gemma_result, view_slot=None):
        return {
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.12,
            "corrected_class": None,
            "reason": "Artwork texture, not paper damage.",
            "latency_ms": 12.0,
        }

    detection = _detection(crop.key, class_name="dino_reference_anomaly")
    detection.update(
        {
            "class_id": -1,
            "source": "dino_reference_delta",
            "proposal_only": True,
            "consensus_sources": ["dino_reference_delta"],
        }
    )
    monkeypatch.setattr(runtime, "_judge_detection", fake_judge)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="dino-proposal-rejected",
    )

    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    rejected = outcome.review_detections[0]
    assert rejected["vlm_rejected"] is True
    assert "proposal_verified" not in rejected
    assert rejected["consensus_sources"] == ["dino_reference_delta"]
    assert rejected["consensus_count"] == 1


@pytest.mark.asyncio
async def test_noncanonical_corrected_class_is_ignored(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)

    async def fake_judge(detection, crop, gemma_result, view_slot=None):
        return {
            "verdict": "confirm",
            "adjusted_severity": 2,
            "adjusted_confidence": 0.90,
            "corrected_class": "mystery_smudge",
            "reason": "Invented class should not be accepted.",
            "latency_ms": 12.0,
        }

    monkeypatch.setattr(runtime, "_judge_detection", fake_judge)

    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key)],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="class-correction-invalid",
    )

    corrected = outcome.accepted_detections[0]
    assert corrected["class_name"] == "water_damage"
    assert "original_class_name" not in corrected
    assert "vlm_corrected_class" not in corrected


@pytest.mark.asyncio
async def test_heuristics_log_mode_attaches_family_lane_signals(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._heuristics_mode = "log"
    runtime._require_vlm_confirmation = False

    class FakeHeuristics:
        def analyze(self, **kwargs):
            return SimpleNamespace(
                decision=SimpleNamespace(value="accept"),
                class_match_score=0.77,
                severity_signal=0.42,
                features={"edge_density": 0.18},
                reason="class-specific cues matched",
                analyzer_name="fake_crease",
                should_reject=False,
            )

    monkeypatch.setattr(
        "app.services.heuristics_engine.heuristics_engine",
        FakeHeuristics(),
    )

    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key, class_name="crease_bend")],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="heuristics-log-smoke",
        max_judge_calls=0,
    )

    assert len(outcome.accepted_detections) == 1
    enriched = outcome.accepted_detections[0]
    assert enriched["heuristic_decision"] == "accept"
    assert enriched["heuristic_class_match"] == pytest.approx(0.77)
    assert enriched["heuristic_severity_signal"] == pytest.approx(0.42)
    assert enriched["heuristic_features"]["edge_density"] == pytest.approx(0.18)
    assert enriched["heuristic_reason"] == "class-specific cues matched"


@pytest.mark.asyncio
async def test_heuristics_active_reject_short_circuits_vlm(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._heuristics_mode = "active"
    runtime._require_vlm_confirmation = False

    class FakeHeuristics:
        def analyze(self, **kwargs):
            return SimpleNamespace(
                decision=SimpleNamespace(value="reject"),
                class_match_score=0.05,
                severity_signal=0.0,
                features={"edge_density": 0.0},
                reason="no physical crease cues",
                analyzer_name="fake_crease",
                should_reject=True,
            )

    class FailingDescribe:
        async def describe(self, *args, **kwargs):
            raise AssertionError("describe should not run after active heuristic reject")

    async def fail_judge(*args, **kwargs):
        raise AssertionError("judge should not run after active heuristic reject")

    monkeypatch.setattr(
        "app.services.heuristics_engine.heuristics_engine",
        FakeHeuristics(),
    )
    runtime._describe_agent = FailingDescribe()
    monkeypatch.setattr(runtime, "_judge_detection", fail_judge)

    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key, class_name="crease_bend")],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="heuristics-active-smoke",
    )

    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    rejected = outcome.review_detections[0]
    assert rejected["heuristic_decision"] == "reject"
    assert rejected["heuristic_rejected"] is True
    assert rejected["heuristic_active_rejected"] is True
    assert "no physical crease cues" in rejected["vlm_description"]
    assert outcome.family_results[0].existence_outcome.existence_status == ExistenceStatus.REJECTED


@pytest.mark.asyncio
async def test_audit_calibration_blocks_uncalled_required_vlm_candidate(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._require_vlm_confirmation = True
    runtime._auto_accept_calibrator = AuditAutoAcceptCalibrator(
        {
            "policy_version": "test_auto_accept_v1",
            "policy": {
                "enabled": True,
                "default_min_confidence": 0.70,
                "allowed_detector_sources": ["yolo"],
                "excluded_sources": ["clean_diff", "dino_reference_delta"],
            },
            "families": {
                "spine_stress": {
                    "auto_accept": True,
                    "reason": "test_structural_accept",
                    "min_confidence": 0.70,
                    "accept_rate": 0.98,
                    "labeled_samples": 100,
                }
            },
        },
        enabled=True,
    )

    async def fail_judge(*args, **kwargs):
        raise AssertionError("judge should not run when max_judge_calls=0")

    monkeypatch.setattr(runtime, "_judge_detection", fail_judge)

    detection = _detection(crop.key, class_name="spine_stress")
    detection["class_id"] = 0
    detection["confidence"] = 0.78

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="audit-auto-accept-spine",
        max_judge_calls=0,
    )

    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_required_missing"] is True
    assert review["vlm_description"] == "VLM confirmation required but not run for this proposal"
    family_result = outcome.family_results[0]
    assert family_result.trust_review.review_status.value == "required_unassigned"
    assert "calibrated_auto_accept" not in family_result.trust_review.review_reason_codes
    assert family_result.existence_outcome.existence_status == ExistenceStatus.REJECTED


@pytest.mark.asyncio
async def test_vlm_uncertain_blocks_audit_auto_accept(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._require_vlm_confirmation = True
    runtime._auto_accept_calibrator = AuditAutoAcceptCalibrator(
        {
            "policy_version": "test_auto_accept_v1",
            "policy": {
                "enabled": True,
                "default_min_confidence": 0.70,
                "allowed_detector_sources": ["yolo"],
                "excluded_sources": ["clean_diff", "dino_reference_delta"],
            },
            "families": {
                "spine_stress": {
                    "auto_accept": True,
                    "reason": "test_structural_accept",
                    "min_confidence": 0.70,
                    "accept_rate": 0.98,
                    "labeled_samples": 100,
                }
            },
        },
        enabled=True,
    )

    async def uncertain_judge(detection, crop, gemma_result, view_slot=None):
        return {
            "verdict": "uncertain",
            "adjusted_severity": 2,
            "adjusted_confidence": 0.86,
            "reason": "Visible mark needs manual review.",
            "latency_ms": 12.0,
        }

    monkeypatch.setattr(runtime, "_judge_detection", uncertain_judge)

    detection = _detection(crop.key, class_name="spine_stress", confidence=0.82)
    detection["class_id"] = 0

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="audit-auto-accept-vlm-uncertain",
        max_judge_calls=1,
    )

    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_uncertain"] is True
    assert review["vlm_required_missing"] is True
    assert "audit_auto_accept" not in review
    assert "calibrated_auto_accept" not in outcome.family_results[0].trust_review.review_reason_codes


@pytest.mark.asyncio
async def test_uncalled_required_vlm_candidate_is_surfaced_for_review(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._require_vlm_confirmation = True

    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key, class_name="water_damage")],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="audit-auto-accept-water",
        max_judge_calls=0,
    )

    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_required_missing"] is True
    assert review["vlm_description"] == "VLM confirmation required but not run for this proposal"
    assert outcome.family_results[0].trust_review.review_status.value == "required_unassigned"
    assert "audit_auto_accept" not in outcome.family_results[0].trust_review.review_reason_codes


@pytest.mark.asyncio
async def test_missing_openrouter_key_counts_failed_judge_attempt_and_requires_review(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "openrouter"
    runtime._openrouter_api_key = None
    runtime._require_vlm_confirmation = True
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key, class_name="tear_chip", confidence=0.88)],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="missing-key-vlm",
        max_judge_calls=1,
    )

    assert outcome.vlm_calls == 1
    assert outcome.vlm_successes == 0
    assert outcome.vlm_failures == 1
    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_judge_attempted"] is True
    assert review["vlm_required_missing"] is True
    assert "no verdict" in review["vlm_description"]


@pytest.mark.asyncio
async def test_active_judge_critic_routes_color_fading_without_reference_to_review(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._judge_critic_mode = "active"
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    async def fake_ollama_call(**kwargs):
        return json.dumps(
            {
                "verdict": "confirm",
                "adjusted_severity": 1,
                "adjusted_confidence": 0.88,
                "corrected_class": "same",
                "canonical_class": "color_fading",
                "subtype": "other_uncertain",
                "severity_label": "minor",
                "severity_score_1_to_10": 3,
                "deduction_points_suggested": 0,
                "impostor_hypothesis": "none",
                "review_recommended": False,
                "review_reasons": [],
                "visual_evidence": "Broad fading visible on the paper.",
                "reason": "Sun fading across cover inks.",
            }
        )

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key, class_name="color_fading", confidence=0.86)],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="critic-color-fading-review",
        max_judge_calls=1,
    )

    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    assert outcome.judge_critic_force_review == 1
    review = outcome.review_detections[0]
    assert review["vlm_judge_critic_mode"] == "active"
    assert review["vlm_judge_critic_force_review"] is True
    assert "color_fading_without_clean_reference" in review["vlm_judge_critic_reasons"]
    assert review["vlm_uncertain"] is True
    assert review["vlm_required_missing"] is True

    reason_codes = outcome.family_results[0].challenge_outcome.challenge_reason_codes
    assert "judge_critic:color_fading_without_clean_reference" in reason_codes
    assert "judge_critic_force_review" in reason_codes


@pytest.mark.asyncio
async def test_active_judge_critic_rejects_surface_wear_lighting_only(monkeypatch):
    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._judge_critic_mode = "active"
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    async def fake_ollama_call(**kwargs):
        return json.dumps(
            {
                "verdict": "confirm",
                "adjusted_severity": 1,
                "adjusted_confidence": 0.91,
                "corrected_class": "same",
                "canonical_class": "surface_wear",
                "subtype": "other_uncertain",
                "severity_label": "minor",
                "severity_score_1_to_10": 2,
                "deduction_points_suggested": 0,
                "impostor_hypothesis": "none",
                "review_recommended": False,
                "review_reasons": [],
                "visual_evidence": "Lighting glare on glossy cover.",
                "reason": "Reflection from lighting.",
            }
        )

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key, class_name="surface_wear", confidence=0.87)],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="critic-surface-wear-reject",
        max_judge_calls=1,
    )

    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    assert outcome.judge_critic_force_reject == 1
    review = outcome.review_detections[0]
    assert review["vlm_rejected"] is True
    assert review["vlm_adjusted_confidence"] <= 0.25
    assert review["vlm_judge_critic_force_reject"] is True
    assert "surface_wear_lighting_only" in review["vlm_judge_critic_reasons"]

    reason_codes = outcome.family_results[0].trust_review.review_reason_codes
    assert "judge_critic:surface_wear_lighting_only" in reason_codes
    assert "judge_critic_force_reject" in reason_codes


@pytest.mark.asyncio
async def test_shadow_memory_judge_runs_parallel_without_changing_baseline(
    monkeypatch,
    tmp_path,
):
    memory_path = tmp_path / "judge_experiences.jsonl"
    ExperienceMemoryStore(memory_path).append(
        JudgeExperienceRecord(
            record_id="memory-surface-wear-false-positive",
            job_id="prior-job",
            image_id="prior-image",
            view=ViewSlot.FRONT_FLAT.value,
            candidate_id="prior-candidate",
            family_id="surface_wear",
            original_class="surface_wear",
            final_class=None,
            human_action="deleted",
            human_reason="Deleted printed glare false positive.",
            outcome_kind="visual_false_positive",
            retrieval_tags=["visual_false_positive"],
            detector_source="rfdetr",
            model_version="judge",
            harness_version="policy",
            eligible_for_retrieval=True,
            eligible_for_training_export=True,
        )
    )
    monkeypatch.setenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", "true")
    monkeypatch.setenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", "true")
    monkeypatch.setenv("PREMIUM_EXPERIENCE_MEMORY_STORE_PATH", str(memory_path))

    crop_service = CropService()
    crop = crop_service.extract(
        _image(),
        [40.0, 60.0, 160.0, 180.0],
        ViewSlot.FRONT_FLAT,
    )
    runtime = FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    prompts = []

    async def fake_ollama_call(**kwargs):
        prompt = kwargs["user_text"]
        prompts.append(prompt)
        if "Prior visual false-positive caution examples" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.18,
                    "corrected_class": "none",
                    "reason": "Memory-context judge sees glare-like texture.",
                    "impostor_hypothesis": "glare",
                }
            )
        return json.dumps(
            {
                "verdict": "confirm",
                "adjusted_severity": 1,
                "adjusted_confidence": 0.89,
                "corrected_class": "same",
                "canonical_class": "surface_wear",
                "subtype": "other_uncertain",
                "severity_label": "minor",
                "severity_score_1_to_10": 3,
                "deduction_points_suggested": 0,
                "impostor_hypothesis": "none",
                "visual_evidence": "Physical surface wear on the paper.",
                "reason": "Visible paper rub.",
            }
        )

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[_detection(crop.key, class_name="surface_wear", confidence=0.86)],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="shadow-memory-current-job",
        max_judge_calls=1,
    )

    assert len(prompts) == 2
    assert "Prior accepted examples" not in prompts[0]
    assert "Prior accepted examples" not in prompts[1]
    assert "Prior visual false-positive caution examples" in prompts[1]
    assert outcome.shadow_memory_judge_calls == 1
    assert outcome.shadow_memory_judge_successes == 1
    assert len(outcome.accepted_detections) == 1
    accepted = outcome.accepted_detections[0]
    assert accepted["vlm_shadow_memory_judge_verdict"] == "reject"
    assert accepted["vlm_shadow_memory_retrieved_example_counts"] == {
        "success": 0,
        "caution": 1,
        "correction": 0,
    }
    assert accepted["vlm_shadow_memory_allowed_buckets"] == ["caution", "correction"]
    assert accepted["vlm_shadow_memory_judge_agrees"] is False
    assert accepted["vlm_shadow_memory_judge_delta"] == {
        "baseline_verdict": "confirm",
        "shadow_verdict": "reject",
        "verdict_agrees": False,
        "baseline_class": "surface_wear",
        "shadow_class": None,
        "class_agrees": False,
        "confidence_delta": -0.71,
    }
    assert accepted["vlm_description"] == "Visible paper rub.; Physical surface wear on the paper."


@pytest.mark.asyncio
async def test_qwen_codex_non_edge_disagreement_uses_critic_and_preserves_telemetry(
    monkeypatch,
):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "surface_wear")
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_judge_flow_enabled = True
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    prompts = []

    async def fake_ollama_call(**kwargs):
        prompt = kwargs["user_text"]
        prompts.append(prompt)
        if "second-pass comic grading critic" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.91,
                    "corrected_class": "same",
                    "canonical_class": "surface_wear",
                    "visual_evidence": "Critic sees matte paper rub in context and zoom.",
                    "reason": "Subtle but physical rub survives the context cross-check.",
                }
            )
        if "context-first candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.19,
                    "corrected_class": "none",
                    "visual_evidence": "Context pass sees likely printed tone variation.",
                    "reason": "Full-cover context makes this look like printed artwork.",
                }
            )
        if "zoom/enhanced candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.86,
                    "corrected_class": "same",
                    "canonical_class": "surface_wear",
                    "visual_evidence": "Zoom pass sees a small dull abrasion.",
                    "reason": "Enhanced crop shows paper-surface rub.",
                }
            )
        raise AssertionError("unexpected Qwen-Codex prompt")

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="qwen-codex-non-edge",
        max_judge_calls=1,
    )

    assert len(prompts) == 3
    assert "context-first candidate sheet" in prompts[0]
    assert "zoom/enhanced candidate sheet" in prompts[1]
    assert "second-pass comic grading critic" in prompts[2]
    assert "Schema:" not in prompts[2]
    assert all("  * outcome_kind=" not in prompt for prompt in prompts[:2])
    assert outcome.vlm_calls == 3
    assert outcome.vlm_successes == 1
    assert len(outcome.accepted_detections) == 1
    accepted = outcome.accepted_detections[0]
    assert accepted["vlm_verdict"] == "confirm"
    assert accepted["vlm_judge_call_count"] == 3
    assert accepted["vlm_judge_visual_pass"] == "final"
    assert accepted["vlm_qwen_codex_flow"] == "context_zoom_disagreement_edge_consensus"
    assert accepted["vlm_final_judge_source"] == "skeptical_non_edge"
    assert accepted["vlm_arbitration_reason"] == (
        "disagreement critic resolved non-edge context/zoom conflict"
    )
    assert accepted["vlm_edge_consensus_required"] is False
    assert accepted["vlm_edge_consensus_met"] is False
    assert accepted["vlm_context_verdict"] == "reject"
    assert accepted["vlm_zoom_verdict"] == "confirm"
    assert accepted["vlm_critic_verdict"] == "confirm"
    assert accepted["vlm_visual_packet_ids"]["context"] == detection["judge_context_crop_key"]
    assert accepted["vlm_visual_packet_ids"]["zoom"] == detection["judge_zoom_crop_key"]
    assert accepted["vlm_visual_packet_ids"]["critic"]
    assert accepted["crop_artifact_ids"]["judge_context"] == detection["judge_context_crop_key"]
    assert accepted["crop_artifact_ids"]["judge_zoom"] == detection["judge_zoom_crop_key"]
    assert accepted["crop_artifact_ids"]["judge_critic"]


@pytest.mark.asyncio
async def test_qwen_codex_box_edit_delete_skips_disagreement_critic(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "crease_bend")
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_judge_flow_enabled = True
    runtime._qwen_codex_box_edit_lane_enabled = True
    runtime._qwen_codex_box_edit_backend = "ollama"
    runtime._qwen_codex_box_edit_model = "gemini-editor"
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    calls = []

    async def fake_ollama_call(**kwargs):
        prompt = kwargs["user_text"]
        calls.append({"model": kwargs["model"], "prompt": prompt})
        if kwargs["model"] == "gemini-editor":
            assert "fast geometry editor" in prompt
            return json.dumps(
                {
                    "action": "delete_box",
                    "confidence": 0.93,
                    "visual_evidence": "The target box is on white scan background.",
                    "reason": "Coordinates place the candidate bbox in scan background, not on cover paper.",
                }
            )
        if "second-pass comic grading critic" in prompt:
            raise AssertionError("box-edit delete should skip the semantic critic")
        if "context-first candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.18,
                    "corrected_class": "none",
                    "visual_evidence": "Context pass sees scan background.",
                    "reason": "The bbox coordinates place this target on scan background, not on the cover.",
                }
            )
        if "zoom/enhanced candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.82,
                    "corrected_class": "same",
                    "canonical_class": "crease_bend",
                    "visual_evidence": "Zoom pass sees a possible line.",
                    "reason": "Enhanced crop may show a crease-like cue.",
                }
            )
        raise AssertionError("unexpected Qwen-Codex prompt")

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="qwen-codex-box-edit-delete",
        max_judge_calls=1,
    )

    assert [call["model"] for call in calls] == ["fake-vlm", "fake-vlm", "gemini-editor"]
    assert outcome.vlm_calls == 3
    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_verdict"] == "reject"
    assert review["vlm_edit_lane_attempted"] is True
    assert review["vlm_edit_lane_action"] == "delete_box"
    assert review["vlm_critic_skipped_by_edit_lane"] is True
    assert review["vlm_critic_skip_reason"] == "box_edit_delete_box"
    assert review["vlm_judge_timing"]["calls_by_role"]["edit_lane"] == 1
    assert "cloud_critic" not in review["vlm_judge_timing"]["calls_by_role"]


@pytest.mark.asyncio
async def test_qwen_codex_box_edit_needs_critic_preserves_telemetry(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "crease_bend")
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_judge_flow_enabled = True
    runtime._qwen_codex_box_edit_lane_enabled = True
    runtime._qwen_codex_box_edit_backend = "ollama"
    runtime._qwen_codex_box_edit_model = "gemini-editor"
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    calls = []

    async def fake_ollama_call(**kwargs):
        prompt = kwargs["user_text"]
        calls.append({"model": kwargs["model"], "prompt": prompt})
        if kwargs["model"] == "gemini-editor":
            return json.dumps(
                {
                    "action": "needs_critic",
                    "confidence": 0.64,
                    "visual_evidence": "The box is on-cover, but the cue may be print.",
                    "reason": "Geometry looks acceptable; class/existence is still semantic.",
                }
            )
        if "second-pass comic grading critic" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.90,
                    "corrected_class": "same",
                    "canonical_class": "crease_bend",
                    "visual_evidence": "Critic sees a physical gloss break crossing print.",
                    "reason": "The line survives context and zoom as paper deformation.",
                }
            )
        if "context-first candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.18,
                    "corrected_class": "none",
                    "visual_evidence": "Context pass sees possible printed line.",
                    "reason": "The bbox coordinates place this target on scan background, not on the cover.",
                }
            )
        if "zoom/enhanced candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.82,
                    "corrected_class": "same",
                    "canonical_class": "crease_bend",
                    "visual_evidence": "Zoom pass sees a possible line.",
                    "reason": "Enhanced crop may show a crease-like cue.",
                }
            )
        raise AssertionError("unexpected Qwen-Codex prompt")

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="qwen-codex-box-edit-needs-critic",
        max_judge_calls=1,
    )

    assert [call["model"] for call in calls] == [
        "fake-vlm",
        "fake-vlm",
        "gemini-editor",
        "fake-vlm",
    ]
    assert outcome.vlm_calls == 4
    assert len(outcome.accepted_detections) == 1
    accepted = outcome.accepted_detections[0]
    assert accepted["vlm_verdict"] == "confirm"
    assert accepted["vlm_edit_lane_attempted"] is True
    assert accepted["vlm_edit_lane_action"] == "needs_critic"
    assert accepted["vlm_critic_skipped_by_edit_lane"] is False
    assert accepted["vlm_judge_timing"]["calls_by_role"]["edit_lane"] == 1
    assert accepted["vlm_judge_timing"]["calls_by_role"]["local_vlm"] == 3
    assert accepted["vlm_critic_verdict"] == "confirm"


@pytest.mark.asyncio
async def test_qwen_codex_kimi_disagreement_critic_replaces_third_qwen_call(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "surface_wear")
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_judge_flow_enabled = True
    runtime._qwen_codex_kimi_disagreement_critic_enabled = True
    runtime._qwen_codex_kimi_disagreement_model = "kimi-k2.7-code:cloud"
    runtime._qwen_codex_kimi_disagreement_backend = "ollama"
    runtime._qwen_codex_kimi_confirm_mode = "review"
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    calls = []

    async def fake_ollama_call(**kwargs):
        prompt = kwargs["user_text"]
        calls.append(
            {
                "model": kwargs["model"],
                "prompt": prompt,
                "image_count": len(kwargs.get("image_b64s") or []),
            }
        )
        if kwargs["model"] == "kimi-k2.7-code:cloud":
            assert "Cloud escalation critic" in prompt
            assert len(kwargs.get("image_b64s") or []) == 2
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.18,
                    "corrected_class": "none",
                    "visual_evidence": "Kimi sees printed art texture, not surface wear.",
                    "reason": "The zoom cue does not survive context.",
                }
            )
        if "second-pass comic grading critic" in prompt:
            raise AssertionError("Kimi success should avoid the third local Qwen critic")
        if "context-first candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.19,
                    "corrected_class": "none",
                    "visual_evidence": "Context pass sees likely printed tone variation.",
                    "reason": "Full-cover context makes this look like printed artwork.",
                }
            )
        if "zoom/enhanced candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.86,
                    "corrected_class": "same",
                    "canonical_class": "surface_wear",
                    "visual_evidence": "Zoom pass sees a small dull abrasion.",
                    "reason": "Enhanced crop shows paper-surface rub.",
                }
            )
        raise AssertionError("unexpected Qwen-Codex prompt")

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="qwen-codex-kimi-disagreement",
        max_judge_calls=1,
    )

    assert [call["model"] for call in calls] == [
        "fake-vlm",
        "fake-vlm",
        "kimi-k2.7-code:cloud",
    ]
    assert [call["image_count"] for call in calls] == [1, 1, 2]
    assert outcome.vlm_calls == 3
    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_verdict"] == "reject"
    assert review["vlm_final_judge_source"] == "skeptical_non_edge"
    assert review["vlm_critic_verdict"] == "reject"
    assert review["vlm_critic_model"] == "kimi-k2.7-code:cloud"
    assert review["vlm_critic_provider"] == "ollama_cloud"
    assert review["vlm_judge_role"] == "cloud_critic"
    assert review["vlm_judge_role_label"] == "cloud-critic"
    assert review["vlm_judge_stage"] == "critic"
    assert review["vlm_qwen_codex_cloud_critic_used"] is True
    assert review["vlm_qwen_codex_cloud_critic_role"] == "cloud_critic"
    assert review["vlm_qwen_codex_cloud_critic_label"] == "cloud-critic"
    assert review["vlm_qwen_codex_cloud_critic_confirm_downgraded"] is False
    assert review["vlm_judge_timing"]["calls_by_role"]["cloud_critic"] == 1


@pytest.mark.asyncio
async def test_qwen_codex_kimi_confirm_routes_to_review_by_default(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "corner_wear")
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_judge_flow_enabled = True
    runtime._qwen_codex_kimi_disagreement_critic_enabled = True
    runtime._qwen_codex_kimi_disagreement_model = "kimi-k2.7-code:cloud"
    runtime._qwen_codex_kimi_disagreement_backend = "ollama"
    runtime._qwen_codex_kimi_confirm_mode = "review"
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    async def fake_ollama_call(**kwargs):
        prompt = kwargs["user_text"]
        if kwargs["model"] == "kimi-k2.7-code:cloud":
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.82,
                    "corrected_class": "same",
                    "canonical_class": "corner_wear",
                    "visual_evidence": "Kimi sees subtle paper fiber loss at the corner.",
                    "reason": "Physical corner wear appears visible in both packets.",
                }
            )
        if "second-pass comic grading critic" in prompt:
            raise AssertionError("Kimi success should avoid the third local Qwen critic")
        if "context-first candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.20,
                    "corrected_class": "none",
                    "visual_evidence": "Context pass is cautious about a clean page edge.",
                    "reason": "Context alone is not decisive.",
                }
            )
        if "zoom/enhanced candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.84,
                    "corrected_class": "same",
                    "canonical_class": "corner_wear",
                    "visual_evidence": "Zoom pass sees subtle corner fibers.",
                    "reason": "Enhanced crop suggests physical wear.",
                }
            )
        raise AssertionError("unexpected Qwen-Codex prompt")

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="qwen-codex-kimi-confirm-review",
        max_judge_calls=1,
    )

    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_verdict"] == "review_rebox_reclass"
    assert review["vlm_uncertain"] is True
    assert review["vlm_qwen_codex_cloud_critic_used"] is True
    assert review["vlm_qwen_codex_cloud_critic_confirm_downgraded"] is True
    assert review["vlm_qwen_codex_cloud_critic_role"] == "cloud_critic"
    assert review["vlm_qwen_codex_cloud_critic_label"] == "cloud-critic"
    assert review["vlm_review_recommended"] is True
    assert "cloud_critic_confirm_requires_qwen_or_human_review" in review["vlm_review_reasons"]
    assert "kimi_cloud_critic_confirm_requires_qwen_or_human_review" in review["vlm_review_reasons"]


def test_qwen_codex_non_edge_unparseable_critic_routes_to_review():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={"class_name": "corner_wear"},
        context_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.72,
            "reason": "Context shows physical corner wear.",
            "visual_evidence": "Blunted corner with exposed paper fibers.",
        },
        zoom_judge={
            "verdict": "uncertain",
            "adjusted_severity": 2,
            "adjusted_confidence": 0.50,
            "reason": "judge_json_parse_failed",
        },
        critic_judge={
            "verdict": "uncertain",
            "adjusted_severity": 2,
            "adjusted_confidence": 0.50,
            "reason": "judge_json_parse_failed",
        },
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "review_rebox_reclass"
    assert final["final_judge_source"] == "critic_failure_review"
    assert final["arbitration_reason"] == (
        "critic unavailable during context/zoom disagreement; routed to retry/escalation "
        "instead of treating either primary pass as final visual evidence"
    )
    assert final["qwen_codex_critic_failure_review"] is True
    assert final["review_recommended"] is True
    assert final["review_reasons"] == ["critic_unavailable_context_zoom_disagreement"]
    assert final["context_verdict"] == "confirm"
    assert final["zoom_verdict"] == "uncertain"
    assert final["critic_verdict"] == "uncertain"


@pytest.mark.asyncio
async def test_qwen_codex_skips_recall_critic_on_double_reject_hygiene(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "surface_wear")
    detection["consensus_sources"] = ["human_added"]
    detection["consensus_count"] = 1
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_judge_flow_enabled = True
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    prompts = []

    async def fake_ollama_call(**kwargs):
        prompt = kwargs["user_text"]
        prompts.append(prompt)
        if "second-pass comic grading critic" in prompt:
            raise AssertionError("double-reject printed-art hygiene should skip critic")
        if "context-first candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.18,
                    "corrected_class": "none",
                    "visual_evidence": "Decorative background texture, no abrasion.",
                    "reason": "Full-cover context shows normal artwork, not physical surface wear.",
                }
            )
        if "zoom/enhanced candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.17,
                    "corrected_class": "none",
                    "visual_evidence": "Halftone print texture continues through the box.",
                    "reason": "Zoom shows printed texture, not ink loss or gloss break.",
                }
            )
        raise AssertionError("unexpected Qwen-Codex prompt")

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="qwen-codex-double-reject-hygiene",
        max_judge_calls=1,
    )

    assert len(prompts) == 2
    assert outcome.vlm_calls == 2
    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_verdict"] == "reject"
    assert review["vlm_final_judge_source"] == "context_zoom_agreement"
    assert review["vlm_critic_verdict"] == ""
    assert review["vlm_qwen_codex_run_hygiene_flags"] == [
        "printed_art_texture_collision"
    ]


@pytest.mark.asyncio
async def test_qwen_codex_runs_recall_critic_on_supported_surface_double_reject_hygiene(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "surface_wear")
    detection["consensus_sources"] = ["human_added", "rfdetr:8+yolo_sahi:16718A81D5BD"]
    detection["consensus_count"] = 2
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_judge_flow_enabled = True
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    prompts = []

    async def fake_ollama_call(**kwargs):
        prompt = kwargs["user_text"]
        prompts.append(prompt)
        if "Agreement recall audit" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 2,
                    "adjusted_confidence": 0.78,
                    "corrected_class": "same",
                    "visual_evidence": "A small surface abrasion with rubbed ink and gloss loss crosses the print.",
                    "reason": "The mark sits on top of the printed image as physical surface disruption, not decorative texture.",
                }
            )
        if "context-first candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.18,
                    "corrected_class": "none",
                    "visual_evidence": "Decorative background texture, no abrasion.",
                    "reason": "Full-cover context shows normal printed artwork, not physical surface wear.",
                }
            )
        if "zoom/enhanced candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.17,
                    "corrected_class": "none",
                    "visual_evidence": "Halftone print texture continues through the box.",
                    "reason": "Zoom shows printed texture, not ink loss or gloss break.",
                }
            )
        raise AssertionError("unexpected Qwen-Codex prompt")

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="qwen-codex-supported-double-reject-hygiene",
        max_judge_calls=1,
    )

    assert len(prompts) == 3
    assert outcome.vlm_calls == 3
    assert len(outcome.accepted_detections) == 1
    accepted = outcome.accepted_detections[0]
    assert accepted["vlm_verdict"] == "confirm"
    assert accepted["vlm_final_judge_source"] == "agreement_recall_critic"
    assert accepted["vlm_critic_verdict"] == "confirm"
    assert set(accepted["vlm_qwen_codex_run_hygiene_flags"]) == {
        "printed_art_collision",
        "printed_art_texture_collision",
    }


def test_qwen_codex_compact_reviewer_prompt_includes_class_specific_recall_rules():
    runtime = FamilyLaneRuntime(CropService())

    crease_prompt = runtime._qwen_codex_compact_reviewer_prompt(
        packet=SimpleNamespace(candidate_class="crease_bend"),
        active_memory=None,
        visual_pass="context",
    )
    staple_prompt = runtime._qwen_codex_compact_reviewer_prompt(
        packet=SimpleNamespace(candidate_class="staple_issue"),
        active_memory=None,
        visual_pass="zoom",
    )

    assert "title or lettering areas" in crease_prompt
    assert "gloss break" in crease_prompt
    assert "staple prongs" in staple_prompt
    assert "paper-layer separation" in staple_prompt


def test_qwen_codex_corner_context_micro_wear_can_override_zoom_reject_inside_image():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={"class_name": "corner_wear", "bbox": [42.0, 48.0, 38.0, 36.0]},
        context_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.76,
            "reason": "Context shows visible rounding and fraying at an exterior corner.",
            "visual_evidence": "Visible rounding and fraying at the cover corner.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.20,
            "reason": "Zoom reads the area as smooth aging.",
            "visual_evidence": "Smooth browning without fiber loss.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.24,
            "reason": "Critic follows the zoom pass.",
            "visual_evidence": "Smooth browning.",
        },
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "corner_context_micro_wear"
    assert final["context_verdict"] == "confirm"
    assert final["zoom_verdict"] == "reject"
    assert final["critic_verdict"] == "reject"


def test_qwen_codex_corner_zoom_micro_wear_can_override_skeptical_critic_inside_image():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "corner_wear",
            "bbox": [24.0, 29.0, 46.0, 48.0],
            "consensus_count": 2,
            "consensus_sources": ["human_added", "rfdetr:8+yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.22,
            "reason": "Context reads the corner as normal aging.",
            "visual_evidence": "Clean paper edge with natural browning.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.78,
            "reason": "Zoom shows natural aging and handling wear at the corner tip.",
            "visual_evidence": "Darker discoloration, natural browning, and slight rounding at the corner tip.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.24,
            "reason": "Critic over-requires material loss.",
            "visual_evidence": "No missing chunk or exposed board.",
        },
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "corner_zoom_micro_wear"
    assert final["context_verdict"] == "reject"
    assert final["zoom_verdict"] == "confirm"
    assert final["critic_verdict"] == "reject"


def test_qwen_codex_corner_context_micro_wear_does_not_override_image_frame_corner():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={"class_name": "corner_wear", "bbox": [0.0, 0.0, 40.0, 40.0]},
        context_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.76,
            "reason": "Context claims frayed paper fibers at the corner.",
            "visual_evidence": "Frayed paper fibers and discoloration.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.20,
            "reason": "Zoom sees standard printed edge without damage.",
            "visual_evidence": "Smooth printed edge.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.24,
            "reason": "Critic rejects the image-frame corner as normal edge.",
            "visual_evidence": "Smooth printed edge with no material damage.",
        },
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "corner_image_frame_guard"
    assert final["context_verdict"] == "confirm"
    assert final["zoom_verdict"] == "reject"
    assert final["critic_verdict"] == "reject"


def test_qwen_codex_corner_image_corner_guard_overrides_vlm_confirmations():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={"class_name": "corner_wear", "bbox": [0.0, 0.0, 40.0, 40.0]},
        context_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.76,
            "reason": "Context claims frayed paper fibers at the scan corner.",
            "visual_evidence": "Frayed paper fibers.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.74,
            "reason": "Zoom claims slight corner rounding.",
            "visual_evidence": "Slight rounding at the outer edge.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.80,
            "reason": "Critic follows the local passes.",
            "visual_evidence": "Subtle fraying and fiber loss.",
        },
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "corner_image_frame_guard"
    assert final["critic_verdict"] == "confirm"
    assert "scan image corner" in final["arbitration_reason"]


def test_qwen_codex_reference_comparator_resolves_corner_false_positive():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={"class_name": "corner_wear", "bbox": [120.0, 140.0, 40.0, 40.0]},
        context_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.76,
            "reason": "Context claims frayed paper fibers at the corner.",
            "visual_evidence": "Frayed paper fibers and discoloration.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.20,
            "reason": "Zoom sees standard printed edge without damage.",
            "visual_evidence": "Smooth printed edge.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.80,
            "reason": "Critic follows context.",
            "visual_evidence": "Frayed paper fibers.",
        },
        reference_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.18,
            "reason": "Clean reference shows the same printed corner edge.",
            "visual_evidence": "Same corner shape is present in the reference cover.",
        },
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "reference": "ref-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "reference_comparator"
    assert final["reference_verdict"] == "reject"
    assert final["context_verdict"] == "confirm"
    assert final["critic_verdict"] == "confirm"


def test_qwen_codex_reference_confirm_needs_local_corroboration():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "surface_wear",
            "bbox": [120.0, 140.0, 40.0, 40.0],
            "clean_reference_comparator_available": True,
        },
        context_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.72,
            "reason": "Context sees possible corner wear.",
            "visual_evidence": "Possible frayed paper fibers.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.20,
            "reason": "Zoom sees a smooth printed edge.",
            "visual_evidence": "No local material loss.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.22,
            "reason": "Critic agrees the local target is normal edge curvature.",
            "visual_evidence": "No visible fray or paper loss.",
        },
        reference_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.78,
            "reason": "Reference is cleaner and straighter.",
            "visual_evidence": "Frayed paper fibers absent from reference.",
        },
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "reference": "ref-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "skeptical_non_edge"
    assert final["reference_verdict"] == "confirm"


def test_qwen_codex_edge_consensus_survives_reference_reject_with_material_evidence():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "tear_chip",
            "bbox": [120.0, 140.0, 80.0, 40.0],
            "consensus_count": 3,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "ollama:ministral-3:14b",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
            ],
            "clean_reference_comparator_available": True,
        },
        context_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.20,
            "reason": "Context reads the target as printed price-box art.",
            "visual_evidence": "Printed typography.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.84,
            "reason": "Zoom sees exposed white backing and irregular torn edge.",
            "visual_evidence": "Exposed white backing and torn fibers.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.22,
            "reason": "Critic remains skeptical of printed art.",
            "visual_evidence": "No clear material loss in context.",
        },
        reference_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.18,
            "reason": "Reference maps the target to matching printed price-box art.",
            "visual_evidence": "Same printed typography appears in reference.",
        },
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "reference": "ref-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "edge_consensus"
    assert final["edge_consensus_met"] is True
    assert final["reference_verdict"] == "reject"


def test_qwen_codex_tear_chip_edge_consensus_accepts_two_source_zoom_and_critic_fibers():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "tear_chip",
            "bbox": [108.1, 26.4, 205.4, 42.0],
            "consensus_count": 2,
            "consensus_sources": ["ollama:nemotron3:33b", "rfdetr:8+yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.20,
            "reason": "Context reads the mark as printed banner art.",
            "visual_evidence": "Printed banner art.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.84,
            "reason": "Zoom sees exposed white backing and torn fibers at the top edge.",
            "visual_evidence": "Exposed white backing and torn fibers at top edge.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.82,
            "reason": "Critic confirms exposed white backing and torn fibers under printed banner text.",
            "visual_evidence": "Exposed white backing and torn fibers in the paper layer.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "edge_consensus"
    assert final["edge_consensus_met"] is True


def test_qwen_codex_staple_zoom_structural_rescue_allows_spine_side_fiber_damage():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "staple_issue",
            "bbox": [788.0, 840.0, 46.0, 82.0],
            "view": "back_flat",
            "consensus_count": 2,
            "consensus_sources": ["human_added", "rfdetr:8+yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.20,
            "reason": "Context reads the target as printed typography.",
            "visual_evidence": "Printed text boundary near Send No Money area.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.84,
            "reason": "Visible torn fibers around staple prong with exposed paper layers and material loss at staple site.",
            "visual_evidence": "Staple prong, torn fibers, exposed paper layers, and material loss.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Critic calls the target printed ad text.",
            "visual_evidence": "No physical paper discontinuity visible in context.",
        },
        reference_judge=None,
        image_width=900,
        image_height=840,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "edge_consensus"
    assert final["edge_consensus_met"] is True
    assert "staple-specific zoom structural evidence" in final["arbitration_reason"]
    assert final["critic_verdict"] == "reject"


def test_qwen_codex_staple_confirm_agreement_allows_spine_side_break_without_visible_metal():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "staple_issue",
            "bbox": [25.1, 283.2, 42.2, 88.8],
            "view": "front_flat",
            "consensus_count": 2,
            "consensus_sources": ["ollama:nemotron3:33b", "rfdetr:8+yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.76,
            "reason": "Spine-side paper separation consistent with staple pull-through.",
            "visual_evidence": "Torn fibers and paper separation at the spine edge.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.80,
            "reason": "Damage appears caused by staple breaking through the paper.",
            "visual_evidence": "Paper separation at the spine edge with radiating stress lines.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.20,
            "reason": "No visible metal staple.",
            "visual_evidence": "Staple prong is not visible.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "context_zoom_agreement"
    assert final["critic_verdict"] == "reject"


def test_qwen_codex_staple_edge_consensus_rejects_hypothetical_prong_attachment():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "staple_issue",
            "bbox": [20.7, 880.8, 43.1, 82.8],
            "view": "front_flat",
            "consensus_count": 3,
            "consensus_sources": ["ollama:nemotron3:33b", "rfdetr:8+yolo_sahi:16718A81D5BD", "vlm"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.20,
            "reason": "Context shows printed speech bubble and clean page edge.",
            "visual_evidence": "No visible staple prongs, torn fibers, or staple-related damage.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.82,
            "reason": "Exposed white backing and paper separation near spine edge indicating staple stress.",
            "visual_evidence": "Paper separation near a spine edge.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.86,
            "reason": "Visible material loss where staple prongs would attach.",
            "visual_evidence": "Exposed white backing and paper separation where staple prongs would attach.",
        },
        reference_judge=None,
        image_width=900,
        image_height=840,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "edge_consensus"
    assert final["edge_consensus_met"] is False
    assert final["context_verdict"] == "reject"
    assert final["critic_verdict"] == "confirm"


def test_qwen_codex_edge_consensus_review_rescue_is_default_off():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "tear_chip",
            "bbox": [240.0, 412.0, 44.0, 31.0],
            "consensus_count": 1,
            "consensus_sources": ["rfdetr:8+yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.18,
            "reason": "Context reads this as printed color transition.",
            "visual_evidence": "Printed color transition with no broad material loss.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.82,
            "reason": "Zoom sees a tiny irregular edge nick with exposed backing.",
            "visual_evidence": "Irregular nick and exposed white backing.",
        },
        critic_judge={
            "verdict": "review_rebox_reclass",
            "adjusted_confidence": 0.52,
            "reason": "Physical cue may be present, but the tight box needs review.",
            "visual_evidence": "Possible torn fibers beside the target box.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "edge_consensus"
    assert final["edge_consensus_met"] is False
    assert "qwen_codex_edge_consensus_review_rescue_applied" not in final


def test_qwen_codex_tear_chip_edge_consensus_review_rescue_routes_to_review(monkeypatch):
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_EDGE_CONSENSUS_REVIEW_RESCUE", "true")
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "tear_chip",
            "bbox": [240.0, 412.0, 44.0, 31.0],
            "consensus_count": 1,
            "consensus_sources": ["rfdetr:8+yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.18,
            "reason": "Context reads this as printed color transition.",
            "visual_evidence": "Printed color transition with no broad material loss.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.82,
            "reason": "Zoom sees a tiny irregular edge nick with exposed backing.",
            "visual_evidence": "Irregular nick and exposed white backing.",
        },
        critic_judge={
            "verdict": "review_rebox_reclass",
            "adjusted_confidence": 0.52,
            "reason": "Physical cue may be present, but the tight box needs review.",
            "visual_evidence": "Possible torn fibers beside the target box.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "review_rebox_reclass"
    assert final["confirmed"] is False
    assert final["final_judge_source"] == "edge_consensus_review_rescue"
    assert final["edge_consensus_met"] is False
    assert final["qwen_codex_edge_consensus_review_rescue_applied"] is True
    assert "edge_consensus_zoom_physical_critic_review_rescue" in final["review_reasons"]


def test_qwen_codex_staple_edge_consensus_review_rescue_routes_to_review(monkeypatch):
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_EDGE_CONSENSUS_REVIEW_RESCUE", "true")
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "staple_issue",
            "bbox": [370.0, 640.0, 38.0, 74.0],
            "view": "front_flat",
            "consensus_count": 1,
            "consensus_sources": ["rfdetr:8+yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.20,
            "reason": "Context reads the area as printed ad text.",
            "visual_evidence": "Printed ad text and normal paper margin.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.80,
            "reason": "Zoom sees pulled paper and torn fibers in a staple-zone mark.",
            "visual_evidence": "Pulled paper, torn fibers, and local attachment damage.",
        },
        critic_judge={
            "verdict": "review_rebox_reclass",
            "adjusted_confidence": 0.50,
            "reason": "There is possible staple-zone damage, but the box should be verified.",
            "visual_evidence": "Possible staple-zone torn fibers just beside the box.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "review_rebox_reclass"
    assert final["confirmed"] is False
    assert final["final_judge_source"] == "edge_consensus_review_rescue"
    assert final["edge_consensus_met"] is False
    assert final["qwen_codex_edge_consensus_review_rescue_applied"] is True
    assert "edge_consensus_zoom_physical_critic_review_rescue" in final["review_reasons"]


def test_qwen_codex_recall_critic_does_not_rescue_tear_chip_reject_agreement_without_zoom_support():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "tear_chip",
            "bbox": [270.0, 775.0, 128.4, 41.8],
            "consensus_count": 3,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "ollama:ministral-3:14b",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
            ],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.20,
            "reason": "Printed green banner art.",
            "visual_evidence": "Printed art with no physical damage visible.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Printed mesh pattern.",
            "visual_evidence": "No exposed backing visible.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.82,
            "reason": "Recall pass sees exposed white backing and irregular torn edge.",
            "visual_evidence": "Exposed white backing and irregular torn edge at the cover edge.",
        },
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "context_zoom_agreement"
    assert final["edge_consensus_met"] is False


def test_qwen_codex_tear_chip_edge_recall_critic_accepts_slight_chipping():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "tear_chip",
            "bbox": [289.2, 15.2, 147.0, 29.6],
            "consensus_count": 3,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "ollama:ministral-3:14b",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
            ],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "Top margin looked like a clean printed border.",
            "visual_evidence": "Printed panel border with clean edge in broad context.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Zoom pass over-weighted the designed dark top band.",
            "visual_evidence": "No large missing material or exposed backing visible.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.82,
            "reason": "Recall pass sees slight physical chipping along the actual top paper edge.",
            "visual_evidence": "Tiny chip, small nick, and worn paper edge on the cover edge.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "agreement_recall_critic"
    assert final["edge_consensus_met"] is True
    assert final["context_verdict"] == "reject"
    assert final["zoom_verdict"] == "reject"
    assert final["critic_verdict"] == "confirm"


def test_qwen_codex_tear_chip_context_material_rescue_requires_three_sources():
    runtime = FamilyLaneRuntime(CropService())

    base_detection = {
        "class_name": "tear_chip",
        "bbox": [270.0, 775.0, 128.4, 41.8],
        "consensus_sources": [
            "facebook/dinov3-vits16-pretrain-lvd1689m",
            "ollama:ministral-3:14b",
            "rfdetr:8+yolo_sahi:16718A81D5BD",
        ],
    }
    context_judge = {
        "verdict": "confirm",
        "adjusted_confidence": 0.78,
        "reason": "Exposed white backing at bottom edge, indicating physical tear in cover paper.",
        "visual_evidence": "Exposed white backing and physical layer break.",
    }
    zoom_judge = {
        "verdict": "reject",
        "adjusted_confidence": 0.24,
        "reason": "Zoom reads the area as printed green banner.",
        "visual_evidence": "Green printed band.",
    }
    critic_judge = {
        "verdict": "reject",
        "adjusted_confidence": 0.24,
        "reason": "Critic follows the printed-banner interpretation.",
        "visual_evidence": "No torn fibers visible in zoom.",
    }

    accepted = runtime._arbitrate_qwen_codex_judges(
        detection={**base_detection, "consensus_count": 3},
        context_judge=context_judge,
        zoom_judge=zoom_judge,
        critic_judge=critic_judge,
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )
    rejected = runtime._arbitrate_qwen_codex_judges(
        detection={
            **base_detection,
            "consensus_count": 2,
            "consensus_sources": [
                "ollama:nemotron3:33b",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
            ],
        },
        context_judge=context_judge,
        zoom_judge=zoom_judge,
        critic_judge=critic_judge,
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert accepted["verdict"] == "confirm"
    assert accepted["final_judge_source"] == "edge_consensus"
    assert accepted["edge_consensus_met"] is True
    assert "three non-VLM proposal sources" in accepted["arbitration_reason"]
    assert rejected["verdict"] == "reject"
    assert rejected["edge_consensus_met"] is False


def test_qwen_codex_tear_chip_context_material_rescue_accepts_two_source_top_edge_fibers():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "tear_chip",
            "bbox": [108.1, 26.4, 205.4, 42.0],
            "consensus_count": 2,
            "consensus_sources": ["ollama:nemotron3:33b", "rfdetr:8+yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.78,
            "reason": "Irregular edge nick at top with visible white backing and torn fibers.",
            "visual_evidence": "Visible white backing and torn fibers at the top edge.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Zoom reads the color mark as printed design.",
            "visual_evidence": "Printed purple mark without material loss.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Critic follows the printed-design interpretation.",
            "visual_evidence": "Printed design element.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "edge_consensus"
    assert final["edge_consensus_met"] is True


def test_qwen_codex_tear_chip_context_rescue_rejects_off_book_frame_artifact():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "tear_chip",
            "bbox": [0.0, 822.7, 21.0, 26.3],
            "consensus_count": 4,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "ollama:ministral-3:14b",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
                "vlm",
            ],
        },
        context_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.78,
            "reason": "Context over-reads the scan-frame edge as exposed paper fibers.",
            "visual_evidence": "Exposed paper fibers and irregular edge nicks at corner.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Zoom identifies an off-book frame artifact.",
            "visual_evidence": "Uniform white artifact with no visible torn fibers or material loss.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Likely scan/compression noise on an off-book printed edge.",
            "visual_evidence": "Uniform white artifact with no visible torn fibers or material loss.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "edge_consensus"
    assert final["edge_consensus_met"] is False


def test_qwen_codex_recall_critic_rescues_tall_crease_reject_agreement():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "crease_bend",
            "bbox": [390.0, 28.0, 172.0, 324.0],
            "consensus_count": 2,
            "consensus_sources": ["ollama:nemotron3:33b", "rfdetr:8+yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "Printed title art.",
            "visual_evidence": "Printed Fantastic title area.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Line aligns with printed text.",
            "visual_evidence": "No paper deformation found.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.83,
            "reason": "Recall pass sees a vertical crease with gloss break crossing printed title art.",
            "visual_evidence": "Vertical crease and paper deformation crossing the title.",
        },
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "agreement_recall_critic"
    assert final["critic_verdict"] == "confirm"


def test_qwen_codex_recall_critic_rescues_lower_outer_crease_reject_agreement():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "crease_bend",
            "bbox": [765.5, 1113.6, 54.0, 63.6],
            "view": "front_flat",
            "consensus_count": 2,
            "consensus_sources": ["ollama:nemotron3:33b", "rfdetr:8+yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "Printed typography near the lower corner.",
            "visual_evidence": "Printed typography in the target box.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Zoom initially reads the mark as printed lettering.",
            "visual_evidence": "No clear deformation found.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.82,
            "reason": "Recall pass sees a small crease crossing the lower outer cover edge.",
            "visual_evidence": "Physical crease with gloss break and paper deformation at the lower edge.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "agreement_recall_critic"
    assert final["context_verdict"] == "reject"
    assert final["zoom_verdict"] == "reject"
    assert final["critic_verdict"] == "confirm"


def test_qwen_codex_recall_critic_routes_lower_corner_crease_adjacent_wear_to_review():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "crease_bend",
            "bbox": [765.5, 1113.6, 54.0, 63.6],
            "view": "front_flat",
            "consensus_count": 2,
            "consensus_sources": ["ollama:nemotron3:33b", "rfdetr:8+yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "Printed typography near the lower corner.",
            "visual_evidence": "Printed text and typography in the target box.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "The mark is read as printed lettering.",
            "visual_evidence": "Printed text with no clear crease called out.",
        },
        critic_judge={
            "verdict": "review_rebox_reclass",
            "adjusted_confidence": 0.78,
            "reason": "Physical damage is present, but the box/class needs correction.",
            "visual_evidence": (
                "The target box captures the bottom-right corner where the paper edge "
                "is rounded, darkened, frayed, and shows corner rub/chipping distinct "
                "from the printed text above."
            ),
            "box_or_class_issue": "recheck lower-corner crease versus corner wear",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "review_rebox_reclass"
    assert final["final_judge_source"] == "agreement_recall_critic"
    assert final["critic_verdict"] == "review_rebox_reclass"


def test_qwen_codex_recall_critic_ignores_flat_crease_reject_agreement():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "crease_bend",
            "bbox": [240.0, 402.0, 45.0, 21.0],
            "consensus_count": 3,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "ollama:ministral-3:14b",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
            ],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "Printed belt buckle.",
            "visual_evidence": "Printed belt buckle/straps.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "No paper deformation.",
            "visual_evidence": "Printed fabric detail.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.80,
            "reason": "Would be a false rescue if used.",
            "visual_evidence": "Ambiguous line.",
        },
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "context_zoom_agreement"


def test_qwen_codex_crease_physical_class_mismatch_routes_to_reclass_review():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "crease_bend",
            "bbox": [22.8, 675.7, 75.6, 129.0],
            "consensus_count": 3,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "ollama:ministral-3:14b",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
            ],
        },
        context_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.72,
            "reason": "Physical paper damage visible on the edge.",
            "visual_evidence": "Physical edge wear and texture deformation at the cover edge.",
        },
        zoom_judge={
            "verdict": "review_rebox_reclass",
            "adjusted_confidence": 0.78,
            "reason": "Surface damage is visible, but there is no distinct crease line.",
            "visual_evidence": "Physical edge wear at corner with paper texture deformation.",
            "box_or_class_issue": "Looks more like surface_wear than crease_bend.",
        },
        critic_judge=None,
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key"},
    )

    assert final["verdict"] == "review_rebox_reclass"
    assert final["final_judge_source"] == "crease_rebox_reclass_guard"
    assert "non-crease" in final["arbitration_reason"]


def test_qwen_codex_crease_top_label_guard_rejects_printed_logo_edge_conflict():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "crease_bend",
            "bbox": [5.4, 114.0, 109.8, 133.2],
            "view": "front_flat",
            "consensus_count": 3,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "ollama:ministral-3:14b",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
            ],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.20,
            "reason": "Rejecting as printed art; no physical damage visible in logo area.",
            "visual_evidence": "Printed Marvel logo and LGY label text in cover artwork.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.82,
            "reason": "Zoom claims paper deformation at the spine edge.",
            "visual_evidence": "Gloss break crossing printed LGY label.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.84,
            "reason": "Critic claims a subtle paper deformation crossing the printed label.",
            "visual_evidence": "Gloss break with subtle deformation at spine edge.",
        },
        reference_judge=None,
        image_width=900,
        image_height=840,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "crease_top_label_guard"
    assert final["context_verdict"] == "reject"
    assert final["critic_verdict"] == "confirm"


def test_qwen_codex_crease_edge_zoom_recall_accepts_lower_corner_deformation():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "crease_bend",
            "bbox": [703.9, 1070.4, 114.5, 99.6],
            "view": "back_flat",
            "consensus_count": 3,
            "consensus_sources": ["human_added", "rfdetr:8+yolo_sahi:16718A81D5BD", "vlm"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "Context focuses on dashed printed border in ad form.",
            "visual_evidence": "Dashed printed border in advertisement form.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.82,
            "reason": "Gloss break and paper deformation visible along edge where cover meets backing.",
            "visual_evidence": "Subtle fold at cover corner with paper deformation and edge curvature.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Critic calls the dashed border printed art.",
            "visual_evidence": "Dashed border in advertisement form.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "crease_edge_zoom_recall"
    assert final["critic_verdict"] == "reject"


def test_qwen_codex_crease_edge_zoom_recall_ignores_interior_print_art():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "crease_bend",
            "bbox": [240.0, 402.0, 45.0, 21.0],
            "consensus_count": 3,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "ollama:ministral-3:14b",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
            ],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "Printed belt buckle.",
            "visual_evidence": "Printed belt buckle/straps.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.80,
            "reason": "Zoom claims a gloss break line on belt buckle surface.",
            "visual_evidence": "Gloss break line on belt buckle surface.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "No physical paper deformation in context.",
            "visual_evidence": "Printed fabric detail.",
        },
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "skeptical_non_edge"


def test_qwen_codex_surface_title_band_guard_rejects_small_top_band_surface_wear():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "surface_wear",
            "bbox": [437.0, 54.0, 44.0, 31.0],
            "consensus_count": 3,
            "consensus_sources": ["ollama:nemotron3:33b", "rfdetr:8+yolo_sahi:16718A81D5BD", "vlm"],
        },
        context_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.76,
            "reason": "Looks like abrasion near title lettering.",
            "visual_evidence": "Faint vertical white abrasion near title lettering.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.78,
            "reason": "Thin white lines on red background.",
            "visual_evidence": "Thin white lines indicating ink abrasion.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.19,
            "reason": "The mark is printed/production art near lettering, not surface wear.",
            "visual_evidence": "Printed title-area mark with no physical texture disruption.",
        },
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "surface_title_band_guard"
    assert "top-band" in final["arbitration_reason"]


def test_qwen_codex_surface_title_band_guard_routes_uncertain_physical_cue_to_review():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "surface_wear",
            "bbox": [437.0, 54.0, 44.0, 31.0],
            "consensus_count": 3,
            "consensus_sources": ["ollama:nemotron3:33b", "rfdetr:8+yolo_sahi:16718A81D5BD", "vlm"],
        },
        context_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.76,
            "reason": "Small irregular white speck disrupts the printed field.",
            "visual_evidence": "Non-repeating white speck with local surface disruption.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.78,
            "reason": "Zoom shows broken ink continuity and slight texture disruption.",
            "visual_evidence": "Faint abrasion and broken ink continuity between lettering strokes.",
        },
        critic_judge={
            "verdict": "review_rebox_reclass",
            "adjusted_confidence": 0.50,
            "reason": "Could be a physical abrasion, but title-band printed-art risk remains.",
            "visual_evidence": "Small non-printed white speck with possible texture disruption.",
        },
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "review_rebox_reclass"
    assert final["final_judge_source"] == "surface_title_band_review"
    assert "printed-art sensitive" in final["box_or_class_issue"]


def test_qwen_codex_surface_scratch_recall_accepts_spine_edge_context_wear():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "surface_wear",
            "bbox": [19.9, 829.2, 44.0, 67.2],
            "view": "front_flat",
            "consensus_count": 3,
            "consensus_sources": ["ollama:nemotron3:33b", "rfdetr:8+yolo_sahi:16718A81D5BD", "vlm"],
        },
        context_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.78,
            "reason": "Faint vertical white scratches near spine edge visible in enhanced crop.",
            "visual_evidence": "Thinned and irregular texture at cover edge with physical damage to cover edge.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Zoom calls the marks printed comic art.",
            "visual_evidence": "Vertical white lines consistent with printed comic artwork.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Critic rejects as printed art.",
            "visual_evidence": "No physical discontinuity visible in context.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "surface_scratch_recall"
    assert final["critic_verdict"] == "reject"


def test_qwen_codex_surface_scratch_recall_accepts_zoom_white_abrasions():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "surface_wear",
            "bbox": [642.2, 564.0, 160.6, 276.0],
            "view": "front_flat",
            "consensus_count": 3,
            "consensus_sources": ["ollama:nemotron3:33b", "vlm", "yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "Context calls it printed cover art.",
            "visual_evidence": "Printed comic art panel.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.82,
            "reason": "Visible white scratch/abrasion patterns on cover surface.",
            "visual_evidence": "Visible vertical white scratches and white abrasions.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Critic rejects as printed art texture.",
            "visual_evidence": "Printed art texture consistent with panel background.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "surface_scratch_recall"


def test_qwen_codex_surface_scratch_recall_accepts_zoom_cover_surface_abrasions():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "surface_wear",
            "bbox": [375.2, 895.2, 198.7, 216.0],
            "view": "front_flat",
            "consensus_count": 2,
            "consensus_sources": ["ollama:nemotron3:33b", "rfdetr:8+yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "Printed comic title text YELLOW EYES is part of cover art.",
            "visual_evidence": "Printed comic title text with no visible physical discontinuities.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.80,
            "reason": "Faded dark area with visible abrasions on the cover's surface.",
            "visual_evidence": (
                "Visible abrasions on the cover's surface indicating physical wear "
                "consistent with handling damage."
            ),
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Critic focuses on printed title text but does not refute the local surface abrasion.",
            "visual_evidence": "Printed comic title text YELLOW EYES.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "surface_scratch_recall"


def test_qwen_codex_surface_scratch_recall_rejects_character_uniform_art():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "surface_wear",
            "bbox": [460.2, 413.8, 82.8, 60.2],
            "view": "front_flat",
            "consensus_count": 4,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "ollama:ministral-3:14b",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
                "vlm",
            ],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "The boxed lines are printed artwork on the character's uniform.",
            "visual_evidence": "Printed artwork lines on character's uniform; no physical damage visible.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.82,
            "reason": "Zoom over-reads parallel scratch lines.",
            "visual_evidence": "Parallel scratch lines with visible abraded texture on cover.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Printed art lines on the uniform, no physical abrasion or texture break.",
            "visual_evidence": "Printed artwork lines on character's uniform visible in context; no physical abrasion or texture break.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "skeptical_non_edge"


def test_qwen_codex_surface_confirm_agreement_uses_skeptic_for_character_art_lines():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "surface_wear",
            "bbox": [460.2, 413.8, 82.8, 60.2],
            "view": "front_flat",
            "consensus_count": 3,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
                "vlm",
            ],
        },
        context_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.72,
            "reason": "Faint parallel abrasions on the character costume.",
            "visual_evidence": "Parallel light lines on the character's costume.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.76,
            "reason": "Thin light-colored scratches near printed yellow speed lines.",
            "visual_evidence": "Lines that may be printed yellow speed lines on the artwork.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "The boxed marks are normal printed character-art linework.",
            "visual_evidence": "Printed art lines on the costume; no physical abrasion inside the box.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "agreement_skeptical_critic"
    assert final["critic_verdict"] == "reject"


def test_qwen_codex_surface_confirm_agreement_routes_adjacent_wear_to_rebox_review():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "surface_wear",
            "bbox": [460.2, 413.8, 82.8, 60.2],
            "view": "front_flat",
            "consensus_count": 3,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
                "vlm",
            ],
        },
        context_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.72,
            "reason": "Faint parallel abrasions on the character costume.",
            "visual_evidence": "Parallel light lines on the character's costume.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.76,
            "reason": "Thin light-colored scratches near printed yellow speed lines.",
            "visual_evidence": "Lines that may be printed yellow speed lines on the artwork.",
        },
        critic_judge={
            "verdict": "review_rebox_reclass",
            "adjusted_confidence": 0.68,
            "reason": "The boxed lines are printed art, but surface wear is visible just to the right.",
            "visual_evidence": "Adjacent rubbed ink and dull surface wear sits next to, not inside, the target box.",
            "box_or_class_issue": "shift the bbox right onto the visible surface wear",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "review_rebox_reclass"
    assert final["final_judge_source"] == "agreement_skeptical_critic"
    assert final["critic_verdict"] == "review_rebox_reclass"


def test_qwen_codex_surface_scratch_recall_rejects_cloud_art_texture():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "surface_wear",
            "bbox": [53.4, 516.9, 48.0, 52.6],
            "view": "front_flat",
            "consensus_count": 3,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "ollama:ministral-3:14b",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
            ],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "Cloud graphic elements from comic cover artwork.",
            "visual_evidence": "Cloud graphic elements from comic cover artwork.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.80,
            "reason": "Subtle texture disruption and uneven discoloration.",
            "visual_evidence": "Uneven discoloration in the crop.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Critic identifies printed cloud artwork.",
            "visual_evidence": "Cloud graphic elements from comic cover artwork.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "skeptical_non_edge"


def test_qwen_codex_text_area_crease_recall_critic_accepts_crossing_deformation():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "crease_bend",
            "bbox": [535.1, 649.2, 137.2, 32.4],
            "view": "back_flat",
            "consensus_count": 2,
            "consensus_sources": ["ollama:nemotron3:33b", "rfdetr:8+yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "Printed typography in a 25 cent value area.",
            "visual_evidence": "Printed typography and promotional text.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Line aligns with lettering.",
            "visual_evidence": "Lettering without obvious deformation.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.82,
            "reason": "A crease crosses the printed lettering with gloss break and paper deformation.",
            "visual_evidence": "Gloss break and physical crease crossing printed text.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "agreement_recall_critic"
    assert final["critic_verdict"] == "confirm"


def test_qwen_codex_surface_reject_agreement_recall_accepts_scuffed_print_area():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "surface_wear",
            "bbox": [375.2, 895.2, 198.7, 216.0],
            "view": "front_flat",
            "consensus_count": 2,
            "consensus_sources": ["ollama:nemotron3:33b", "rfdetr:8+yolo_sahi:16718A81D5BD"],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "Target overlaps printed title text.",
            "visual_evidence": "Printed title text and dark cover art.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.24,
            "reason": "Looks like printed background texture.",
            "visual_evidence": "Printed texture without obvious abrasion.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.80,
            "reason": "Broad dull scuffed patch with rubbed ink and gloss loss on top of the print.",
            "visual_evidence": "Scuffing, rubbed ink, and gloss loss across the cover surface.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "agreement_recall_critic"
    assert final["critic_verdict"] == "confirm"


def test_qwen_codex_surface_reject_agreement_recall_keeps_decorative_border_rejected():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "surface_wear",
            "bbox": [261.6, 443.6, 24.6, 20.4],
            "view": "front_flat",
            "consensus_count": 3,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "ollama:ministral-3:14b",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
            ],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.20,
            "reason": "Printed decorative border pattern on comic cover artwork.",
            "visual_evidence": "Decorative printed border pattern.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.20,
            "reason": "Repeating printed pattern with no physical damage.",
            "visual_evidence": "Printed circular and line design.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.20,
            "reason": "No scuffing, abrasion, gloss loss, or rubbed ink visible.",
            "visual_evidence": "Decorative printed border only.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "agreement_recall_critic"
    assert final["critic_verdict"] == "reject"


def test_qwen_codex_corner_image_corner_human_added_routes_to_rebox_review():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "corner_wear",
            "bbox": [0.0, 803.9, 40.2, 36.1],
            "view": "front_flat",
            "consensus_count": 3,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "human_added",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
            ],
        },
        context_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "Context sees photo background and a clipped page edge.",
            "visual_evidence": "Box overlaps scan frame near the lower cover corner.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_confidence": 0.22,
            "reason": "Zoom crop is mostly scan background.",
            "visual_evidence": "Clean scan background, clipped cover corner nearby.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.78,
            "reason": "Physical corner wear is visible on the adjacent comic cover corner, but the bbox is clipped into the scan frame.",
            "visual_evidence": "Rounded/blunted cover corner with paper softening adjacent to the clipped box.",
        },
        reference_judge=None,
        image_width=900,
        image_height=840,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "review_rebox_reclass"
    assert final["final_judge_source"] == "corner_image_frame_rebox_critic"
    assert "rebox" in final["box_or_class_issue"]


def test_qwen_codex_corner_image_corner_without_human_added_stays_guard_reject():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={
            "class_name": "corner_wear",
            "bbox": [0.0, 0.0, 40.8, 39.3],
            "view": "front_flat",
            "consensus_count": 3,
            "consensus_sources": [
                "facebook/dinov3-vits16-pretrain-lvd1689m",
                "ollama:ministral-3:14b",
                "rfdetr:8+yolo_sahi:16718A81D5BD",
            ],
        },
        context_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.76,
            "reason": "Context claims corner wear.",
            "visual_evidence": "Possible rounded scan corner.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.76,
            "reason": "Zoom claims corner wear.",
            "visual_evidence": "Possible paper softening.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_confidence": 0.80,
            "reason": "Would be a false rescue without human-added localization support.",
            "visual_evidence": "Ambiguous image-frame corner.",
        },
        reference_judge=None,
        image_width=900,
        image_height=1200,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "corner_image_frame_guard"


def test_qwen_codex_corner_frame_guard_rejects_without_zoom_confirmation():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={"class_name": "corner_wear", "bbox": [0.0, 120.0, 40.0, 40.0]},
        context_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.76,
            "reason": "Context claims frayed paper fibers at the scan corner.",
            "visual_evidence": "Frayed paper fibers.",
        },
        zoom_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.20,
            "reason": "Zoom sees standard image-frame edge.",
            "visual_evidence": "Smooth page/image boundary.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.80,
            "reason": "Critic follows context.",
            "visual_evidence": "Frayed paper fibers.",
        },
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "corner_frame_guard"
    assert final["critic_verdict"] == "confirm"


def test_qwen_codex_corner_frame_agreement_requires_critic_confirmation():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={"class_name": "corner_wear", "bbox": [0.0, 120.0, 40.0, 40.0]},
        context_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.76,
            "reason": "Context claims frayed paper fibers at the scan corner.",
            "visual_evidence": "Frayed paper fibers.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.74,
            "reason": "Zoom claims slight corner rounding.",
            "visual_evidence": "Slight rounding at the outer edge.",
        },
        critic_judge={
            "verdict": "reject",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.22,
            "reason": "The target is a scan frame/page boundary, not cover-local damage.",
            "visual_evidence": "No localized paper fiber loss on the cover.",
        },
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "reject"
    assert final["final_judge_source"] == "corner_frame_guard"
    assert final["critic_verdict"] == "reject"


def test_qwen_codex_corner_frame_agreement_accepts_critic_confirmation():
    runtime = FamilyLaneRuntime(CropService())

    final = runtime._arbitrate_qwen_codex_judges(
        detection={"class_name": "corner_wear", "bbox": [0.0, 120.0, 40.0, 40.0]},
        context_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.76,
            "reason": "Context claims frayed paper fibers at the scan corner.",
            "visual_evidence": "Frayed paper fibers.",
        },
        zoom_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.74,
            "reason": "Zoom claims slight corner rounding.",
            "visual_evidence": "Slight rounding at the outer edge.",
        },
        critic_judge={
            "verdict": "confirm",
            "adjusted_severity": 1,
            "adjusted_confidence": 0.80,
            "reason": "The cover corner itself has localized paper fiber loss.",
            "visual_evidence": "Localized paper fiber loss and blunting inside the target box.",
        },
        reference_judge=None,
        image_width=600,
        image_height=900,
        visual_packet_ids={"context": "context-key", "zoom": "zoom-key", "critic": "critic-key"},
    )

    assert final["verdict"] == "confirm"
    assert final["final_judge_source"] == "corner_frame_critic"
    assert final["critic_verdict"] == "confirm"


@pytest.mark.asyncio
async def test_qwen_codex_edge_disagreement_rejects_without_critic_consensus(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "staple_issue")
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_judge_flow_enabled = True
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    prompts = []

    async def fake_ollama_call(**kwargs):
        prompt = kwargs["user_text"]
        prompts.append(prompt)
        if "second-pass comic grading critic" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.16,
                    "corrected_class": "none",
                    "visual_evidence": "Critic cannot verify staple damage in context.",
                    "reason": "Zoom-only mark does not survive edge consensus.",
                }
            )
        if "context-first candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.20,
                    "corrected_class": "none",
                    "visual_evidence": "Context pass sees no physical staple defect.",
                    "reason": "Staple area appears intact in full-cover context.",
                }
            )
        if "zoom/enhanced candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.84,
                    "corrected_class": "same",
                    "canonical_class": "staple_issue",
                    "visual_evidence": "Zoom pass sees a possible bright staple-edge nick.",
                    "reason": "Enhanced crop suggests edge/staple damage.",
                }
            )
        raise AssertionError("unexpected Qwen-Codex prompt")

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="qwen-codex-edge",
        max_judge_calls=1,
    )

    assert len(prompts) == 3
    assert "second-pass comic grading critic" in prompts[2]
    assert "Schema:" not in prompts[2]
    assert outcome.vlm_calls == 3
    assert outcome.vlm_successes == 1
    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_verdict"] == "reject"
    assert review["vlm_rejected"] is True
    assert review["vlm_adjusted_confidence"] <= 0.25
    assert review["vlm_judge_call_count"] == 3
    assert review["vlm_qwen_codex_flow"] == "context_zoom_disagreement_edge_consensus"
    assert review["vlm_final_judge_source"] == "edge_consensus"
    assert review["vlm_edge_consensus_required"] is True
    assert review["vlm_edge_consensus_met"] is False
    assert review["vlm_context_verdict"] == "reject"
    assert review["vlm_zoom_verdict"] == "confirm"
    assert review["vlm_critic_verdict"] == "reject"
    assert "lacked consensus" in review["vlm_arbitration_reason"]
    assert "lacked consensus" in review["vlm_description"]


@pytest.mark.asyncio
async def test_qwen_codex_tear_chip_zoom_material_loss_can_pass_with_proposal_consensus(
    monkeypatch,
):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "tear_chip")
    detection["consensus_sources"] = [
        "facebook/dinov3-vits16-pretrain-lvd1689m",
        "ollama:ministral-3:14b",
        "rfdetr:8+yolo_sahi:16718A81D5BD",
    ]
    detection["consensus_count"] = 3
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_judge_flow_enabled = True
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    async def fake_ollama_call(**kwargs):
        prompt = kwargs["user_text"]
        if "second-pass comic grading critic" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.18,
                    "corrected_class": "none",
                    "visual_evidence": "Critic reads the area as printed price-box art.",
                    "reason": "Context is subtle, so the critic stays skeptical.",
                }
            )
        if "context-first candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.20,
                    "corrected_class": "none",
                    "visual_evidence": "Context pass sees printed price-box art.",
                    "reason": "No obvious paper loss in full-cover context.",
                }
            )
        if "zoom/enhanced candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.86,
                    "corrected_class": "same",
                    "canonical_class": "tear_chip",
                    "visual_evidence": "Irregular paper loss exposing white backing board at the top edge.",
                    "reason": "Zoom shows exposed white backing and torn fibers at the cover edge.",
                }
            )
        raise AssertionError("unexpected Qwen-Codex prompt")

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="qwen-codex-tear-chip-proposal-edge",
        max_judge_calls=1,
    )

    assert outcome.vlm_calls == 3
    assert outcome.review_detections == []
    assert len(outcome.accepted_detections) == 1
    accepted = outcome.accepted_detections[0]
    assert accepted["vlm_verdict"] == "confirm"
    assert accepted["vlm_final_judge_source"] == "edge_consensus"
    assert accepted["vlm_edge_consensus_required"] is True
    assert accepted["vlm_edge_consensus_met"] is True
    assert accepted["vlm_context_verdict"] == "reject"
    assert accepted["vlm_zoom_verdict"] == "confirm"
    assert accepted["vlm_critic_verdict"] == "reject"
    assert "upstream proposal consensus" in accepted["vlm_arbitration_reason"]
    assert accepted["consensus_count"] == 4
    assert "vlm" in accepted["consensus_sources"]


@pytest.mark.asyncio
async def test_qwen_codex_staple_issue_zoom_and_critic_can_pass_with_structural_evidence(
    monkeypatch,
):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "staple_issue")
    detection["consensus_sources"] = ["human_added", "rfdetr:8+yolo_sahi:16718A81D5BD"]
    detection["consensus_count"] = 2
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_judge_flow_enabled = True
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    async def fake_ollama_call(**kwargs):
        prompt = kwargs["user_text"]
        if "second-pass comic grading critic" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.86,
                    "corrected_class": "same",
                    "canonical_class": "staple_issue",
                    "visual_evidence": "Exposed paper fibers and separation at staple location with visible tear edges.",
                    "reason": "Zoom evidence survives context as staple-zone structural damage.",
                }
            )
        if "context-first candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.20,
                    "corrected_class": "none",
                    "visual_evidence": "Context pass sees printed page-edge material.",
                    "reason": "No obvious staple damage in full-cover context.",
                }
            )
        if "zoom/enhanced candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.84,
                    "corrected_class": "same",
                    "canonical_class": "staple_issue",
                    "visual_evidence": "Visible tear and separation at staple location with exposed paper fibers.",
                    "reason": "Enhanced crop shows tear and fiber exposure at the staple site.",
                }
            )
        raise AssertionError("unexpected Qwen-Codex prompt")

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="qwen-codex-staple-structural-edge",
        max_judge_calls=1,
    )

    assert outcome.vlm_calls == 3
    assert outcome.review_detections == []
    assert len(outcome.accepted_detections) == 1
    accepted = outcome.accepted_detections[0]
    assert accepted["vlm_verdict"] == "confirm"
    assert accepted["vlm_final_judge_source"] == "edge_consensus"
    assert accepted["vlm_edge_consensus_required"] is True
    assert accepted["vlm_edge_consensus_met"] is True
    assert accepted["vlm_context_verdict"] == "reject"
    assert accepted["vlm_zoom_verdict"] == "confirm"
    assert accepted["vlm_critic_verdict"] == "confirm"
    assert "upstream proposal consensus" in accepted["vlm_arbitration_reason"]
    assert "vlm" in accepted["consensus_sources"]


@pytest.mark.asyncio
async def test_qwen_codex_codex_provider_uses_two_image_disagreement_critic(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "surface_wear")
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_judge_flow_enabled = True
    runtime._vlm_provider = "codex"
    runtime._qwen_codex_single_primary_pass = False
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    calls = []

    async def fake_codex_cli_call(**kwargs):
        prompt = kwargs["user_text"]
        calls.append(
            {
                "prompt": prompt,
                "image_count": len(kwargs.get("images") or []),
                "model": kwargs.get("model"),
            }
        )
        if "second-pass comic grading critic" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.91,
                    "corrected_class": "same",
                    "canonical_class": "surface_wear",
                    "visual_evidence": "Codex critic sees paper rub in both images.",
                    "reason": "The zoom cue survives context cross-check.",
                }
            )
        if "context-first candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.19,
                    "corrected_class": "none",
                    "visual_evidence": "Context pass sees likely printed tone variation.",
                    "reason": "Full-cover context makes this look like printed artwork.",
                }
            )
        if "zoom/enhanced candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.86,
                    "corrected_class": "same",
                    "canonical_class": "surface_wear",
                    "visual_evidence": "Zoom pass sees a small dull abrasion.",
                    "reason": "Enhanced crop shows paper-surface rub.",
                }
            )
        raise AssertionError("unexpected Qwen-Codex prompt")

    monkeypatch.setattr("app.harness.lanes._codex_cli_call", fake_codex_cli_call)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="qwen-codex-codex-provider",
        max_judge_calls=1,
    )

    assert [call["image_count"] for call in calls] == [1, 1, 2]
    assert "Image 1 is the context-first reviewer sheet" in calls[2]["prompt"]
    assert "Image 2 is the zoom/enhanced reviewer sheet" in calls[2]["prompt"]
    assert "second-pass comic grading critic" in calls[2]["prompt"]
    assert "Schema:" not in calls[2]["prompt"]
    accepted = outcome.accepted_detections[0]
    assert accepted["vlm_final_judge_source"] == "skeptical_non_edge"
    assert accepted["vlm_visual_packet_ids"]["critic_context_image"]
    assert accepted["vlm_visual_packet_ids"]["critic_zoom_image"]


@pytest.mark.asyncio
async def test_qwen_codex_codex_provider_runs_frame_critic_on_corner_agreement(monkeypatch):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", raising=False)

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "corner_wear")
    detection["bbox"] = [0.0, 120.0, 40.0, 40.0]
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_judge_flow_enabled = True
    runtime._vlm_provider = "codex"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    calls = []

    async def fake_codex_cli_call(**kwargs):
        prompt = kwargs["user_text"]
        calls.append(
            {
                "prompt": prompt,
                "image_count": len(kwargs.get("images") or []),
            }
        )
        if "second-pass comic grading critic" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.20,
                    "corrected_class": "none",
                    "visual_evidence": "The target is scan frame/page boundary, not cover-local paper loss.",
                    "reason": "Frame-edge audit rejects a generic outer silhouette.",
                }
            )
        if "context-first candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.72,
                    "corrected_class": "same",
                    "visual_evidence": "Context pass claims frayed fibers at the upper-left edge.",
                    "reason": "Looks like corner wear in context.",
                }
            )
        if "zoom/enhanced candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.76,
                    "corrected_class": "same",
                    "visual_evidence": "Zoom pass claims subtle rounding at the corner.",
                    "reason": "Enhanced crop suggests paper softening.",
                }
            )
        raise AssertionError("unexpected Qwen-Codex prompt")

    monkeypatch.setattr("app.harness.lanes._codex_cli_call", fake_codex_cli_call)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="qwen-codex-frame-corner",
        max_judge_calls=1,
    )

    assert [call["image_count"] for call in calls] == [1, 1, 2]
    assert "Frame-edge audit" in calls[2]["prompt"]
    assert outcome.vlm_calls == 3
    assert outcome.accepted_detections == []
    assert len(outcome.review_detections) == 1
    review = outcome.review_detections[0]
    assert review["vlm_verdict"] == "reject"
    assert review["vlm_final_judge_source"] == "corner_frame_guard"
    assert review["vlm_critic_verdict"] == "reject"


@pytest.mark.asyncio
async def test_qwen_codex_shadow_memory_runs_once_after_final_arbitration(
    monkeypatch,
    tmp_path,
):
    memory_path = tmp_path / "judge_experiences.jsonl"
    ExperienceMemoryStore(memory_path).append(
        JudgeExperienceRecord(
            record_id="memory-surface-wear-false-positive",
            job_id="prior-job",
            image_id="prior-image",
            view=ViewSlot.FRONT_FLAT.value,
            candidate_id="prior-candidate",
            family_id="surface_wear",
            original_class="surface_wear",
            final_class=None,
            human_action="deleted",
            human_reason="Deleted printed glare false positive.",
            outcome_kind="visual_false_positive",
            retrieval_tags=["visual_false_positive"],
            detector_source="rfdetr",
            model_version="judge",
            harness_version="policy",
            eligible_for_retrieval=True,
            eligible_for_training_export=True,
        )
    )
    monkeypatch.setenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", "true")
    monkeypatch.setenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", "true")
    monkeypatch.setenv("PREMIUM_QWEN_CODEX_PRIMARY_MEMORY_ENABLED", "false")
    monkeypatch.setenv("PREMIUM_EXPERIENCE_MEMORY_STORE_PATH", str(memory_path))

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "surface_wear")
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_judge_flow_enabled = True
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    prompts = []

    async def fake_ollama_call(**kwargs):
        prompt = kwargs["user_text"]
        prompts.append(prompt)
        if "Prior visual false-positive caution examples" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.17,
                    "corrected_class": "none",
                    "reason": "Human-grounded caution examples match printed glare.",
                    "impostor_hypothesis": "printed_glare",
                }
            )
        return json.dumps(
            {
                "verdict": "confirm",
                "adjusted_severity": 1,
                "adjusted_confidence": 0.90,
                "corrected_class": "same",
                "canonical_class": "surface_wear",
                "visual_evidence": "Paper rub remains visible.",
                "reason": "Context and zoom both show physical surface wear.",
            }
        )

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="qwen-codex-shadow-memory",
        max_judge_calls=1,
    )

    assert len(prompts) == 3
    assert "context-first candidate sheet" in prompts[0]
    assert "zoom/enhanced candidate sheet" in prompts[1]
    assert "Visual packet role: disagreement critic" not in prompts[2]
    assert "  * outcome_kind=" not in prompts[0]
    assert "  * outcome_kind=" not in prompts[1]
    assert "Prior visual false-positive caution examples" in prompts[2]
    assert outcome.vlm_calls == 2
    assert outcome.shadow_memory_judge_calls == 1
    assert outcome.shadow_memory_judge_successes == 1
    assert len(outcome.accepted_detections) == 1
    accepted = outcome.accepted_detections[0]
    assert accepted["vlm_final_judge_source"] == "context_zoom_agreement"
    assert accepted["vlm_shadow_memory_allowed_buckets"] == ["caution", "correction"]
    assert accepted["vlm_shadow_memory_retrieved_example_counts"] == {
        "success": 0,
        "caution": 1,
        "correction": 0,
    }
    assert accepted["vlm_shadow_memory_judge_verdict"] == "reject"
    assert accepted["vlm_shadow_memory_judge_delta"]["baseline_verdict"] == "confirm"
    assert accepted["vlm_shadow_memory_judge_delta"]["shadow_verdict"] == "reject"


@pytest.mark.asyncio
async def test_qwen_codex_primary_memory_feeds_context_zoom_not_critic(
    monkeypatch,
    tmp_path,
):
    memory_path = tmp_path / "judge_experiences.jsonl"
    store = ExperienceMemoryStore(memory_path)
    store.append(
        JudgeExperienceRecord(
            record_id="memory-corner-wear-positive",
            job_id="prior-positive-job",
            image_id="prior-positive-image",
            view=ViewSlot.FRONT_FLAT.value,
            candidate_id="prior-positive-candidate",
            family_id="corner_edge_wear",
            original_class="corner_wear",
            final_class="corner_wear",
            vlm_visual_evidence="subtle exposed paper fibers at a blunted corner",
            human_action="accepted",
            human_reason="Accepted subtle physical corner wear.",
            outcome_kind="visual_positive",
            retrieval_tags=["visual_positive"],
            detector_source="rfdetr",
            model_version="judge",
            harness_version="policy",
            eligible_for_retrieval=True,
            eligible_for_training_export=True,
        )
    )
    store.append(
        JudgeExperienceRecord(
            record_id="memory-corner-wear-false-positive",
            job_id="prior-negative-job",
            image_id="prior-negative-image",
            view=ViewSlot.FRONT_FLAT.value,
            candidate_id="prior-negative-candidate",
            family_id="corner_edge_wear",
            original_class="corner_wear",
            final_class=None,
            vlm_visual_evidence="model claimed a printed square was corner wear",
            human_action="deleted",
            human_reason="Deleted printed square false positive.",
            outcome_kind="visual_false_positive",
            retrieval_tags=["visual_false_positive"],
            detector_source="rfdetr",
            model_version="judge",
            harness_version="policy",
            eligible_for_retrieval=True,
            eligible_for_training_export=True,
        )
    )
    monkeypatch.setenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", "true")
    monkeypatch.setenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", "false")
    monkeypatch.setenv("PREMIUM_EXPERIENCE_MEMORY_STORE_PATH", str(memory_path))

    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, "corner_wear")
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_judge_flow_enabled = True
    runtime._vlm_provider = "ollama"
    runtime._qwen_model = "fake-vlm"
    runtime._qwen_fallback_models = []
    runtime._describe_agent.describe = AsyncMock(return_value=None)

    prompts = []

    async def fake_ollama_call(**kwargs):
        prompt = kwargs["user_text"]
        prompts.append(prompt)
        if "second-pass comic grading critic" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.88,
                    "corrected_class": "same",
                    "canonical_class": "corner_wear",
                    "visual_evidence": "Critic sees blunted physical corner fibers.",
                    "reason": "Subtle corner wear survives context and zoom.",
                }
            )
        if "context-first candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.20,
                    "corrected_class": "none",
                    "visual_evidence": "Context pass remains cautious.",
                    "reason": "Context alone is not decisive.",
                }
            )
        if "zoom/enhanced candidate sheet" in prompt:
            return json.dumps(
                {
                    "verdict": "confirm",
                    "adjusted_severity": 1,
                    "adjusted_confidence": 0.84,
                    "corrected_class": "same",
                    "canonical_class": "corner_wear",
                    "visual_evidence": "Zoom pass sees exposed paper fibers.",
                    "reason": "Enhanced crop shows blunted paper corner.",
                }
            )
        raise AssertionError("unexpected Qwen-Codex prompt")

    monkeypatch.setattr("app.harness.lanes._ollama_call", fake_ollama_call)

    outcome = await runtime.analyze_view(
        detections=[detection],
        view=ViewSlot.FRONT_FLAT,
        img_w=600,
        img_h=900,
        image_id="qwen-codex-primary-memory",
        max_judge_calls=1,
    )

    assert len(prompts) == 3
    assert "accepted positive examples" in prompts[0]
    assert "accepted positive examples" in prompts[1]
    assert "false-positive caution examples" in prompts[0]
    assert "false-positive caution examples" in prompts[1]
    assert "human_outcome=Deleted printed square false positive." in prompts[0]
    assert "rejected_model_claim=model claimed a printed square was corner wear" in prompts[0]
    assert "accepted positive examples" not in prompts[2]
    assert "false-positive caution examples" not in prompts[2]
    accepted = outcome.accepted_detections[0]
    assert accepted["vlm_qwen_codex_primary_memory_enabled"] is True
    assert accepted["vlm_qwen_codex_primary_memory_example_counts"] == {
        "success": 1,
        "caution": 1,
        "correction": 0,
    }
    assert accepted["vlm_final_judge_source"] == "skeptical_non_edge"


def _single_call_runtime(monkeypatch, crop_service, verdict):
    monkeypatch.delenv("PREMIUM_EXPERIENCE_MEMORY_ENABLED", raising=False)
    monkeypatch.setenv("PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED", "true")
    monkeypatch.setenv("PREMIUM_JUDGE_SINGLE_CALL", "true")
    runtime = FamilyLaneRuntime(crop_service)
    runtime._qwen_codex_single_primary_pass = True
    runtime._qwen_codex_second_pass_provider = "kimi"
    runtime._qwen_codex_kimi_second_pass_policy = "qwen_nonconfirm"
    calls: list[str] = []

    async def fake_judge_detection_single(_detection, _crop, _describe_result, _view_slot=None, *,
                                          visual_pass="single", **_kwargs):
        calls.append(visual_pass)
        return {
            "verdict": verdict,
            "adjusted_confidence": 0.8 if verdict == "confirm" else 0.2,
            "adjusted_severity": 3,
            "visual_evidence": "primary judge evidence",
            "reason": "primary judge reason",
            "latency_ms": 10.0,
            "judge_visual_pass": visual_pass,
            "judge_call_count": 1,
        }

    async def forbidden(**_kwargs):
        calls.append("follow_up")
        raise AssertionError("single-call mode made a follow-up call")

    runtime._judge_detection_single = fake_judge_detection_single
    runtime._judge_detection_kimi_context_second_pass = forbidden
    runtime._judge_detection_kimi_disagreement_critic = forbidden
    runtime._judge_detection_box_edit_lane = forbidden
    runtime._run_shadow_memory_for_final_qwen_codex = forbidden
    return runtime, calls


def _describe(*damage):
    return SimpleNamespace(features=[
        {"physical_damage": value, "family": "tear_chip", "what_is_visible": "mark"}
        for value in damage
    ])


async def _judge_single_call(monkeypatch, class_name, verdict, describe_result):
    crop_service = CropService()
    detection = _detection_with_qwen_codex_sheets(crop_service, class_name)
    crop = crop_service.get(detection["crop_key"])
    runtime, calls = _single_call_runtime(monkeypatch, crop_service, verdict)
    final = await runtime._judge_detection_qwen_codex(
        detection, crop, describe_result, view_slot=ViewSlot.FRONT_FLAT,
    )
    assert calls == ["combined_primary"]
    return final


@pytest.mark.asyncio
async def test_single_call_flags_judge_reject_of_described_damage_for_review(monkeypatch):
    final = await _judge_single_call(monkeypatch, "surface_wear", "reject", _describe("no", "yes"))

    assert final["verdict"] == "review_rebox_reclass"
    assert final["review_recommended"] is True
    assert final["single_call_review_reasons"] == ["describer_found_damage"]


@pytest.mark.asyncio
async def test_single_call_flags_damage_the_describer_did_not_see(monkeypatch):
    final = await _judge_single_call(monkeypatch, "surface_wear", "confirm", _describe("no", "no"))

    assert final["verdict"] == "review_rebox_reclass"
    assert final["single_call_review_reasons"] == ["describer_found_no_damage"]


@pytest.mark.asyncio
async def test_single_call_keeps_agreement_and_ignores_uncertain_features(monkeypatch):
    agreed = await _judge_single_call(monkeypatch, "surface_wear", "reject", _describe("no", "uncertain"))

    assert agreed["verdict"] == "reject"
    assert agreed["single_call_review_reasons"] == []


@pytest.mark.asyncio
async def test_single_call_sends_rare_family_confirms_to_review(monkeypatch):
    agreed = SimpleNamespace(features=[{"physical_damage": "yes", "family": "missing_piece",
                                        "what_is_visible": "paper missing at the corner"}])
    final = await _judge_single_call(monkeypatch, "missing_piece", "confirm", agreed)

    assert final["verdict"] == "review_rebox_reclass"
    assert "rare_family" in final["single_call_review_reasons"]


@pytest.mark.asyncio
async def test_single_call_keeps_a_confirm_the_describer_agrees_with(monkeypatch):
    final = await _judge_single_call(monkeypatch, "surface_wear", "confirm", _describe("yes"))

    assert final["single_call_review_reasons"] == []
    assert final["verdict"] in {"confirm", "review_rebox_reclass"}


def _describe_families(*pairs):
    return SimpleNamespace(features=[
        {"physical_damage": damage, "family": family, "what_is_visible": "mark"}
        for damage, family in pairs
    ])


def _missing_piece_final(runtime, final, describe_result):
    return runtime._single_call_review(
        final,
        detection={"class_name": "missing_piece"},
        describe_result=describe_result,
        triggers=[],
    )


def test_missing_piece_takes_the_judges_retyped_family(monkeypatch):
    monkeypatch.setenv("PREMIUM_JUDGE_SINGLE_CALL", "true")
    runtime = FamilyLaneRuntime(CropService())
    out = _missing_piece_final(
        runtime,
        {"verdict": "review_rebox_reclass", "corrected_class": "corner_wear"},
        _describe_families(("yes", "corner_wear")),
    )
    assert out["single_call_effective_class"] == "corner_wear"
    assert out["single_call_review_reasons"] == ["missing_piece_retyped"]


def test_missing_piece_stays_when_describer_and_judge_agree(monkeypatch):
    monkeypatch.setenv("PREMIUM_JUDGE_SINGLE_CALL", "true")
    runtime = FamilyLaneRuntime(CropService())
    out = _missing_piece_final(
        runtime,
        {"verdict": "confirm", "corrected_class": "missing_piece"},
        _describe_families(("yes", "missing_piece"), ("yes", "crease_bend")),
    )
    assert "single_call_effective_class" not in out
    assert out["single_call_review_reasons"] == ["rare_family"]


def test_missing_piece_the_describer_did_not_see_takes_the_describer_family(monkeypatch):
    monkeypatch.setenv("PREMIUM_JUDGE_SINGLE_CALL", "true")
    runtime = FamilyLaneRuntime(CropService())
    out = _missing_piece_final(
        runtime,
        {"verdict": "confirm", "corrected_class": None},
        _describe_families(("no", "not_damage"), ("yes", "tear_chip")),
    )
    assert out["single_call_effective_class"] == "tear_chip"
    assert out["verdict"] == "review_rebox_reclass"


def test_missing_piece_rule_leaves_rejects_and_other_families_alone(monkeypatch):
    monkeypatch.setenv("PREMIUM_JUDGE_SINGLE_CALL", "true")
    runtime = FamilyLaneRuntime(CropService())
    rejected = _missing_piece_final(runtime, {"verdict": "reject"}, _describe_families(("no", "not_damage")))
    other = runtime._single_call_review(
        {"verdict": "review_rebox_reclass", "corrected_class": "corner_wear"},
        detection={"class_name": "tear_chip"},
        describe_result=_describe_families(("yes", "tear_chip")),
        triggers=[],
    )
    assert "single_call_effective_class" not in rejected
    assert "single_call_effective_class" not in other
