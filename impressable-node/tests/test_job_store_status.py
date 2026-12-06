"""Redis job hash status transitions (job:{id}, app/services/job_store.py).

Issue #153: FINAL_COMPLETE is absorbing. A redelivered legacy capture job
must not have its completed hash reset by create_job to SYNC_PENDING (and
then FINAL_RUNNING by the worker).
"""
from __future__ import annotations

import pytest

from app.services import job_store


class HashRedis:
    """Hash/zset subset of redis-py used by create_job/update_job/get_job."""

    def __init__(self):
        self.hashes: dict[str, dict[str, str]] = {}
        self.zsets: dict[str, dict[str, float]] = {}

    def hset(self, key, mapping):
        self.hashes.setdefault(key, {}).update({k: str(v) for k, v in mapping.items()})

    def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def expire(self, *_args):
        return True

    def zadd(self, key, mapping):
        self.zsets.setdefault(key, {}).update(mapping)


@pytest.fixture(params=["redis", "memory"])
def backend(request, monkeypatch):
    monkeypatch.setattr(job_store, "_mem_store", {})
    client = HashRedis() if request.param == "redis" else None
    monkeypatch.setattr(job_store, "_get_redis", lambda: client)
    return request.param


def test_create_job_keeps_final_complete(backend):
    job_id, user_id = "job-153", "user-1"
    job_store.create_job(job_id, user_id, slots=["front_flat"])
    result_key = "users/uk/submissions/sub/pipeline/job-153/result-abc.json"
    job_store.update_job(
        job_id,
        status_final=job_store.FinalStatus.FINAL_COMPLETE,
        stage_final="complete",
        progress_final="100",
        result_s3_key=result_key,
    )

    # A redelivery of the same job (capture_gpu_worker.process) calls
    # create_job again. The completed hash must survive it, and the caller
    # must be stopped before it writes FINAL_RUNNING over it.
    refused = False
    try:
        job_store.create_job(job_id, user_id, slots=["front_flat"])
    except job_store.JobAlreadyComplete:
        refused = True

    job = job_store.get_job(job_id)
    assert job["status_final"] == job_store.FinalStatus.FINAL_COMPLETE
    assert job["stage_final"] == "complete"
    assert job["progress_final"] == "100"
    assert job["result_s3_key"] == result_key
    assert refused


@pytest.mark.parametrize("status", [
    job_store.FinalStatus.SYNC_PENDING,
    job_store.FinalStatus.FINAL_RUNNING,
    job_store.FinalStatus.FINAL_FAILED,
])
def test_create_job_still_resets_non_complete_hash(backend, status):
    """Retries of running/failed legacy work keep the existing reset contract."""
    job_store.create_job("job-retry", "user-1")
    job_store.update_job("job-retry", status_final=status, stage_final="retry_pending")
    job_store.create_job("job-retry", "user-1")
    job = job_store.get_job("job-retry")
    assert job["status_final"] == job_store.FinalStatus.SYNC_PENDING
    assert job["stage_final"] == ""
