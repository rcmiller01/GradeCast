"""Issue #155: a queued + dispatched capture job whose Redis stream entry and
dispatch guard were both lost (flush, replaced volume, or the AOF everysec
window) must be detected by the periodic reconciler, not stranded forever.

The tests drive the real dispatch path (``requeue_queued_capture_jobs`` ->
``_dispatch_committed_capture_job`` -> ``job_store.dispatch_capture_job``)
against a hermetic in-memory Redis stand-in. Set ``CAPTURE_TEST_REDIS_URL``
(for example ``redis://localhost:6390/0``) to run the same tests against a
disposable real Redis 7 instead; every key the tests touch carries the
``f155`` prefix and is deleted afterwards.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.capture import CaptureSubmissionCreate
from app.models.db_models import (
    CaptureArtifact,
    CaptureAsset,
    CaptureEvent,
    CaptureJob,
    CaptureReplicationReceipt,
    CaptureSubmission,
    PremiumGradeRecord,
)
from app.services import capture_intake, capture_object_store, job_store
from app.services.capture_execution import DURABLE_EXECUTION_PROTOCOL, protocol_for_new_capture_job
from app.services.capture_object_store import LocalCaptureObjectStore
from app.services.capture_result_ingester import requeue_queued_capture_jobs


TABLES = (
    CaptureSubmission.__table__, CaptureAsset.__table__, CaptureJob.__table__,
    CaptureArtifact.__table__, CaptureEvent.__table__,
    CaptureReplicationReceipt.__table__, PremiumGradeRecord.__table__,
)
GRACE_SECONDS = 600


# ---------------------------------------------------------------------------
# Hermetic Redis stand-in: only the commands the capture transport uses.


def _sid(entry_id: str) -> tuple[int, int]:
    ms, _, seq = entry_id.partition("-")
    return int(ms), int(seq or 0)


class _ResponseError(Exception):
    pass


class FakeRedis:
    """In-memory strings, hashes and streams with consumer-group PELs."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self.groups: dict[str, dict[str, dict]] = {}
        self._seq = 0

    # keys
    def exists(self, *keys: str) -> int:
        return sum(1 for k in keys if k in self.kv or k in self.hashes or k in self.streams)

    def delete(self, *keys: str) -> int:
        removed = 0
        for k in keys:
            for table in (self.kv, self.hashes, self.streams, self.groups):
                if k in table:
                    del table[k]
                    removed += 1
        return removed

    def flushall(self) -> None:
        self.__init__()

    def expire(self, *_args, **_kwargs) -> bool:
        return True

    def set(self, key: str, value: str, nx: bool = False, **_kwargs):
        if nx and key in self.kv:
            return None
        self.kv[key] = str(value)
        return True

    def get(self, key: str):
        return self.kv.get(key)

    def incr(self, key: str) -> int:
        self.kv[key] = str(int(self.kv.get(key, "0")) + 1)
        return int(self.kv[key])

    def hset(self, key: str, mapping: dict[str, str] | None = None, **_kwargs) -> int:
        self.hashes.setdefault(key, {}).update({k: str(v) for k, v in (mapping or {}).items()})
        return len(mapping or {})

    def hget(self, key: str, field: str):
        return self.hashes.get(key, {}).get(field)

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    # streams
    def xadd(self, name: str, fields: dict[str, str], *_args, **_kwargs) -> str:
        self._seq += 1
        entry_id = f"{self._seq}-0"
        self.streams.setdefault(name, []).append((entry_id, {k: str(v) for k, v in fields.items()}))
        return entry_id

    def xlen(self, name: str) -> int:
        return len(self.streams.get(name, []))

    def xrange(self, name: str, min: str = "-", max: str = "+", count: int | None = None):
        exclusive = min.startswith("(")
        low = None if min == "-" else _sid(min.lstrip("("))
        high = None if max == "+" else _sid(max)
        out = []
        for entry_id, fields in self.streams.get(name, []):
            sid = _sid(entry_id)
            if low is not None and (sid < low or (exclusive and sid == low)):
                continue
            if high is not None and sid > high:
                continue
            out.append((entry_id, dict(fields)))
            if count is not None and len(out) >= count:
                break
        return out

    def xgroup_create(self, name: str, groupname: str, id: str = "$", mkstream: bool = False) -> bool:
        if name not in self.streams:
            if not mkstream:
                raise _ResponseError("ERR no such key")
            self.streams[name] = []
        groups = self.groups.setdefault(name, {})
        if groupname in groups:
            raise _ResponseError("BUSYGROUP Consumer Group name already exists")
        last = "0-0" if id == "0" else (self.streams[name][-1][0] if self.streams[name] else "0-0")
        groups[groupname] = {"last": last, "pel": {}}
        return True

    def xinfo_groups(self, name: str):
        if name not in self.streams:
            raise _ResponseError("ERR no such key")
        return [
            {"name": g, "pending": len(v["pel"]), "last-delivered-id": v["last"]}
            for g, v in self.groups.get(name, {}).items()
        ]

    def xreadgroup(self, groupname: str, consumername: str, streams: dict[str, str], count=None, block=None):
        (name, _cursor), = streams.items()
        group = self.groups[name][groupname]
        fresh = self.xrange(name, "(" + group["last"], "+", count=count or 1)
        if not fresh:
            return []
        for entry_id, _ in fresh:
            group["pel"][entry_id] = consumername
            group["last"] = entry_id
        return [[name, fresh]]

    def xack(self, name: str, groupname: str, *ids: str) -> int:
        pel = self.groups.get(name, {}).get(groupname, {}).get("pel", {})
        return sum(1 for i in ids if pel.pop(i, None) is not None)

    def xpending_range(self, name: str, groupname: str, min: str = "-", max: str = "+", count: int = 10, **_kw):
        if name not in self.groups or groupname not in self.groups[name]:
            raise _ResponseError("NOGROUP No such key or consumer group")
        pel = self.groups[name][groupname]["pel"]
        ids = sorted(pel, key=_sid)[:count]
        return [
            {"message_id": i, "consumer": pel[i], "time_since_delivered": 0, "times_delivered": 1}
            for i in ids
        ]

    # Lua: the only script the capture transport runs is the dispatch guard.
    def eval(self, script: str, numkeys: int, guard: str, stream: str, *argv: str):
        assert numkeys == 2 and "SET', KEYS[1], '1', 'NX'" in script
        if not self.set(guard, "1", nx=True):
            return ""
        job_id, user_id, manifest_key, queued_at, protocol, generation, submission = argv
        fields = {"job_id": job_id, "user_id": user_id, "manifest_key": manifest_key, "queued_at": queued_at}
        if protocol == DURABLE_EXECUTION_PROTOCOL and generation and submission:
            fields.update(execution_protocol=protocol, execution_generation=generation, submission_id=submission)
        return self.xadd(stream, fields)

    def pipeline(self, transaction: bool = True):
        return _FakePipeline(self)


class _FakePipeline:
    def __init__(self, redis: FakeRedis) -> None:
        self._redis = redis
        self._calls: list = []

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        self._calls = []

    def __getattr__(self, name: str):
        def queue(*args, **kwargs):
            self._calls.append((name, args, kwargs))
            return self
        return queue

    def execute(self):
        results = []
        for name, args, kwargs in self._calls:
            try:
                results.append(getattr(self._redis, name)(*args, **kwargs))
            except _ResponseError as exc:
                results.append(exc)
        self._calls = []
        return results


# ---------------------------------------------------------------------------
# Fixtures


@pytest.fixture
def redis_backend(monkeypatch, request):
    """Real Redis when CAPTURE_TEST_REDIS_URL is set, else the hermetic fake."""
    tag = f"f155:{request.node.name}"
    for attr, suffix in (
        ("CAPTURE_STREAM_KEY", "dispatch"),
        ("CAPTURE_GROUP", "workers"),
        ("CAPTURE_COMPLETION_STREAM", "completion"),
        ("CAPTURE_COMPLETION_GROUP", "ingesters"),
        ("CAPTURE_DEAD_LETTER_STREAM", "dead_letter"),
        ("CAPTURE_ATTEMPT_STREAM_PREFIX", "attempts"),
    ):
        monkeypatch.setattr(job_store, attr, f"{tag}:{suffix}")
    url = os.getenv("CAPTURE_TEST_REDIS_URL", "").strip()
    if url:
        redis = pytest.importorskip("redis")
        client = redis.from_url(url, decode_responses=True, socket_connect_timeout=2)
        try:
            client.ping()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"CAPTURE_TEST_REDIS_URL unreachable: {exc}")
    else:
        client = FakeRedis()
    monkeypatch.setattr(job_store, "_redis_client", client)
    monkeypatch.setattr(job_store, "_get_redis", lambda: client)
    yield client
    if url:
        for key in client.scan_iter("*f155*"):
            client.delete(key)


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'capture.db'}")
    for table in TABLES:
        table.create(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


@pytest.fixture
def store(tmp_path, monkeypatch):
    archive = LocalCaptureObjectStore(tmp_path / "archive")
    monkeypatch.setattr(capture_object_store, "_capture_store", archive)
    return archive


class Clock:
    def __init__(self, monkeypatch) -> None:
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        monkeypatch.setattr(capture_intake, "utcnow", lambda: self.now)

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


def make_job(db, store, monkeypatch, *, v1: bool, name: str) -> CaptureJob:
    monkeypatch.setenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", "true" if v1 else "false")
    monkeypatch.setenv("CAPTURE_MIN_FREE_BYTES", "0")
    sub = capture_intake.create_submission(
        db, "user-1", CaptureSubmissionCreate(client_submission_id=f"f155-{name}", capture_plan="raw_premium_v2"),
    )
    job_id = f"f155-job-{name}"
    manifest = json.dumps({"job_id": job_id, "submission_id": sub.submission_id}).encode()
    handle, staged = store.staging_file()
    with handle:
        handle.write(manifest)
    manifest_key = f"manifests/{job_id}.json"
    store.put_immutable(staged, manifest_key, hashlib.sha256(manifest).hexdigest(), len(manifest), "application/json")
    protocol, exec_state, generation, result_state = protocol_for_new_capture_job()
    assert (protocol == DURABLE_EXECUTION_PROTOCOL) is v1
    now = capture_intake.utcnow()
    job = CaptureJob(
        id=job_id, submission_id=sub.submission_id, user_id="user-1", job_type="premium_grade",
        state="queued", attempt_count=0, max_attempts=2, manifest_object_key=manifest_key,
        created_at=now, queued_at=now, dispatch_state="pending", execution_protocol=protocol,
        execution_state=exec_state, execution_generation=generation, durable_result_state=result_state,
    )
    db.add(job)
    db.commit()
    return job


def stream_job_ids(client, stream: str) -> list[str]:
    return [fields.get("job_id") for _id, fields in client.xrange(stream, "-", "+")]


def lose_redis(client, job_id: str) -> None:
    """Delete everything Redis held for this job: entry, guard, group, hashes."""
    client.delete(
        job_store.CAPTURE_STREAM_KEY,
        job_store.CAPTURE_COMPLETION_STREAM,
        f"capture_job_enqueued:{job_id}",
        f"job:{job_id}",
        f"capture_job_attempt:{job_id}",
    )


# ---------------------------------------------------------------------------
# Named regression test (#155)


@pytest.mark.parametrize("v1", [False, True], ids=["legacy", "v1"])
def test_dispatched_job_missing_from_stream_is_detected(db, store, redis_backend, monkeypatch, v1):
    client = redis_backend
    monkeypatch.setenv("CAPTURE_LOST_DISPATCH_GRACE_SECONDS", str(GRACE_SECONDS))
    clock = Clock(monkeypatch)
    job = make_job(db, store, monkeypatch, v1=v1, name="v1" if v1 else "legacy")
    job_id = job.id
    guard = f"capture_job_enqueued:{job_id}"

    # 1. Real dispatch through the periodic reconciler and the dispatch Lua.
    assert requeue_queued_capture_jobs(db) == 1
    db.refresh(job)
    assert (job.state, job.dispatch_state) == ("queued", "dispatched")
    assert client.exists(guard) == 1
    assert stream_job_ids(client, job_store.CAPTURE_STREAM_KEY) == [job_id]

    # 2. Redis loses the entry and the guard.
    clock.advance(60)
    lose_redis(client, job_id)

    # 3. The next reconciler pass detects the loss and surfaces it on the row,
    #    but does not act inside the grace period.
    assert requeue_queued_capture_jobs(db) == 0
    db.expire_all()
    job = db.get(CaptureJob, job_id)
    assert (job.state, job.dispatch_state) == ("queued", "dispatched")
    assert job.dispatch_last_error == "redis_entry_missing"
    assert stream_job_ids(client, job_store.CAPTURE_STREAM_KEY) == []

    # Still inside the grace period: no action.
    clock.advance(GRACE_SECONDS - 1)
    assert requeue_queued_capture_jobs(db) == 0
    db.expire_all()
    job = db.get(CaptureJob, job_id)
    assert (job.state, job.dispatch_state) == ("queued", "dispatched")

    # 4. After the grace period the loss is resolved without a duplicate run.
    clock.advance(2)
    republished = requeue_queued_capture_jobs(db)
    db.expire_all()
    job = db.get(CaptureJob, job_id)
    submission = db.get(CaptureSubmission, job.submission_id)
    if v1:
        # Never claimed (state still queued), so the claim fence admits at
        # most one paid run: republish through the normal dispatch path.
        assert republished == 1
        assert (job.state, job.dispatch_state, job.execution_state) == ("queued", "dispatched", "queued")
        assert job.dispatch_last_error is None
        assert client.exists(guard) == 1
        assert stream_job_ids(client, job_store.CAPTURE_STREAM_KEY) == [job_id]
    else:
        # Legacy rows have no durable claim, so a republish could repeat paid
        # inference. No result object exists, so the job ends as a retryable
        # dead letter that the owner can retry.
        assert republished == 0
        assert job.state == "dead_letter"
        assert job.error_class == "RedisDispatchEntryLost"
        failure = json.loads(job.error_message)
        assert failure["retryable"] is True
        assert submission.state == "failed"
        assert stream_job_ids(client, job_store.CAPTURE_STREAM_KEY) == []

    # 5. Further passes are no-ops.
    clock.advance(GRACE_SECONDS * 3)
    assert requeue_queued_capture_jobs(db) == 0
    db.expire_all()
    assert stream_job_ids(client, job_store.CAPTURE_STREAM_KEY) == ([job_id] if v1 else [])


# ---------------------------------------------------------------------------
# Safety: never act while an entry may still be live or a worker may run it.


def dispatch_then(db, store, client, monkeypatch, clock, *, v1: bool, name: str) -> CaptureJob:
    monkeypatch.setenv("CAPTURE_LOST_DISPATCH_GRACE_SECONDS", str(GRACE_SECONDS))
    job = make_job(db, store, monkeypatch, v1=v1, name=name)
    assert requeue_queued_capture_jobs(db) == 1
    clock.advance(60)
    return job


def run_past_grace(db, clock, passes: int = 3) -> None:
    for _ in range(passes):
        requeue_queued_capture_jobs(db)
        clock.advance(GRACE_SECONDS + 1)
    requeue_queued_capture_jobs(db)


def reload(db, job_id: str) -> CaptureJob:
    db.expire_all()
    return db.get(CaptureJob, job_id)


@pytest.mark.parametrize("v1", [False, True], ids=["legacy", "v1"])
def test_entry_pending_in_consumer_pel_without_guard_is_never_acted_on(db, store, redis_backend, monkeypatch, v1):
    """A worker may be mid paid run with its entry pending: leave the row alone."""
    client = redis_backend
    clock = Clock(monkeypatch)
    job = dispatch_then(db, store, client, monkeypatch, clock, v1=v1, name=f"pel-{v1}")
    delivered = job_store.read_capture_job(timeout_ms=10, consumer_name="f155-worker")
    assert delivered is not None and delivered[1]["job_id"] == job.id
    client.delete(f"capture_job_enqueued:{job.id}")

    run_past_grace(db, clock)

    job = reload(db, job.id)
    assert (job.state, job.dispatch_state, job.dispatch_last_error) == ("queued", "dispatched", None)
    assert stream_job_ids(client, job_store.CAPTURE_STREAM_KEY) == [job.id]


def test_undelivered_entry_without_guard_is_never_acted_on(db, store, redis_backend, monkeypatch):
    client = redis_backend
    clock = Clock(monkeypatch)
    job = dispatch_then(db, store, client, monkeypatch, clock, v1=False, name="undelivered")
    client.delete(f"capture_job_enqueued:{job.id}")

    run_past_grace(db, clock)

    job = reload(db, job.id)
    assert (job.state, job.dispatch_state, job.dispatch_last_error) == ("queued", "dispatched", None)
    assert stream_job_ids(client, job_store.CAPTURE_STREAM_KEY) == [job.id]


def test_completion_waiting_for_the_ingester_is_never_acted_on(db, store, redis_backend, monkeypatch):
    client = redis_backend
    clock = Clock(monkeypatch)
    job = dispatch_then(db, store, client, monkeypatch, clock, v1=False, name="completion")
    lose_redis(client, job.id)
    client.xadd(job_store.CAPTURE_COMPLETION_STREAM, {"job_id": job.id, "result_key": "k", "result_sha256": "0" * 64})

    run_past_grace(db, clock)

    job = reload(db, job.id)
    assert (job.state, job.dispatch_state, job.dispatch_last_error) == ("queued", "dispatched", None)


def test_recent_legacy_worker_activity_defers_action(db, store, redis_backend, monkeypatch):
    client = redis_backend
    clock = Clock(monkeypatch)
    job = dispatch_then(db, store, client, monkeypatch, clock, v1=False, name="worker")
    lose_redis(client, job.id)
    assert requeue_queued_capture_jobs(db) == 0
    assert reload(db, job.id).dispatch_last_error == "redis_entry_missing"

    clock.advance(GRACE_SECONDS + 1)
    # A surviving worker rewrites job:{id} after the loss.
    client.hset(f"job:{job.id}", mapping={"updated_at": str(int(clock.now.timestamp()))})
    assert requeue_queued_capture_jobs(db) == 0
    job = reload(db, job.id)
    assert (job.state, job.dispatch_state, job.dispatch_last_error) == ("queued", "dispatched", "redis_entry_missing")

    # The worker went quiet for a full grace period: now the row is resolved.
    clock.advance(GRACE_SECONDS + 1)
    requeue_queued_capture_jobs(db)
    assert reload(db, job.id).state == "dead_letter"


def test_entry_that_reappears_clears_the_detection(db, store, redis_backend, monkeypatch):
    client = redis_backend
    clock = Clock(monkeypatch)
    job = dispatch_then(db, store, client, monkeypatch, clock, v1=False, name="reappear")
    guard = f"capture_job_enqueued:{job.id}"
    client.delete(guard)
    client.delete(job_store.CAPTURE_STREAM_KEY)
    requeue_queued_capture_jobs(db)
    assert reload(db, job.id).dispatch_last_error == "redis_entry_missing"

    client.set(guard, "1")  # e.g. an older RDB/AOF restored after the first pass
    run_past_grace(db, clock)
    job = reload(db, job.id)
    assert (job.state, job.dispatch_state, job.dispatch_last_error) == ("queued", "dispatched", None)


def test_unreachable_redis_is_never_read_as_loss(db, store, redis_backend, monkeypatch):
    client = redis_backend
    clock = Clock(monkeypatch)
    job = dispatch_then(db, store, client, monkeypatch, clock, v1=True, name="down")
    lose_redis(client, job.id)
    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    monkeypatch.setattr(job_store, "redis_required", lambda: False)

    run_past_grace(db, clock)

    job = reload(db, job.id)
    assert (job.state, job.dispatch_state, job.dispatch_last_error) == ("queued", "dispatched", None)


def test_v1_row_claimed_during_the_grace_period_is_left_to_its_worker(db, store, redis_backend, monkeypatch):
    """A worker holding the lost entry claims it before the grace ends."""
    from app.services.capture_execution import claim_capture_execution

    client = redis_backend
    clock = Clock(monkeypatch)
    job = dispatch_then(db, store, client, monkeypatch, clock, v1=True, name="claimed")
    lose_redis(client, job.id)
    requeue_queued_capture_jobs(db)
    claim = claim_capture_execution(
        db, job_id=job.id, user_id=job.user_id, manifest_object_key=job.manifest_object_key,
        submission_id=job.submission_id, generation=job.execution_generation, worker_id="f155-worker",
    )
    db.commit()
    assert claim is not None

    run_past_grace(db, clock)

    job = reload(db, job.id)
    assert (job.state, job.execution_state, job.dispatch_state) == ("running", "running", "dispatched")
    assert stream_job_ids(client, job_store.CAPTURE_STREAM_KEY) == []


def test_republished_v1_entry_admits_one_claim_only(db, store, redis_backend, monkeypatch):
    """The stale delivery a worker held across the loss loses to the fence."""
    from app.services.capture_execution import claim_capture_execution

    client = redis_backend
    clock = Clock(monkeypatch)
    job = dispatch_then(db, store, client, monkeypatch, clock, v1=True, name="fence")
    lose_redis(client, job.id)
    run_past_grace(db, clock)
    assert stream_job_ids(client, job_store.CAPTURE_STREAM_KEY) == [job.id]

    kwargs = dict(
        job_id=job.id, user_id=job.user_id, manifest_object_key=job.manifest_object_key,
        submission_id=job.submission_id, generation=job.execution_generation,
    )
    first = claim_capture_execution(db, worker_id="republished", **kwargs)
    db.commit()
    stale = claim_capture_execution(db, worker_id="stale", **kwargs)
    db.commit()
    assert first is not None and stale is None


def _write_result(store, job: CaptureJob, comic_id: str) -> str:
    from app.models.premium import PremiumGradeResult
    from app.services.capture_intake import _opaque_user_key

    body = json.dumps(
        PremiumGradeResult(
            comic_id=comic_id, current_grade="8.5", potential_grade="9.0", grade_confidence=0.9,
        ).model_dump(mode="json"),
        sort_keys=True, separators=(",", ":"),
    ).encode()
    digest = hashlib.sha256(body).hexdigest()
    key = (
        f"users/{_opaque_user_key(job.user_id)}/submissions/{job.submission_id}/"
        f"pipeline/{job.id}/result-{digest}.json"
    )
    handle, staged = store.staging_file()
    with handle:
        handle.write(body)
    store.put_immutable(staged, key, digest, len(body), "application/json")
    staged.unlink(missing_ok=True)
    return key


def test_legacy_result_written_before_the_loss_is_ingested_not_rerun(db, store, redis_backend, monkeypatch):
    client = redis_backend
    clock = Clock(monkeypatch)
    job = dispatch_then(db, store, client, monkeypatch, clock, v1=False, name="written")
    key = _write_result(store, job, "f155-comic")
    lose_redis(client, job.id)  # the completion entry went with it

    run_past_grace(db, clock)

    job = reload(db, job.id)
    assert (job.state, job.result_object_key) == ("complete", key)
    assert db.get(CaptureSubmission, job.submission_id).state == "audit_ready"
    assert stream_job_ids(client, job_store.CAPTURE_STREAM_KEY) == []


def test_legacy_with_several_result_objects_is_held_for_an_operator(db, store, redis_backend, monkeypatch):
    client = redis_backend
    clock = Clock(monkeypatch)
    job = dispatch_then(db, store, client, monkeypatch, clock, v1=False, name="several")
    _write_result(store, job, "f155-comic-a")
    _write_result(store, job, "f155-comic-b")
    lose_redis(client, job.id)

    run_past_grace(db, clock)

    job = reload(db, job.id)
    assert (job.state, job.dispatch_state, job.dispatch_last_error) == (
        "queued", "dispatched", "redis_entry_missing_held",
    )
    assert stream_job_ids(client, job_store.CAPTURE_STREAM_KEY) == []


def _hash_names_result(client, job: CaptureJob, key: str, clock) -> None:
    """The fields the worker's FINAL_COMPLETE update_job writes (#153), with
    updated_at at the fake clock's now."""
    digest = key.rsplit("result-", 1)[1][: -len(".json")]
    client.hset(job_store._job_key(job.id), mapping={
        "job_id": job.id,
        "status_final": job_store.FinalStatus.FINAL_COMPLETE,
        "stage_final": "complete",
        "progress_final": "100",
        "result_s3_key": key,
        "result_sha256": digest,
        "result_attempt": "1",
        "result_worker_started_at": "0",
        "updated_at": str(int(clock.now.timestamp())),
    })


def test_legacy_two_results_with_complete_hash_ingests_the_hash_result(db, store, redis_backend, monkeypatch):
    """#153 x #155: run 1 writes a result and FINAL_COMPLETE, its publish raises; Redis
    is lost; the delivery in hand runs again, writes result 2 and FINAL_COMPLETE naming
    it, and that publish raises too. No entry, no guard, two result objects."""
    client = redis_backend
    clock = Clock(monkeypatch)
    job = dispatch_then(db, store, client, monkeypatch, clock, v1=False, name="twohash")
    key1 = _write_result(store, job, "f155-comic-run1")
    _hash_names_result(client, job, key1, clock)
    lose_redis(client, job.id)
    key2 = _write_result(store, job, "f155-comic-run2")
    _hash_names_result(client, job, key2, clock)
    assert not client.exists(f"capture_job_enqueued:{job.id}")

    run_past_grace(db, clock)

    job = reload(db, job.id)
    assert (job.state, job.result_object_key) == ("complete", key2)
    assert stream_job_ids(client, job_store.CAPTURE_STREAM_KEY) == []


def test_legacy_two_results_with_mismatched_hash_digest_stay_held(db, store, redis_backend, monkeypatch):
    client = redis_backend
    clock = Clock(monkeypatch)
    job = dispatch_then(db, store, client, monkeypatch, clock, v1=False, name="mismatch")
    _write_result(store, job, "f155-comic-m1")
    key2 = _write_result(store, job, "f155-comic-m2")
    lose_redis(client, job.id)
    _hash_names_result(client, job, key2, clock)
    client.hset(job_store._job_key(job.id), mapping={"result_sha256": "0" * 64})

    run_past_grace(db, clock)

    job = reload(db, job.id)
    assert (job.state, job.dispatch_last_error) == ("queued", "redis_entry_missing_held")


def test_legacy_two_results_unreadable_hash_takes_no_action(db, store, redis_backend, monkeypatch):
    client = redis_backend
    clock = Clock(monkeypatch)
    job = dispatch_then(db, store, client, monkeypatch, clock, v1=False, name="unreadable")
    _write_result(store, job, "f155-comic-u1")
    key2 = _write_result(store, job, "f155-comic-u2")
    lose_redis(client, job.id)
    _hash_names_result(client, job, key2, clock)

    def boom(_job_id):
        raise ConnectionError("redis down")

    monkeypatch.setattr(job_store, "get_job", boom)
    run_past_grace(db, clock)

    job = reload(db, job.id)
    assert (job.state, job.dispatch_last_error) == ("queued", "redis_entry_missing")


def test_grace_period_never_drops_below_worker_reclaim_idle(monkeypatch):
    from app.services.capture_result_ingester import lost_dispatch_grace_seconds

    monkeypatch.setenv("CAPTURE_LOST_DISPATCH_GRACE_SECONDS", "5")
    monkeypatch.setenv("CAPTURE_JOB_RECLAIM_IDLE_MS", "300000")
    assert lost_dispatch_grace_seconds() == 300
    monkeypatch.delenv("CAPTURE_LOST_DISPATCH_GRACE_SECONDS")
    assert lost_dispatch_grace_seconds() == 1800


def test_s3_store_lists_result_keys_without_its_own_prefix():
    from app.services.capture_object_store import S3CaptureObjectStore

    calls = []

    class Paginator:
        def paginate(self, **kwargs):
            calls.append(kwargs)
            yield {"Contents": [{"Key": "capture-archive/users/u/pipeline/j/result-b.json"}]}
            yield {"Contents": [{"Key": "capture-archive/users/u/pipeline/j/result-a.json"}]}
            yield {}

    class Client:
        def get_paginator(self, name):
            assert name == "list_objects_v2"
            return Paginator()

    s3 = object.__new__(S3CaptureObjectStore)
    s3.bucket, s3.prefix, s3.client = "bucket", "capture-archive", Client()

    assert s3.list_keys("users/u/pipeline/j/result-") == [
        "users/u/pipeline/j/result-a.json", "users/u/pipeline/j/result-b.json",
    ]
    assert calls == [{"Bucket": "bucket", "Prefix": "capture-archive/users/u/pipeline/j/result-"}]


def test_local_store_lists_keys_by_partial_last_segment(store):
    for key in ("p/job/result-1.json", "p/job/result-2.json", "p/job/other.json", "p/jobber/result-3.json"):
        handle, staged = store.staging_file()
        with handle:
            handle.write(key.encode())
        store.put_immutable(staged, key, hashlib.sha256(key.encode()).hexdigest(), len(key), "application/json")
    assert store.list_keys("p/job/result-") == ["p/job/result-1.json", "p/job/result-2.json"]
    assert store.list_keys("missing/result-") == []


def test_a_failing_lost_entry_pass_never_blocks_ordinary_dispatch(db, store, redis_backend, monkeypatch):
    from app.services import capture_result_ingester

    def boom(*_args, **_kwargs):
        raise RuntimeError("lost-entry pass failed")

    Clock(monkeypatch)
    make_job(db, store, monkeypatch, v1=False, name="isolated")
    monkeypatch.setattr(capture_result_ingester, "_reconcile_lost_dispatched_capture_jobs", boom)
    assert requeue_queued_capture_jobs(db) == 1
