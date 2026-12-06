"""History: every comic an account uploaded, newest first (alpha plan M2.6).

"History tied to the account and recording every scan." On 10 Nov 2026 the web's History showed the
account's completed audits and, below them, scans kept in the browser by the older quick-grade page.
A comic that was still being assessed, had failed, or was waiting for its audit was in no history.

The account's uploads are already listed by ``GET /capture-submissions/audit-queue`` in every state.
For a history that listing is read newest first (``order=newest``), and each row carries the grade
once the audit has been locked into one.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.models import db_models
from tests.two_account_world import build_world

QUEUE = "/capture-submissions/audit-queue"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    try:
        yield build_world(tmp_path_factory.mktemp("history"), patch)
    finally:
        patch.undo()


def history(world, who, **params):
    return world.ok(who, "GET", QUEUE, params={"state": "all", "order": "newest", **params}).json()


def everything(world, who, limit=100):
    rows, cursor = [], None
    while True:
        page = history(world, who, limit=limit, **({"cursor": cursor} if cursor else {}))
        rows += page["items"]
        cursor = page["next_cursor"]
        if not cursor:
            return rows


def test_history_holds_every_upload_of_the_account_in_whatever_state_and_no_one_elses(world):
    alice = world.alice
    rows = {row["submission_id"]: row for row in everything(world, alice)}
    expected = {alice.graded.id: "in_review", alice.draft.id: "uploading", alice.ready.id: "uploading",
                alice.blurred.id: "needs_attention", alice.failed.id: "needs_attention", alice.retaking.id: "needs_attention"}
    assert {sid: rows[sid]["state"] for sid in expected} == expected
    assert rows[alice.failed.id]["failure"]["message"] == "model timed out"
    theirs = {world.bob.graded.id, world.bob.draft.id, world.bob.failed.id}
    assert not theirs & set(rows)
    assert world.call(None, "GET", QUEUE, params={"state": "all", "order": "newest"}).status_code == 401


def test_history_is_newest_first_and_the_queue_stays_oldest_first(world):
    alice = world.alice
    first = world.book(alice, "history-first", "graded")
    second = world.book(alice, "history-second", "failed")
    with world.factory() as db:      # uploads made in one test run land within the same second
        now = datetime.now(timezone.utc)
        db.get(db_models.CaptureSubmission, first.id).created_at = now + timedelta(minutes=1)
        db.get(db_models.CaptureSubmission, second.id).created_at = now + timedelta(minutes=2)
        db.commit()
    newest = [row["submission_id"] for row in everything(world, alice)]
    assert newest[:2] == [second.id, first.id]
    stamps = [row["created_at"] for row in everything(world, alice)]
    assert stamps == sorted(stamps, reverse=True)
    oldest = world.ok(alice, "GET", QUEUE, params={"state": "all", "limit": 100}).json()["items"]
    assert [row["submission_id"] for row in oldest][-2:] == [first.id, second.id]       # unchanged without order
    assert [row["submission_id"] for row in oldest] == list(reversed(newest))


def test_history_pages_newest_first_without_a_gap_or_a_repeat(world):
    alice = world.alice
    whole = [row["submission_id"] for row in everything(world, alice)]
    assert len(whole) >= 8
    paged = [row["submission_id"] for row in everything(world, alice, limit=3)]
    assert paged == whole
    assert len(set(paged)) == len(paged)
    counts = history(world, alice, limit=1)["counts"]
    assert sum(counts.values()) == len(whole)                           # the counts are of the whole history


def test_a_cursor_that_is_not_one_is_refused(world):
    assert world.call(world.alice, "GET", QUEUE, params={"state": "all", "order": "newest", "cursor": "not-a-cursor"}).status_code == 422
    assert world.call(world.alice, "GET", QUEUE, params={"state": "all", "order": "sideways"}).status_code == 422


def test_a_row_carries_the_grade_once_the_audit_is_locked_and_not_before(world):
    alice = world.alice
    book = world.book(alice, "history-graded", "graded")
    world.ok(alice, "PUT", f"/capture-submissions/{book.id}/review", json=world.review_body(alice, book.id))
    row = next(row for row in everything(world, alice) if row["submission_id"] == book.id)
    assert row["state"] == "in_review" and row["grade"] is None          # the worker's 8.5 is a proposal, not a grade

    with world.factory() as db:      # the audit is completed and locked, as the result page does it
        review = db.query(db_models.CaptureAuditReview).filter_by(submission_id=book.id).one()
        review.state = "completed"
        draft = db.query(db_models.PremiumGradeRecord).filter_by(submission_id=book.id, status="draft").one()
        draft.status = "superseded"
        db.add(db_models.PremiumGradeRecord(
            user_id=draft.user_id, comic_id=draft.comic_id, submission_id=book.id, status="confirmed",
            version=(draft.version or 1) + 1, previous_version_id=draft.id,
            grade_result={**draft.grade_result, "current_grade": "6.0"}, current_grade=Decimal("6.0"),
            potential_grade=draft.potential_grade, grade_confidence=draft.grade_confidence,
            model_versions=draft.model_versions, policy_version=draft.policy_version))
        db.commit()
    row = next(row for row in everything(world, alice) if row["submission_id"] == book.id)
    assert row["state"] == "completed" and row["grade"] == "6.0"
    assert all(other["grade"] is None for other in everything(world, world.bob))      # bob's rows do not borrow it
    # The waiting queue reads the same rows and now names the grade too.
    done = world.ok(alice, "GET", QUEUE, params={"state": "completed"}).json()["items"]
    assert next(item for item in done if item["submission_id"] == book.id)["grade"] == "6.0"
