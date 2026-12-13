"""Grade again: the owner re-grades a finished book they have not audited (Robert, 14 Nov 2026).

"after that we can rerun any or all of these comics through the new pipeline"; he chose the eight books with no
answers yet. A retry only follows a failed job, so a finished book could not be graded again. A re-grade is one new
job from the retained originals (the parent's manifest and photos untouched). The book's draft grade is retired
first: the ingester reuses a submission's draft record (verification finding "draft-record reuse"), so
without that the new result would sit under the old draft and the result and the lock would read the old grading.
Refused for a book whose audit is completed or has answers, one still grading, retired, or another owner's.
"""

import hashlib
import json

import pytest
from fastapi import HTTPException
from sqlalchemy import JSON

from app.models.db_models import CaptureAuditReview, CaptureEvent, CaptureJob, CaptureSubmission, Collection, PremiumGradeRecord
from app.models.premium import PremiumGradeResult
from app.services import capture_intake, job_store
from app.services.capture_result_ingester import ingest_capture_result
from app.services.capture_retry import regrade_capture_job
from tests.test_capture_retry import create, db, jpeg_bytes, store, upload  # noqa: F401  (fixtures and helpers)


async def graded_book(db, store, monkeypatch, grade="4.0", client_id="regrade-1"):
    """A submission whose first job finished with ``grade``: its job, and the draft record the ingester made."""
    monkeypatch.setattr(job_store, "enqueue_capture_job", lambda *args: "enqueued")
    created = create(db, client_id=client_id)
    for slot in ("front_flat", "back_flat"):
        await capture_intake.archive_slot(db, store, "user-1", created.submission_id, slot, slot, upload(jpeg_bytes()), {}, None)
    first = capture_intake.complete_submission(db, store, "user-1", created.submission_id)
    finish(db, store, first.job_id, grade)
    return created.submission_id, db.query(CaptureJob).filter_by(id=first.job_id).one()


def finish(db, store, job_id, grade):
    body = json.dumps(PremiumGradeResult(comic_id="regrade-comic", current_grade=grade, potential_grade=grade,
                                         grade_confidence=0.9).model_dump(mode="json"), sort_keys=True).encode()
    digest = hashlib.sha256(body).hexdigest()
    handle, path = store.staging_file()
    with handle:
        handle.write(body)
    key = f"results/{job_id}.json"
    store.put_immutable(path, key, digest, len(body), "application/json")
    path.unlink()
    assert ingest_capture_result(db, store, job_id, key, digest, attempt_count=1)


def drafts(db, sid):
    return db.query(PremiumGradeRecord).filter_by(submission_id=sid).order_by(PremiumGradeRecord.created_at).all()


@pytest.mark.asyncio
async def test_a_finished_book_is_graded_again_as_one_new_job_and_its_new_result_is_the_draft(db, store, monkeypatch):
    sid, parent = await graded_book(db, store, monkeypatch, grade="4.0")
    parent_manifest = store.read(parent.manifest_object_key)
    [first_draft] = drafts(db, sid)
    assert first_draft.status == "draft" and str(first_draft.current_grade) == "4.0"
    child = regrade_capture_job(db, store, "user-1", sid)
    again = regrade_capture_job(db, store, "user-1", sid)                        # a repeated request: the same job
    assert child.job_id == again.job_id != parent.id and child.state == "queued"
    assert db.query(CaptureJob).count() == 2
    assert db.query(CaptureJob).filter_by(id=child.job_id).one().dispatch_state != "pending"     # handed to the worker
    db.refresh(parent)
    assert parent.state == "complete" and store.read(parent.manifest_object_key) == parent_manifest   # untouched
    manifest = json.loads(store.read(db.query(CaptureJob).filter_by(id=child.job_id).one().manifest_object_key))
    assert manifest["parent_job_id"] == parent.id and manifest["regrade_requested_by"] == "user-1"
    assert manifest["assets"] == json.loads(parent_manifest)["assets"]          # the same retained originals
    assert db.query(CaptureSubmission).one().state == "queued"
    db.refresh(first_draft)
    assert first_draft.status == "superseded"                                  # retired before the new result lands

    finish(db, store, child.job_id, "6.5")
    current = [r for r in drafts(db, sid) if r.status == "draft"]
    assert len(current) == 1 and current[0].id != first_draft.id and str(current[0].current_grade) == "6.5"
    assert db.query(CaptureSubmission).one().state == "audit_ready"


@pytest.mark.asyncio
async def test_a_book_with_an_audit_started_but_no_answers_is_graded_again(db, store, monkeypatch):
    sid, parent = await graded_book(db, store, monkeypatch)
    db.add(CaptureAuditReview(submission_id=sid, user_id="user-1", job_id=parent.id, version=1, state="in_review",
                              snapshot={"cases": [], "reviewed": 0, "total": 4}, last_mutation_id="m", last_mutation_hash="h"))
    db.commit()
    assert regrade_capture_job(db, store, "user-1", sid).state == "queued"


@pytest.mark.asyncio
@pytest.mark.parametrize("state,reviewed", [("completed", 4), ("in_review", 1)])
async def test_a_book_with_audit_answers_is_not_graded_again(db, store, monkeypatch, state, reviewed):
    sid, parent = await graded_book(db, store, monkeypatch)
    db.add(CaptureAuditReview(submission_id=sid, user_id="user-1", job_id=parent.id, version=1, state=state,
                              snapshot={"cases": [], "reviewed": reviewed, "total": 4}, last_mutation_id="m", last_mutation_hash="h"))
    db.commit()
    with pytest.raises(HTTPException) as refused:
        regrade_capture_job(db, store, "user-1", sid)
    assert refused.value.status_code == 409
    assert db.query(CaptureJob).count() == 1 and drafts(db, sid)[0].status == "draft"


@pytest.mark.asyncio
async def test_another_owners_book_or_a_retired_one_is_not_graded_again(db, store, monkeypatch):
    sid, _ = await graded_book(db, store, monkeypatch)
    with pytest.raises(HTTPException) as foreign:
        regrade_capture_job(db, store, "someone-else", sid)
    assert foreign.value.status_code == 404
    submission = db.query(CaptureSubmission).filter_by(id=sid).one()
    submission.retention_state = "excluded"
    db.commit()
    with pytest.raises(HTTPException) as retired:
        regrade_capture_job(db, store, "user-1", sid)
    assert retired.value.status_code == 409
    assert db.query(CaptureJob).count() == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("child_state", ["queued", "running"])
async def test_asking_again_while_it_grades_replays_the_same_job_and_a_finished_one_can_be_graded_again(
    db, store, monkeypatch, child_state,
):
    sid, _ = await graded_book(db, store, monkeypatch)
    first = regrade_capture_job(db, store, "user-1", sid)
    child = db.query(CaptureJob).filter_by(id=first.job_id).one()
    child.state = child_state
    db.commit()
    assert regrade_capture_job(db, store, "user-1", sid).job_id == first.job_id      # no second paid run
    assert db.query(CaptureJob).count() == 2
    child.state = "queued"
    db.commit()
    finish(db, store, first.job_id, "6.0")
    third = regrade_capture_job(db, store, "user-1", sid)                       # from the newest finished grading
    assert third.job_id not in {first.job_id} and db.query(CaptureJob).count() == 3
    assert [r.status for r in drafts(db, sid)] == ["superseded", "superseded"]


@pytest.mark.asyncio
async def test_a_book_whose_grading_failed_uses_retry_not_grade_again(db, store, monkeypatch):
    sid, parent = await graded_book(db, store, monkeypatch)
    parent.state = "failed"
    db.commit()
    with pytest.raises(HTTPException) as refused:
        regrade_capture_job(db, store, "user-1", sid)
    assert refused.value.status_code == 409


@pytest.mark.asyncio
async def test_a_finished_audit_is_graded_again_only_when_its_owner_asks_to_replace_it(db, store, monkeypatch):
    sid, parent = await graded_book(db, store, monkeypatch)
    monkeypatch.setattr(Collection.__table__.c.cover_embedding, "type", JSON())
    Collection.__table__.create(db.get_bind(), checkfirst=True)
    db.add(Collection(job_id=parent.id, user_id="user-1", title="Replaced", grade=4, grade_source="ai_premium",
                      extra_data={"capture_submission_id": sid}))
    db.add(CaptureAuditReview(submission_id=sid, user_id="user-1", job_id=parent.id, version=3, state="completed",
                              snapshot={"cases": [], "reviewed": 1, "total": 1}, last_mutation_id="m", last_mutation_hash="h"))
    db.query(CaptureSubmission).filter_by(id=sid).one().retention_state = "audited"
    db.commit()
    with pytest.raises(HTTPException) as refused:
        regrade_capture_job(db, store, "user-1", sid)                            # not without asking
    assert refused.value.status_code == 409 and db.query(CaptureJob).count() == 1
    child = regrade_capture_job(db, store, "user-1", sid, replace_audit=True)
    assert child.state == "queued" and db.query(CaptureJob).count() == 2
    assert db.query(Collection).one().grade is None
    event = db.query(CaptureEvent).filter_by(submission_id=sid, event_type="audit_replaced").one()
    assert event.payload["child_job_id"] == child.job_id and event.payload["review"]["version"] == 3
    assert db.query(CaptureSubmission).filter_by(id=sid).one().retention_state == "unreviewed"
    assert drafts(db, sid)[0].status == "superseded"
    again = regrade_capture_job(db, store, "user-1", sid, replace_audit=True)   # a repeated request: the same job
    assert again.job_id == child.job_id and db.query(CaptureEvent).filter_by(event_type="audit_replaced").count() == 1
