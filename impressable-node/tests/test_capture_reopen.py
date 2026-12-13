"""Reopening a locked audit (Robert, 13 Nov 2026: re-read #62 and #70 with edge wear, counted ticks and zoom).

The owner reopens their own completed audit; every answer stays for them to change. The locked grade stops being
shown: it goes back to a draft stamped ``reopened_at`` (the table allows draft, confirmed, superseded only), and
locking again builds the next revision from it, so the history reads draft -> locked -> reopened -> locked again.
"""

from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.models.capture_audit import CaptureAuditSave
from app.models.db_models import Collection, CaptureAuditReview, PremiumGradeRecord
from app.services import capture_audit_queue as queue
from app.services import capture_result
from app.services.collection_changes import feed_item
from app.services.collection_export import items
from app.services.market_values import bracket
from app.services.postgres_collection_adapter import PostgresCollectionService
from tests.test_capture_result import audit, book, db, lock, store  # noqa: F401  (fixtures and helpers)


def records(db, submission):
    return db.query(PremiumGradeRecord).filter_by(submission_id=submission.id).order_by(PremiumGradeRecord.version).all()


def test_reopening_retires_the_grade_and_its_value_in_the_same_collection_change(db, store):
    submission, _ = book(db)
    audit(db, store, submission)
    grade = float(lock(db, store, submission)["grade"])
    item = db.query(Collection).one()
    item.notes, item.purchase_price = "Kept", 40
    item.grade_confidence, item.fmv_value = .85, 220
    db.commit()
    cursor, copy_id = item.change_seq, item.id
    assert bracket({str(grade): 22000}, item.grade)
    queue.reopen_review(db, "owner", submission.id)
    db.expire_all()
    item = db.query(Collection).one()
    assert item.id == copy_id and item.change_seq > cursor
    assert (item.notes, item.purchase_price) == ("Kept", 40)
    assert item.grade is item.grade_source is item.grade_confidence is item.fmv_value is None
    assert not bracket({str(grade): 22000}, item.grade)
    assert "locked_grade_record_id" not in item.extra_data and "grade_locked_at" not in item.extra_data
    assert items(db, "owner")[0]["grade"] is None
    for row in (feed_item(item), PostgresCollectionService()._db_to_model(item).to_dict()):
        assert row["grade"] is None and row["previous_grade"] == grade


def test_reopen_cannot_withdraw_a_different_owners_collection_grade(db, store):
    submission, _ = book(db)
    audit(db, store, submission)
    first = lock(db, store, submission)
    item = db.query(Collection).one()
    item.user_id = "other"
    db.commit()
    queue.reopen_review(db, "owner", submission.id)
    assert str(db.query(Collection).one().grade) == first["grade"]


def test_a_locked_audit_reopens_with_its_answers_and_locks_again_as_the_next_revision(db, store):
    submission, _job = book(db)
    audit(db, store, submission)
    first = lock(db, store, submission)
    assert first["state"] == "ready"
    locked = records(db, submission)[-1]
    before = queue.read_review(db, store, "owner", submission.id)

    reopened = queue.reopen_review(db, "owner", submission.id)
    assert reopened["state"] == "in_review" and reopened["version"] == before["version"] + 1
    assert reopened["cases"] == before["cases"]                                  # every answer kept
    assert capture_result.read_result(db, "owner", submission.id)["state"] == "needs_audit"
    db.refresh(locked)
    assert locked.status == "draft" and locked.telemetry_snapshot["reopened_at"]   # kept, shown to nobody

    # The owner changes an answer and completes again: the corner goes from Major to Minor.
    review = queue.read_review(db, store, "owner", submission.id)
    body = CaptureAuditSave.model_validate({
        "version": review["version"], "job_id": review["job_id"], "mutation_id": str(uuid4()), "cases": review["cases"],
        "selected_case_id": review["selected_case_id"], "state": "completed"})
    corner = next(p for case in body.cases for p in case.proposals if p.proposal_id == "corner")
    corner.severity_band = 2
    queue.save_review(db, store, "owner", submission.id, body)

    assert db.query(Collection).one().grade is None  # the new answers still need a lock
    again = lock(db, store, submission)
    assert again["state"] == "ready"
    history = records(db, submission)
    assert [r.status for r in history] == ["superseded", "superseded", "confirmed"]
    assert history[-1].previous_version_id == locked.id and history[-1].version == locked.version + 1
    assert float(again["grade"]) > float(first["grade"])                         # a lighter corner, a better grade
    item = db.query(Collection).filter_by(id=history[-1].collection_item_id).one()
    assert str(item.grade) == again["grade"] and item.extra_data["locked_grade_record_id"] == history[-1].id
    assert feed_item(item).get("previous_grade") is None
    assert item.extra_data["audit_review_version"] == db.query(CaptureAuditReview).one().version


def test_a_completed_audit_not_yet_locked_reopens_without_touching_a_grade(db, store):
    submission, _job = book(db)
    audit(db, store, submission)
    assert queue.reopen_review(db, "owner", submission.id)["state"] == "in_review"
    assert [r.status for r in records(db, submission)] == ["draft"]


def test_only_a_completed_audit_of_ones_own_book_reopens(db, store):
    submission, _job = book(db)
    audit(db, store, submission, complete=False)
    with pytest.raises(HTTPException) as unfinished:
        queue.reopen_review(db, "owner", submission.id)
    assert unfinished.value.status_code == 409
    audit_done, _ = book(db)
    audit(db, store, audit_done)
    with pytest.raises(HTTPException) as foreign:
        queue.reopen_review(db, "someone-else", audit_done.id)
    assert foreign.value.status_code == 404
    record = db.query(CaptureAuditReview).filter_by(submission_id=audit_done.id).one()
    assert record.state == "completed"


def test_reopening_twice_is_refused_until_it_is_completed_again(db, store):
    submission, _job = book(db)
    audit(db, store, submission)
    lock(db, store, submission)
    queue.reopen_review(db, "owner", submission.id)
    with pytest.raises(HTTPException) as again:
        queue.reopen_review(db, "owner", submission.id)
    assert again.value.status_code == 409
