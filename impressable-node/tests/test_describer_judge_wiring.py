"""Feature-list describer, harness model settings, and describer findings in the judge."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from app.harness import agents as agents_mod
from app.harness.agents import (
    VlmDescribeAgent,
    describe_result_from_features,
    parse_describe_features,
)
from app.harness.crop_service import CropService
from app.harness.family_judge_harness import render_describe_context
from app.harness.lanes import FamilyLaneRuntime, describer_findings_prompt_block

FEATURES = [
    {
        "what_is_visible": "small tear at the staple",
        "location_in_crop": "center-left",
        "physical_damage": "yes",
        "family": "staple_issue",
        "not_damage_kind": "none",
        "severity": "light",
    },
    {
        "what_is_visible": "printed creator signature",
        "location_in_crop": "right",
        "physical_damage": "no",
        "family": "not_damage",
        "not_damage_kind": "printed_text_or_signature",
        "severity": "not_applicable",
    },
]


@pytest.fixture
def openrouter_runtime(monkeypatch):
    monkeypatch.setattr("app.harness.lanes.app_settings.PREMIUM_VLM_PROVIDER", "openrouter")
    monkeypatch.setenv("PREMIUM_SURFACE_WEAR_HUMAN_AUDIT_REQUIRED", "false")

    def build(**env):
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        return FamilyLaneRuntime(CropService())

    return build


def test_features_reply_derives_legacy_fields():
    features = parse_describe_features({"features": FEATURES})
    result = describe_result_from_features(features, "spine_stress", 12.0)

    assert result.success and result.prompt_mode == "features"
    assert result.features == features
    assert result.likely_defect is True
    assert result.suggested_class == "staple_issue"
    assert result.severity_estimate == 3
    assert "printed creator signature" in result.description


def test_all_no_features_mark_likely_false_positive():
    features = parse_describe_features({"features": [FEATURES[1]]})
    result = describe_result_from_features(features, "writing_marking", 1.0)

    assert result.likely_defect is False
    assert result.suggested_class == "none"
    assert result.severity_estimate == 0


def test_uncertain_feature_is_not_evidence_against_the_proposal():
    uncertain = {**FEATURES[0], "physical_damage": "uncertain"}
    result = describe_result_from_features(
        parse_describe_features({"features": [uncertain]}), "staple_issue", 1.0)

    assert result.likely_defect is True
    assert result.severity_estimate == 0


@pytest.mark.parametrize("bad", [
    {"features": []},
    {"features": [{**FEATURES[0], "family": "spine_stress"}]},
    {"features": [{**FEATURES[0], "physical_damage": "maybe"}]},
    {"description": "legacy reply"},
])
def test_features_parser_rejects_unusable_replies(bad):
    assert parse_describe_features(bad) is None


def test_features_prompt_offers_canonical_families_and_view():
    agent = VlmDescribeAgent({"tear_chip"}, prompt_mode="features")
    prompt = agent._prompt("tear_chip", "front_angled")

    assert agent.prompt_mode == "features"
    assert "staple_issue" in prompt and "spine_issue" in prompt
    assert "front cover photographed at an angle" in prompt
    assert '"features"' in prompt


def test_features_mode_describe_end_to_end(monkeypatch):
    reply = json.dumps({"features": FEATURES, "region_summary": "staple tear"})
    call = AsyncMock(return_value=reply)
    monkeypatch.setattr(agents_mod, "_openrouter_call", call)
    agent = VlmDescribeAgent({"spine_stress"}, model="google/gemini-3.8-flash",
                             api_key="test", prompt_mode="features")
    crop = SimpleNamespace(image=Image.new("RGB", (32, 32)))

    result = asyncio.run(agent.describe(crop, "spine_stress", view_slot="front_flat"))

    assert result.success and result.features[0]["family"] == "staple_issue"
    assert call.await_args.kwargs["model"] == "google/gemini-3.8-flash"
    assert "front cover photographed flat" in call.await_args.kwargs["user_text"]


def test_legacy_mode_describe_unchanged(monkeypatch):
    reply = json.dumps({"description": "crease", "likely_defect": True,
                        "suggested_class": "crease_bend", "severity_estimate": 4,
                        "location_in_crop": "center"})
    monkeypatch.setattr(agents_mod, "_openrouter_call", AsyncMock(return_value=reply))
    agent = VlmDescribeAgent({"crease_bend"}, api_key="test")
    crop = SimpleNamespace(image=Image.new("RGB", (32, 32)))

    result = asyncio.run(agent.describe(crop, "crease_bend"))

    assert result.success and result.prompt_mode == "legacy" and result.features == []
    assert result.suggested_class == "crease_bend"


def test_harness_model_settings_select_describer_and_judge(openrouter_runtime):
    runtime = openrouter_runtime(
        PREMIUM_JUDGE_MODEL="xiaomi/mimo-v2.6-pro",
        PREMIUM_DESCRIBE_MODEL="google/gemini-3.8-flash",
        PREMIUM_DESCRIBE_PROMPT="features",
        OPENROUTER_VLM_MODEL="qwen/qwen3-vl-32b-instruct",
        VLM_DESCRIBE_MODEL="google/gemma-3-27b-it",
    )

    assert runtime._qwen_model == "xiaomi/mimo-v2.6-pro"
    assert runtime._describe_agent._model == "google/gemini-3.8-flash"
    assert runtime._describe_agent.prompt_mode == "features"


def test_compact_judge_prompt_carries_describer_findings_only_when_enabled(openrouter_runtime):
    detection = {"class_name": "spine_stress", "bbox": [1, 2, 3, 4], "describe_features": FEATURES}

    on = openrouter_runtime(PREMIUM_JUDGE_DESCRIBER_CONTEXT="true")
    prompt = on._qwen_codex_compact_combined_primary_prompt(
        detection=detection, active_memory=None)
    assert "Describer findings" in prompt
    assert "small tear at the staple" in prompt
    assert prompt.index("Describer findings") < prompt.index("Important rules")

    off = openrouter_runtime(PREMIUM_JUDGE_DESCRIBER_CONTEXT="false")
    assert "Describer findings" not in off._qwen_codex_compact_combined_primary_prompt(
        detection=detection, active_memory=None)


def test_describe_veto_stands_down_when_judge_saw_findings(openrouter_runtime):
    describe = SimpleNamespace(success=True, likely_defect=False, description="printed art")
    judge = {"verdict": "confirm", "adjusted_confidence": 0.5, "reason": "tear"}

    on = openrouter_runtime(PREMIUM_JUDGE_DESCRIBER_CONTEXT="true")
    assert on._apply_describe_false_positive_veto(dict(judge), describe)["verdict"] == "confirm"

    off = openrouter_runtime(PREMIUM_JUDGE_DESCRIBER_CONTEXT="false")
    assert off._apply_describe_false_positive_veto(dict(judge), describe)["verdict"] == "reject"


def test_findings_block_and_legacy_render_list_each_feature():
    block = describer_findings_prompt_block(FEATURES)
    assert "feature 1: physical_damage=yes; staple_issue" in block
    assert "not damage (printed_text_or_signature)" in block
    assert describer_findings_prompt_block([]) == ""

    packet = SimpleNamespace(describe_model_context={"features": FEATURES})
    rendered = render_describe_context(packet)
    assert "Describe model findings" in rendered and "small tear at the staple" in rendered


def test_describer_reasoning_effort_reaches_openrouter(monkeypatch, openrouter_runtime):
    runtime = openrouter_runtime(PREMIUM_DESCRIBE_PROMPT="features",
                                 PREMIUM_DESCRIBE_REASONING_EFFORT="minimal")
    call = AsyncMock(return_value=json.dumps({"features": FEATURES}))
    monkeypatch.setattr(agents_mod, "_openrouter_call", call)
    runtime._describe_agent._api_key = "test"
    crop = SimpleNamespace(image=Image.new("RGB", (32, 32)))

    asyncio.run(runtime._describe_agent.describe(crop, "spine_stress", view_slot="front_flat"))

    assert call.await_args.kwargs["reasoning_effort"] == "minimal"


def test_edge_families_keep_full_reasoning(monkeypatch, openrouter_runtime):
    runtime = openrouter_runtime(PREMIUM_DESCRIBE_PROMPT="features",
                                 PREMIUM_DESCRIBE_REASONING_EFFORT="minimal",
                                 PREMIUM_DESCRIBE_FULL_REASONING_CLASSES="tear_chip,corner_wear")
    call = AsyncMock(return_value=json.dumps({"features": FEATURES}))
    monkeypatch.setattr(agents_mod, "_openrouter_call", call)
    runtime._describe_agent._api_key = "test"
    runtime._describe_agent._describe_classes = {"tear_chip", "crease_bend"}
    crop = SimpleNamespace(image=Image.new("RGB", (32, 32)))

    asyncio.run(runtime._describe_agent.describe(crop, "tear_chip", view_slot="front_flat"))
    assert call.await_args.kwargs["reasoning_effort"] is None
    asyncio.run(runtime._describe_agent.describe(crop, "crease_bend", view_slot="front_flat"))
    assert call.await_args.kwargs["reasoning_effort"] == "minimal"


def test_locked_judge_rules_add_boundaries_definitions_and_staple_note(openrouter_runtime):
    spine = {"class_name": "tear_chip", "bbox": [10, 1800, 60, 120], "view_slot": "front_flat",
             "image_width": 1800, "image_height": 2400}
    middle = {**spine, "bbox": [900, 1200, 60, 60]}
    on = openrouter_runtime(PREMIUM_JUDGE_LOCKED_RULES="true")
    prompt = on._qwen_codex_compact_combined_primary_prompt(detection=spine, active_memory=None)
    assert "not writing_marking" in prompt
    assert "missing_piece means cover paper is absent" in prompt
    assert "- staple_issue:" in prompt
    assert "check the staple" in prompt
    assert "check the staple" not in on._qwen_codex_compact_combined_primary_prompt(
        detection=middle, active_memory=None)
    angled = {**spine, "view_slot": "front_angled"}
    assert "check the staple" not in on._qwen_codex_compact_combined_primary_prompt(
        detection=angled, active_memory=None)

    off = openrouter_runtime(PREMIUM_JUDGE_LOCKED_RULES="false")
    assert "not writing_marking" not in off._qwen_codex_compact_combined_primary_prompt(
        detection=spine, active_memory=None)


def test_describer_sends_angled_closeup_with_legend(monkeypatch):
    call = AsyncMock(return_value=json.dumps({"features": FEATURES}))
    monkeypatch.setattr(agents_mod, "_openrouter_call", call)
    agent = VlmDescribeAgent({"tear_chip"}, api_key="test", prompt_mode="features")
    flat = SimpleNamespace(image=Image.new("RGB", (32, 32)))
    angled = SimpleNamespace(image=Image.new("RGB", (32, 32), "white"))

    asyncio.run(agent.describe(flat, "tear_chip", view_slot="front_flat", extra_crops=[angled]))

    kwargs = call.await_args.kwargs
    assert len(kwargs["image_b64s"]) == 2
    assert "angled photo of the same cover" in kwargs["user_text"]


def test_judge_prompt_numbers_the_angled_image(openrouter_runtime):
    runtime = openrouter_runtime()
    crop = runtime._crop_service.register_image(Image.new("RGB", (20, 20)), "front_angled")
    detection = {"class_name": "tear_chip", "bbox": [1, 2, 3, 4], "judge_angled_crop_key": crop.key}
    prompt = runtime._qwen_codex_compact_combined_primary_prompt(detection=detection, active_memory=None)
    assert "Image 3 is the same area from an angled photo" in prompt
    plain = runtime._qwen_codex_compact_combined_primary_prompt(
        detection={"class_name": "tear_chip", "bbox": [1, 2, 3, 4]}, active_memory=None)
    assert "Image 3 is the same area" not in plain


@pytest.mark.asyncio
async def test_openrouter_call_retries_a_dropped_connection(monkeypatch):
    posts = []

    class FakeResponse:
        status_code = 200
        headers: dict = {}
        text = ""

        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "{\"ok\": true}"}}]}

    class FakeAsyncClient:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, json, headers):
            posts.append(url)
            if len(posts) == 1:
                raise agents_mod.httpx.RemoteProtocolError(
                    "peer closed connection without sending complete message body")
            return FakeResponse()

    monkeypatch.setenv("PREMIUM_OPENROUTER_MAX_ATTEMPTS", "2")
    monkeypatch.setattr(agents_mod.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(agents_mod, "_openrouter_sleep_before_retry", AsyncMock(return_value=0.0))
    raw = await agents_mod._openrouter_call(
        api_key="test", model="xiaomi/mimo-v2.6-pro", system="s", user_text="u",
        image_b64="abc", max_tokens=10, temperature=0.0,
    )
    assert raw == "{\"ok\": true}"
    assert len(posts) == 2


def test_reasoning_off_disables_openrouter_thinking(monkeypatch):
    payloads = []

    class FakeResponse:
        status_code = 200
        headers: dict = {}
        text = ""

        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "{\"ok\": true}"}}]}

    class FakeAsyncClient:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, json, headers):
            payloads.append(json)
            return FakeResponse()

    monkeypatch.setattr(agents_mod.httpx, "AsyncClient", FakeAsyncClient)
    asyncio.run(agents_mod._openrouter_call(
        api_key="test", model="xiaomi/mimo-v2.6-pro", system="s", user_text="u",
        image_b64="abc", max_tokens=10, temperature=0.0, reasoning_effort="off",
    ))
    assert payloads[0]["reasoning"] == {"enabled": False}


def test_judge_reasoning_reaches_only_the_judge_model(monkeypatch, openrouter_runtime):
    runtime = openrouter_runtime(PREMIUM_JUDGE_MODEL="xiaomi/mimo-v2.6-pro",
                                 PREMIUM_JUDGE_REASONING="off")
    runtime._openrouter_api_key = "test"
    call = AsyncMock(return_value=json.dumps({"verdict": "confirm"}))
    monkeypatch.setattr("app.harness.lanes._openrouter_call", call)
    crop = SimpleNamespace(image=Image.new("RGB", (32, 32)))
    detection = {"class_name": "tear_chip", "bbox": [0, 0, 5, 5]}

    asyncio.run(runtime._invoke_judge_vlm(detection=detection, crop=crop, prompt="p"))
    assert call.await_args.kwargs["reasoning_effort"] == "off"

    monkeypatch.setattr(runtime, "_qwen_codex_primary_model_candidates",
                        lambda _detection: ["anthropic/claude-sonnet-5"])
    asyncio.run(runtime._invoke_judge_vlm(detection=detection, crop=crop, prompt="p"))
    assert call.await_args.kwargs["reasoning_effort"] is None


def test_describe_replay_reuses_saved_findings_by_signature(tmp_path, openrouter_runtime):
    detection = {"class_name": "tear_chip", "bbox": [10, 20, 30, 40], "source": "rfdetr"}
    probe = openrouter_runtime()
    signature = probe._candidate_progress_signature(detection)
    progress = tmp_path / "progress.jsonl"
    progress.write_text("\n".join(json.dumps(row) for row in [
        {"event": "candidate_started", "candidate_signature": signature},
        {"event": "candidate_completed", "candidate_signature": signature,
         "review_detection": {"describe_features": FEATURES}},
        {"event": "candidate_completed", "candidate_signature": "confirmed",
         "review_detection": None, "accepted_detection": {"describe_features": FEATURES}},
    ]) + "\n")

    runtime = openrouter_runtime(PREMIUM_DESCRIBE_REPLAY_PROGRESS=str(progress))

    assert runtime._describe_replay == {signature: FEATURES, "confirmed": FEATURES}


def test_model_rpm_cap_spaces_requests_evenly(monkeypatch):
    monkeypatch.setenv("PREMIUM_OPENROUTER_MODEL_RPM", "google/gemini-3.8-flash=120, other/model=0")
    monkeypatch.setattr(agents_mod, "_MODEL_NEXT_SLOT", {})
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(round(seconds, 2))

    monkeypatch.setattr(agents_mod.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(agents_mod.time, "monotonic", lambda: 100.0)

    async def three_calls():
        return [await agents_mod._openrouter_wait_for_rate_slot("google/gemini-3.8-flash")
                for _ in range(3)]

    assert asyncio.run(three_calls()) == [0.0, 0.5, 1.0]
    assert sleeps == [0.5, 1.0]
    assert asyncio.run(agents_mod._openrouter_wait_for_rate_slot("other/model")) == 0.0
    assert asyncio.run(agents_mod._openrouter_wait_for_rate_slot("uncapped/model")) == 0.0


def test_rate_limit_reset_is_read_from_the_error_body():
    class Response:
        headers: dict = {}

        def json(self):
            return {"error": {"code": 429, "metadata": {"headers": {
                "X-RateLimit-Limit": "300", "X-RateLimit-Reset": "1790355180000"}}}}

    assert agents_mod._openrouter_rate_limit_reset_seconds(Response(), now=1790355160.0) == 20.0
    assert agents_mod._openrouter_rate_limit_reset_seconds(Response(), now=1790355190.0) == 0.0


def test_provider_order_pins_byok_provider_for_listed_models(monkeypatch):
    payloads = []

    class FakeResponse:
        status_code = 200
        headers: dict = {}
        text = ""

        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "{\"ok\": true}"}}]}

    class FakeAsyncClient:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, json, headers):
            payloads.append(json)
            return FakeResponse()

    monkeypatch.setenv("PREMIUM_OPENROUTER_PROVIDER_ORDER",
                       "google/gemini-3.8-flash=Google AI Studio|Google; x/y=Z")
    monkeypatch.setattr(agents_mod.httpx, "AsyncClient", FakeAsyncClient)
    for model in ("google/gemini-3.8-flash", "xiaomi/mimo-v2.6-pro"):
        asyncio.run(agents_mod._openrouter_call(
            api_key="test", model=model, system="s", user_text="u",
            image_b64="abc", max_tokens=10, temperature=0.0,
        ))
    assert payloads[0]["provider"] == {"order": ["Google AI Studio", "Google"]}
    assert "provider" not in payloads[1]
