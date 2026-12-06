"""A cancelled call under a job is that call's failure, never the worker's death.

On 2026-10-11 one cancelled Gemini judge call ended the GPU worker process: `asyncio.CancelledError`
is a BaseException, so it passed every `except Exception` between the judge call and the Redis
stream consumer, and Docker restarted the worker. These tests pin the rule at each layer: a
CancelledError seen while the current task has no pending cancellation request is a dropped
sub-call and becomes an ordinary exception; cancelling the task itself (shutdown, a parent being
torn down) still cancels it.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path

import pytest

from app.harness import agents as agents_mod
from app.harness.crop_service import CropService
from app.harness.lanes import FamilyLaneRuntime
from app.models.premium import ViewSlot
from app.services import job_store, premium_pipeline as premium_pipeline_module, premium_vlm_worker

WORKER_SCRIPT = Path(__file__).resolve().parents[1] / "scripts/premium_worker.py"
CAPTURE_WORKER_SCRIPT = Path(__file__).resolve().parents[1] / "scripts/capture_gpu_worker.py"


async def _dropped(*_args, **_kwargs):
    """What a client does when it drops the call: the awaiting task was never cancelled."""
    raise asyncio.CancelledError()


async def _hangs(*_args, **_kwargs):
    await asyncio.Event().wait()


def _runtime(**attrs) -> FamilyLaneRuntime:
    runtime = FamilyLaneRuntime(CropService())
    for name, value in attrs.items():
        setattr(runtime, name, value)
    return runtime


def _load_script(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_worker_script():
    return _load_script(WORKER_SCRIPT, "premium_worker_script")


async def _cancel_once_running(coroutine):
    task = asyncio.create_task(coroutine)
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# ── the helper ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_cancelled_sub_call_becomes_an_ordinary_failure():
    from app.harness.cancellation import CallCancelled, fail_on_stray_cancellation

    with pytest.raises(CallCancelled) as info:
        await fail_on_stray_cancellation(_dropped(), "OpenRouter call")
    assert isinstance(info.value, Exception)
    assert "OpenRouter call" in str(info.value)
    assert isinstance(info.value.__cause__, asyncio.CancelledError)


@pytest.mark.asyncio
async def test_cancelling_the_awaiting_task_still_cancels_it():
    from app.harness.cancellation import fail_on_stray_cancellation

    await _cancel_once_running(fail_on_stray_cancellation(_hangs(), "OpenRouter call"))


# ── the judge call ───────────────────────────────────────────────────────────

class _FakeResponse:
    status_code = 200
    headers: dict = {}
    text = '{"choices":[{"message":{"content":"{\\"verdict\\":\\"confirm\\"}"}}]}'

    def raise_for_status(self):
        return None

    def json(self):
        return {"choices": [{"message": {"content": json.dumps({"verdict": "confirm", "reason": "visible"})}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1}}


@pytest.mark.asyncio
async def test_a_cancelled_openrouter_judge_call_falls_back_to_the_next_model(monkeypatch):
    posted = []

    class FakeAsyncClient:
        def __init__(self, timeout=None):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, json, headers=None):
            posted.append(json["model"])
            if json["model"] == "primary":
                raise asyncio.CancelledError()  # the client dropped it; this task was not cancelled
            return _FakeResponse()

    monkeypatch.setattr(agents_mod.httpx, "AsyncClient", FakeAsyncClient)
    runtime = _runtime(
        _vlm_provider="openrouter", _openrouter_api_key="key", _qwen_model="primary",
        _qwen_fallback_models=["fallback"], _judge_reasoning=None, _judge_json_repair_retries=0,
        _qwen_codex_primary_model_candidates=lambda detection: ["primary", "fallback"],
    )

    raw, parse_failures, model_used = await runtime._invoke_judge_vlm(
        detection={"class_name": "corner_wear", "confidence": 0.9}, crop=None, prompt="judge", text_only=True,
    )

    assert posted == ["primary", "fallback"]
    assert model_used == "fallback"
    assert json.loads(raw)["verdict"] == "confirm"
    assert parse_failures == {}


# ── the candidate task ───────────────────────────────────────────────────────

def _candidate_runtime(rows, artifacts, analyze):
    return _runtime(
        _write_candidate_progress=rows.append, _write_candidate_task_artifact=artifacts.append,
        _candidate_progress_timestamp=lambda: "2026-10-11T18:48:03Z", _analyze_detection=analyze,
    )


def _run_candidate(runtime):
    return runtime._run_candidate_analysis_task(
        detection={"class_name": "corner_wear", "confidence": 0.9}, crop=None,
        progress_base={"candidate_id": "c-1", "vlm_lane": "default"}, view=ViewSlot.FRONT_FLAT,
        img_w=1800, img_h=2400, image_id="front", should_judge=True,
    )


@pytest.mark.asyncio
async def test_a_cancelled_call_under_a_candidate_fails_that_candidate_with_an_ordinary_error():
    rows, artifacts = [], []
    with pytest.raises(Exception) as info:
        await _run_candidate(_candidate_runtime(rows, artifacts, _dropped))
    assert not isinstance(info.value, asyncio.CancelledError)
    failed = [row for row in rows if row.get("event") == "candidate_failed"]
    assert len(failed) == 1
    assert failed[0]["error_type"] == "CancelledError"
    assert [row.get("event") for row in artifacts] == ["candidate_started", "candidate_failed"]


@pytest.mark.asyncio
async def test_cancelling_the_candidate_task_itself_still_cancels_it():
    rows, artifacts = [], []
    await _cancel_once_running(_run_candidate(_candidate_runtime(rows, artifacts, _hangs)))
    assert not [row for row in rows if row.get("event") == "candidate_failed"]


# ── the worker's job loop ────────────────────────────────────────────────────

def _job(monkeypatch, job_id):
    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    job_store.create_job(job_id=job_id, user_id="user-1", comic_title="Spider-Man", issue_number="144",
                         slots=["front_cover", "back_cover"])


@pytest.mark.asyncio
async def test_a_cancelled_call_under_the_job_fails_the_job_and_not_the_worker(monkeypatch):
    job_id = "cancelled-judge-call"
    _job(monkeypatch, job_id)
    monkeypatch.setattr(premium_vlm_worker, "_run_finalization", _dropped)
    try:
        await premium_vlm_worker.run_finalization_worker(job_id, "user-1")
        job = job_store.get_job(job_id) or {}
        assert job["status_final"] == job_store.FinalStatus.FINAL_FAILED
        assert job["stage_final"] == "error"
        assert "cancel" in job["error"].lower()

        with pytest.raises(Exception) as info:
            await premium_vlm_worker.run_finalization_worker(job_id, "user-1", propagate_failure=True)
        assert not isinstance(info.value, asyncio.CancelledError)
    finally:
        premium_pipeline_module._sessions.pop(f"bulk:{job_id}", None)


@pytest.mark.asyncio
async def test_cancelling_the_job_task_itself_still_cancels_it(monkeypatch):
    job_id = "worker-shutdown"
    _job(monkeypatch, job_id)
    monkeypatch.setattr(premium_vlm_worker, "_run_finalization", _hangs)
    await _cancel_once_running(premium_vlm_worker.run_finalization_worker(job_id, "user-1"))


# ── the Redis stream consumer ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_stream_consumer_fails_the_message_on_a_cancelled_job_instead_of_dying(monkeypatch):
    module = _load_worker_script()
    failed, acked = [], []
    monkeypatch.setattr(module, "run_finalization_worker", _dropped)
    monkeypatch.setattr(module.job_store, "fail_finalization_job",
                        lambda message_id, job_id, error: failed.append((message_id, job_id, error)) or True)
    monkeypatch.setattr(module.job_store, "ack_finalization_job", acked.append)

    await module._handle_message("1700000000000-0", {"job_id": "job-1", "user_id": "user-1"})

    assert failed == [("1700000000000-0", "job-1", "CallCancelled")]
    assert acked == []


@pytest.mark.asyncio
async def test_cancelling_the_stream_consumer_itself_still_cancels_it(monkeypatch):
    module = _load_worker_script()
    monkeypatch.setattr(module, "run_finalization_worker", _hangs)
    await _cancel_once_running(module._handle_message("1700000000000-1", {"job_id": "job-2", "user_id": "u"}))


# ── the GPU capture worker (the process that died on 2026-10-11) ─────────────

def _capture_worker(monkeypatch, finalize, record, failures):
    worker = _load_script(CAPTURE_WORKER_SCRIPT, "capture_gpu_worker_script")
    monkeypatch.delenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", raising=False)

    class Store:
        def read(self, _key):
            return json.dumps({"job_id": "job", "submission_id": "sub",
                               "assets": [{"slot": "front_flat", "object_key": "original.jpg"}]})

    def fail(*args, **kwargs):
        failures.append((args, kwargs))
        return not kwargs["retryable"]

    monkeypatch.setattr(worker, "get_capture_object_store", lambda: Store())
    monkeypatch.setattr(worker, "inspect_capture_quality", lambda *_args: {})
    monkeypatch.setattr(worker, "_run_finalization", finalize)
    monkeypatch.setattr(worker.job_store, "get_job", lambda *_args: {})
    monkeypatch.setattr(worker.job_store, "create_job", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(worker.job_store, "next_capture_attempt", lambda *_args: 1)
    monkeypatch.setattr(worker.job_store, "update_job", lambda _job_id, **fields: record.update(fields))
    monkeypatch.setattr(worker.job_store, "fail_capture_job", fail)
    return worker


@pytest.mark.asyncio
async def test_the_capture_worker_retries_a_job_whose_judge_call_was_cancelled_instead_of_dying(monkeypatch):
    record, failures = {}, []
    worker = _capture_worker(monkeypatch, _dropped, record, failures)

    await worker.process("message", {"job_id": "job", "user_id": "owner", "manifest_key": "manifest"})

    assert len(failures) == 1
    assert failures[0][0][:2] == ("message", "job")
    assert failures[0][1]["retryable"] is True
    assert record["stage_final"] == "retry_pending"
    assert record["error"] == "CallCancelled"


@pytest.mark.asyncio
async def test_cancelling_the_capture_worker_itself_still_cancels_it(monkeypatch):
    record, failures = {}, []
    worker = _capture_worker(monkeypatch, _hangs, record, failures)
    await _cancel_once_running(
        worker.process("message", {"job_id": "job", "user_id": "owner", "manifest_key": "manifest"})
    )
    assert failures == []
