"""The worker's side of grading on an account's own model key (alpha plan M2.10).

"A key failure pauses the job." The control plane's side is in ``test_own_key.py``. Here:

- a job whose manifest says ``model_key: own`` makes every model call with the key sealed for it, and
  never with GradeCast's key. A job on GradeCast's key is unchanged;
- the key is in nothing the worker records: not a usage row, not the summary, not a log line;
- when the provider refuses the key (not accepted, no credit, its spending limit reached) the job's
  remaining calls stop at once and the job ends as a pause its owner can resume. Before this, every
  such error was swallowed and the comic was delivered with a grade made without the models;
- the usage summary says whose key was used, which providers served the calls, and what an upstream
  provider charged through the gateway.

No test calls the provider: the HTTP client is given a stand-in transport.
"""
from __future__ import annotations

import hashlib
import json
import logging

import httpx
import pytest

from app.harness import agents, usage_context
from app.harness.usage_context import (
    OpenRouterJobBudgetExceeded,
    OpenRouterKeyProblem,
    begin_openrouter_usage,
    end_openrouter_usage,
    record_openrouter_usage,
    reserve_openrouter_attempt,
    write_openrouter_usage_row,
)
from tests.test_capture_gpu_worker import legacy_capture  # noqa: F401  (a fixture)
from tests.private_files import needs_private

JOB_KEY = "sk-or-v1-" + "jobKEY12" * 6           # the account's own key; made up
OUR_KEY = "sk-or-v1-" + "ourKEY34" * 6           # GradeCast's key; made up
GOOD = {"id": "gen-1", "model": "google/gemini-3.8-flash", "provider": "Google AI Studio",
        "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105, "cost": 0.002,
                  "cost_details": {"upstream_inference_cost": 0.011}}}


def error(code, message="refused", **metadata):
    return {"error": {"code": code, "message": message, "metadata": metadata}}


@pytest.fixture
def run():
    token, current = begin_openrouter_usage("job-1", "owner")
    yield current
    end_openrouter_usage(token)


@pytest.fixture
def provider(monkeypatch):
    """A stand-in for the provider: answers are queued, requests are kept. No waiting between tries."""
    seen, answers = [], []

    def handler(request):
        seen.append(request)
        status, body, headers = answers.pop(0) if answers else (200, GOOD, {})
        return httpx.Response(status, json=body, headers=headers)
    real = httpx.AsyncClient
    monkeypatch.setattr(agents.httpx, "AsyncClient", lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs))

    async def no_wait(*_args, **_kwargs):
        return 0.0
    monkeypatch.setattr(agents, "_openrouter_sleep_before_retry", no_wait)
    monkeypatch.setattr(agents, "_openrouter_wait_for_rate_slot", no_wait)
    return type("Provider", (), {"seen": seen, "answers": answers,
                                 "keys": lambda self: [r.headers["authorization"] for r in seen]})()


async def call(key=OUR_KEY):
    return await agents._openrouter_call(key, "google/gemini-3.8-flash", "system", "text", "", 16, 0.0)


# --- the key goes with the job, and into nothing it records ----------------------------------------

@pytest.mark.asyncio
async def test_a_job_with_its_own_key_makes_its_calls_with_that_key(run, provider):
    run.api_key = JOB_KEY
    await call(OUR_KEY)                       # the caller still passes the key the worker started with
    assert provider.keys() == [f"Bearer {JOB_KEY}"]


@pytest.mark.asyncio
async def test_a_job_on_our_key_is_unchanged(run, provider):
    await call(OUR_KEY)
    assert provider.keys() == [f"Bearer {OUR_KEY}"]
    assert run.snapshot()["key_source"] == "service"


@pytest.mark.asyncio
async def test_the_key_is_in_nothing_the_job_records(run, provider, caplog):
    run.api_key = JOB_KEY
    provider.answers.append((401, error(401, "No auth credentials found"), {}))
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(OpenRouterKeyProblem):
            await call()
    everything = repr(run) + json.dumps(run.rows) + json.dumps(run.snapshot()) + caplog.text
    assert JOB_KEY not in everything and JOB_KEY[9:] not in everything
    assert run.snapshot()["key_source"] == "own"


def test_the_job_key_helper_prefers_the_jobs_own_key(run):
    assert usage_context.job_api_key(OUR_KEY) == OUR_KEY
    run.api_key = JOB_KEY
    assert usage_context.job_api_key(OUR_KEY) == JOB_KEY


def test_outside_a_job_the_helper_gives_back_what_it_was_given():
    assert usage_context.job_api_key(OUR_KEY) == OUR_KEY


# --- a key the provider refuses stops the job ------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("status, body, kind", [
    (401, error(401, "No auth credentials found"), "invalid"),
    (402, error(402, "Insufficient credits"), "no_credit"),
    (402, error(402, "too large", reason="weight_exceeds_budget", limit_source="openrouter_credits"), "no_credit"),
    (403, error(403, "Budget limit exceeded", limit_source="openrouter_key_limit"), "limit_reached"),
    (403, error(403, "Budget limit exceeded", limit_source="openrouter_guardrail_budget"), "limit_reached"),
])
async def test_a_refused_key_stops_the_jobs_calls_at_once(run, provider, status, body, kind):
    run.api_key = JOB_KEY
    provider.answers.append((status, body, {}))
    with pytest.raises(OpenRouterKeyProblem) as stopped:
        await call()
    assert stopped.value.kind == kind and run.key_problem == kind
    assert isinstance(stopped.value, OpenRouterJobBudgetExceeded)      # so the callers that swallow errors let it through
    assert len(provider.seen) == 1                                     # not tried again
    with pytest.raises(OpenRouterKeyProblem):
        await call()                                                   # and no later call reaches the provider
    assert len(provider.seen) == 1
    assert run.snapshot()["key_problem"] == kind


@pytest.mark.asyncio
async def test_a_passing_shortage_while_other_calls_settle_is_waited_out_not_a_pause(run, provider):
    run.api_key = JOB_KEY
    provider.answers.append((402, error(402, "in flight", reason="in_flight_budget_exhausted",
                                        limit_source="openrouter_in_flight_budget"), {"Retry-After": "1"}))
    await call()
    assert len(provider.seen) == 2 and run.key_problem is None


@pytest.mark.asyncio
async def test_a_refusal_that_is_not_about_the_key_is_not_a_pause(run, provider):
    run.api_key = JOB_KEY
    provider.answers.append((403, error(403, "Request blocked: moderation", reasons=["x"]), {}))
    with pytest.raises(httpx.HTTPStatusError):
        await call()
    assert run.key_problem is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 402])
async def test_our_own_key_failing_does_not_pause_a_job(run, provider, status):
    provider.answers.append((status, error(status), {}))
    with pytest.raises(httpx.HTTPStatusError):
        await call(OUR_KEY)
    assert run.key_problem is None and run.snapshot()["key_problem"] is None


@pytest.mark.asyncio
async def test_once_a_key_problem_is_known_no_attempt_is_reserved(run):
    run.api_key, run.key_problem = JOB_KEY, "no_credit"
    with pytest.raises(OpenRouterKeyProblem):
        await reserve_openrouter_attempt()
    assert run.attempts_started == 0


# --- the summary ------------------------------------------------------------------------------------

def test_the_summary_names_the_providers_and_adds_what_an_upstream_provider_charged(run):
    run.api_key = JOB_KEY
    write_openrouter_usage_row(model="google/gemini-3.8-flash", response_payload=GOOD, latency_ms=10)
    write_openrouter_usage_row(model="google/gemini-3.8-flash", response_payload={**GOOD, "provider": "Google Vertex"}, latency_ms=10)
    write_openrouter_usage_row(model="anthropic/claude-sonnet-5", latency_ms=10, response_payload={
        "model": "anthropic/claude-sonnet-5", "provider": "Anthropic", "usage": {"cost": 0.05}})
    record_openrouter_usage({"model": "google/gemini-3.8-flash", "status": "failure", "error": "timeout"})
    summary = run.snapshot()
    assert summary["cost_usd"] == pytest.approx(0.054) and summary["provider_cost_usd"] == pytest.approx(0.022)
    gemini = summary["models"]["google/gemini-3.8-flash"]
    assert gemini["providers"] == ["Google AI Studio", "Google Vertex"] and gemini["provider_cost_usd"] == pytest.approx(0.022)
    assert summary["models"]["anthropic/claude-sonnet-5"]["providers"] == ["Anthropic"]
    assert summary["key_source"] == "own" and summary["key_problem"] is None


# --- the worker ------------------------------------------------------------------------------------

def own_job(s, monkeypatch, sealed=JOB_KEY):
    """The fixture's job, but on its owner's key: the manifest says so and a key is (or is not) sealed for it."""
    manifest = {"job_id": "job-own", "submission_id": "sub-own", "user_key": "uk", "schema_version": "capture_manifest_v1",
                "model_key": "own", "assets": [{"slot": "front_flat", "object_key": "front.jpg"}]}
    body = json.dumps(manifest).encode()
    handle, staged = s.store.staging_file()
    with handle:
        handle.write(body)
    s.store.put_immutable(staged, "own.json", hashlib.sha256(body).hexdigest(), len(body), "application/json")
    s.asked, s.forgotten = [], []
    monkeypatch.setattr(s.worker.job_model_key, "unseal", lambda job_id: s.asked.append(job_id) or sealed)
    monkeypatch.setattr(s.worker.job_model_key, "forget", lambda job_id: s.forgotten.append(job_id))
    return {"job_id": "job-own", "user_id": "owner", "manifest_key": "own.json"}


@pytest.mark.asyncio
async def test_the_worker_gives_an_own_key_job_its_key_and_forgets_it_when_the_job_ends(legacy_capture, monkeypatch):  # noqa: F811
    s = legacy_capture
    payload = own_job(s, monkeypatch)
    used = []
    paid = s.worker._run_finalization

    async def finalize(job_id, user_id):
        used.append(usage_context.job_api_key(OUR_KEY))
        return await paid(job_id, user_id)
    monkeypatch.setattr(s.worker, "_run_finalization", finalize)
    await s.worker.process("1-0", payload)
    assert used == [JOB_KEY]
    assert s.asked == ["job-own"] and s.forgotten == ["job-own"]
    assert len(s.completions) == 1 and s.failures == []
    result = json.loads(s.store.read(s.completions[0][2]))
    assert result["telemetry_snapshot"]["openrouter_usage"]["key_source"] == "own"
    assert JOB_KEY not in json.dumps(result) and JOB_KEY not in json.dumps(s.job_store.get_job("job-own"))


@pytest.mark.asyncio
async def test_an_own_key_job_with_no_key_to_read_is_paused_before_any_paid_work(legacy_capture, monkeypatch):  # noqa: F811
    s = legacy_capture
    payload = own_job(s, monkeypatch, sealed=None)
    await s.worker.process("1-0", payload)
    assert s.paid == [] and s.completions == []                        # nothing ran on anyone's key
    assert len(s.failures) == 1 and s.failures[0]["retryable"] is False    # the worker does not try again by itself
    failure = json.loads(s.failures[0]["failure_json"])
    assert failure["code"] == "own_key_unavailable" and failure["retryable"] is True   # its owner can resume it
    assert s.job_store.get_job("job-own")["status_final"] == "FINAL_FAILED"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["invalid", "no_credit", "limit_reached"])
async def test_a_key_that_fails_during_the_job_pauses_it_and_no_result_is_published(legacy_capture, monkeypatch, kind):  # noqa: F811
    s = legacy_capture
    payload = own_job(s, monkeypatch)
    paid = s.worker._run_finalization

    async def finalize(job_id, user_id):
        # What the call layer does when the provider refuses the key; every caller above it swallows
        # the error, so the pipeline still returns a result, made without the models.
        usage_context._CURRENT_OPENROUTER_USAGE.get().key_problem = kind
        return await paid(job_id, user_id)
    monkeypatch.setattr(s.worker, "_run_finalization", finalize)
    await s.worker.process("1-0", payload)
    assert s.completions == []                                         # the degraded result is not delivered
    failure = json.loads(s.failures[0]["failure_json"])
    assert failure["code"] == f"own_key_{kind}" and failure["retryable"] is True
    assert s.failures[0]["retryable"] is False and s.failures[0]["error_class"] == "OpenRouterKeyProblem"
    assert s.forgotten == ["job-own"]


@pytest.mark.asyncio
async def test_a_job_on_our_key_reads_no_key_at_all(legacy_capture, monkeypatch):  # noqa: F811
    s = legacy_capture
    asked = []
    monkeypatch.setattr(s.worker.job_model_key, "unseal", lambda job_id: asked.append(job_id))
    await s.worker.process("1-0", s.payload)
    assert asked == [] and len(s.completions) == 1
    result = json.loads(s.store.read(s.completions[0][2]))
    assert result["telemetry_snapshot"]["openrouter_usage"]["key_source"] == "service"


@needs_private("deploy/home/redis-users.acl.example")
def test_the_sealed_key_helper_uses_only_what_the_workers_redis_user_may_run():
    from pathlib import Path
    import re

    source = (Path(__file__).resolve().parents[1] / "app/services/job_model_key.py").read_text()
    used = set(re.findall(r"redis\.([a-z_]+)\(", source))
    assert used == {"set", "get", "expire"}
    assert 'f"capture_job_model_key:{job_id}"' in source                # inside the worker's ~capture_job* key pattern
    acl = (Path(__file__).resolve().parents[2] / "deploy/home/redis-users.acl.example").read_text()
    worker = next(line for line in acl.splitlines() if line.startswith("user worker "))
    assert {"+get", "+set", "+expire", "~capture_job*"} <= set(worker.split())
