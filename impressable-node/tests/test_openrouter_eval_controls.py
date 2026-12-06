from __future__ import annotations

import asyncio
import json

import pytest

from app.harness import agents


def test_shared_openrouter_eval_controls_default_off(monkeypatch):
    captured: dict = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "id": "generation-default",
                "model": "qwen/default",
                "provider": "Default Provider",
                "choices": [{"message": {"content": "{}"}}],
            }

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, _url, *, json, headers):
            captured["payload"] = json
            captured["headers"] = headers
            return FakeResponse()

    async def reserve():
        return None

    monkeypatch.setattr(agents.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(
        "app.harness.usage_context.reserve_openrouter_attempt",
        reserve,
    )
    monkeypatch.setattr(agents, "_write_openrouter_usage_row", lambda **_kwargs: None)

    import asyncio

    result = asyncio.run(
        agents._openrouter_call(
            api_key="test-key",
            model="qwen/default",
            system="system",
            user_text="user",
            image_b64="",
            max_tokens=10,
            temperature=0.1,
        )
    )

    assert result == "{}"
    assert "seed" not in captured["payload"]
    assert "top_p" not in captured["payload"]
    assert "provider" not in captured["payload"]


def test_shared_openrouter_eval_controls_and_metadata(monkeypatch):
    captured: dict = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "id": "generation-pinned",
                "model": "qwen/pinned",
                "provider": "Pinned Provider",
                "choices": [{"message": {"content": '{"verdict":"target_defect"}'}}],
            }

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, _url, *, json, headers):
            captured["payload"] = json
            captured["headers"] = headers
            return FakeResponse()

    async def reserve():
        return None

    monkeypatch.setattr(agents.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(
        "app.harness.usage_context.reserve_openrouter_attempt",
        reserve,
    )
    monkeypatch.setattr(agents, "_write_openrouter_usage_row", lambda **_kwargs: None)

    import asyncio

    metadata: dict = {}
    result = asyncio.run(
        agents._openrouter_call(
            api_key="test-key",
            model="qwen/pinned",
            system="system",
            user_text="user",
            image_b64="",
            max_tokens=10,
            temperature=0,
            seed=20260724,
            top_p=0.95,
            provider_order=["Pinned Provider"],
            allow_fallbacks=False,
            require_parameters=True,
            response_metadata=metadata,
        )
    )

    assert result == '{"verdict":"target_defect"}'
    assert captured["payload"]["seed"] == 20260724
    assert captured["payload"]["top_p"] == 0.95
    assert captured["payload"]["provider"] == {
        "order": ["Pinned Provider"],
        "allow_fallbacks": False,
        "require_parameters": True,
    }
    assert metadata == {
        "generation_id": "generation-pinned",
        "response_model": "qwen/pinned",
        "serving_provider": "Pinned Provider",
        "requested_seed": 20260724,
        "requested_top_p": 0.95,
        "requested_provider_order": ["Pinned Provider"],
        "requested_allow_fallbacks": False,
        "requested_require_parameters": True,
        "finish_reason": None,
        "native_finish_reason": None,
        "usage": {},
    }


def test_shared_openrouter_eval_contract_applies_and_checks_identity(monkeypatch):
    captured: dict = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "id": "generation-eval",
                "model": "qwen/frozen",
                "provider": "Frozen Provider",
                "choices": [{"message": {"content": "{}"}}],
            }

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, _url, *, json, headers):
            captured["payload"] = json
            return FakeResponse()

    async def reserve():
        return None

    contract = {
        "schema_version": "openrouter_eval_contract.v1",
        "seed": 20260729,
        "top_p": 1.0,
        "models": {
            "qwen/frozen": {
                "seed": 20260729,
                "provider_order": ["frozen/fp8"],
                "allow_fallbacks": False,
                "require_parameters": True,
                "expected_response_model": "qwen/frozen",
                "expected_provider": "Frozen Provider",
            }
        },
    }
    import asyncio
    import json

    monkeypatch.setenv(agents._OPENROUTER_EVAL_CONTRACT_ENV, json.dumps(contract))
    monkeypatch.setattr(agents.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr("app.harness.usage_context.reserve_openrouter_attempt", reserve)
    monkeypatch.setattr(agents, "_write_openrouter_usage_row", lambda **_kwargs: None)

    assert asyncio.run(
        agents._openrouter_call(
            api_key="test-key",
            model="qwen/frozen",
            system="system",
            user_text="user",
            image_b64="",
            max_tokens=10,
            temperature=0.1,
        )
    ) == "{}"
    assert captured["payload"]["seed"] == 20260729
    assert captured["payload"]["top_p"] == 1.0
    assert captured["payload"]["provider"] == {
        "order": ["frozen/fp8"],
        "allow_fallbacks": False,
        "require_parameters": True,
    }


def test_shared_openrouter_eval_contract_fails_on_unregistered_or_drift(monkeypatch):
    contract = {
        "schema_version": "openrouter_eval_contract.v1",
        "seed": 20260729,
        "top_p": 1.0,
        "models": {
            "qwen/frozen": {
                "seed": 20260729,
                "provider_order": ["frozen/fp8"],
                "allow_fallbacks": False,
                "require_parameters": True,
                "expected_response_model": "qwen/frozen",
                "expected_provider": "Frozen Provider",
            }
        },
    }
    import asyncio
    import json
    import pytest

    monkeypatch.setenv(agents._OPENROUTER_EVAL_CONTRACT_ENV, json.dumps(contract))
    with pytest.raises(RuntimeError, match="not registered"):
        asyncio.run(
            agents._openrouter_call(
                api_key="test-key",
                model="qwen/other",
                system="system",
                user_text="user",
                image_b64="",
                max_tokens=10,
                temperature=0.1,
            )
        )


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"id": "valid-id", "model": "qwen/frozen", "provider": "Frozen Provider"}, "lacks choices"),
        ({
            "id": "valid-id",
            "model": "qwen/frozen",
            "provider": "Frozen Provider",
            "choices": [{}],
        }, "lacks a message"),
        ({
            "id": "valid-id",
            "model": "qwen/frozen",
            "provider": "Frozen Provider",
            "choices": [{"message": {"content": ""}}],
        }, "no text content"),
    ],
)
def test_eval_success_identity_with_malformed_body_is_failure_accounted(
    monkeypatch, body, message
):
    contract = {
        "schema_version": "openrouter_eval_contract.v1",
        "seed": 20260729,
        "top_p": 1.0,
        "models": {
            "qwen/frozen": {
                "seed": 20260729,
                "provider_order": ["frozen/fp8"],
                "allow_fallbacks": False,
                "require_parameters": True,
                "expected_response_model": "qwen/frozen",
                "expected_provider": "Frozen Provider",
            }
        },
    }
    rows: list[dict] = []

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return body

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, _url, *, json, headers):
            return FakeResponse()

    async def reserve():
        return None

    monkeypatch.setenv(agents._OPENROUTER_EVAL_CONTRACT_ENV, json.dumps(contract))
    monkeypatch.setattr(agents.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr("app.harness.usage_context.reserve_openrouter_attempt", reserve)
    monkeypatch.setattr(agents, "_write_openrouter_usage_row", lambda **row: rows.append(row))

    with pytest.raises(RuntimeError, match=message):
        asyncio.run(
            agents._openrouter_call(
                api_key="test-key",
                model="qwen/frozen",
                system="system",
                user_text="user",
                image_b64="",
                max_tokens=10,
                temperature=0.1,
            )
        )
    assert len(rows) == 1
    assert rows[0]["error"]


def test_eval_two_xx_non_json_body_is_failure_accounted(monkeypatch):
    contract = {
        "schema_version": "openrouter_eval_contract.v1",
        "seed": 20260729,
        "top_p": 1.0,
        "models": {
            "qwen/frozen": {
                "seed": 20260729,
                "provider_order": ["frozen/fp8"],
                "allow_fallbacks": False,
                "require_parameters": True,
                "expected_response_model": "qwen/frozen",
                "expected_provider": "Frozen Provider",
            }
        },
    }
    rows: list[dict] = []

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            raise ValueError("not JSON")

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, _url, *, json, headers):
            return FakeResponse()

    async def reserve():
        return None

    monkeypatch.setenv(agents._OPENROUTER_EVAL_CONTRACT_ENV, json.dumps(contract))
    monkeypatch.setattr(agents.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr("app.harness.usage_context.reserve_openrouter_attempt", reserve)
    monkeypatch.setattr(agents, "_write_openrouter_usage_row", lambda **row: rows.append(row))

    with pytest.raises(RuntimeError, match="non-JSON success body"):
        asyncio.run(
            agents._openrouter_call(
                api_key="test-key",
                model="qwen/frozen",
                system="system",
                user_text="user",
                image_b64="",
                max_tokens=10,
                temperature=0.1,
            )
        )
    assert len(rows) == 1
    assert rows[0]["error"] == "OpenRouter returned a non-JSON success body"

def test_shared_openrouter_eval_contract_fails_on_identity_drift(monkeypatch):
    contract = {
        "schema_version": "openrouter_eval_contract.v1",
        "seed": 20260729,
        "top_p": 1.0,
        "models": {
            "qwen/frozen": {
                "seed": 20260729,
                "provider_order": ["frozen/fp8"],
                "allow_fallbacks": False,
                "require_parameters": True,
                "expected_response_model": "qwen/frozen",
                "expected_provider": "Frozen Provider",
            }
        },
    }
    monkeypatch.setenv(agents._OPENROUTER_EVAL_CONTRACT_ENV, json.dumps(contract))

    class DriftedResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "id": "generation-drifted",
                "model": "qwen/frozen",
                "provider": "Other Provider",
                "choices": [{"message": {"content": "{}"}}],
            }

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, _url, *, json, headers):
            return DriftedResponse()

    async def reserve():
        return None

    monkeypatch.setattr(agents.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr("app.harness.usage_context.reserve_openrouter_attempt", reserve)
    monkeypatch.setattr(agents, "_write_openrouter_usage_row", lambda **_kwargs: None)
    with pytest.raises(RuntimeError, match="response identity mismatch"):
        asyncio.run(
            agents._openrouter_call(
                api_key="test-key",
                model="qwen/frozen",
                system="system",
                user_text="user",
                image_b64="",
                max_tokens=10,
                temperature=0.1,
            )
        )
