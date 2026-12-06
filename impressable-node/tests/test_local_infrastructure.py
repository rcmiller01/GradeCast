"""Local beta infrastructure helper tests."""

from __future__ import annotations

import json

from app.services import job_store, s3_client


def test_normalize_bucket_name_accepts_plain_or_s3_uri() -> None:
    assert s3_client.normalize_bucket_name("comic-grader-covers") == "comic-grader-covers"
    assert s3_client.normalize_bucket_name("s3://comic-grader-covers/") == "comic-grader-covers"
    assert s3_client.normalize_bucket_name("") is None


def test_proxy_upload_url_encodes_reserved_key_chars(monkeypatch) -> None:
    monkeypatch.setattr(s3_client, "PUBLIC_API_URL", "http://localhost:5031")

    url = s3_client.proxy_upload_url("uploads/user/job/amazing_spider_man_#300.jpg")

    assert url == (
        "http://localhost:5031/premium/dev-upload/"
        "uploads/user/job/amazing_spider_man_%23300.jpg"
    )


def test_redis_finalization_stream_helpers(monkeypatch) -> None:
    class FakeRedis:
        def __init__(self) -> None:
            self.created_groups = []
            self.added = []
            self.acked = []
            self.keys: dict[str, str] = {}

        def xgroup_create(self, **kwargs):
            self.created_groups.append(kwargs)

        def set(self, name, value, nx=False, ex=None):
            if nx and name in self.keys:
                return None
            self.keys[name] = value
            return True

        def xadd(self, stream, payload):
            self.added.append((stream, payload))
            return f"{len(self.added)}-0"

        def xreadgroup(self, **kwargs):
            return [
                (
                    kwargs["streams"].keys().__iter__().__next__(),
                    [("1-0", {"job_id": "job-1", "user_id": "user-1"})],
                )
            ]

        def xack(self, stream, group, message_id):
            self.acked.append((stream, group, message_id))

    fake = FakeRedis()
    monkeypatch.setattr(job_store, "_get_redis", lambda: fake)

    message_id = job_store.enqueue_finalization_job("job-1", "user-1")
    duplicate = job_store.enqueue_finalization_job("job-1", "user-1")
    item = job_store.read_finalization_job(timeout_ms=1, consumer_name="test-worker")
    job_store.ack_finalization_job("1-0")

    assert message_id == "1-0"
    assert duplicate is None
    assert len(fake.added) == 1
    stream, payload = fake.added[0]
    assert stream == job_store.FINALIZATION_STREAM_KEY
    assert payload["job_id"] == "job-1"
    assert payload["user_id"] == "user-1"
    assert payload["queued_at"]
    assert item == ("1-0", {"job_id": "job-1", "user_id": "user-1"})
    assert fake.acked == [(job_store.FINALIZATION_STREAM_KEY, job_store.FINALIZATION_GROUP, "1-0")]


def test_fail_finalization_job_dead_letters_after_max_attempts(monkeypatch) -> None:
    class Pipeline:
        def __init__(self, parent):
            self.parent = parent
            self.operations = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def xadd(self, stream, payload):
            self.operations.append(("xadd", stream, payload))

        def xack(self, stream, group, message_id):
            self.operations.append(("xack", stream, group, message_id))

        def execute(self):
            self.parent.transactions.append(list(self.operations))

    class FakeRedis:
        def __init__(self):
            self.hashes: dict[str, dict[str, str]] = {}
            self.transactions = []

        def hincrby(self, key, field, amount):
            record = self.hashes.setdefault(key, {})
            record[field] = str(int(record.get(field) or 0) + int(amount))
            return int(record[field])

        def hset(self, key, mapping=None, **_kwargs):
            record = self.hashes.setdefault(key, {})
            record.update(mapping or {})

        def hgetall(self, key):
            return dict(self.hashes.get(key) or {})

        def pipeline(self, transaction=True):
            assert transaction
            return Pipeline(self)

    fake = FakeRedis()
    monkeypatch.setattr(job_store, "_get_redis", lambda: fake)
    job_key = job_store._job_key("job-1")
    fake.hashes[job_key] = {
        "job_id": "job-1",
        "status_final": job_store.FinalStatus.FINAL_RUNNING,
    }

    assert job_store.fail_finalization_job("1-0", "job-1", "TimeoutError", 3) is False
    assert job_store.fail_finalization_job("1-0", "job-1", "TimeoutError", 3) is False
    assert job_store.fail_finalization_job("1-0", "job-1", "TimeoutError", 3) is True

    assert fake.hashes[job_key]["status_final"] == job_store.FinalStatus.FINAL_FAILED
    assert fake.hashes[job_key]["stage_final"] == "error"
    assert len(fake.transactions) == 1
    transaction = fake.transactions[0]
    assert transaction[0][0:2] == ("xadd", job_store.FINALIZATION_DEAD_LETTER_STREAM)
    assert transaction[1] == (
        "xack",
        job_store.FINALIZATION_STREAM_KEY,
        job_store.FINALIZATION_GROUP,
        "1-0",
    )


def test_list_recent_jobs_filters_and_sorts_in_memory(monkeypatch) -> None:
    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    job_store._mem_store.update(
        {
            "job:old": {
                "job_id": "old",
                "status_final": job_store.FinalStatus.FINAL_FAILED,
                "updated_at": "10",
            },
            "job:new": {
                "job_id": "new",
                "status_final": job_store.FinalStatus.FINAL_COMPLETE,
                "updated_at": "30",
            },
            "job:failed-new": {
                "job_id": "failed-new",
                "status_final": job_store.FinalStatus.FINAL_FAILED,
                "updated_at": "20",
            },
        }
    )

    recent = job_store.list_recent_jobs(limit=2)
    failed = job_store.list_recent_jobs(
        limit=10,
        status_final=job_store.FinalStatus.FINAL_FAILED,
    )

    assert [job["job_id"] for job in recent] == ["new", "failed-new"]
    assert [job["job_id"] for job in failed] == ["failed-new", "old"]


def test_capture_completion_and_ack_share_one_redis_transaction(monkeypatch) -> None:
    class Pipeline:
        def __init__(self, parent):
            self.parent = parent
            self.operations = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def xadd(self, stream, payload):
            self.operations.append(("xadd", stream, payload))

        def xack(self, stream, group, message_id):
            self.operations.append(("xack", stream, group, message_id))

        def execute(self):
            self.parent.transactions.append(list(self.operations))

    class FakeRedis:
        def __init__(self):
            self.transactions = []

        def pipeline(self, transaction=True):
            assert transaction
            return Pipeline(self)

    fake = FakeRedis()
    monkeypatch.setattr(job_store, "_get_redis", lambda: fake)
    job_store.complete_capture_job("1-0", "job-1", "results/job-1.json", "a" * 64)

    assert len(fake.transactions) == 1
    transaction = fake.transactions[0]
    assert transaction[0][0:2] == ("xadd", job_store.CAPTURE_COMPLETION_STREAM)
    assert transaction[1] == (
        "xack",
        job_store.CAPTURE_STREAM_KEY,
        job_store.CAPTURE_GROUP,
        "1-0",
    )


def test_capture_retry_remains_pending_before_dead_letter(monkeypatch) -> None:
    class FakeRedis:
        pass

    monkeypatch.setattr(job_store, "_get_redis", lambda: FakeRedis())
    assert not job_store.fail_capture_job("1-0", "job-1", 1, "TimeoutError", 3)


def test_capture_full_retry_default_is_one_retry(monkeypatch) -> None:
    monkeypatch.delenv("CAPTURE_JOB_MAX_ATTEMPTS", raising=False)
    assert job_store.capture_max_attempts() == 2
    monkeypatch.setenv("CAPTURE_JOB_MAX_ATTEMPTS", "1")
    assert job_store.capture_max_attempts() == 1
    monkeypatch.setenv("CAPTURE_JOB_MAX_ATTEMPTS", "invalid")
    assert job_store.capture_max_attempts() == 2


def test_capture_attempt_history_survives_runtime_hash_refresh(monkeypatch) -> None:
    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    job_store._mem_store.clear()
    job_store.create_job("job-1", "user-1")
    job_store.append_capture_attempt_event(
        "job-1",
        {"attempt": 1, "event": "failed", "error_class": "TimeoutError"},
    )

    job_store.create_job("job-1", "user-1")

    record = job_store.get_job("job-1") or {}
    history = json.loads(record["attempt_history_json"])
    assert history[0]["attempt"] == 1
    assert history[0]["event"] == "failed"
    assert history[0]["error_class"] == "TimeoutError"


def test_capture_attempt_history_uses_append_only_stream_without_hash_read(monkeypatch) -> None:
    class FakeRedis:
        def __init__(self):
            self.calls = []

        def xadd(self, stream, payload, *, maxlen, approximate):
            self.calls.append((stream, payload, maxlen, approximate))
            return "1-0"

        def expire(self, stream, seconds):
            self.calls.append(("expire", stream, seconds))

    fake = FakeRedis()
    monkeypatch.setattr(job_store, "_get_redis", lambda: fake)

    job_store.append_capture_attempt_event(
        "job-1",
        {"attempt": 1, "event": "failed", "attempt_elapsed_ms": 1250.5},
    )

    stream, payload, maxlen, approximate = fake.calls[0]
    assert stream == f"{job_store.CAPTURE_ATTEMPT_STREAM_PREFIX}:job-1"
    assert maxlen == 20
    assert approximate is True
    event = json.loads(payload["payload_json"])
    assert event["attempt"] == 1
    assert event["attempt_elapsed_ms"] == 1250.5
    assert fake.calls[1] == ("expire", stream, 60 * 60 * 24 * 30)
