"""Removing a book from the audit queue, and putting it back (Robert, 14 Nov 2026).

"can you remove one of the werewolf by night #40 and Marvel Comics #15 from the queue? those are duplicates from
when we where testing." The only retire tool needed a completed audit, so a book never audited could not leave the
queue. The owner now removes a book they have not audited; it is marked retired (``retention_state`` "excluded", out
of the dataset), every photo and result kept, and an event records what it was so "Put back" restores exactly that.
A book retired any other way (an operator retiring a completed audit) is not put back by this.
"""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.types import JSON

import pytest
from fastapi import HTTPException

from app.models.db_models import (
    AuditEvent, AuditProposal, AuditSession, CaptureAsset, CaptureAuditReview, CaptureEvent, CaptureJob,
    CaptureSubmission, Collection, PremiumGradeRecord,
)
from app.services import capture_audit_queue as queue
from tests.test_capture_result import audit, book, store  # noqa: F401  (fixture and helpers)


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'queue.sqlite'}")
    monkeypatch.setattr(Collection.__table__.c.tags, "type", JSON())
    monkeypatch.setattr(Collection.__table__.c.cover_embedding, "type", JSON())
    for model in (CaptureSubmission, CaptureJob, CaptureAsset, CaptureAuditReview, AuditSession, AuditProposal,
                  AuditEvent, Collection, PremiumGradeRecord, CaptureEvent):
        model.__table__.create(engine)
    with sessionmaker(bind=engine)() as session:
        yield session


def ids(db, state="all", owner="owner"):
    return [item["submission_id"] for item in queue.list_queue(db, owner, state, None, 100)["items"]]


def test_a_book_never_audited_leaves_the_queue_and_comes_back_as_it_was(db):
    duplicate, _ = book(db)
    kept, _ = book(db)
    assert set(ids(db)) == {duplicate.id, kept.id}

    removed = queue.remove_from_queue(db, "owner", duplicate.id)
    assert removed == {"submission_id": duplicate.id, "removed": True}
    assert ids(db) == [kept.id] and ids(db, "waiting") == [kept.id]           # gone from the queue and its counts
    retired = queue.list_queue(db, "owner", "retired", None, 100)["items"]
    assert [(item["submission_id"], item["can_put_back"]) for item in retired] == [(duplicate.id, True)]
    db.refresh(duplicate)
    assert duplicate.retention_state == "excluded" and duplicate.dataset_use_allowed is False
    assert len(duplicate.assets) == 5                                          # every photo kept
    event = db.query(CaptureEvent).filter_by(submission_id=duplicate.id).one()
    assert event.event_type == "queue_removed" and event.payload["before"] == {
        "retention_state": "unreviewed", "dataset_use_allowed": False}

    assert queue.put_back_in_queue(db, "owner", duplicate.id) == {"submission_id": duplicate.id, "removed": False}
    db.refresh(duplicate)
    assert duplicate.retention_state == "unreviewed" and duplicate.dataset_use_allowed is False   # as it was
    assert set(ids(db)) == {duplicate.id, kept.id}
    assert [e.event_type for e in db.query(CaptureEvent).filter_by(submission_id=duplicate.id).order_by(CaptureEvent.sequence)] \
        == ["queue_removed", "queue_put_back"]
    queue.remove_from_queue(db, "owner", duplicate.id)                         # and it can be removed again
    assert ids(db) == [kept.id]


def test_a_book_with_its_audit_started_but_not_finished_can_be_removed(db, store):
    started, _ = book(db)
    audit(db, store, started, complete=False)
    queue.remove_from_queue(db, "owner", started.id)
    assert ids(db) == []


@pytest.mark.parametrize("job_state", ["failed", "dead_letter"])
def test_a_book_that_failed_grading_can_be_removed(db, job_state):
    failed, _ = book(db, job_state=job_state)
    queue.remove_from_queue(db, "owner", failed.id)
    assert ids(db) == []


def test_a_completed_audit_is_not_removed_here(db, store):
    done, _ = book(db)
    audit(db, store, done)
    with pytest.raises(HTTPException) as refused:
        queue.remove_from_queue(db, "owner", done.id)
    assert refused.value.status_code == 409
    assert ids(db) == [done.id]


@pytest.mark.parametrize("job_state", ["queued", "running", None])
def test_a_book_still_grading_or_uploading_is_not_removed(db, job_state):
    busy, _ = book(db, job_state=job_state)
    with pytest.raises(HTTPException) as refused:
        queue.remove_from_queue(db, "owner", busy.id)
    assert refused.value.status_code == 409


def test_only_the_owner_removes_or_puts_back(db):
    mine, _ = book(db)
    with pytest.raises(HTTPException) as foreign:
        queue.remove_from_queue(db, "someone-else", mine.id)
    assert foreign.value.status_code == 404
    queue.remove_from_queue(db, "owner", mine.id)
    with pytest.raises(HTTPException) as foreign_back:
        queue.put_back_in_queue(db, "someone-else", mine.id)
    assert foreign_back.value.status_code == 404


def test_removing_twice_or_putting_back_a_book_in_the_queue_is_refused(db):
    duplicate, _ = book(db)
    with pytest.raises(HTTPException) as not_removed:
        queue.put_back_in_queue(db, "owner", duplicate.id)
    assert not_removed.value.status_code == 409
    queue.remove_from_queue(db, "owner", duplicate.id)
    with pytest.raises(HTTPException) as twice:
        queue.remove_from_queue(db, "owner", duplicate.id)
    assert twice.value.status_code == 409


def test_a_book_retired_another_way_is_not_put_back_here(db):
    operator_retired, _ = book(db)
    operator_retired.retention_state, operator_retired.dataset_use_allowed = "excluded", False
    db.commit()
    assert [item["can_put_back"] for item in queue.list_queue(db, "owner", "retired", None, 100)["items"]] == [False]
    with pytest.raises(HTTPException) as refused:
        queue.put_back_in_queue(db, "owner", operator_retired.id)
    assert refused.value.status_code == 409
    db.refresh(operator_retired)
    assert operator_retired.retention_state == "excluded"
