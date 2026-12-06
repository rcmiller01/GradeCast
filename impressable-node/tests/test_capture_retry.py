import hashlib


import io


import json


from datetime import datetime, timezone


import pytest


from fastapi import HTTPException, UploadFile


from PIL import Image


from sqlalchemy import create_engine


from sqlalchemy.orm import sessionmaker


from app.models.capture import (
    CaptureEventBatch,
    CaptureEventInput,
    CaptureSubmissionCreate,
    ReplicationReceiptInput,
)


from app.models.db_models import (
    AuditSession,
    CaptureArtifact,
    CaptureAsset,
    CaptureAuditReview,
    CaptureEvent,
    CaptureJob,
    CaptureReplicationReceipt,
    CaptureSubmission,
    PremiumGradeRecord,
)


from app.models.premium import ComicIssueIdentity, PremiumGradeResult


from app.services import capture_intake, job_store


from app.services.capture_object_store import LocalCaptureObjectStore


from app.services.capture_result_ingester import ingest_capture_result


from app.services.capture_result_ingester import ingest_capture_failure


from app.services.capture_quality import CaptureInputQualityError, CaptureQualityIssue, read_failure


from app.services.capture_retry import CaptureRetryRequest, retry_capture_job


TABLES = (
    CaptureSubmission.__table__,
    CaptureAuditReview.__table__,
    CaptureAsset.__table__,
    CaptureJob.__table__,
    CaptureArtifact.__table__,
    CaptureEvent.__table__,
    CaptureReplicationReceipt.__table__,
    PremiumGradeRecord.__table__,
    AuditSession.__table__,      # a replaced audit's sessions are archived (14 Nov 2026)
)


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'capture.db'}")
    for table in TABLES:
        table.create(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPTURE_MIN_FREE_BYTES", "0")
    return LocalCaptureObjectStore(tmp_path / "archive")


def jpeg_bytes(color=(120, 60, 30)) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (900, 1200), color).save(output, format="JPEG", quality=90)
    return output.getvalue()


def upload(data: bytes) -> UploadFile:
    return UploadFile(filename="synthetic.jpg", file=io.BytesIO(data))


def create(db, client_id="client-submission-1"):
    return capture_intake.create_submission(
        db,
        "user-1",
        CaptureSubmissionCreate(client_submission_id=client_id),
    )


@pytest.mark.asyncio
async def test_quality_failure_persists_and_retry_is_owner_scoped_hash_bound_idempotent(db, store, monkeypatch):
    from app.models.upload_quality import UploadQualityGateEvidence
    from app.api import routes_capture
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    created = create(db)
    monkeypatch.setattr(job_store, "enqueue_capture_job", lambda *args: "enqueued")
    for slot in ("front_flat", "back_flat"):
        await capture_intake.archive_slot(db, store, "user-1", created.submission_id, slot, slot, upload(jpeg_bytes()), {}, None)
    first = capture_intake.complete_submission(db, store, "user-1", created.submission_id)
    parent = db.query(CaptureJob).one()
    original_manifest = store.read(parent.manifest_object_key)
    digest = db.query(CaptureAsset).filter(CaptureAsset.slot == "back_flat").one().sha256
    gate = UploadQualityGateEvidence(overall_score=50, passed=False, verdict="warn", allowed=False,
        checked_at="2026-08-28T00:00:00Z", policy_version="test-v1",
        issues=[dict(issue="shadow", severity="moderate", score=50)])
    failure = CaptureInputQualityError([CaptureQualityIssue(slot="back_flat", sha256=digest, quality_gate=gate)]).failure
    event = dict(job_id=first.job_id, state="failed", error_class="CaptureInputQualityError",
        attempt_count="1", failure_json=failure.model_dump_json(), failed_at="1787883200")
    assert ingest_capture_failure(db, event)
    assert not ingest_capture_failure(db, event)
    assert parent.state == "failed" and parent.attempt_count == 1
    assert db.query(CaptureSubmission).one().state == "failed"
    assert read_failure(parent.error_message).can_acknowledge

    app = FastAPI()
    app.include_router(routes_capture.router)
    app.dependency_overrides[routes_capture.get_db] = lambda: db
    app.dependency_overrides[routes_capture.get_current_user] = lambda: {"user_id": "user-1"}
    app.dependency_overrides[routes_capture.capture_store] = lambda: store
    monkeypatch.setattr(routes_capture.limiter, "enabled", False)
    def unavailable_redis(_):
        raise RuntimeError("Redis unavailable")
    monkeypatch.setattr(job_store, "get_job", unavailable_redis)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        status = (await client.get(f"/capture-submissions/jobs/{parent.id}")).json()
        assert status["status"] == "failed" and status["failure"]["can_acknowledge"]
        assert "shadow" in status["message"]
        assert (await client.get("/capture-submissions/latest-job")).json()["job_id"] == parent.id
        assert (await client.post(f"/capture-submissions/jobs/{parent.id}/retry", json={})).status_code == 422
        app.dependency_overrides[routes_capture.get_current_user] = lambda: {"user_id": "foreign"}
        assert (await client.get("/capture-submissions/latest-job")).json()["job_id"] is None
        assert (await client.post(f"/capture-submissions/jobs/{parent.id}/retry", json={})).status_code == 404

    for value in ({}, {"back_flat": {"sha256": "0" * 64, "policy_version": "test-v1"}}):
        with pytest.raises(HTTPException) as err:
            retry_capture_job(db, store, "user-1", parent.id, CaptureRetryRequest(acknowledged_warnings=value))
        assert err.value.status_code == 422
    request = CaptureRetryRequest(acknowledged_warnings={"back_flat": {"sha256": digest, "policy_version": "test-v1"}})
    child = retry_capture_job(db, store, "user-1", parent.id, request)
    repeated = retry_capture_job(db, store, "user-1", parent.id, request)
    assert child.job_id == repeated.job_id != parent.id
    assert db.query(CaptureJob).count() == 2
    assert parent.state == "failed" and parent.attempt_count == 1
    assert db.query(CaptureSubmission).one().state == "queued"
    assert db.query(CaptureSubmission).one().protected_at is None
    assert store.read(parent.manifest_object_key) == original_manifest
    assert not ingest_capture_failure(db, event)
    assert db.query(CaptureSubmission).one().state == "queued"
    # Even forged client acknowledgment must not override server-side blocks.
    failure.can_acknowledge = False
    parent.error_message = failure.model_dump_json()
    db.commit()
    with pytest.raises(HTTPException) as err:
        retry_capture_job(db, store, "user-1", parent.id, request)
    assert err.value.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("durable", [False, True])
async def test_blocked_quality_job_can_recheck_retained_originals_under_current_policy(
    db, store, monkeypatch, durable
):
    from app.models.upload_quality import UploadQualityGateEvidence
    from app.services import capture_retry

    created = create(db, client_id="quality-policy-recheck")
    monkeypatch.setattr(job_store, "enqueue_capture_job", lambda *args: "enqueued")
    for slot in ("front_flat", "back_flat"):
        await capture_intake.archive_slot(
            db,
            store,
            "user-1",
            created.submission_id,
            slot,
            slot,
            upload(jpeg_bytes()),
            {},
            None,
        )
    capture_intake.complete_submission(db, store, "user-1", created.submission_id)
    parent = db.query(CaptureJob).one()
    digest = db.query(CaptureAsset).filter(CaptureAsset.slot == "front_flat").one().sha256
    old_gate = UploadQualityGateEvidence(
        overall_score=10,
        passed=False,
        verdict="block",
        allowed=False,
        checked_at="2026-08-29T00:00:00Z",
        policy_version="upload_quality_gate_v2",
        issues=[dict(issue="blur", severity="severe", score=10)],
    )
    parent.state = "failed"
    parent.error_message = CaptureInputQualityError(
        [CaptureQualityIssue(slot="front_flat", sha256=digest, quality_gate=old_gate)]
    ).failure.model_dump_json()
    db.commit()

    monkeypatch.setattr(capture_retry, "inspect_capture_quality", lambda *_args, **_kwargs: {})
    monkeypatch.setenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", str(durable).lower())
    dispatches = []
    def dispatch(*args, **kwargs):
        dispatches.append((args, kwargs))
        return job_store.CaptureDispatchReceipt("enqueued", "1-0")
    monkeypatch.setattr(job_store, "dispatch_capture_job", dispatch)
    child = retry_capture_job(
        db,
        store,
        "user-1",
        parent.id,
        CaptureRetryRequest(recheck_current_quality=True),
    )

    assert child.job_id != parent.id
    child_row = db.query(CaptureJob).filter_by(id=child.job_id).one()
    # A retry is a new job with its own folder, so it starts its own attempt count (#172).
    from app.services import capture_attempt_record
    child_folder = capture_attempt_record.job_folder(child_row.manifest_object_key, child_row.id)
    assert child_folder is not None
    assert child_folder != capture_attempt_record.job_folder(parent.manifest_object_key, parent.id)
    retained = json.loads(store.read(child_row.manifest_object_key))
    assert retained["parent_job_id"] == parent.id
    assert retained["recovery_quality_recheck"] is True
    assert retained["recovery_acknowledgments"] == {}
    replay = retry_capture_job(db, store, "user-1", parent.id, CaptureRetryRequest(recheck_current_quality=True))
    assert replay.job_id == child.job_id
    assert len(dispatches) == 1
    if durable:
        from app.services.capture_execution import DURABLE_EXECUTION_PROTOCOL
        assert dispatches[0][1]["execution_protocol"] == DURABLE_EXECUTION_PROTOCOL
    db.add(CaptureAuditReview(
        submission_id=created.submission_id, user_id="user-1", job_id=child.job_id,
        version=1, state="in_review", title="Review", snapshot={},
        last_mutation_id="00000000-0000-0000-0000-000000000001",
        last_mutation_hash="0" * 64,
    ))
    db.commit()
    with pytest.raises(HTTPException) as reviewed:
        retry_capture_job(
            db, store, "user-1", parent.id,
            CaptureRetryRequest(recheck_current_quality=True),
        )
    assert reviewed.value.status_code == 409



def test_legacy_retry_cannot_bypass_durable_execution_recovery(monkeypatch):
    monkeypatch.setenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", "true")
    with pytest.raises(HTTPException) as exc:
        retry_capture_job(None, None, "user-1", "job", CaptureRetryRequest())
    assert exc.value.status_code == 409
