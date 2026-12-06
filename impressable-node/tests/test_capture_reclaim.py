"""Issue #151: a second consumer must not reclaim a legacy job that is still running.

The stream tests drive the real ``scripts/capture_gpu_worker.process``, the real
``job_store`` stream functions and the real result ingester (sqlite fixtures from
test_capture_intake). Only paid inference and the image quality check are stubbed.

XAUTOCLAIM idle times, PEL ownership and delivery counters are Redis server
semantics, so these tests need a real Redis 7. Set ``CAPTURE_REDIS_TEST_URL``
(for example ``redis://localhost:6390/0``); without it they skip. Every key is
under a random ``f151-`` prefix (a module's ``KEY_PREFIX`` when it reuses this
harness) and is deleted afterwards.

``CAPTURE_JOB_RECLAIM_IDLE_MS`` is scaled down from compose's 30000 to 600 so
the tests use real elapsed time instead of rewriting the PEL idle clock.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.models.db_models import CaptureJob
from app.models.premium import PremiumGradeResult
from app.services import job_store
from app.services.capture_result_ingester import (
    ingest_capture_failure,
    ingest_capture_result,
)

from tests.test_capture_intake import create, db, store  # noqa: F401  (fixtures)

RECLAIM_IDLE_MS = 600  # compose.gpu-worker.yml uses 30000; scaled for real time
PAST_IDLE_S = RECLAIM_IDLE_MS * 2.5 / 1000


class ProcessKilled(BaseException):
    """SIGKILL stand-in: escapes ``except (Exception, CancelledError)`` in process()."""


def _load_capture_worker():
    path = Path(__file__).resolve().parents[1] / "scripts" / "capture_gpu_worker.py"
    spec = importlib.util.spec_from_file_location(f"capture_gpu_worker_{uuid.uuid4().hex}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _put_bytes(store, key: str, body: bytes) -> str:  # noqa: F811
    digest = hashlib.sha256(body).hexdigest()
    handle, path = store.staging_file()
    with handle:
        handle.write(body)
    store.put_immutable(path, key, digest, len(body), "application/json")
    path.unlink(missing_ok=True)
    return digest


def _result() -> dict:
    return PremiumGradeResult(
        comic_id="c", current_grade="8.5", potential_grade="9.0", grade_confidence=0.9,
    ).model_dump(mode="json")


class Harness:
    def __init__(self, client, worker, db, store, job_id, user_id, manifest_key):  # noqa: F811
        self.r = client
        self.worker = worker
        self.db = db
        self.store = store
        self.job_id = job_id
        self.user_id = user_id
        self.manifest_key = manifest_key
        self.paid_calls: list[str] = []
        self.inference = None  # async callable(job_id, user_id) -> dict

    def dispatch(self) -> str:
        receipt = job_store.dispatch_capture_job(self.job_id, self.user_id, self.manifest_key)
        assert receipt.outcome == "enqueued"
        return receipt.message_id

    def read(self, consumer: str):
        # The read path main() uses: XREADGROUP '>' then XAUTOCLAIM.
        return job_store.read_capture_job(timeout_ms=1, consumer_name=consumer)

    def pending(self):
        return self.r.xpending_range(
            job_store.CAPTURE_STREAM_KEY, job_store.CAPTURE_GROUP, "-", "+", 10,
        )

    def completions(self):
        return [fields for _id, fields in self.r.xrange(job_store.CAPTURE_COMPLETION_STREAM)]

    def ingest_all(self):
        """Feed completion events to the real ingester, oldest first."""
        outcomes = []
        for event in self.completions():
            try:
                if event.get("event_type") == "failure":
                    outcomes.append(("failure", ingest_capture_failure(self.db, event)))
                else:
                    outcomes.append(("result", ingest_capture_result(
                        self.db, self.store, event["job_id"], event["result_key"],
                        event["result_sha256"], attempt_count=int(event["attempt_count"]),
                    )))
            except ValueError as exc:
                self.db.rollback()
                outcomes.append(("raised", str(exc)))
        return outcomes

    def db_job(self):
        self.db.expire_all()
        return self.db.query(CaptureJob).filter_by(id=self.job_id).one()


def _heartbeat_threads():
    return [t for t in threading.enumerate() if t.name.startswith("capture-claim-heartbeat")]


@pytest.fixture
def harness(db, store, monkeypatch, request):  # noqa: F811
    url = os.getenv("CAPTURE_REDIS_TEST_URL", "").strip()
    if not url:
        pytest.skip("CAPTURE_REDIS_TEST_URL not set; stream reclaim tests need a real Redis 7")
    import redis

    try:
        client = redis.Redis.from_url(url, decode_responses=True, socket_connect_timeout=2)
        client.ping()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Redis at CAPTURE_REDIS_TEST_URL unavailable: {exc}")
    prefix = f"{getattr(request.module, 'KEY_PREFIX', 'f151')}-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(job_store, "_get_redis", lambda: client)
    monkeypatch.setattr(job_store, "CAPTURE_STREAM_KEY", f"{prefix}:dispatch")
    monkeypatch.setattr(job_store, "CAPTURE_GROUP", f"{prefix}-workers")
    monkeypatch.setattr(job_store, "CAPTURE_COMPLETION_STREAM", f"{prefix}:completion")
    monkeypatch.setattr(job_store, "CAPTURE_COMPLETION_GROUP", f"{prefix}-ingesters")
    monkeypatch.setattr(job_store, "CAPTURE_DEAD_LETTER_STREAM", f"{prefix}:dead_letter")
    monkeypatch.setattr(job_store, "CAPTURE_ATTEMPT_STREAM_PREFIX", f"{prefix}:attempts")
    # Legacy configuration from compose.gpu-worker.yml, idle time scaled down.
    monkeypatch.setenv("JOB_QUEUE_MODE", "redis")
    monkeypatch.delenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", raising=False)
    monkeypatch.delenv("CAPTURE_JOB_MAX_ATTEMPTS", raising=False)  # default 2
    monkeypatch.delenv("CAPTURE_JOB_HEARTBEAT_MS", raising=False)  # derived from idle
    monkeypatch.setenv("CAPTURE_JOB_RECLAIM_IDLE_MS", str(RECLAIM_IDLE_MS))
    monkeypatch.setenv("CAPTURE_WORKER_NAME", "gpu-A")
    monkeypatch.setenv("PREMIUM_MAX_OPENROUTER_ATTEMPTS_PER_JOB", "300")
    monkeypatch.setenv("CAPTURE_S3_PREFIX", "")

    created = create(db, prefix)
    job_id = f"{prefix}-job"
    user_id = "user-1"  # the owner create() uses
    manifest_key = f"{prefix}/manifest.json"
    db.add(CaptureJob(
        id=job_id, submission_id=created.submission_id, user_id=user_id,
        job_type="premium_grade", state="queued", attempt_count=0, max_attempts=2,
        manifest_object_key=manifest_key, created_at=datetime.now(timezone.utc),
        dispatch_state="dispatched",
    ))
    db.commit()
    _put_bytes(store, manifest_key, json.dumps({
        "job_id": job_id, "submission_id": created.submission_id, "user_key": "uk",
        "schema_version": "capture_manifest_v1",
        "assets": [{"slot": "front_flat", "object_key": "front.jpg"}],
    }).encode())

    worker = _load_capture_worker()
    h = Harness(client, worker, db, store, job_id, user_id, manifest_key)

    async def paid_inference(jid, uid):
        h.paid_calls.append(jid)
        if h.inference is not None:
            return await h.inference(jid, uid)
        return _result()

    monkeypatch.setattr(worker, "_run_finalization", paid_inference)
    monkeypatch.setattr(worker, "inspect_capture_quality", lambda *_a: {})
    monkeypatch.setattr(worker, "get_capture_object_store", lambda: store)
    try:
        yield h
    finally:
        for key in client.scan_iter(f"*{prefix}*"):
            client.delete(key)
        for key in (f"job:{job_id}", f"capture_job_attempt:{job_id}", f"capture_job_enqueued:{job_id}"):
            client.delete(key)
        client.zrem(f"user_jobs:{user_id}", job_id)


async def _start_long_run(h):
    """Consumer A reads the entry and starts a paid run that waits for a release."""
    msg_id = h.dispatch()
    first = h.read("gpu-A")
    assert first is not None and first[0] == msg_id
    started, release = asyncio.Event(), asyncio.Event()
    default = h.inference

    async def inference(jid, uid):
        if len(h.paid_calls) == 1:  # A: a premium run that takes minutes
            started.set()
            await release.wait()
            return _result()
        if default is not None:
            return await default(jid, uid)
        return _result()

    h.inference = inference
    task = asyncio.create_task(h.worker.process(*first))
    await started.wait()
    return msg_id, task, release


@pytest.mark.asyncio
async def test_running_entry_not_reclaimed_by_second_consumer(harness):
    h = harness
    msg_id, task_a, release_a = await _start_long_run(h)

    await asyncio.sleep(PAST_IDLE_S)  # A has run 2.5x CAPTURE_JOB_RECLAIM_IDLE_MS
    assert h.read("gpu-B") is None  # A is alive: B must not take its entry
    [entry] = h.pending()
    assert entry["consumer"] == "gpu-A"
    assert entry["times_delivered"] == 1  # the claim refresh is not a redelivery
    assert entry["time_since_delivered"] < RECLAIM_IDLE_MS

    release_a.set()
    await task_a
    assert h.paid_calls == [h.job_id]  # one paid run
    events = h.completions()
    assert len(events) == 1 and events[0]["attempt_count"] == "1"
    assert h.pending() == []
    assert h.ingest_all() == [("result", True)]
    assert h.db_job().state == "complete"


@pytest.mark.asyncio
async def test_duplicate_dead_letter_cannot_discard_a_valid_success(harness):
    """Criterion 2: with the live entry kept, no duplicate run can dead-letter first."""
    h = harness

    async def failing(_jid, _uid):
        raise RuntimeError("transient provider error")  # what B's duplicate run would hit

    h.inference = failing
    _msg_id, task_a, release_a = await _start_long_run(h)
    await asyncio.sleep(PAST_IDLE_S)
    second = h.read("gpu-B")
    if second is not None:  # pre-fix behaviour: B runs attempt 2 and dead-letters
        await h.worker.process(*second)
    release_a.set()
    await task_a

    assert second is None
    kinds = [e.get("event_type", "result") for e in h.completions()]
    assert kinds == ["result"]
    assert h.ingest_all() == [("result", True)]
    job = h.db_job()
    assert job.state == "complete"
    assert job.result_object_key == h.completions()[0]["result_key"]


@pytest.mark.asyncio
async def test_refresh_survives_inference_that_blocks_the_event_loop(harness):
    """The refresh runs on a thread, so synchronous inference cannot starve it."""
    h = harness
    msg_id = h.dispatch()
    first = h.read("gpu-A")
    stolen: list = []

    def consumer_b():
        time.sleep(PAST_IDLE_S)
        stolen.append(h.read("gpu-B"))

    async def blocking(_jid, _uid):
        reader = threading.Thread(target=consumer_b)
        reader.start()
        time.sleep(PAST_IDLE_S + 0.5)  # holds the event loop
        reader.join()
        return _result()

    h.inference = blocking
    await h.worker.process(*first)
    assert stolen == [None]
    assert h.paid_calls == [h.job_id]
    assert len(h.completions()) == 1
    assert h.pending() == []
    assert msg_id


@pytest.mark.asyncio
async def test_crashed_worker_entry_is_still_reclaimed_after_idle(harness):
    h = harness
    msg_id = h.dispatch()
    first = h.read("gpu-A")

    async def killed(_jid, _uid):
        await asyncio.sleep(RECLAIM_IDLE_MS * 1.5 / 1000)
        raise ProcessKilled()

    h.inference = killed
    with pytest.raises(ProcessKilled):
        await h.worker.process(*first)
    assert _heartbeat_threads() == []  # the refresh died with the run

    assert h.read("gpu-B") is None  # refreshed moments ago
    await asyncio.sleep(PAST_IDLE_S)
    second = h.read("gpu-B")
    assert second is not None and second[0] == msg_id
    [entry] = h.pending()
    assert entry["consumer"] == "gpu-B"
    assert entry["times_delivered"] == 2  # only the real reclaim counts


@pytest.mark.asyncio
async def test_retryable_failure_entry_becomes_reclaimable_after_run_ends(harness):
    h = harness
    msg_id = h.dispatch()
    first = h.read("gpu-A")

    async def failing(_jid, _uid):
        await asyncio.sleep(RECLAIM_IDLE_MS * 1.5 / 1000)
        raise RuntimeError("transient provider error")

    h.inference = failing
    await h.worker.process(*first)  # attempt 1 of 2: left pending for a retry
    assert _heartbeat_threads() == []
    assert [e["consumer"] for e in h.pending()] == ["gpu-A"]
    await asyncio.sleep(PAST_IDLE_S)
    retry = h.read("gpu-B")
    assert retry is not None and retry[0] == msg_id


@pytest.mark.asyncio
async def test_refresh_never_takes_back_an_entry_another_consumer_owns(harness):
    """If A lost the entry (e.g. Redis unreachable from A past the idle time), its
    refresh must not steal it back; it stops instead."""
    h = harness
    msg_id, task_a, release_a = await _start_long_run(h)
    h.r.execute_command(
        "XCLAIM", job_store.CAPTURE_STREAM_KEY, job_store.CAPTURE_GROUP,
        "gpu-B", 0, msg_id, "JUSTID",
    )
    await asyncio.sleep(PAST_IDLE_S)
    assert [e["consumer"] for e in h.pending()] == ["gpu-B"]
    release_a.set()
    await task_a
    assert _heartbeat_threads() == []


@pytest.mark.parametrize(
    ("idle", "override", "expected"),
    [
        ("30000", None, 10.0),     # compose: refresh every 10 s
        ("30000", "5000", 5.0),
        ("30000", "29000", 10.0),  # never closer than a third of the idle time
        ("30000", "junk", 10.0),
        ("30000", "0", 10.0),
        (None, None, 100.0),       # job_store default idle 300000
        ("0", None, None),         # reclaim is immediate; nothing to refresh
        ("2", None, None),
    ],
)
def test_claim_refresh_interval_is_derived_from_reclaim_idle(monkeypatch, idle, override, expected):
    worker = _load_capture_worker()
    for name, value in (("CAPTURE_JOB_RECLAIM_IDLE_MS", idle), ("CAPTURE_JOB_HEARTBEAT_MS", override)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert worker._claim_refresh_interval_s() == expected
