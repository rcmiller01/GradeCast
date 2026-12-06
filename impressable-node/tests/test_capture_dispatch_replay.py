"""Issue #150: a second publisher must not republish a completed capture job.

The dispatch guard is a Redis Lua script, so these tests need real Redis
semantics (SET NX, XADD, XREADGROUP). Point CAPTURE_DISPATCH_TEST_REDIS_URL at
a disposable Redis 7 (for example redis://localhost:6390/0); without it the
tests skip. Every key they touch carries the "f150" prefix and is removed.
"""

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.db_models import CaptureJob
from app.models.premium import PremiumGradeResult
from app.services import capture_intake, job_store
from app.services.capture_result_ingester import ingest_capture_result

from tests.test_capture_intake import create, db, store  # noqa: F401  (fixtures)

JOB_ID = "f150-legacy-job"
GUARD = f"capture_job_enqueued:{JOB_ID}"
STREAM = "f150:capture_jobs:dispatch"
GROUP = "f150-workers"


@pytest.fixture
def real_redis(monkeypatch):
    url = os.getenv("CAPTURE_DISPATCH_TEST_REDIS_URL")
    if not url:
        pytest.skip("CAPTURE_DISPATCH_TEST_REDIS_URL is not set")
    redis = pytest.importorskip("redis")
    client = redis.Redis.from_url(url, decode_responses=True)
    try:
        client.ping()
    except Exception:
        pytest.skip("Redis at CAPTURE_DISPATCH_TEST_REDIS_URL is unreachable")
    client.delete(STREAM, GUARD)
    monkeypatch.setattr(job_store, "_get_redis", lambda: client)
    monkeypatch.setattr(job_store, "CAPTURE_STREAM_KEY", STREAM)
    monkeypatch.setattr(job_store, "CAPTURE_GROUP", GROUP)
    yield client
    client.delete(STREAM, GUARD)


def _put_result(store, key, comic_id):
    body = json.dumps(
        PremiumGradeResult(
            comic_id=comic_id, current_grade="8.5", potential_grade="9.0", grade_confidence=0.9
        ).model_dump(mode="json"),
        sort_keys=True,
    ).encode()
    digest = hashlib.sha256(body).hexdigest()
    handle, path = store.staging_file()
    with handle:
        handle.write(body)
    store.put_immutable(path, key, digest, len(body), "application/json")
    path.unlink()
    return digest


def test_second_publisher_does_not_republish_completed_job(db, store, real_redis, monkeypatch):
    created = create(db, "f150-sub")
    job = CaptureJob(
        id=JOB_ID,
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="queued",
        attempt_count=0,
        max_attempts=3,
        manifest_object_key="manifest.json",
        created_at=datetime.now(timezone.utc),
        dispatch_state="pending",
    )
    db.add(job)
    db.commit()
    _put_result(store, "manifest.json", "manifest-placeholder")

    # First publisher: claim, Lua (guard set, entry added), then the process
    # dies before the dispatched update. The row stays dispatching and its
    # 300 s lease has expired by the time another process looks.
    first_receipt = capture_intake._dispatch_committed_capture_job(db, job)
    assert first_receipt.outcome == "enqueued"
    db.query(CaptureJob).filter_by(id=JOB_ID).update(
        {
            "dispatch_state": "dispatching",
            "dispatched_at": None,
            "dispatch_last_attempt_at": datetime.now(timezone.utc) - timedelta(minutes=6),
        }
    )
    db.commit()

    # The legacy worker reads the entry, runs inference once and ACKs it.
    first = job_store.read_capture_job(timeout_ms=100, consumer_name="f150-w")
    assert first is not None and first[1]["job_id"] == JOB_ID
    real_redis.xack(STREAM, GROUP, first[0])
    key1 = "results/f150-run1.json"
    sha1 = _put_result(store, key1, "run-1")

    ingester_db = sessionmaker(bind=db.get_bind())()
    real_dispatch = job_store.dispatch_capture_job
    receipts = []

    def redis_call_after_ingest(*args, **kwargs):
        # The second publisher has committed its claim. Inside its
        # claim-to-Redis gap the ingester commits complete for run 1.
        assert ingest_capture_result(ingester_db, store, JOB_ID, key1, sha1)
        receipt = real_dispatch(*args, **kwargs)
        receipts.append(receipt)
        return receipt

    monkeypatch.setattr(job_store, "dispatch_capture_job", redis_call_after_ingest)

    # Second publisher: a repeated client /complete (complete_submission).
    db.expire_all()
    capture_intake.complete_submission(db, store, "user-1", created.submission_id)
    assert len(receipts) == 1

    # The Redis call published nothing for the completed job.
    assert receipts[0].outcome not in {"enqueued", "already_enqueued"}
    assert receipts[0].message_id is None
    assert real_redis.xlen(STREAM) == 1
    assert job_store.read_capture_job(timeout_ms=100, consumer_name="f150-w") is None

    # The completed row keeps its committed result and is not marked dispatched.
    db.expire_all()
    row = db.query(CaptureJob).filter_by(id=JOB_ID).one()
    assert row.state == "complete"
    assert row.result_object_key == key1
    assert row.result_sha256 == sha1
    assert row.dispatch_state != "dispatched"
    assert row.dispatched_at is None

    # Repeated client calls and reconciler passes stay no-ops.
    capture_intake.complete_submission(db, store, "user-1", created.submission_id)
    assert len(receipts) == 1
    assert real_redis.xlen(STREAM) == 1
    ingester_db.close()


def _queued_job(db, client_id, job_id=JOB_ID):
    created = create(db, client_id)
    job = CaptureJob(
        id=job_id,
        submission_id=created.submission_id,
        user_id="user-1",
        job_type="premium_grade",
        state="queued",
        attempt_count=0,
        max_attempts=3,
        manifest_object_key="manifest.json",
        created_at=datetime.now(timezone.utc),
        dispatch_state="pending",
    )
    db.add(job)
    db.commit()
    return job


def test_terminal_failure_ingest_also_blocks_a_late_publisher(db, store, real_redis):
    job = _queued_job(db, "f150-fail")
    assert capture_intake._dispatch_committed_capture_job(db, job).outcome == "enqueued"
    from app.services.capture_result_ingester import ingest_capture_failure

    assert ingest_capture_failure(db, {
        "job_id": JOB_ID,
        "state": "dead_letter",
        "error_class": "RuntimeError",
        "failure_json": json.dumps({
            "code": "processing_failed", "message": "x", "retryable": False,
        }),
        "attempt_count": "2",
        "failed_at": str(datetime.now(timezone.utc).timestamp()),
    })
    assert real_redis.get(GUARD) == "terminal"
    receipt = job_store.dispatch_capture_job(JOB_ID, "user-1", "manifest.json")
    assert receipt.outcome == "terminal"
    assert real_redis.xlen(STREAM) == 1


def test_live_guard_keeps_no_expiry_and_terminal_guard_expires(real_redis, monkeypatch):
    # A live guard (job may still be queued) never expires; #155 relies on its
    # presence. Only the terminal value carries a TTL.
    assert job_store.dispatch_capture_job(JOB_ID, "user-1", "m.json").outcome == "enqueued"
    assert real_redis.get(GUARD) == "1"
    assert real_redis.ttl(GUARD) == -1
    assert job_store.dispatch_capture_job(JOB_ID, "user-1", "m.json").outcome == "already_enqueued"
    monkeypatch.setenv("CAPTURE_DISPATCH_TERMINAL_GUARD_TTL_SECONDS", "120")
    job_store.retire_capture_dispatch_guard(JOB_ID)
    assert real_redis.get(GUARD) == "terminal"
    assert 0 < real_redis.ttl(GUARD) <= 120
    assert job_store.dispatch_capture_job(JOB_ID, "user-1", "m.json").outcome == "terminal"
    assert real_redis.xlen(STREAM) == 1


# Hermetic checks below run without Redis (CI has none).


def test_dispatch_lua_refuses_a_terminal_guard(monkeypatch):
    class TerminalGuardRedis:
        def __init__(self, reply):
            self.reply = reply
            self.scripts = []

        def eval(self, script, *_args):
            self.scripts.append(script)
            return self.reply

    monkeypatch.setattr(job_store, "ensure_capture_group", lambda: None)
    for reply in ("terminal", b"terminal"):
        fake = TerminalGuardRedis(reply)
        monkeypatch.setattr(job_store, "_get_redis", lambda: fake)
        receipt = job_store.dispatch_capture_job("job-1", "user-1", "manifest.json")
        assert receipt == job_store.CaptureDispatchReceipt("terminal")
        assert "redis.call('GET', KEYS[1]) == 'terminal'" in fake.scripts[0]
        # The terminal check runs only when SET NX was refused, before XADD.
        script = fake.scripts[0]
        assert script.index("'SET', KEYS[1], '1', 'NX'") < script.index("'terminal'")
        assert script.index("'terminal'") < script.index("'XADD'")


def test_retire_overwrites_guard_with_terminal_value_and_ttl(monkeypatch):
    calls = []

    class SetOnlyRedis:
        def set(self, key, value, **kwargs):
            calls.append((key, value, kwargs))

        def delete(self, *_keys):
            raise AssertionError("the guard must not be deleted (#150)")

    monkeypatch.setattr(job_store, "_get_redis", lambda: SetOnlyRedis())
    monkeypatch.delenv("CAPTURE_DISPATCH_TERMINAL_GUARD_TTL_SECONDS", raising=False)
    job_store.retire_capture_dispatch_guard("job-9")
    assert calls == [("capture_job_enqueued:job-9", "terminal", {"ex": 7 * 24 * 3600})]


def test_terminal_receipt_does_not_mark_row_dispatched(db, monkeypatch):
    job = _queued_job(db, "f150-terminal-receipt", job_id="f150-terminal-receipt-job")
    monkeypatch.setattr(
        job_store, "dispatch_capture_job",
        lambda *_args, **_kwargs: job_store.CaptureDispatchReceipt("terminal"),
    )
    receipt = capture_intake._dispatch_committed_capture_job(db, job)
    assert receipt.outcome == "terminal"
    db.expire_all()
    row = db.query(CaptureJob).filter_by(id=job.id).one()
    assert row.dispatch_state != "dispatched"
    assert row.dispatched_at is None
    assert row.dispatch_last_error == "job_terminal"
