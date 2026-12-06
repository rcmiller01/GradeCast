"""Grading a finished-audit book again, its answers set aside (Robert, 14 Nov 2026: "Yes, those two").

Marvel Age #116 and Thunder Strike #4 were graded by the September pipeline, which found 3 boxes and 1; their audits
were finished. Grade again refused a finished audit so it could not wipe out real work. Now the owner may ask for it
with ``replace_audit``: the finished audit is set aside, never deleted. Its answers are copied into an
``audit_replaced`` event and its training rows (audit sessions, proposals, events) stay where they are, marked
archived. The new grading's audit gets audit ids of its own, so completing it cannot collide with the old rows (the
promotion refuses a proposal that vanished without a deletion event). Refused for a book whose audit is locked into a
grade or locked in.
"""

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.models.db_models import AuditProposal, AuditSession, CaptureEvent, CaptureJob, CaptureSubmission
from app.services import capture_audit_queue as queue
from tests.test_capture_result import audit, book, db, lock, store  # noqa: F401  (fixtures and helpers)


def new_grading(db, submission):
    """What the worker and ingester leave after Grade again: a newer complete job (same fake result)."""
    child = CaptureJob(id=str(uuid4()), user_id="owner", submission_id=submission.id, state="complete",
                       manifest_object_key=f"{submission.id}/child-manifest", result_object_key=f"{submission.id}/child-result",
                       created_at=datetime(2026, 11, 14, tzinfo=timezone.utc))
    db.add(child)
    db.commit()
    return child


def test_a_finished_audit_is_set_aside_and_the_new_grading_is_audited_and_locked_on_its_own_ids(db, store):
    submission, first = book(db)
    audit(db, store, submission)
    old_sessions = {s.audit_session_id for s in db.query(AuditSession).filter_by(submission_id=submission.id)}
    old_proposals = db.query(AuditProposal).filter(AuditProposal.audit_session_id.in_(old_sessions)).count()
    assert len(old_sessions) == 5 and old_proposals > 0

    child = new_grading(db, submission)
    queue.set_aside_audit(db, "owner", submission.id, child_job_id=child.id)
    db.commit()
    event = db.query(CaptureEvent).filter_by(submission_id=submission.id, event_type="audit_replaced").one()
    assert event.payload["job_id"] == first.id and event.payload["child_job_id"] == child.id
    assert event.payload["review"]["state"] == "completed" and len(event.payload["review"]["snapshot"]["cases"]) == 5
    archived = db.query(AuditSession).filter(AuditSession.audit_session_id.in_(old_sessions)).all()
    assert {s.status for s in archived} == {"archived"}                                  # kept, out of truth
    assert db.query(AuditProposal).filter(AuditProposal.audit_session_id.in_(old_sessions)).count() == old_proposals
    db.refresh(submission)
    assert submission.retention_state == "unreviewed"

    fresh = queue.read_review(db, store, "owner", submission.id)
    assert fresh["job_id"] == child.id and fresh["state"] == "ready"
    new_ids = {case["id"] for case in fresh["cases"]}
    assert len(new_ids) == 5 and not new_ids & old_sessions                               # ids of its own
    assert set(fresh["cover_outlines"]) <= new_ids
    def fresh_event_ids(body, front, back):        # a browser gives every answer a new event id
        front.audit_log[-1].event_id = front.audit_log[-1].client_event_id = f"again-{uuid4()}"
    audit(db, store, submission, extra=fresh_event_ids)                                   # completes: no collision
    result = lock(db, store, submission)
    assert result["state"] == "ready" and result["grade"]
    assert {s.status for s in db.query(AuditSession).filter(AuditSession.audit_session_id.in_(old_sessions))} == {"archived"}
    assert {s.status for s in db.query(AuditSession).filter(AuditSession.audit_session_id.in_(new_ids))} == {"complete"}


def test_a_locked_grade_or_a_locked_in_book_is_not_set_aside(db, store):
    submission, _ = book(db)
    audit(db, store, submission)
    lock(db, store, submission)
    with pytest.raises(HTTPException) as refused:
        queue.set_aside_audit(db, "owner", submission.id, child_job_id="x")
    assert refused.value.status_code == 409
    assert db.query(CaptureEvent).filter_by(event_type="audit_replaced").count() == 0
    assert db.query(CaptureSubmission).one().retention_state == "audited"
