from __future__ import annotations

import importlib.util
import hashlib
import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from app.harness.usage_context import (
    OpenRouterJobBudgetExceeded,
    begin_openrouter_usage,
    end_openrouter_usage,
    ensure_openrouter_usage,
    record_openrouter_usage,
    reserve_openrouter_attempt,
)
from app.models.upload_quality import UploadQualityGateEvidence
from app.services import capture_quality


def _load_capture_worker():
    path = Path(__file__).resolve().parents[1] / "scripts" / "capture_gpu_worker.py"
    spec = importlib.util.spec_from_file_location("capture_gpu_worker_under_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
@pytest.mark.parametrize("durable", [False, True])
@pytest.mark.parametrize("ack_mode", ["missing", "valid", "wrong_hash", "old_policy", "hard_block"])
async def test_capture_quality_is_checked_before_inference_and_preserves_recovery_details(
    monkeypatch, tmp_path, durable, ack_mode,
):
    worker = _load_capture_worker()
    monkeypatch.setenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", str(durable).lower())
    monkeypatch.setenv("PREMIUM_MAX_OPENROUTER_ATTEMPTS_PER_JOB", "300")
    monkeypatch.setenv("DATABASE_URL", "postgresql://synthetic")
    originals = {"front.jpg": b"immutable front", "angle.jpg": b"immutable angled view"}
    digest = hashlib.sha256(originals["angle.jpg"]).hexdigest()
    acknowledgment = {} if ack_mode == "missing" else {
        "front_angled": {
            "sha256": "0" * 64 if ack_mode == "wrong_hash" else digest,
            "policy_version": "old" if ack_mode == "old_policy" else "current",
        },
    }
    manifest = {
        "job_id": "job", "submission_id": "sub", "user_key": "owner-key",
        "assets": [
            {"slot": slot, "object_key": key, "sha256": hashlib.sha256(originals[key]).hexdigest()}
            for slot, key in [("front_flat", "front.jpg"), ("front_angled", "angle.jpg")]
        ],
        "quality_acknowledgments": acknowledgment,
    }
    checked = []
    finalized = []
    completed = []
    failures = []
    fenced = []
    # Stale Redis state must not substitute for a manifest acknowledgment.
    record = {"upload_quality_acknowledgments_json": '{"front_angled": true}'}

    class Store:
        def read(self, key):
            return json.dumps(manifest).encode() if key == "manifest" else originals[key]

        def staging_file(self):
            path = tmp_path / "result.json"
            return path.open("wb"), path

        def put_immutable(self, *_args):
            pass

    class Gate:
        policy_version = "current"

        def evaluate_bytes(self, content, *, view, acknowledged, **_kwargs):
            checked.append((view, acknowledged))
            assert content == originals["front.jpg" if view == "front_flat" else "angle.jpg"]
            verdict = "pass" if view == "front_flat" else ("block" if ack_mode == "hard_block" else "warn")
            return UploadQualityGateEvidence(
                overall_score=60, passed=verdict != "block", verdict=verdict,
                allowed=verdict == "pass" or (verdict == "warn" and acknowledged),
                requires_acknowledgment=verdict == "warn" and not acknowledged,
                acknowledged=acknowledged, policy_version=self.policy_version,
                checked_at="2026-09-06T00:00:00Z",
            )

    async def finalize(*_args):
        assert checked == [("front_flat", False), ("front_angled", True)]
        assert json.loads(record["upload_quality_acknowledgments_json"]) == {"front_angled": True}
        finalized.append(True)
        return {}

    def fail(*args, **kwargs):
        failures.append(kwargs)
        assert kwargs["retryable"] is False
        return True

    @contextmanager
    def db():
        yield object()

    monkeypatch.setattr(capture_quality, "get_upload_quality_gate", Gate)
    monkeypatch.setattr(worker, "get_capture_object_store", Store)
    monkeypatch.setattr(worker, "_run_finalization", finalize)
    monkeypatch.setattr(worker, "get_db_session", db)
    monkeypatch.setattr(worker, "claim_capture_execution", lambda *_a, **_k: worker.CaptureExecutionClaim(1, "claim", 1))
    monkeypatch.setattr(worker, "record_capture_result_ready", lambda *_a, **_k: True)
    monkeypatch.setattr(worker, "record_capture_terminal_failure", lambda *_a, **fields: fenced.append(fields) or True)
    monkeypatch.setattr(worker.job_store, "next_capture_attempt", lambda *_a: 1)
    monkeypatch.setattr(worker.job_store, "get_job", lambda *_a: record)
    monkeypatch.setattr(worker.job_store, "create_job", lambda *_a, **_k: {})
    monkeypatch.setattr(worker.job_store, "update_job", lambda *_a, **fields: record.update(fields))
    monkeypatch.setattr(worker.job_store, "complete_capture_job", lambda *_a, **_k: completed.append(True))
    monkeypatch.setattr(worker.job_store, "fail_capture_job", fail)
    payload = {"job_id": "job", "user_id": "owner", "manifest_key": "manifest"}
    if durable:
        payload.update(submission_id="sub", execution_protocol="capture_execution_v1", execution_generation="1")
    await worker.process("message", payload)

    assert len(checked) == 2
    usage = json.loads(record["openrouter_usage_json"])
    assert usage["attempts"] == 0 and usage["calls"] == 0
    if ack_mode == "valid":
        assert finalized == completed == [True]
        assert failures == fenced == []
    else:
        assert finalized == completed == []
        assert len(failures) == 1
        failure = json.loads(failures[0]["failure_json"])
        assert failure["code"] == "input_quality"
        assert failure["can_acknowledge"] is (ack_mode != "hard_block")
        assert failure["issues"][0]["slot"] == "front_angled"
        assert failure["issues"][0]["sha256"] == digest
        if durable:
            assert fenced[0]["claim_token"] == "claim"
            assert json.loads(fenced[0]["failure_json"]) == failure
        else:
            assert record["stage_final"] == "error"
            assert json.loads(record["failure_json"]) == failure


@pytest.mark.asyncio
async def test_capture_worker_reuses_existing_openrouter_usage(
    monkeypatch, tmp_path
) -> None:
    worker = _load_capture_worker()
    job_id = "capture-job"
    user_id = "capture-user"
    seen: dict[str, object] = {}

    class FakeStore:
        def read(self, _key: str) -> str:
            return json.dumps(
                {
                    "job_id": job_id,
                    "submission_id": "sub-1",
                    "user_key": "user-key",
                    "schema_version": "capture_manifest_v1",
                    "assets": [{"slot": "front_flat", "object_key": "front.jpg"}],
                }
            )

        def staging_file(self):
            staged = tmp_path / "staged.json"
            return staged.open("wb"), staged

        def put_immutable(self, *_args, **_kwargs) -> None:
            return None

    async def fake_finalization(_job_id: str, _user_id: str) -> dict:
        token, run = ensure_openrouter_usage("inner-should-not-exist", "inner-user")
        seen["nested_token"] = token
        seen["run_job_id"] = run.job_id
        seen["run_user_id"] = run.user_id
        record_openrouter_usage(
            {
                "model": "test-model",
                "status": "success",
                "cost": 0.02,
                "attempts": 1,
            }
        )
        return {"telemetry_snapshot": {}}

    monkeypatch.setattr(worker, "get_capture_object_store", lambda: FakeStore())
    monkeypatch.setattr(worker, "inspect_capture_quality", lambda *_args: {})
    monkeypatch.setattr(worker.job_store, "next_capture_attempt", lambda _job_id: 1)
    monkeypatch.setattr(worker.job_store, "get_job", lambda _job_id: None)
    monkeypatch.setattr(worker.job_store, "create_job", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(worker.job_store, "update_job", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        worker.job_store, "complete_capture_job", lambda *_args, **_kwargs: seen.setdefault("completed", True)
    )
    monkeypatch.setattr(
        worker.job_store, "fail_capture_job", lambda *_args, **_kwargs: seen.setdefault("failed", True)
    )
    monkeypatch.setattr(worker, "_run_finalization", fake_finalization)

    token, outer = begin_openrouter_usage("outer-job", "outer-user")
    record_openrouter_usage(
        {
            "model": "intake-model",
            "status": "success",
            "cost": 0.01,
            "attempts": 1,
        }
    )
    try:
        await worker.process(
            "1-0",
            {
                "job_id": job_id,
                "user_id": user_id,
                "manifest_key": "manifest.json",
            },
        )
        leftover_token, leftover = ensure_openrouter_usage("after-process", "after-user")
    finally:
        end_openrouter_usage(token)

    assert seen.get("failed") is not True
    assert seen.get("completed") is True
    assert seen["nested_token"] is None
    assert seen["run_job_id"] == "outer-job"
    assert seen["run_user_id"] == "outer-user"
    assert leftover_token is None
    assert leftover is outer
    assert leftover.job_id == "outer-job"
    snapshot = leftover.snapshot()
    assert snapshot["calls"] == 2
    assert snapshot["job_id"] == "outer-job"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_kind", ["budget", "transient", "timeout_at_limit"])
async def test_capture_failure_keeps_usage_and_only_retries_transient_errors(monkeypatch, failure_kind):
    worker = _load_capture_worker()
    monkeypatch.delenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", raising=False)
    monkeypatch.setenv("PREMIUM_MAX_OPENROUTER_ATTEMPTS_PER_JOB", "2")
    record = {}
    failures = []
    budget_failure = failure_kind != "transient"

    class Store:
        def read(self, _key):
            return json.dumps({"job_id": "job", "submission_id": "sub", "assets": [
                {"slot": "front_flat", "object_key": "original.jpg"},
            ]})

    async def finalize(*_args):
        for _ in range(2 if budget_failure else 1):
            await reserve_openrouter_attempt()
            record_openrouter_usage({"model": "synthetic", "status": "success", "cost": 0.01})
        if failure_kind == "budget":
            await reserve_openrouter_attempt()
        raise TimeoutError("synthetic transient failure")

    monkeypatch.setattr(worker, "get_capture_object_store", lambda: Store())
    monkeypatch.setattr(worker, "inspect_capture_quality", lambda *_args: {})
    monkeypatch.setattr(worker, "_run_finalization", finalize)
    monkeypatch.setattr(worker.job_store, "get_job", lambda *_args: {})
    monkeypatch.setattr(worker.job_store, "create_job", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(worker.job_store, "next_capture_attempt", lambda *_args: 1)
    monkeypatch.setattr(worker.job_store, "update_job", lambda _job_id, **fields: record.update(fields))

    def fail(*args, **kwargs):
        failures.append((args, kwargs))
        return not kwargs["retryable"]

    monkeypatch.setattr(worker.job_store, "fail_capture_job", fail)
    await worker.process("message", {"job_id": "job", "user_id": "owner", "manifest_key": "manifest"})

    usage = json.loads(record["openrouter_usage_json"])
    expected_calls = 2 if budget_failure else 1
    assert usage["calls"] == expected_calls and usage["attempts"] == expected_calls
    assert usage["cost_usd"] == 0.01 * expected_calls and usage["cost_telemetry_complete"] is True
    assert failures[0][1]["retryable"] is not budget_failure
    assert record["stage_final"] == ("error" if budget_failure else "retry_pending")
    if budget_failure:
        assert usage["budget_exhausted"] is True
        assert json.loads(failures[0][1]["failure_json"])["retryable"] is False
        assert record["error"] == OpenRouterJobBudgetExceeded.__name__


@pytest.mark.asyncio
async def test_legacy_pending_budget_failure_cannot_restart_paid_work(monkeypatch):
    worker = _load_capture_worker()
    monkeypatch.delenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", raising=False)
    updates = {}
    failures = []
    monkeypatch.setattr(worker.job_store, "next_capture_attempt", lambda *_args: 2)
    monkeypatch.setattr(worker.job_store, "get_job", lambda *_args: {
        "error": "OpenRouterJobBudgetExceeded", "stage_final": "retry_pending",
        "openrouter_usage_json": "retained prior usage",
    })
    monkeypatch.setattr(worker.job_store, "update_job", lambda _job_id, **fields: updates.update(fields))
    monkeypatch.setattr(worker, "get_capture_object_store", lambda: pytest.fail("must not rematerialize originals"))
    monkeypatch.setattr(worker, "_run_finalization", lambda *_args: pytest.fail("must not repeat inference"))

    def fail(*args, **kwargs):
        failures.append((args, kwargs))
        return True

    monkeypatch.setattr(worker.job_store, "fail_capture_job", fail)
    await worker.process("message", {"job_id": "job", "user_id": "owner", "manifest_key": "manifest"})
    assert len(failures) == 1 and failures[0][1]["retryable"] is False
    assert updates["stage_final"] == "error"
    assert "openrouter_usage_json" not in updates  # Preserve the prior attempt receipt.


@pytest.mark.asyncio
@pytest.mark.parametrize("new_limit,allowed", [(120, False), (300, True)])
async def test_operator_budget_recovery_requires_a_larger_bounded_limit(monkeypatch, new_limit, allowed):
    worker = _load_capture_worker()
    monkeypatch.delenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", raising=False)
    monkeypatch.setenv("PREMIUM_MAX_OPENROUTER_ATTEMPTS_PER_JOB", str(new_limit))
    calls = []
    failures = []

    class Store:
        def read(self, _key):
            return json.dumps({"job_id": "job", "submission_id": "sub", "assets": [
                {"slot": "front_flat", "object_key": "original.jpg"},
            ]})

    async def finalize(*_args):
        _, run = ensure_openrouter_usage("job", "owner")
        calls.append(run.max_attempts)
        raise TimeoutError("end synthetic recovery without external requests")

    monkeypatch.setattr(worker, "get_capture_object_store", lambda: Store())
    monkeypatch.setattr(worker, "inspect_capture_quality", lambda *_args: {})
    monkeypatch.setattr(worker, "_run_finalization", finalize)
    monkeypatch.setattr(worker.job_store, "get_job", lambda *_args: {
        "error": "OpenRouterJobBudgetExceeded", "stage_final": "retry_pending",
    })
    monkeypatch.setattr(worker.job_store, "next_capture_attempt", lambda *_args: 2)
    monkeypatch.setattr(worker.job_store, "create_job", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(worker.job_store, "update_job", lambda *_args, **_kwargs: None)

    def fail(*args, **kwargs):
        failures.append((args, kwargs))
        return True

    monkeypatch.setattr(worker.job_store, "fail_capture_job", fail)
    await worker.process("message", {"job_id": "job", "user_id": "owner", "manifest_key": "manifest"},
                         authorized_previous_budget_limit=120)
    assert calls == ([300] if allowed else [])
    assert failures[0][1]["retryable"] is allowed


@pytest.mark.asyncio
async def test_v1_worker_gate_mismatch_holds_without_finalization(monkeypatch):
    worker = _load_capture_worker()
    monkeypatch.delenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", raising=False)
    monkeypatch.setattr(
        worker,
        "_run_finalization",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not infer")),
    )
    monkeypatch.setattr(
        worker.job_store,
        "next_capture_attempt",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not count")),
    )

    await worker.process(
        "v1-held",
        {
            "job_id": "capture-job",
            "user_id": "capture-user",
            "manifest_key": "manifest.json",
            "execution_protocol": "capture_execution_v1",
            "execution_generation": "1",
        },
    )


@pytest.mark.asyncio
async def test_v1_worker_malformed_binding_holds_without_ack_or_finalization(monkeypatch):
    worker = _load_capture_worker()
    monkeypatch.setenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", "true")
    monkeypatch.setenv("DATABASE_URL", "postgresql://synthetic")
    acked = []
    monkeypatch.setattr(worker.job_store, "ack_capture_job", lambda item: acked.append(item))
    monkeypatch.setattr(
        worker,
        "_run_finalization",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not infer")),
    )

    await worker.process(
        "v1-malformed",
        {
            "job_id": "capture-job",
            "user_id": "capture-user",
            "manifest_key": "manifest.json",
            "execution_protocol": "capture_execution_v1",
            "execution_generation": "1",
        },
    )
    assert acked == []


@pytest.mark.asyncio
async def test_v1_worker_wrong_binding_holds_without_ack_or_finalization(monkeypatch):
    worker = _load_capture_worker()
    monkeypatch.setenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", "true")
    monkeypatch.setenv("DATABASE_URL", "postgresql://synthetic")
    acked = []

    @contextmanager
    def fake_session():
        yield object()

    monkeypatch.setattr(worker, "get_db_session", fake_session)
    monkeypatch.setattr(worker, "claim_capture_execution", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(worker, "capture_execution_delivery_is_bound", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(worker.job_store, "ack_capture_job", lambda item: acked.append(item))
    monkeypatch.setattr(
        worker,
        "_run_finalization",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not infer")),
    )

    await worker.process(
        "v1-wrong-binding",
        {
            "job_id": "capture-job",
            "user_id": "wrong-user",
            "manifest_key": "wrong-manifest.json",
            "submission_id": "wrong-submission",
            "execution_protocol": "capture_execution_v1",
            "execution_generation": "1",
        },
    )
    assert acked == []


@pytest.mark.asyncio
async def test_gate_on_rejects_fieldless_delivery_of_authoritative_v1_job(monkeypatch):
    worker = _load_capture_worker()
    monkeypatch.setenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", "true")
    monkeypatch.setenv("DATABASE_URL", "postgresql://synthetic")
    acked = []

    @contextmanager
    def fake_session():
        yield object()

    monkeypatch.setattr(worker, "get_db_session", fake_session)
    monkeypatch.setattr(worker, "capture_execution_protocol", lambda *_args: "capture_execution_v1")
    monkeypatch.setattr(worker.job_store, "ack_capture_job", lambda item: acked.append(item))
    monkeypatch.setattr(
        worker,
        "_run_finalization",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not infer")),
    )

    await worker.process(
        "fieldless-v1",
        {"job_id": "capture-job", "user_id": "capture-user", "manifest_key": "manifest.json"},
    )
    assert acked == []


@pytest.mark.asyncio
async def test_gate_on_holds_fieldless_delivery_with_unknown_protocol(monkeypatch):
    worker = _load_capture_worker()
    monkeypatch.setenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", "true")
    monkeypatch.setenv("DATABASE_URL", "postgresql://synthetic")
    acked = []

    @contextmanager
    def fake_session():
        yield object()

    monkeypatch.setattr(worker, "get_db_session", fake_session)
    monkeypatch.setattr(worker, "capture_execution_protocol", lambda *_args: None)
    monkeypatch.setattr(worker.job_store, "ack_capture_job", lambda item: acked.append(item))
    monkeypatch.setattr(
        worker,
        "_run_finalization",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not infer")),
    )

    await worker.process(
        "fieldless-unknown",
        {"job_id": "capture-job", "user_id": "capture-user", "manifest_key": "manifest.json"},
    )
    assert acked == []


# ---------------------------------------------------------------------------
# Issue #153: a legacy job whose Redis hash reached FINAL_COMPLETE (its result
# object is written) must not be reset or paid for again on redelivery.


class _ProcessKilled(BaseException):
    """SIGKILL/OOM stand-in: not caught by the worker's except clause."""


@pytest.fixture
def legacy_capture(monkeypatch, tmp_path):
    """Real job_store hash functions (in-memory backend) and a real local
    object store; only paid inference and the Redis stream calls are stubbed."""
    import redis as redis_lib

    from app.models.premium import PremiumGradeResult
    from app.services import job_store
    from app.services.capture_object_store import LocalCaptureObjectStore

    worker = _load_capture_worker()
    monkeypatch.delenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", raising=False)
    monkeypatch.delenv("JOB_STORE_REQUIRE_REDIS", raising=False)
    monkeypatch.setenv("PREMIUM_MAX_OPENROUTER_ATTEMPTS_PER_JOB", "300")
    monkeypatch.setenv("CAPTURE_S3_PREFIX", "")
    monkeypatch.setattr(job_store, "_mem_store", {})
    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    store = LocalCaptureObjectStore(tmp_path / "archive")
    manifest = {
        "job_id": "job-153", "submission_id": "sub-153", "user_key": "uk",
        "schema_version": "capture_manifest_v1",
        "assets": [{"slot": "front_flat", "object_key": "front.jpg"}],
    }
    body = json.dumps(manifest).encode()
    handle, staged = store.staging_file()
    with handle:
        handle.write(body)
    store.put_immutable(staged, "manifest.json", hashlib.sha256(body).hexdigest(), len(body), "application/json")

    class State:
        paid: list[str] = []
        completions: list[tuple] = []
        failures: list[dict] = []
        statuses: list[str] = []
        attempts = iter(range(1, 100))
        complete_effect = None  # exception to raise from complete_capture_job

    state = State()
    state.paid, state.completions, state.failures, state.statuses = [], [], [], []
    state.attempts = iter(range(1, 100))

    async def paid_inference(job_id, _user_id):
        state.paid.append(job_id)
        return PremiumGradeResult(
            comic_id="c", current_grade="8.5", potential_grade="9.0", grade_confidence=0.9,
        ).model_dump(mode="json")

    def complete(message_id, job_id, result_key, digest, **kwargs):
        if state.complete_effect is not None:
            effect, state.complete_effect = state.complete_effect, None
            raise effect
        state.completions.append((message_id, job_id, result_key, digest, kwargs))

    def fail(message_id, job_id, attempt, error_class, **kwargs):
        state.failures.append({"attempt": attempt, "error_class": error_class, **kwargs})
        return attempt >= 2 or not kwargs.get("retryable", True)

    real_update = job_store.update_job

    def tracking_update(job_id, **fields):
        real_update(job_id, **fields)
        if "status_final" in fields:
            state.statuses.append(fields["status_final"])

    monkeypatch.setattr(worker, "_run_finalization", paid_inference)
    monkeypatch.setattr(worker, "inspect_capture_quality", lambda *_a: {})
    monkeypatch.setattr(worker, "get_capture_object_store", lambda: store)
    monkeypatch.setattr(worker.job_store, "next_capture_attempt", lambda _job_id: next(state.attempts))
    monkeypatch.setattr(worker.job_store, "complete_capture_job", complete)
    monkeypatch.setattr(worker.job_store, "fail_capture_job", fail)
    monkeypatch.setattr(worker.job_store, "update_job", tracking_update)
    state.worker, state.store, state.job_store, state.redis = worker, store, job_store, redis_lib
    state.payload = {"job_id": "job-153", "user_id": "owner", "manifest_key": "manifest.json"}
    return state


@pytest.mark.asyncio
async def test_legacy_redelivery_after_final_complete_republishes_without_rerun(legacy_capture):
    s = legacy_capture
    s.complete_effect = _ProcessKilled("killed between FINAL_COMPLETE and the completion publish")
    with pytest.raises(_ProcessKilled):
        await s.worker.process("1-0", s.payload)
    first = s.job_store.get_job("job-153")
    assert first["status_final"] == "FINAL_COMPLETE"
    result_key = first["result_s3_key"]
    stored = s.store.head(result_key)
    assert stored is not None and s.paid == ["job-153"] and s.completions == []

    # The restarted worker reclaims the same entry.
    s.statuses.clear()
    await s.worker.process("1-0", s.payload)

    assert s.paid == ["job-153"]  # no second paid inference
    assert s.statuses == []  # the hash never left FINAL_COMPLETE
    after = s.job_store.get_job("job-153")
    assert (after["status_final"], after["stage_final"], after["progress_final"]) == (
        "FINAL_COMPLETE", "complete", "100",
    )
    assert after["result_s3_key"] == result_key
    # Same result key and digest as the original run: the ingester treats a
    # second same-key event on a complete job as an idempotent no-op.
    assert len(s.completions) == 1
    message_id, job_id, key, digest, kwargs = s.completions[0]
    assert (message_id, job_id, key, digest) == ("1-0", "job-153", result_key, stored.sha256)
    assert kwargs["attempt_count"] == 1
    assert s.failures == []


@pytest.mark.asyncio
@pytest.mark.parametrize("attempt", [1, 2])
async def test_legacy_completion_publish_error_keeps_final_complete_and_no_rerun(legacy_capture, attempt):
    """#153 comment: a transient redis.ConnectionError from complete_capture_job
    after the result is written must not rewrite FINAL_COMPLETE to
    FINAL_RUNNING/retry_pending (attempt 1) or dead-letter a written success
    (attempt 2, the last), and the redelivery must not pay again."""
    s = legacy_capture
    s.attempts = iter(range(attempt, 100))
    s.complete_effect = s.redis.ConnectionError("Connection reset by peer")
    await s.worker.process("1-0", s.payload)

    first = s.job_store.get_job("job-153")
    assert (first["status_final"], first["stage_final"]) == ("FINAL_COMPLETE", "complete")
    assert s.failures == []  # neither retry_pending nor a dead letter
    assert s.completions == []

    s.statuses.clear()
    await s.worker.process("1-0", s.payload)
    assert s.paid == ["job-153"]
    assert s.statuses == []
    assert [c[2] for c in s.completions] == [first["result_s3_key"]]
    assert s.completions[0][4]["attempt_count"] == attempt
