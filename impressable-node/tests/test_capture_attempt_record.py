"""The legacy worker's attempt records, kept in the photo store (#172).

The legacy capture worker has Redis and the photo store, and no database. Its
attempt counter lived only in Redis, so a Redis state loss reset it. These
tests cover the records the worker now writes next to a job's manifest.
"""
from __future__ import annotations

import hashlib
import json

import pytest

from app.services import capture_attempt_record as record
from app.services.capture_object_store import LocalCaptureObjectStore, S3CaptureObjectStore


FOLDER = "users/user-key/submissions/sub/pipeline/job"
RESULT_KEY = f"{FOLDER}/result-{'a' * 64}.json"


@pytest.fixture
def store(tmp_path):
    return LocalCaptureObjectStore(tmp_path / "archive")


def _start(store, attempt, **changes):
    fields = {"job_id": "job", "attempt": attempt, "worker": "gpu-1", "message_id": "1-0",
              "started_at": 1000.0 + attempt, **changes}
    record.record_start(store, FOLDER, **fields)


def _completed(store, **changes):
    fields = {"job_id": "job", "attempt": 1, "result_key": RESULT_KEY, "result_sha256": "a" * 64,
              "result_byte_size": 12, "worker_started_at": 1001.0, **changes}
    record.record_completed(store, FOLDER, **fields)


def test_the_job_folder_is_the_manifests_own_folder():
    assert record.job_folder(f"{FOLDER}/manifest.json", "job") == FOLDER
    assert record.job_folder(f"/{FOLDER}/manifest.json/", "job") == FOLDER


@pytest.mark.parametrize("key", [
    "manifest.json",                                             # no folder at all
    "users/user-key/submissions/sub/manifest.json",              # a folder shared by every job of the book
    "users/user-key/submissions/sub/pipeline/other/manifest.json",   # another job's folder
    f"{FOLDER}/manifest-v2.json",
    "",
])
def test_a_key_that_does_not_name_this_jobs_folder_gives_no_folder(key):
    assert record.job_folder(key, "job") is None


def test_no_attempt_is_recorded_before_the_first(store):
    assert record.last_started(store, FOLDER, 2) == 0


def test_the_last_started_attempt_is_the_highest_one_recorded(store):
    _start(store, 1)
    assert record.last_started(store, FOLDER, 2) == 1
    _start(store, 2)
    assert record.last_started(store, FOLDER, 2) == 2


def test_a_gap_in_the_records_does_not_hide_a_later_attempt(store):
    _start(store, 2)
    assert record.last_started(store, FOLDER, 3) == 2


def test_an_attempt_is_recorded_once(store):
    _start(store, 1)
    with pytest.raises(record.AttemptRecordUnavailable):
        _start(store, 1, worker="gpu-2", started_at=2000.0)
    saved = json.loads(store.read(f"{FOLDER}/attempt-1.json"))
    assert saved["worker"] == "gpu-1" and saved["attempt"] == 1 and saved["job_id"] == "job"


def test_another_jobs_records_are_not_counted(store):
    record.record_start(store, "users/user-key/submissions/sub/pipeline/other", job_id="other", attempt=1,
                        worker="gpu-1", message_id="2-0", started_at=1.0)
    assert record.last_started(store, FOLDER, 2) == 0


def test_no_result_is_recorded_until_one_is_written(store):
    _start(store, 1)
    assert record.recorded_result(store, FOLDER, "job") is None


def test_the_recorded_result_comes_back_as_written(store):
    _completed(store, attempt=2, worker_started_at=1234.5)
    found = record.recorded_result(store, FOLDER, "job")
    assert (found.attempt, found.result_key, found.result_sha256, found.result_byte_size, found.worker_started_at) == (
        2, RESULT_KEY, "a" * 64, 12, 1234.5)


def test_the_first_recorded_result_stands(store):
    _completed(store)
    with pytest.raises(record.AttemptRecordUnavailable):
        _completed(store, attempt=2, result_key=f"{FOLDER}/result-{'b' * 64}.json", result_sha256="b" * 64)
    assert record.recorded_result(store, FOLDER, "job").result_sha256 == "a" * 64


@pytest.mark.parametrize("body", [
    b"not json",
    json.dumps({"schema": "something_else"}).encode(),
    json.dumps({"schema": record.COMPLETED_SCHEMA, "job_id": "other", "attempt": 1, "result_key": RESULT_KEY,
                "result_sha256": "a" * 64, "result_byte_size": 12}).encode(),
    json.dumps({"schema": record.COMPLETED_SCHEMA, "job_id": "job", "attempt": 1,
                "result_key": "users/user-key/submissions/sub/pipeline/other/result-x.json",
                "result_sha256": "a" * 64, "result_byte_size": 12}).encode(),
    json.dumps({"schema": record.COMPLETED_SCHEMA, "job_id": "job", "attempt": 0, "result_key": RESULT_KEY,
                "result_sha256": "a" * 64, "result_byte_size": 12}).encode(),
])
def test_a_result_record_that_cannot_be_trusted_is_an_error_not_an_absence(store, body):
    handle, staged = store.staging_file()
    with handle:
        handle.write(body)
    store.put_immutable(staged, f"{FOLDER}/completed.json", hashlib.sha256(body).hexdigest(), len(body), "application/json")
    with pytest.raises(record.AttemptRecordUnavailable):
        record.recorded_result(store, FOLDER, "job")


def test_the_records_are_not_mistaken_for_result_objects(store):
    """The lost-dispatch reconciler lists ``<folder>/result-*.json`` and ingests what it finds."""
    _start(store, 1)
    _completed(store)
    assert store.list_keys(f"{FOLDER}/result-") == []
    assert store.list_keys(f"{FOLDER}/") == [f"{FOLDER}/attempt-1.json", f"{FOLDER}/completed.json"]


class _Refused(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.response = {"ResponseMetadata": {"HTTPStatusCode": status}, "Error": {"Code": str(status)}}


class _Bucket:                              # just enough of an S3 client
    """``missing_answer`` is what the server says for an object that is not there: 404, or 403 as
    some servers do for a key that may not list the bucket. ``may_list`` is whether listing works."""

    def __init__(self, objects=(), fail_with=None, missing_answer=404, may_list=True):
        self.objects, self.fail_with = set(objects), fail_with
        self.missing_answer, self.may_list, self.listed = missing_answer, may_list, []

    def head_object(self, Bucket, Key):
        if self.fail_with is not None:
            raise self.fail_with
        if Key not in self.objects:
            raise _Refused(self.missing_answer)
        return {"ContentLength": 1, "Metadata": {}}

    def list_objects_v2(self, Bucket, Prefix, MaxKeys):
        self.listed.append(Prefix)
        if not self.may_list:
            raise _Refused(403)
        return {"Contents": [{"Key": key} for key in sorted(self.objects) if key.startswith(Prefix)][:MaxKeys]}


def _remote(client):
    remote = object.__new__(S3CaptureObjectStore)
    remote.bucket, remote.prefix, remote.client = "bucket", "capture-archive", client
    return remote


def test_the_local_store_says_whether_an_object_is_there(store):
    assert store.exists(f"{FOLDER}/attempt-1.json") is False
    _start(store, 1)
    assert store.exists(f"{FOLDER}/attempt-1.json") is True


def test_the_s3_store_tells_a_missing_object_from_a_store_that_did_not_answer():
    there = _remote(_Bucket({f"capture-archive/{FOLDER}/attempt-1.json"}))
    assert there.exists(f"{FOLDER}/attempt-1.json") is True
    assert there.exists(f"{FOLDER}/attempt-2.json") is False
    assert there.client.listed == []            # a plain 404 needs no second question
    for failure in (_Refused(503), _Refused(500), ConnectionError("no route to the store")):
        with pytest.raises(type(failure)):
            _remote(_Bucket(fail_with=failure)).exists(f"{FOLDER}/attempt-1.json")
    # head() keeps its old meaning for its other callers: any failure reads as "not there".
    assert _remote(_Bucket(fail_with=_Refused(503))).head(f"{FOLDER}/attempt-1.json") is None


def test_a_403_for_a_missing_object_is_settled_by_listing_that_one_key():
    """Some S3 servers answer 403 for a missing object unless the key may list the bucket."""
    masked = _remote(_Bucket({f"capture-archive/{FOLDER}/attempt-1.json"}, missing_answer=403))
    assert masked.exists(f"{FOLDER}/attempt-1.json") is True
    assert masked.exists(f"{FOLDER}/attempt-2.json") is False
    assert masked.exists(f"{FOLDER}/attempt-") is False        # a prefix of a key is not that key
    assert masked.client.listed == [f"capture-archive/{FOLDER}/attempt-2.json", f"capture-archive/{FOLDER}/attempt-"]
    refused = _remote(_Bucket(missing_answer=403, may_list=False))
    with pytest.raises(_Refused):
        refused.exists(f"{FOLDER}/attempt-1.json")


def test_the_worker_can_check_at_startup_that_its_store_reports_absence(store):
    record.require_store_that_reports_absence(store)
    record.require_store_that_reports_absence(_remote(_Bucket()))
    record.require_store_that_reports_absence(_remote(_Bucket(missing_answer=403)))
    for unusable in (_Bucket(missing_answer=403, may_list=False), _Bucket(fail_with=ConnectionError("down"))):
        with pytest.raises(record.AttemptRecordUnavailable, match="did not say whether a missing object exists"):
            record.require_store_that_reports_absence(_remote(unusable))


def test_a_store_that_did_not_answer_is_never_read_as_no_attempts():
    down = _remote(_Bucket(fail_with=_Refused(503)))
    with pytest.raises(Exception):
        record.last_started(down, FOLDER, 2)
    with pytest.raises(Exception):
        record.recorded_result(down, FOLDER, "job")
