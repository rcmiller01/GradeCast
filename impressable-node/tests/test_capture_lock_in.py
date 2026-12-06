"""Locking in a finished grade (Robert, 14 Nov 2026).

"rather than the 'view in collection' button can we 'lock it in', that locks in the grade and can still send it to
the collection. it should remove it from the completed list, maybe to history just to track it."

Completing an audit already puts the book in the collection, and opening the result locks the audit into a grade.
Locking it in is the owner saying they are done with the book: it leaves the queue's Completed list (state
"locked_in"), stays in History and the collection with its grade, and is recorded as an event naming the audit
version. Reopening the audit bumps that version, so a reopened book is back in the queue and is locked in again only
by asking again. Refused before the audit has a grade, for a retired book, and for another owner's book.
"""

import pytest
from fastapi import HTTPException

from app.models.db_models import CaptureEvent, Collection
from app.services import capture_audit_queue as queue
from app.services import capture_result
from tests.test_capture_result import audit, book, db, lock, store  # noqa: F401  (fixtures and helpers)


def states(db, state="all"):
    listing = queue.list_queue(db, "owner", state, None, 100)
    return {item["submission_id"]: item["state"] for item in listing["items"]}, listing["counts"]


def test_a_graded_book_locked_in_leaves_completed_and_stays_in_history_and_the_collection(db, store):
    done, _ = book(db)
    audit(db, store, done)
    graded = lock(db, store, done)
    other, _ = book(db)
    audit(db, store, other)
    lock(db, store, other)
    assert graded["locked_in"] is False

    answer = queue.lock_in(db, "owner", done.id)
    again = queue.lock_in(db, "owner", done.id)                                  # asking twice is harmless
    assert answer == again and answer["submission_id"] == done.id and answer["locked_in"] is True
    assert db.query(CaptureEvent).filter_by(submission_id=done.id, event_type="queue_locked_in").count() == 1

    completed, counts = states(db, "completed")
    assert list(completed) == [other.id] and counts["completed"] == 1 and counts["locked_in"] == 1
    everything, _ = states(db, "all")                                            # History
    assert everything == {done.id: "locked_in", other.id: "completed"}
    assert states(db, "waiting")[0] == {}
    row = next(i for i in queue.list_queue(db, "owner", "all", None, 100)["items"] if i["submission_id"] == done.id)
    assert row["grade"] == graded["grade"]
    item = db.query(Collection).filter_by(user_id="owner").filter(Collection.extra_data["capture_submission_id"].as_string() == done.id).one()
    assert str(item.grade) == graded["grade"]                                    # still in the collection
    result = capture_result.read_result(db, "owner", done.id)
    assert result["state"] == "ready" and result["locked_in"] is True and result["grade"] == graded["grade"]


def test_reopening_a_locked_in_book_puts_it_back_in_the_queue(db, store):
    done, _ = book(db)
    audit(db, store, done)
    lock(db, store, done)
    queue.lock_in(db, "owner", done.id)
    queue.reopen_review(db, "owner", done.id)
    assert states(db, "all")[0] == {done.id: "in_review"}
    with pytest.raises(HTTPException) as refused:
        queue.lock_in(db, "owner", done.id)                                      # no grade until it is completed again
    assert refused.value.status_code == 409


def test_only_a_graded_book_of_ones_own_can_be_locked_in(db, store):
    audited, _ = book(db)
    audit(db, store, audited)                                                    # complete, but no grade yet
    with pytest.raises(HTTPException) as ungraded:
        queue.lock_in(db, "owner", audited.id)
    assert ungraded.value.status_code == 409
    lock(db, store, audited)
    with pytest.raises(HTTPException) as foreign:
        queue.lock_in(db, "someone-else", audited.id)
    assert foreign.value.status_code == 404
    audited.retention_state = "excluded"
    db.commit()
    with pytest.raises(HTTPException) as retired:
        queue.lock_in(db, "owner", audited.id)
    assert retired.value.status_code == 409
    assert db.query(CaptureEvent).filter_by(event_type="queue_locked_in").count() == 0
