"""Legacy capture worker: the attempt cap holds across crash/redelivery (#152)
and across a dropped or emptied Redis (#172).

A worker process that dies mid-inference (OOM, Docker restart) never reaches
the exception path, so the cap must be checked before paid inference. The
real ``job_store`` functions run against a small in-memory Redis stand-in, so
the tests need no live Redis. The stand-in can drop its link (every command
raises) and lose its state (every key and stream gone).
"""
from __future__ import annotations

import hashlib
import json

import pytest

from app.services import job_store
from app.services.capture_object_store import LocalCaptureObjectStore

from tests.test_capture_gpu_worker import _load_capture_worker


class ProcessKilled(BaseException):
    """Stands in for SIGKILL/OOM: not caught by the worker's ``except Exception``."""


class _Pipeline:
    def __init__(self, redis: "_FakeRedis") -> None:
        self._redis = redis
        self._ops: list[tuple] = []

    def __enter__(self) -> "_Pipeline":
        return self

    def __exit__(self, *_exc) -> None:
        self._ops.clear()

    def xadd(self, stream, fields, **_kwargs):
        self._ops.append(("xadd", stream, dict(fields)))

    def xack(self, stream, group, message_id):
        self._ops.append(("xack", stream, group, message_id))

    def execute(self):
        self._redis._link()
        for op in self._ops:
            if op[0] == "xadd":
                self._redis.streams.setdefault(op[1], []).append(op[2])
            else:
                self._redis.acked.append(op[1:])
        self._ops.clear()


class _FakeRedis:
    """Only the commands the legacy worker's job_store calls use."""

    def __init__(self) -> None:
        self.counters: dict[str, int] = {}
        self.hashes: dict[str, dict] = {}
        self.streams: dict[str, list[dict]] = {}
        self.expiring: set[str] = set()
        self.acked: list[tuple] = []        # every XACK ever sent; a test's record, so lose_state keeps it
        self.down = False

    def _link(self) -> None:
        if self.down:
            raise ConnectionError("the link to Redis dropped")

    def lose_state(self) -> None:
        """A replaced container, a flush, or a restart without its file: every key and stream is gone."""
        self.counters.clear()
        self.hashes.clear()
        self.streams.clear()
        self.expiring.clear()

    def incr(self, key):
        self._link()
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    def expire(self, key, *_args, **_kwargs):
        self._link()
        self.expiring.add(key)
        return True

    def hget(self, key, field):
        self._link()
        return self.hashes.get(key, {}).get(field)

    def hgetall(self, key):
        self._link()
        return dict(self.hashes.get(key, {}))

    def hset(self, key, mapping=None, **_kwargs):
        self._link()
        self.hashes.setdefault(key, {}).update(mapping or {})

    def zadd(self, *_args, **_kwargs):
        self._link()

    def pipeline(self, transaction=True):
        self._link()
        assert transaction is True
        return _Pipeline(self)


@pytest.mark.asyncio
async def test_redelivery_past_max_attempts_does_not_run_inference(monkeypatch):
    worker = _load_capture_worker()
    monkeypatch.delenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", raising=False)
    monkeypatch.setenv("CAPTURE_JOB_MAX_ATTEMPTS", "2")
    redis = _FakeRedis()
    monkeypatch.setattr(job_store, "_get_redis", lambda: redis)
    record: dict = {}
    paid_calls: list[str] = []

    class Store:
        def read(self, _key):
            return json.dumps({"job_id": "job", "submission_id": "sub", "assets": [
                {"slot": "front_flat", "object_key": "original.jpg"},
            ]})

    async def finalize(job_id, _user_id):
        paid_calls.append(job_id)
        raise ProcessKilled("OOM-killed mid-inference")

    monkeypatch.setattr(worker, "get_capture_object_store", lambda: Store())
    monkeypatch.setattr(worker, "inspect_capture_quality", lambda *_args: {})
    monkeypatch.setattr(worker, "_run_finalization", finalize)
    monkeypatch.setattr(worker.job_store, "get_job", lambda *_args: dict(record))
    monkeypatch.setattr(worker.job_store, "create_job", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(worker.job_store, "update_job", lambda _job_id, **fields: record.update(fields))

    payload = {"job_id": "job", "user_id": "owner", "manifest_key": "manifest"}
    crashes = 0
    # Redis redelivers the unacknowledged entry after each restart until it is
    # ACKed. Stop once the source entry is ACKed (terminal publication).
    for _delivery in range(5):
        if redis.acked:
            break
        try:
            await worker.process("1-0", payload)
        except ProcessKilled:
            crashes += 1

    cap = job_store.capture_max_attempts()
    assert cap == 2
    assert len(paid_calls) == cap  # never a paid run past the cap
    assert crashes == cap
    assert redis.counters["capture_job_attempt:job"] == cap + 1

    # Dead-lettered through the existing failure-path publication.
    dead = redis.streams.get(job_store.CAPTURE_DEAD_LETTER_STREAM, [])
    completions = redis.streams.get(job_store.CAPTURE_COMPLETION_STREAM, [])
    assert len(dead) == 1 and completions == dead
    assert dead[0]["state"] == "dead_letter"
    assert dead[0]["event_type"] == "failure"
    assert dead[0]["attempt_count"] == str(cap + 1)
    assert json.loads(dead[0]["failure_json"])["code"] == "processing_failed"
    assert redis.acked == [(job_store.CAPTURE_STREAM_KEY, job_store.CAPTURE_GROUP, "1-0")]
    assert record["status_final"] == job_store.FinalStatus.FINAL_FAILED
    assert record["stage_final"] == "error"


FOLDER = "users/user-key/submissions/sub/pipeline/job"
PAYLOAD = {"job_id": "job", "user_id": "owner", "manifest_key": f"{FOLDER}/manifest.json"}
SOURCE_ACK = (job_store.CAPTURE_STREAM_KEY, job_store.CAPTURE_GROUP, "1-0")


def _legacy_worker(monkeypatch, tmp_path, *, cap, store_class=LocalCaptureObjectStore):
    """The real worker and job_store, a Redis stand-in, and a real photo store holding the job's manifest."""
    worker = _load_capture_worker()
    monkeypatch.delenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", raising=False)
    monkeypatch.setenv("CAPTURE_JOB_MAX_ATTEMPTS", str(cap))
    redis = _FakeRedis()
    monkeypatch.setattr(job_store, "_get_redis", lambda: redis)
    store = store_class(tmp_path / "archive")
    manifest = json.dumps({
        "schema_version": "capture_manifest_v1", "job_id": "job", "submission_id": "sub", "user_key": "user-key",
        "assets": [{"slot": "front_flat", "object_key": "original.jpg"}],
    }).encode()
    handle, staged = LocalCaptureObjectStore.staging_file(store)
    with handle:
        handle.write(manifest)
    LocalCaptureObjectStore.put_immutable(
        store, staged, PAYLOAD["manifest_key"], hashlib.sha256(manifest).hexdigest(), len(manifest), "application/json")
    staged.unlink()
    monkeypatch.setattr(worker, "get_capture_object_store", lambda: store)
    monkeypatch.setattr(worker, "inspect_capture_quality", lambda *_args: {})
    return worker, redis, store


@pytest.mark.asyncio
async def test_attempt_cap_survives_redis_state_loss(monkeypatch, tmp_path):
    """#172: the attempt counter lived only in Redis, so losing Redis restarted it at 1 and paid again."""
    worker, redis, store = _legacy_worker(monkeypatch, tmp_path, cap=2)
    paid: list[str] = []
    recorded_first: list[bool] = []

    async def finalize(job_id, _user_id):
        recorded_first.append(store.head(f"{FOLDER}/attempt-{len(paid) + 1}.json") is not None)
        paid.append(job_id)
        raise ProcessKilled("OOM-killed mid-inference")

    monkeypatch.setattr(worker, "_run_finalization", finalize)

    for _delivery in range(6):
        if redis.acked:
            break
        redis.lose_state()      # the counter and the job hash are gone before every delivery
        try:
            await worker.process("1-0", PAYLOAD)
        except ProcessKilled:
            pass

    assert len(paid) == 2                       # never a paid run past the cap
    assert recorded_first == [True, True]       # each attempt was on record before its paid work began
    dead = redis.streams.get(job_store.CAPTURE_DEAD_LETTER_STREAM, [])
    assert len(dead) == 1 and dead[0]["state"] == "dead_letter" and dead[0]["attempt_count"] == "3"
    assert redis.streams.get(job_store.CAPTURE_COMPLETION_STREAM, []) == dead
    assert redis.acked == [SOURCE_ACK]
    assert redis.counters["capture_job_attempt:job"] == 1      # Redis itself only remembers the last delivery


@pytest.mark.asyncio
@pytest.mark.parametrize("cap,state_lost", [(1, False), (2, False), (2, True)])
async def test_result_finished_while_redis_was_away_is_published_not_run_again(monkeypatch, tmp_path, cap, state_lost):
    """The link drops during the paid run. The result is written, and the redelivery publishes that
    result: no second paid run, no attempt counted, and never a dead letter for a finished book."""
    worker, redis, store = _legacy_worker(monkeypatch, tmp_path, cap=cap)
    paid: list[str] = []

    async def finalize(job_id, _user_id):
        paid.append(job_id)
        redis.down = True       # the link drops while the model calls are running
        return {"telemetry_snapshot": {}}

    monkeypatch.setattr(worker, "_run_finalization", finalize)

    await worker.process("1-0", PAYLOAD)        # must not raise: the result is written, the entry stays pending
    assert paid == ["job"] and redis.acked == []
    written = store.list_keys(f"{FOLDER}/result-")
    assert len(written) == 1

    redis.down = False
    if state_lost:
        redis.lose_state()
    await worker.process("1-0", PAYLOAD)        # the entry is delivered again once Redis answers

    assert paid == ["job"]
    assert redis.streams.get(job_store.CAPTURE_DEAD_LETTER_STREAM, []) == []
    completions = redis.streams[job_store.CAPTURE_COMPLETION_STREAM]
    assert len(completions) == 1 and "event_type" not in completions[0]
    assert completions[0]["result_key"] == written[0]
    assert completions[0]["result_sha256"] == store.head(written[0]).sha256
    assert completions[0]["attempt_count"] == "1"
    assert redis.acked == [SOURCE_ACK]
    assert redis.counters.get("capture_job_attempt:job", 0) == (0 if state_lost else 1)    # the replay counts nothing
    status = redis.hashes["job:job"]
    assert status["status_final"] == job_store.FinalStatus.FINAL_COMPLETE
    assert status["result_s3_key"] == written[0] and status["user_id"] == "owner"
    assert "job:job" in redis.expiring          # a hash made again after a loss still expires
    assert store.list_keys(f"{FOLDER}/result-") == written


@pytest.mark.asyncio
async def test_no_paid_run_unless_the_attempt_is_on_record_first(monkeypatch, tmp_path):
    class NoAttemptWrites(LocalCaptureObjectStore):
        def put_immutable(self, staged_path, key, *args, **kwargs):
            if "/attempt-" in key:
                raise IOError("the photo store refused the write")
            return super().put_immutable(staged_path, key, *args, **kwargs)

    worker, redis, _store = _legacy_worker(monkeypatch, tmp_path, cap=2, store_class=NoAttemptWrites)
    paid: list[str] = []

    async def finalize(job_id, _user_id):
        paid.append(job_id)
        return {"telemetry_snapshot": {}}

    monkeypatch.setattr(worker, "_run_finalization", finalize)
    await worker.process("1-0", PAYLOAD)

    assert paid == []
    # The ordinary failure path: attempt 1 of 2, so the entry stays pending for one more try.
    assert redis.acked == [] and redis.streams == {}
    assert redis.hashes["job:job"]["stage_final"] == "retry_pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("unreadable,attempts_counted", [("completed.json", 0), ("attempt-", 1)])
async def test_a_photo_store_that_does_not_answer_is_not_read_as_a_fresh_job(
    monkeypatch, tmp_path, unreadable, attempts_counted,
):
    class Unanswering(LocalCaptureObjectStore):
        def exists(self, key):
            if unreadable in key:
                raise OSError("the photo store did not answer")
            return super().exists(key)

    worker, redis, _store = _legacy_worker(monkeypatch, tmp_path, cap=2, store_class=Unanswering)
    paid: list[str] = []

    async def finalize(job_id, _user_id):
        paid.append(job_id)
        return {"telemetry_snapshot": {}}

    monkeypatch.setattr(worker, "_run_finalization", finalize)
    await worker.process("1-0", PAYLOAD)

    assert paid == []
    assert redis.acked == []
    assert redis.counters.get("capture_job_attempt:job", 0) == attempts_counted


@pytest.mark.asyncio
async def test_a_job_whose_manifest_is_not_in_its_own_folder_still_runs_on_the_redis_count(monkeypatch, tmp_path):
    """Every job made today has its manifest in its own folder (the intake, retry and retake tests pin
    that). A key in any other shape gets the old behaviour, not a refusal."""
    worker, redis, store = _legacy_worker(monkeypatch, tmp_path, cap=2)
    paid: list[str] = []

    async def finalize(job_id, _user_id):
        paid.append(job_id)
        return {"telemetry_snapshot": {}}

    class AnyKey:
        def __getattr__(self, name):
            return getattr(store, name)

        def read(self, _key):
            return store.read(PAYLOAD["manifest_key"])

    monkeypatch.setattr(worker, "get_capture_object_store", lambda: AnyKey())
    monkeypatch.setattr(worker, "_run_finalization", finalize)
    await worker.process("1-0", {**PAYLOAD, "manifest_key": "manifest"})

    assert paid == ["job"] and redis.acked == [SOURCE_ACK]
    assert store.list_keys(f"{FOLDER}/attempt-") == [] and store.head(f"{FOLDER}/completed.json") is None


@pytest.mark.asyncio
async def test_the_worker_does_not_start_on_a_store_that_cannot_report_absence(monkeypatch, tmp_path):
    """Otherwise every delivery would look unreadable and be held, one job at a time, with no clear cause."""
    class Refusing(LocalCaptureObjectStore):
        def exists(self, key):
            raise PermissionError("403 Forbidden")

    worker, _redis, _store = _legacy_worker(monkeypatch, tmp_path, cap=2, store_class=Refusing)
    monkeypatch.setattr(job_store, "queue_mode", lambda: "redis")
    read: list[str] = []
    monkeypatch.setattr(job_store, "ensure_capture_group", lambda: read.append("group"))
    monkeypatch.setattr(job_store, "read_capture_job", lambda **_kwargs: read.append("read"))

    with pytest.raises(SystemExit, match="cannot start: the photo store did not say whether a missing object exists"):
        await worker.main()
    assert read == []


@pytest.mark.asyncio
async def test_the_worker_starts_on_a_store_that_reports_absence(monkeypatch, tmp_path):
    worker, _redis, _store = _legacy_worker(monkeypatch, tmp_path, cap=2)
    monkeypatch.setattr(job_store, "queue_mode", lambda: "redis")
    monkeypatch.setattr(job_store, "ensure_capture_group", lambda: None)

    def read_once(**_kwargs):
        worker.shutdown = True
        return None

    monkeypatch.setattr(job_store, "read_capture_job", read_once)
    await worker.main()
    assert worker.shutdown is True
