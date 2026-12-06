import io
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, UploadFile
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.capture import CaptureRetakeBeginRequest, CaptureSubmissionCreate
from app.models.db_models import CaptureAsset, CaptureAuditReview, CaptureEvent, CaptureJob, CaptureSubmission
from app.services import capture_intake, capture_retake, job_store
from app.services.capture_object_store import LocalCaptureObjectStore
from app.services.capture_quality import CaptureInputQualityError, CaptureQualityIssue
from app.models.upload_quality import UploadQualityGateEvidence


TABLES = (
    CaptureSubmission.__table__, CaptureAuditReview.__table__, CaptureAsset.__table__,
    CaptureJob.__table__, CaptureEvent.__table__,
)


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'retake.db'}")
    for table in TABLES:
        table.create(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPTURE_MIN_FREE_BYTES", "0")
    return LocalCaptureObjectStore(tmp_path / "archive")


def jpeg(color):
    output = io.BytesIO()
    Image.new("RGB", (900, 1200), color).save(output, format="JPEG", quality=90)
    return output.getvalue()


def upload(content):
    return UploadFile(filename="capture.jpg", file=io.BytesIO(content))


async def failed_submission(db, store, monkeypatch):
    monkeypatch.setattr(
        job_store, "dispatch_capture_job",
        lambda *args, **kwargs: job_store.CaptureDispatchReceipt("enqueued", "1-0"),
    )
    created = capture_intake.create_submission(
        db, "owner", CaptureSubmissionCreate(client_submission_id="retake-source")
    )
    for slot, color in (("front_flat", "red"), ("back_flat", "blue")):
        await capture_intake.archive_slot(
            db, store, "owner", created.submission_id, slot, slot,
            upload(jpeg(color)), {}, None,
        )
    completed = capture_intake.complete_submission(db, store, "owner", created.submission_id)
    parent = db.query(CaptureJob).filter_by(id=completed.job_id).one()
    front = db.query(CaptureAsset).filter_by(slot="front_flat", state="current").one()
    parent.state = "failed"
    parent.error_message = json.dumps({
        "code": "input_quality", "message": "front flat: blur",
        "retryable": False, "can_acknowledge": False,
        "issues": [{
            "slot": "front_flat", "sha256": front.sha256,
            "quality_gate": {
                "overall_score": 1, "passed": False, "verdict": "block",
                "allowed": False, "checked_at": "2026-09-07T00:00:00Z",
                "policy_version": "gate-v-test",
                "issues": [{"issue": "blur", "severity": "severe", "score": 1}],
            },
        }],
    })
    submission = db.query(CaptureSubmission).one()
    submission.state = "failed"
    db.commit()
    return submission, parent, front


def current_issue(front):
    return SimpleNamespace(
        slot="front_flat", sha256=front.sha256,
        quality_gate=SimpleNamespace(
            verdict="block", policy_version="gate-v-test",
            failing_checks=[SimpleNamespace(issue="blur")],
        ),
    )


def blocking_evidence():
    return UploadQualityGateEvidence(
        overall_score=1, passed=False, verdict="block", allowed=False,
        policy_version="gate-v-test", checked_at="2026-09-07T00:00:00Z",
        issues=[{"issue": "blur", "severity": "severe", "score": 1}],
    )


@pytest.mark.asyncio
async def test_plan_is_read_only_begin_does_not_queue_and_upload_is_bounded(db, store, monkeypatch):
    submission, parent, front = await failed_submission(db, store, monkeypatch)
    monkeypatch.setattr(capture_retake, "get_upload_quality_gate", lambda: SimpleNamespace(policy_version="gate-v-test"))
    monkeypatch.setattr(capture_retake, "_current_issues", lambda *_: [current_issue(front)])

    before_events = db.query(CaptureEvent).count()
    preview = capture_retake.get_plan(db, store, "owner", submission.id, parent.id)
    assert preview.status == "available"
    assert preview.required_block_slots == ["front_flat"]
    assert preview.current_assets[0].download_url.startswith("/capture-submissions/")
    assert db.query(CaptureEvent).count() == before_events

    started = capture_retake.begin_plan(
        db, store, "owner", submission.id,
        CaptureRetakeBeginRequest(source_job_id=parent.id),
    )
    assert started.status == "started"
    assert started.selected_slots == ["front_flat"]
    assert db.query(CaptureJob).count() == 1

    with pytest.raises(HTTPException) as kept:
        await capture_intake.archive_slot(
            db, store, "owner", submission.id, "back_flat", "back-new",
            upload(jpeg("green")), {}, None, started.plan_id,
        )
    assert kept.value.status_code == 409
    with pytest.raises(HTTPException):
        await capture_intake.archive_slot(
            db, store, "owner", submission.id, "front_flat", "front-missing-plan",
            upload(jpeg("green")), {}, None,
        )
    with pytest.raises(HTTPException) as ordinary_complete:
        capture_intake.complete_submission(db, store, "owner", submission.id)
    assert ordinary_complete.value.status_code == 409


@pytest.mark.asyncio
async def test_complete_preserves_original_and_creates_one_child(db, store, monkeypatch):
    submission, parent, front = await failed_submission(db, store, monkeypatch)
    old_key, old_bytes = front.object_key, store.read(front.object_key)
    monkeypatch.setattr(capture_retake, "get_upload_quality_gate", lambda: SimpleNamespace(policy_version="gate-v-test"))
    monkeypatch.setattr(capture_retake, "_current_issues", lambda *_: [current_issue(front)] if db.query(CaptureAsset).filter_by(slot="front_flat", state="current").one().id == front.id else [])
    monkeypatch.setattr(capture_retake, "inspect_capture_quality", lambda *_: {})
    started = capture_retake.begin_plan(
        db, store, "owner", submission.id,
        CaptureRetakeBeginRequest(source_job_id=parent.id),
    )
    await capture_intake.archive_slot(
        db, store, "owner", submission.id, "front_flat", "front-retake-1",
        upload(jpeg("green")), {}, None, started.plan_id,
    )
    post_upload = capture_retake.get_plan(db, store, "owner", submission.id, parent.id)
    assert post_upload.plan_hash == started.plan_hash
    assert post_upload.selected_slots == ["front_flat"]
    assert capture_retake.pending_plans(db, store, "owner")[0].plan_id == started.plan_id
    replayed_begin = capture_retake.begin_plan(
        db, store, "owner", submission.id,
        CaptureRetakeBeginRequest(source_job_id=parent.id),
    )
    assert replayed_begin.plan_hash == started.plan_hash
    replacement = db.query(CaptureAsset).filter_by(slot="front_flat", state="current").one()
    warning = SimpleNamespace(
        slot="front_flat", sha256=replacement.sha256,
        quality_gate=SimpleNamespace(
            verdict="warn", policy_version="gate-v-test",
            failing_checks=[SimpleNamespace(issue="glare")],
        ),
    )
    monkeypatch.setattr(capture_retake, "_current_issues", lambda *_: [warning])
    with pytest.raises(HTTPException) as missing_ack:
        capture_retake.complete_plan(
            db, store, "owner", submission.id, started.plan_id, started.plan_hash, {},
        )
    assert missing_ack.value.status_code == 422
    result = capture_retake.complete_plan(
        db, store, "owner", submission.id, started.plan_id, started.plan_hash,
        {"front_flat": {"sha256": replacement.sha256, "policy_version": "gate-v-test"}},
    )
    # Model a crash after immutable manifest creation by removing the DB-side
    # child/event while retaining the object. The next completion must adopt
    # the exact retained manifest instead of regenerating its timestamp.
    db.query(CaptureEvent).filter_by(event_type=capture_retake.COMPLETED_EVENT).delete()
    db.query(CaptureJob).filter_by(id=result.job_id).delete()
    db.query(CaptureSubmission).one().state = "archived"
    db.commit()
    result = capture_retake.complete_plan(
        db, store, "owner", submission.id, started.plan_id, started.plan_hash,
        {"front_flat": {"sha256": replacement.sha256, "policy_version": "gate-v-test"}},
    )
    replay = capture_retake.complete_plan(
        db, store, "owner", submission.id, started.plan_id, started.plan_hash,
        {"front_flat": {"sha256": replacement.sha256, "policy_version": "gate-v-test"}},
    )
    assert result.job_id == replay.job_id
    assert db.query(CaptureJob).count() == 2
    assert store.read(old_key) == old_bytes
    child_row = db.query(CaptureJob).filter_by(id=result.job_id).one()
    # A retake's job has its own folder, so it starts its own attempt count (#172).
    from app.services import capture_attempt_record
    child_folder = capture_attempt_record.job_folder(child_row.manifest_object_key, child_row.id)
    assert child_folder is not None
    assert child_folder != capture_attempt_record.job_folder(parent.manifest_object_key, parent.id)
    child_manifest = json.loads(store.read(child_row.manifest_object_key))
    assert child_manifest["parent_job_id"] == parent.id
    assert child_manifest["retake_selected_slots"] == ["front_flat"]
    completed_view = capture_retake.get_plan(db, store, "owner", submission.id, parent.id)
    assert completed_view.status == "completed"
    assert completed_view.child_job_id == result.job_id
    with pytest.raises(HTTPException):
        capture_retake.begin_plan(
            db, store, "owner", submission.id,
            CaptureRetakeBeginRequest(source_job_id=parent.id),
        )

    child = db.query(CaptureJob).filter_by(id=result.job_id).one()
    child.dispatch_state = "pending"
    db.commit()
    repaired = capture_retake.complete_plan(
        db, store, "owner", submission.id, started.plan_id, started.plan_hash,
        {"front_flat": {"sha256": replacement.sha256, "policy_version": "gate-v-test"}},
    )
    assert repaired.job_id == child.id
    assert db.query(CaptureJob).filter_by(id=child.id).one().dispatch_state == "dispatched"

    child.state = "failed"
    child.error_message = parent.error_message
    db.query(CaptureSubmission).one().state = "failed"
    db.commit()
    monkeypatch.setattr(capture_retake, "_current_issues", lambda *_: [warning])
    next_preview = capture_retake.get_plan(db, store, "owner", submission.id, child.id)
    assert next_preview.plan_id != started.plan_id
    assert next_preview.status == "available"


@pytest.mark.asyncio
async def test_owner_and_stale_job_guards(db, store, monkeypatch):
    submission, parent, front = await failed_submission(db, store, monkeypatch)
    monkeypatch.setattr(capture_retake, "get_upload_quality_gate", lambda: SimpleNamespace(policy_version="gate-v-test"))
    monkeypatch.setattr(capture_retake, "_current_issues", lambda *_: [current_issue(front)])
    with pytest.raises(HTTPException) as foreign:
        capture_retake.get_plan(db, store, "foreign", submission.id, parent.id)
    assert foreign.value.status_code == 404
    with pytest.raises(HTTPException) as stale:
        capture_retake.get_plan(db, store, "owner", submission.id, "not-latest")
    assert stale.value.status_code == 409


@pytest.mark.asyncio
async def test_started_plan_quality_check_uses_current_replacement_manifest(db, store, monkeypatch):
    submission, parent, _front = await failed_submission(db, store, monkeypatch)
    monkeypatch.setattr(capture_retake, "get_upload_quality_gate", lambda: SimpleNamespace(policy_version="gate-v-test"))
    seen_asset_ids = []

    def inspect_current(manifest, _store):
        asset = next(item for item in manifest["assets"] if item["slot"] == "front_flat")
        seen_asset_ids.append(asset["asset_id"])
        raise CaptureInputQualityError([
            CaptureQualityIssue(
                slot="front_flat", sha256=asset["sha256"],
                quality_gate=blocking_evidence(),
            )
        ])

    monkeypatch.setattr(capture_retake, "inspect_capture_quality", inspect_current)
    started = capture_retake.begin_plan(
        db, store, "owner", submission.id,
        CaptureRetakeBeginRequest(source_job_id=parent.id),
    )
    await capture_intake.archive_slot(
        db, store, "owner", submission.id, "front_flat", "replacement-manifest-check",
        upload(jpeg("yellow")), {}, None, started.plan_id,
    )
    replacement = db.query(CaptureAsset).filter_by(slot="front_flat", state="current").one()
    current = capture_retake.get_plan(db, store, "owner", submission.id, parent.id)
    assert current.issues[0].asset_id == replacement.id
    assert seen_asset_ids[-1] == replacement.id


@pytest.mark.asyncio
async def test_completion_rejects_missing_retained_slot(db, store, monkeypatch):
    submission, parent, front = await failed_submission(db, store, monkeypatch)
    monkeypatch.setattr(capture_retake, "get_upload_quality_gate", lambda: SimpleNamespace(policy_version="gate-v-test"))
    monkeypatch.setattr(capture_retake, "_current_issues", lambda *_: [current_issue(front)] if db.query(CaptureAsset).filter_by(slot="front_flat", state="current").one().id == front.id else [])
    started = capture_retake.begin_plan(
        db, store, "owner", submission.id,
        CaptureRetakeBeginRequest(source_job_id=parent.id),
    )
    await capture_intake.archive_slot(
        db, store, "owner", submission.id, "front_flat", "front-for-missing-kept",
        upload(jpeg("purple")), {}, None, started.plan_id,
    )
    db.query(CaptureAsset).filter_by(slot="back_flat", state="current").one().state = "superseded"
    db.commit()
    with pytest.raises(HTTPException) as rejected:
        capture_retake.complete_plan(
            db, store, "owner", submission.id, started.plan_id, started.plan_hash, {},
        )
    assert rejected.value.status_code == 409
    assert rejected.value.detail["code"] == "retake_asset_set_changed"


@pytest.mark.asyncio
async def test_upload_revalidates_submission_after_await_with_fresh_db_state(db, store):
    created = capture_intake.create_submission(
        db, "owner", CaptureSubmissionCreate(client_submission_id="upload-race")
    )
    content = jpeg("orange")

    class StateChangingUpload:
        def __init__(self):
            self.sent = False

        async def read(self, _size):
            if self.sent:
                return b""
            self.sent = True
            other = sessionmaker(bind=db.get_bind())()
            try:
                other.query(CaptureSubmission).filter_by(id=created.submission_id).update(
                    {"state": "queued"}
                )
                other.commit()
            finally:
                other.close()
            return content

        async def close(self):
            return None

    with pytest.raises(HTTPException) as rejected:
        await capture_intake.archive_slot(
            db, store, "owner", created.submission_id, "front_flat", "racing-asset",
            StateChangingUpload(), {}, None,
        )
    assert rejected.value.status_code == 409
    assert db.query(CaptureAsset).count() == 0


def test_client_cannot_forge_retake_plan_event(db):
    created = capture_intake.create_submission(
        db, "owner", CaptureSubmissionCreate(client_submission_id="forge")
    )
    from app.models.capture import CaptureEventBatch, CaptureEventInput
    with pytest.raises(HTTPException) as rejected:
        capture_intake.append_events(db, "owner", created.submission_id, CaptureEventBatch(events=[
            CaptureEventInput(event_id="fake", sequence=0, event_type=capture_retake.PLAN_EVENT, payload={})
        ]))
    assert rejected.value.status_code == 422
    with pytest.raises(HTTPException):
        capture_intake.append_events(db, "owner", created.submission_id, CaptureEventBatch(events=[
            CaptureEventInput(event_id="retake-plan:fake", sequence=1, event_type="generic", payload={})
        ]))
