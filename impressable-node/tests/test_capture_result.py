"""The result a tester ends on after uploading a book and finishing the audit (alpha plan M2.1).

Synthetic data only. The spec is docs/PLAN_20261029_v1_result_screen_spec.md, section 2: the locked
grade, the AI grade before the audit, counts of what the tester changed, the defect list as audited
with rejected rows still listed, the "not checked" notice and the by-eye checklist. No price, no
pressing advice and no confidence figure.
"""
import asyncio
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import JSON, create_engine
from sqlalchemy.orm import sessionmaker

from app.models.audit import AuditEventCreate, AuditProposalUpsert, AuditRejectionReason, AuditStatus
from app.models.capture_audit import CaptureAuditSave
from app.models.db_models import (
    AuditEvent,
    AuditProposal,
    AuditSession,
    CaptureAsset,
    CaptureEvent,
    CaptureAuditReview,
    CaptureJob,
    CaptureSubmission,
    Collection,
    PremiumGradeRecord,
)
from app.models.premium import DefectEvidence, PremiumGradeResult, ViewEvidence
from app.services import capture_audit_queue as queue
from app.services import capture_result

VIEWS = ("front_flat", "back_flat", "front_angled", "back_angled", "centerfold")


def ai_result():
    """What the worker delivered: three proposed defects and an AI grade of 8.5."""
    return PremiumGradeResult(
        comic_id="bulk:synthetic", current_grade="8.5", potential_grade="9.0", grade_confidence=.9,
        views=[ViewEvidence(view=view, image_width=900, image_height=1200) for view in VIEWS],
        defects=[
            DefectEvidence(id="corner", defect_type="corner_wear", class_id=1, view="front_flat", bbox=[760, 40, 110, 120], confidence=.8),
            DefectEvidence(id="tear", defect_type="tear_chip", class_id=3, view="front_flat", bbox=[40, 600, 60, 80], confidence=.7),
            DefectEvidence(id="crease", defect_type="crease_bend", class_id=2, view="back_flat", bbox=[300, 500, 200, 60], confidence=.9),
        ])


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'result.sqlite'}")
    monkeypatch.setattr(Collection.__table__.c.tags, "type", JSON())
    monkeypatch.setattr(Collection.__table__.c.cover_embedding, "type", JSON())
    for model in (CaptureSubmission, CaptureJob, CaptureAsset, CaptureAuditReview, AuditSession, AuditProposal,
                  AuditEvent, Collection, PremiumGradeRecord, CaptureEvent):
        model.__table__.create(engine)
    with sessionmaker(bind=engine)() as session:
        yield session


@pytest.fixture
def store():
    return SimpleNamespace(read=lambda _key: ai_result().model_dump_json().encode())


def book(db, owner="owner", job_state="complete"):
    """A five-view submission with its latest job, and the draft grade record the ingester makes for a result."""
    sid = str(uuid4())
    submission = CaptureSubmission(id=sid, user_id=owner, client_submission_id=f"test-{sid[:8]}",
                                   state="audit_ready" if job_state == "complete" else "queued" if job_state else "draft",
                                   created_at=datetime(2026, 11, 11))
    db.add(submission)
    job = None
    if job_state:
        job = CaptureJob(id=str(uuid4()), user_id=owner, submission_id=sid, state=job_state, manifest_object_key=f"{sid}/manifest",
                         result_object_key=f"{sid}/result" if job_state == "complete" else None, created_at=submission.created_at)
        db.add(job)
    for slot in VIEWS:
        db.add(CaptureAsset(id=str(uuid4()), submission_id=sid, user_id=owner, slot=slot, revision=1, client_asset_id=f"{sid}-{slot}",
                            object_key=f"{sid}/{slot}", sha256="0" * 64, byte_size=1, mime_type="image/jpeg", raw_width=900, raw_height=1200))
    if job_state == "complete":
        result = ai_result()
        db.add(PremiumGradeRecord(user_id=owner, comic_id=result.comic_id, submission_id=sid, status="draft",
                                  grade_result=result.model_dump(mode="json"), current_grade=Decimal("8.5"), potential_grade=Decimal("9.0"),
                                  grade_confidence=Decimal("0.9"), model_versions={}, policy_version="premium_v1"))
    db.commit()
    return submission, job


def audit(db, store, submission, *, owner="owner", extra=None, complete=True):
    """The tester's audit: keep the corner at a higher severity, reject the tear as artwork, keep the crease,
    and draw one missed stain. ``extra`` may change the save before it is sent."""
    review = queue.read_review(db, store, owner, submission.id)
    body = CaptureAuditSave.model_validate({
        "version": review["version"], "job_id": review["job_id"], "mutation_id": str(uuid4()), "cases": review["cases"],
        "selected_case_id": review["cases"][-1]["id"], "state": "completed" if complete else "in_review"})
    front, back = body.cases[0], body.cases[1]
    by_id = {p.proposal_id: p for case in body.cases for p in case.proposals}
    by_id["corner"].status, by_id["corner"].severity_band = AuditStatus.ACCEPTED, 4
    by_id["tear"].status, by_id["tear"].rejection_reason = AuditStatus.REJECTED, AuditRejectionReason.ARTWORK
    by_id["crease"].status = AuditStatus.ACCEPTED
    front.proposals.append(AuditProposalUpsert(id="missed-stain", family="stain", originalFamily="stain", bbox=[400, 700, 520, 820],
                                               status="accepted", severityBand=3, source="manual"))
    front.audit_log.append(AuditEventCreate(
        event_id=f"add-stain-{submission.id}", client_event_id=f"add-stain-{submission.id}", reviewer_id=owner, online_state="online",
        display={"action": "Draw box", "details": "Synthetic stain"}, audit_session_id=front.audit_session_id,
        proposal_id="missed-stain", view=front.view, event_type="box_added", created_at_client=datetime.now(),
        source_models=front.source_models, before={"proposal_exists": False},
        after={"bbox": [400, 700, 520, 820], "family": "stain", "status": "accepted", "severity_band": 3}))
    if extra:
        extra(body, front, back)
    return queue.save_review(db, store, owner, submission.id, body)


def lock(db, store, submission, owner="owner"):
    return asyncio.run(capture_result.lock_result(db, store, owner, submission.id))


def row(result, defect_id):
    return next(item for item in result["defects"] if item["id"] == defect_id)


# --- before there is a grade ------------------------------------------------------------------

@pytest.mark.parametrize("job_state,expected", [(None, "uploading"), ("queued", "processing"), ("running", "processing"),
                                                ("failed", "failed"), ("dead_letter", "failed")])
def test_before_the_job_finishes_the_result_says_where_the_book_is(db, job_state, expected):
    submission, _job = book(db, job_state=job_state)
    result = capture_result.read_result(db, "owner", submission.id)
    assert result["state"] == expected and result["submission_id"] == submission.id
    assert "grade" not in result and "defects" not in result


def test_a_finished_job_needs_the_audit_before_it_has_a_grade(db, store):
    submission, job = book(db)
    result = capture_result.read_result(db, "owner", submission.id)
    assert result["state"] == "needs_audit" and result["job_id"] == job.id
    assert "grade" not in result and "ai_grade" not in result      # no number before the tester has looked

    audit(db, store, submission, complete=False)
    assert capture_result.read_result(db, "owner", submission.id)["state"] == "needs_audit"


def test_a_finished_jobs_status_carries_no_grade_before_the_audit(db, store, monkeypatch):
    """The phone polls GET /capture-submissions/jobs/{id} while a comic is assessed. Once the job is done
    the status says the comic is ready for its audit and carries no AI grade: decision 14 (12 Nov) hid the
    grade before the audit, and decision 16 (13 Nov) applies it to Android. The grade comes from /result."""
    import json
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from app.api import routes_capture

    submission, job = book(db)
    app = FastAPI()
    app.include_router(routes_capture.router)
    app.dependency_overrides[routes_capture.get_db] = lambda: db
    app.dependency_overrides[routes_capture.get_current_user] = lambda: {"user_id": "owner"}
    app.dependency_overrides[routes_capture.capture_store] = lambda: store
    monkeypatch.setattr(routes_capture.limiter, "enabled", False)

    async def read():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return (await client.get(f"/capture-submissions/jobs/{job.id}")).json()

    status = asyncio.run(read())
    assert status["status"] == "complete" and status["message"] == "Ready for audit"
    assert status["result"] is None
    assert "8.5" not in json.dumps(status) and "9.0" not in json.dumps(status)
    assert status["submission_id"] == submission.id        # so the phone opens this comic's result


@pytest.mark.parametrize("stage", ["queued", "starting", "waiting_for_uploads", "materializing_uploads",
                                   "premium_pipeline", "retry_pending", "complete", "some_new_stage"])
def test_a_running_jobs_status_says_where_it_is_in_words_never_a_code(db, store, monkeypatch, stage):
    """Seen 15 Nov on the first comic sent from the iPhone app: the progress screen read "materializing_uploads",
    the worker's stage code. Android shows the message as served, and the phones carry no phase words of their own
    (mobile/CLAUDE.md), so the server says each stage in words; a stage it has no words for yet is still not a code."""
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from app.api import routes_capture

    submission, job = book(db, job_state="running")
    monkeypatch.setattr(routes_capture.job_store, "get_job", lambda _id: {
        "status_final": "FINAL_RUNNING", "stage_final": stage, "progress_final": "15"})
    app = FastAPI()
    app.include_router(routes_capture.router)
    app.dependency_overrides[routes_capture.get_db] = lambda: db
    app.dependency_overrides[routes_capture.get_current_user] = lambda: {"user_id": "owner"}
    app.dependency_overrides[routes_capture.capture_store] = lambda: store
    monkeypatch.setattr(routes_capture.limiter, "enabled", False)

    async def read():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return (await client.get(f"/capture-submissions/jobs/{job.id}")).json()

    status = asyncio.run(read())
    assert status["status"] == "processing" and status["progress"] == 0.15
    message = status["message"]
    assert message and "_" not in message and message[0].isupper(), message
    assert message != stage


def test_a_completed_audit_is_not_a_grade_until_it_is_locked(db, store):
    submission, _job = book(db)
    audit(db, store, submission)
    result = capture_result.read_result(db, "owner", submission.id)
    assert result["state"] == "needs_lock" and "grade" not in result


def test_nothing_is_locked_before_the_audit_is_complete(db, store):
    """Asking to lock always answers with where the book is; it only locks a completed audit."""
    submission, _job = book(db)
    assert lock(db, store, submission)["state"] == "needs_audit"
    audit(db, store, submission, complete=False)
    assert lock(db, store, submission)["state"] == "needs_audit"
    assert [r.status for r in db.query(PremiumGradeRecord).all()] == ["draft"]


# --- the locked result --------------------------------------------------------------------------

def test_the_locked_result_is_graded_from_what_the_tester_decided(db, store):
    submission, job = book(db)
    audit(db, store, submission)
    result = lock(db, store, submission)

    assert result["state"] == "ready" and result["job_id"] == job.id
    # Robert, 12 Nov (plan decision 14): the AI's grade before the audit is not shown, because on real books
    # its ~300 boxes floor it at 0.5. It stays in the record it came from.
    assert "ai_grade" not in result
    draft = db.query(PremiumGradeRecord).filter_by(submission_id=submission.id, status="superseded").one()
    assert draft.grade_result["current_grade"] == "8.5"
    confirmed = db.query(PremiumGradeRecord).filter_by(submission_id=submission.id, status="confirmed").one()
    assert result["grade"] == confirmed.grade_result["current_grade"] == str(confirmed.current_grade)
    assert confirmed.grade_result["grading_status"] == "confirmed_after_audit"
    graded_ids = set(confirmed.grade_result["audit_lock"]["locked_defect_ids"])
    assert graded_ids == {"corner", "crease", "missed-stain"}           # the rejected tear is not graded
    assert result["locked_at"]

    assert result["counts"] == {"kept": 2, "rejected": 1, "added": 1, "severity_changed": 1, "type_changed": 0, "noted": 0}


def test_the_defect_list_shows_the_audit_as_the_tester_left_it(db, store):
    submission, _job = book(db)
    audit(db, store, submission)
    result = lock(db, store, submission)

    assert [item["id"] for item in result["defects"]] == ["corner", "missed-stain", "tear", "crease"]   # by view, kept rows first
    corner = row(result, "corner")
    assert corner["view"] == "front_flat" and corner["type"] == "corner_wear" and corner["status"] == "kept"
    assert corner["label"] == "Top right corner wear"
    assert corner["severity"] == "Major" and corner["ai_severity"] == "Minor"       # changed rows show both values
    tear = row(result, "tear")
    assert tear["status"] == "rejected" and tear["rejected_because"] == "artwork"   # rejected rows stay listed
    assert tear["label"] == "Middle left tear or chip"
    stain = row(result, "missed-stain")
    assert stain["status"] == "added" and stain["severity"] == "Moderate" and stain["ai_severity"] is None
    crease = row(result, "crease")
    assert crease["view"] == "back_flat" and crease["status"] == "kept" and crease["ai_severity"] is None


def test_every_result_carries_the_two_notices(db, store):
    submission, _job = book(db)
    audit(db, store, submission)
    result = lock(db, store, submission)
    assert result["check_by_eye"] == ["stains", "foxing", "surface wear", "fading", "water damage"]
    assert result["not_checked"] == ["the interior beyond the centerfold", "restoration", "missing pages or coupons"]
    assert result["disclaimer"] == "Decision support, not a certified grade."


def test_the_result_carries_no_price_pressing_advice_or_confidence(db, store, monkeypatch):
    asked = []

    async def price(*args, **kwargs):
        asked.append(args)
        raise AssertionError("a price source was asked")

    import app.services.pricing_providers as pricing_providers
    monkeypatch.setattr(pricing_providers, "get_composite_price", price)
    submission, _job = book(db)
    audit(db, store, submission)
    result = lock(db, store, submission)
    assert asked == []

    def names(node):
        if isinstance(node, dict):
            for key, value in node.items():
                yield key
                yield from names(value)
        elif isinstance(node, list):
            for value in node:
                yield from names(value)

    fields = sorted(set(names(result)))
    for word in ("price", "value", "press", "roi", "confidence", "fmv", "fee", "cost"):
        assert not [name for name in fields if word in name.lower()], (word, fields)
    confirmed = db.query(PremiumGradeRecord).filter_by(submission_id=submission.id, status="confirmed").one()
    pressing = confirmed.grade_result.get("pressing") or {}
    assert not pressing.get("estimated_current_value") and not pressing.get("pricing_source")   # nothing priced behind it either


def test_locking_twice_gives_the_same_result_and_one_confirmed_grade(db, store):
    submission, _job = book(db)
    audit(db, store, submission)
    first = lock(db, store, submission)
    second = lock(db, store, submission)
    assert second == first == capture_result.read_result(db, "owner", submission.id)
    records = db.query(PremiumGradeRecord).filter_by(submission_id=submission.id).order_by(PremiumGradeRecord.version).all()
    assert [(r.status, r.version) for r in records] == [("superseded", 1), ("confirmed", 2)]
    assert records[1].previous_version_id == records[0].id and records[1].confirmed_at is not None


def test_a_box_kept_as_a_note_is_listed_but_not_graded(db, store):
    def note(body, front, _back):
        front.proposals.append(AuditProposalUpsert(id="odd-mark", family="custom", originalFamily="custom", bbox=[100, 100, 180, 180],
                                                   status="accepted", source="manual", reviewerNote="printer's mark, not damage"))
        front.audit_log.append(AuditEventCreate(
            event_id=f"add-note-{body.job_id}", client_event_id=f"add-note-{body.job_id}", reviewer_id="owner", online_state="online",
            display={"action": "Draw box", "details": "Synthetic note"}, audit_session_id=front.audit_session_id,
            proposal_id="odd-mark", view=front.view, event_type="box_added", created_at_client=datetime.now(),
            source_models=front.source_models, before={"proposal_exists": False},
            after={"bbox": [100, 100, 180, 180], "family": "custom", "status": "accepted"}))

    plain, _ = book(db)
    audit(db, store, plain)
    with_note, _ = book(db)
    audit(db, store, with_note, extra=note)
    result = lock(db, store, with_note)
    assert result["grade"] == lock(db, store, plain)["grade"]            # the note does not move the grade
    mark = row(result, "odd-mark")
    assert mark["status"] == "noted" and mark["severity"] is None and mark["label"] == "Top left note"
    assert result["counts"]["noted"] == 1 and result["counts"]["added"] == 1
    confirmed = db.query(PremiumGradeRecord).filter_by(submission_id=with_note.id, status="confirmed").one()
    assert "odd-mark" not in confirmed.grade_result["audit_lock"]["locked_defect_ids"]


def test_the_locked_grade_reaches_the_collection_row(db, store):
    submission, _job = book(db)
    audit(db, store, submission)
    item = db.query(Collection).filter_by(user_id="owner").one()
    assert item.grade is None                                            # a result still awaiting its audit has no grade to store
    result = lock(db, store, submission)
    db.expire_all()
    item = db.query(Collection).filter_by(user_id="owner").one()
    assert str(item.grade) == result["grade"] and item.extra_data["grade_locked_at"] == result["locked_at"]


# --- whose result it is -------------------------------------------------------------------------

def test_another_account_can_neither_read_nor_lock_the_result(db, store):
    submission, _job = book(db)
    audit(db, store, submission)
    for attempt in (lambda: capture_result.read_result(db, "someone-else", submission.id),
                    lambda: lock(db, store, submission, owner="someone-else")):
        with pytest.raises(HTTPException) as error:
            attempt()
        assert error.value.status_code == 404
    assert db.query(PremiumGradeRecord).filter_by(status="confirmed").count() == 0
    assert capture_result.read_result(db, "owner", submission.id)["state"] == "needs_lock"


def test_the_two_routes_exist_and_are_open_to_an_ordinary_signed_in_account():
    from fastapi.routing import APIRoute

    from app.core.route_policy import classify
    from app.main import app

    routes = {(method, route.path) for route in app.routes if isinstance(route, APIRoute) for method in route.methods}
    for method in ("GET", "POST"):
        assert (method, "/capture-submissions/{submission_id}/result") in routes
        assert classify(method, "/capture-submissions/{submission_id}/result") == "user"
