"""Size, completeness and attachment from the current guide through a real local lock."""
import copy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.core.audit_guide import audit_guide
from app.models.audit import AuditProposalUpsert
from app.models.capture_audit import CaptureAuditSave
from app.models.db_models import AuditProposal, CaptureAuditReview
from app.services import audit_grade_lock as locking
from app.services import capture_audit_queue as queue
from tests.test_capture_result import audit, book, db, lock, row, store  # noqa: F401
from tests.test_guided_audit import added, shadow


def test_guide_covers_large_and_complete_losses_without_teaching_the_grades():
    guide = audit_guide()
    assert guide["version"] == "audit_guide_v2_20261213"
    kinds = guide["kinds"]
    assert len(guide["offered"]) == 17
    assert kinds["missing_piece"]["band_state"] == "sized_piece"
    assert kinds["spine_split"]["band_state"] == "partial_split"
    assert kinds["missing_piece"]["states"][0]["id"] == "third_of_cover"
    assert kinds["spine_split"]["states"][0]["id"] == "through"
    assert "1/4" in kinds["missing_piece"]["guidance"]
    assert "1/4" in kinds["tear_chip"]["guidance"]
    assert "over 4 in" in kinds["missing_piece"]["descriptions"][-1]
    assert "over 2 in" in kinds["spine_split"]["descriptions"][-1]
    assert "glare" in kinds["color_fading"]["guidance"].lower()
    assert all(len(kinds[k]["descriptions"]) == 5 for k in guide["offered"] if k != "detached_cover")
    assert not any(k in str(guide) for k in ("levels", "lowest", "9.8", "exponent"))


@pytest.mark.parametrize("kind,band,state", [
    ("detached_cover", None, None), ("detached_cover", 5, None),
    ("missing_piece", 5, None), ("spine_split", 5, None),
    ("missing_piece", 4, "third_of_cover"), ("spine_split", 1, "through"),
    ("corner_wear", 2, "one_staple"), ("spine_split", 5, "sized_piece"),
])
def test_missing_or_crossed_answer_stops_completion_and_direct_lock(db, store, kind, band, state):
    submission, _ = book(db)
    with pytest.raises(HTTPException) as exc:
        audit(db, store, submission, extra=lambda _, f, b: added(f, "misread", kind, severityBand=band, attachmentState=state))
    assert exc.value.status_code == 422
    p = SimpleNamespace(proposal_id="misread", status="accepted", family=kind, severity_band=band,
                        attachment_state=state, bbox=[10, 20, 30, 40])
    with pytest.raises(locking.AuditGradeLockError, match="misread"):
        locking._validate_proposals([p])


@pytest.mark.parametrize("family,band,state,level", [
    ("missing_piece", 1, "sized_piece", "8.0"), ("missing_piece", 5, "sized_piece", "2.0"),
    ("missing_piece", 5, "third_of_cover", "0.5"),
    ("spine_split", 5, "partial_split", "4.0"), ("spine_split", 5, "through", "1.8"),
    ("detached_cover", None, "one_staple", "7.0"), ("detached_cover", None, "detached", "4.0"),
    ("detached_cover", None, "detached_split", "1.8"),
])
def test_measured_state_survives_save_resume_promotion_and_lock(db, store, family, band, state, level):
    sub, _ = book(db)
    audit(db, store, sub, complete=False,
          extra=lambda _, f, b: added(f, "observed", family, severityBand=band, attachmentState=state))
    resumed = queue.read_review(db, store, "owner", sub.id)
    body = CaptureAuditSave.model_validate({**resumed, "mutation_id": str(uuid4()), "state": "completed"})
    queue.save_review(db, store, "owner", sub.id, body)
    assert db.query(AuditProposal).filter_by(proposal_id="observed").one().attachment_state == state
    locked = lock(db, store, sub)
    assert {r["kind"]: r["level"] for r in shadow(db, sub)["kinds"]}[family] == level
    assert row(locked, "observed")["state"]
    if state == "third_of_cover":
        assert locked["grade"] == "0.5"
    reopened = queue.reopen_review(db, "owner", sub.id)
    found = next(p for c in reopened["cases"] for p in c["proposals"] if p["id"] == "observed")
    assert (found["severityBand"], found["attachmentState"]) == (band, state)


def test_legacy_draft_needs_remeasurement_but_the_snapshot_does_not_change(db, store):
    sub, _ = book(db)
    audit(db, store, sub, complete=False,
          extra=lambda _, f, b: added(f, "legacy", "missing_piece", severityBand=5))
    saved = db.query(CaptureAuditReview).one()
    snapshot = copy.deepcopy(saved.snapshot)
    previous = next(p for c in snapshot["cases"] for p in c["proposals"] if p["id"] == "legacy")
    previous["severityBand"] = 5
    previous["attachmentState"] = None
    saved.snapshot = snapshot
    db.commit()
    resumed = queue.read_review(db, store, "owner", sub.id)
    found = next(p for c in resumed["cases"] for p in c["proposals"] if p["id"] == "legacy")
    assert found["severityBand"] is None
    assert db.query(CaptureAuditReview).one().snapshot == snapshot


@pytest.mark.parametrize("family", ["missing_piece", "spine_split", "detached_cover"])
def test_automatic_keep_cannot_supply_structural_evidence(db, store, monkeypatch, family):
    sub, job = book(db)
    baseline = queue.initial_cases(db, store, "owner", sub.id, job)
    baseline[0].proposals.append(AuditProposalUpsert(
        id="guessed", family=family, bbox=[10, 20, 30, 50], severityBand=5, originalSeverityBand=5,
        status="accepted", vlm={"evidence": {"audit_auto_resolved": True, "qa_sample": False}}))
    monkeypatch.setattr(queue, "initial_cases", lambda *args: copy.deepcopy(baseline))
    read = queue.read_review(db, store, "owner", sub.id)
    guessed = next(p for c in read["cases"] for p in c["proposals"] if p["id"] == "guessed")
    assert guessed["originalSeverityBand"] == 5 and guessed["severityBand"] is None
    assert guessed["vlm"]["evidence"]["qa_sample"]
    with pytest.raises(HTTPException) as exc:
        audit(db, store, sub)
    assert exc.value.status_code == 422


def test_older_native_editor_must_choose_a_new_size_under_the_served_guide(db, store):
    sub, _ = book(db)

    def legacy(_body, front, _back):
        added(front, "choice", "missing_piece", severityBand=3)
        event = front.audit_log[-1].model_copy(deep=True)
        event.event_id = event.client_event_id = "choose-size"
        event.event_type = type(event.event_type)("severity_changed")
        event.after.severity_band = 3
        front.audit_log.append(event)

    audit(db, store, sub, extra=legacy)
    assert db.query(AuditProposal).filter_by(proposal_id="choice").one().attachment_state == "sized_piece"
    assert row(lock(db, store, sub), "choice")["state"] == "over 1 in to 2 in"

    def stale(body, front, back):
        legacy(body, front, back)
        front.severity_guide = None

    another, _ = book(db)
    with pytest.raises(HTTPException) as exc:
        audit(db, store, another, extra=stale)
    assert exc.value.status_code == 422
