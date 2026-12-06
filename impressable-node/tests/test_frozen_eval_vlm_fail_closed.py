from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from PIL import Image

from app.harness import agents, lanes
from app.harness.crop_service import CropService
from app.harness.usage_context import OpenRouterJobBudgetExceeded
from app.models.premium import ViewSlot


@pytest.fixture(autouse=True)
def _evaluation_mode(monkeypatch: pytest.MonkeyPatch):
    # Individual calls are stubbed, so only activation semantics matter here.
    monkeypatch.setenv(agents._OPENROUTER_EVAL_CONTRACT_ENV, "{}")


def _runtime_packet():
    crop_service = CropService()
    image = Image.new("RGB", (600, 900), (160, 160, 160))
    context = crop_service.extract(
        image, [40.0, 60.0, 160.0, 180.0], ViewSlot.FRONT_FLAT
    )
    zoom = crop_service.register_image(
        Image.new("RGB", (320, 320), (180, 180, 180)),
        ViewSlot.FRONT_FLAT,
        image_width=600,
        image_height=900,
        crop_xyxy=context.crop_xyxy,
        context_ratio=context.context_ratio,
    )
    detection = {
        "detection_id": "eval-det-1",
        "class_name": "surface_wear",
        "class_id": 6,
        "bbox": [40.0, 60.0, 160.0, 180.0],
        "confidence": 0.82,
        "source": "yolo",
        "view": ViewSlot.FRONT_FLAT.value,
        "crop_key": context.key,
    }
    runtime = lanes.FamilyLaneRuntime(crop_service)
    runtime._vlm_provider = "openrouter"
    runtime._openrouter_api_key = "test-key"
    runtime._qwen_model = "qwen/frozen"
    runtime._qwen_fallback_models = []
    return runtime, detection, context, zoom


@pytest.mark.asyncio
async def test_describe_unrecovered_json_is_terminal(monkeypatch: pytest.MonkeyPatch):
    async def malformed(**_kwargs):
        return "not-json"

    monkeypatch.setattr(agents, "_openrouter_call", malformed)
    describe = agents.VlmDescribeAgent(
        {"surface_wear"},
        model="qwen/describe",
        api_key="test-key",
        provider="openrouter",
    )
    crop = SimpleNamespace(image=Image.new("RGB", (32, 32), "white"))

    with pytest.raises(agents.OpenRouterEvaluationTerminalError) as raised:
        await describe.describe(crop, "surface_wear")
    assert raised.value.evidence() == {
        "stage": "describe",
        "model": "qwen/describe",
        "kind": "json_parse_failed",
    }


@pytest.mark.asyncio
async def test_primary_unrecovered_json_is_terminal(monkeypatch: pytest.MonkeyPatch):
    runtime, detection, context, _ = _runtime_packet()
    runtime._judge_json_repair_retries = 0

    async def malformed(**_kwargs):
        return "not-json"

    monkeypatch.setattr(lanes, "_openrouter_call", malformed)
    with pytest.raises(agents.OpenRouterEvaluationTerminalError) as raised:
        await runtime._judge_detection_single(
            detection,
            context,
            None,
            view_slot=ViewSlot.FRONT_FLAT,
            visual_pass="combined_primary",
            run_shadow_memory=False,
        )
    assert raised.value.kind == "json_parse_failed"


@pytest.mark.asyncio
async def test_primary_repaired_json_remains_diagnostic(monkeypatch: pytest.MonkeyPatch):
    runtime, detection, context, _ = _runtime_packet()
    runtime._judge_json_repair_retries = 1
    responses = iter(
        [
            "not-json",
            json.dumps(
                {
                    "verdict": "reject",
                    "adjusted_confidence": 0.1,
                    "adjusted_severity": 1,
                    "visual_evidence": "No physical defect.",
                    "reason": "Printed art only.",
                }
            ),
        ]
    )

    async def repaired(**_kwargs):
        return next(responses)

    monkeypatch.setattr(lanes, "_openrouter_call", repaired)
    judge = await runtime._judge_detection_single(
        detection,
        context,
        None,
        view_slot=ViewSlot.FRONT_FLAT,
        visual_pass="combined_primary",
        run_shadow_memory=False,
    )
    assert judge is not None
    assert judge["verdict"] == "reject"
    assert judge["parse_failures_by_model"] == {"qwen/frozen": 1}


@pytest.mark.asyncio
async def test_second_pass_unrecovered_json_is_terminal(monkeypatch: pytest.MonkeyPatch):
    runtime, detection, context, zoom = _runtime_packet()
    runtime._qwen_codex_second_pass_model = "anthropic/claude-sonnet-frozen"
    runtime._qwen_codex_second_pass_backend = "openrouter"

    async def malformed(**_kwargs):
        return "not-json"

    monkeypatch.setattr(lanes, "_openrouter_call", malformed)
    with pytest.raises(agents.OpenRouterEvaluationTerminalError) as raised:
        await runtime._judge_detection_kimi_context_second_pass(
            detection=detection,
            context_crop=context,
            zoom_crop=zoom,
            context_judge={"verdict": "confirm"},
        )
    assert raised.value.evidence() == {
        "stage": "second_pass",
        "model": "anthropic/claude-sonnet-frozen",
        "kind": "json_parse_failed",
    }


@pytest.mark.asyncio
async def test_critic_unrecovered_json_is_terminal(monkeypatch: pytest.MonkeyPatch):
    runtime, detection, context, zoom = _runtime_packet()
    runtime._qwen_codex_kimi_disagreement_critic_enabled = True
    runtime._qwen_codex_kimi_disagreement_model = "anthropic/claude-sonnet-critic"
    runtime._qwen_codex_kimi_disagreement_backend = "openrouter"

    async def malformed(**_kwargs):
        return "not-json"

    monkeypatch.setattr(lanes, "_openrouter_call", malformed)
    with pytest.raises(agents.OpenRouterEvaluationTerminalError) as raised:
        await runtime._judge_detection_kimi_disagreement_critic(
            detection=detection,
            context_crop=context,
            zoom_crop=zoom,
            context_judge={"verdict": "confirm"},
            zoom_judge={"verdict": "reject"},
        )
    assert raised.value.evidence() == {
        "stage": "critic",
        "model": "anthropic/claude-sonnet-critic",
        "kind": "json_parse_failed",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [RuntimeError("contract failure"), OpenRouterJobBudgetExceeded("job cap")],
)
async def test_primary_pre_call_and_job_cap_failures_are_terminal(
    monkeypatch: pytest.MonkeyPatch, failure: Exception
):
    runtime, detection, context, _ = _runtime_packet()

    async def fail(**_kwargs):
        raise failure

    monkeypatch.setattr(lanes, "_openrouter_call", fail)
    with pytest.raises(agents.OpenRouterEvaluationTerminalError) as raised:
        await runtime._judge_detection_single(
            detection,
            context,
            None,
            view_slot=ViewSlot.FRONT_FLAT,
            run_shadow_memory=False,
        )
    assert raised.value.kind == "api_or_contract_error"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [RuntimeError("contract failure"), OpenRouterJobBudgetExceeded("job cap")],
)
async def test_bbox_verification_call_failure_is_terminal_in_evaluation(
    monkeypatch: pytest.MonkeyPatch, failure: Exception
):
    runtime, detection, context, _ = _runtime_packet()

    async def fail(**_kwargs):
        raise failure

    monkeypatch.setattr(runtime, "_invoke_judge_vlm", fail)
    with pytest.raises(agents.OpenRouterEvaluationTerminalError) as raised:
        await runtime._verify_box_correction(
            detection,
            context,
            [45.0, 65.0, 150.0, 170.0],
            {"reason": "box should shift"},
        )
    assert raised.value.evidence() == {
        "stage": "bbox_verification",
        "model": "qwen/frozen",
        "kind": "api_or_contract_error",
    }


@pytest.mark.asyncio
async def test_bbox_verification_unrecovered_json_is_terminal_in_evaluation(
    monkeypatch: pytest.MonkeyPatch,
):
    runtime, detection, context, _ = _runtime_packet()

    async def malformed(**_kwargs):
        return "not-json", {"qwen/frozen": 1}, "qwen/frozen"

    monkeypatch.setattr(runtime, "_invoke_judge_vlm", malformed)
    with pytest.raises(agents.OpenRouterEvaluationTerminalError) as raised:
        await runtime._verify_box_correction(
            detection,
            context,
            [45.0, 65.0, 150.0, 170.0],
            {"reason": "box should shift"},
        )
    assert raised.value.evidence() == {
        "stage": "bbox_verification",
        "model": "qwen/frozen",
        "kind": "json_parse_failed",
    }


@pytest.mark.asyncio
async def test_bbox_verification_production_failure_still_returns_unverified(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv(agents._OPENROUTER_EVAL_CONTRACT_ENV)
    runtime, detection, context, _ = _runtime_packet()

    async def fail(**_kwargs):
        raise RuntimeError("temporary provider error")

    monkeypatch.setattr(runtime, "_invoke_judge_vlm", fail)
    result = await runtime._verify_box_correction(
        detection,
        context,
        [45.0, 65.0, 150.0, 170.0],
        {"reason": "box should shift"},
    )
    assert result["verified"] is False
    assert result["reason"].startswith("box_edit_verification_error:")
