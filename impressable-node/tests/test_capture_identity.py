"""What comic it is: read from the cover, and corrected by its owner in one step (alpha plan M2.7).

"Book identity on the upload flow: title and issue from the cover with one-tap correction. Done when:
a collection entry has the right title and issue, or the tester fixed it in one step."

The worker reads the title and issue from the cover. Until now a tester had no way in the capture flow
to say it had read them wrong: the name went into the audit, the result, History and the collection
entry as read.

- ``PUT /capture-submissions/{id}/identity`` records the owner's correction. It is kept beside what the
  cover was read as, never over it: the read stays as evidence, and every change is in a ledger.
- The correction wins wherever the comic is named: the audit, the result, History and the queue, and the
  collection entry, whether the entry is made later or already exists.
"""
import hashlib
import json
from datetime import datetime, timezone

import pytest

from app.models import db_models
from app.models.premium import ComicIssueIdentity, IdentitySource
from app.services.capture_identity_projection import identity_snapshot_from_components
from tests.two_account_world import build_world

SUBMISSIONS = "/capture-submissions"
RIGHT = {"title": "The Amazing Spider-Man", "issue_number": "301", "publisher": "Marvel", "year": 1988, "gcd_issue_id": 44701}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    try:
        yield build_world(tmp_path_factory.mktemp("identity"), patch)
    finally:
        patch.undo()


def read_as(world, book, series_name, issue_number, **more):
    """As the ingester leaves it: what the worker read from the cover."""
    with world.factory() as db:
        submission = db.get(db_models.CaptureSubmission, book.id)
        submission.identity_snapshot = identity_snapshot_from_components(
            identity=ComicIssueIdentity(series_name=series_name, issue_number=issue_number, source=IdentitySource.COVER_OCR, **more),
            evidence=None, source="pipeline_result")
        db.commit()


def book_read_as(world, who, name, series_name="Amazing Spider-Man", issue_number="300", **more):
    book = world.book(who, name, "graded")
    if series_name is not None:
        read_as(world, book, series_name, issue_number, **more)
    return book


def correct(world, who, book, **body):
    return world.call(who, "PUT", f"{SUBMISSIONS}/{book.id}/identity", json=body)


def result(world, who, book):
    return world.ok(who, "GET", f"{SUBMISSIONS}/{book.id}/result").json()


def review(world, who, book):
    return world.ok(who, "GET", f"{SUBMISSIONS}/{book.id}/review").json()


def queue_row(world, who, book):
    rows = world.ok(who, "GET", f"{SUBMISSIONS}/audit-queue", params={"state": "all", "limit": 100}).json()["items"]
    return next(row for row in rows if row["submission_id"] == book.id)


def complete(world, who, book):
    """The audit saved and marked complete, as the web does before the grade is locked."""
    world.ok(who, "PUT", f"{SUBMISSIONS}/{book.id}/review", json=world.review_body(who, book.id))
    with world.factory() as db:
        row = db.query(db_models.CaptureAuditReview).filter_by(submission_id=book.id).one()
        row.state, row.completed_at = "completed", datetime.now(timezone.utc)
        db.commit()


def collection_entry(world, who, book):
    from app.services.capture_collection import sync_completed_capture_collection

    with world.factory() as db:
        item = sync_completed_capture_collection(db, world.store, submission_id=book.id, user_id=who.sub)
        db.commit()
        return {"id": item.id, "title": item.title, "issue_number": item.issue_number, "publisher": item.publisher,
                "year": item.year, "gcd_issue_id": item.gcd_issue_id, "notes": item.notes}


# --- what the cover was read as --------------------------------------------------------------------

def test_the_result_and_the_audit_say_what_the_cover_was_read_as(world):
    book = book_read_as(world, world.alice, "identity-read", publisher="Marvel", year=1988)
    identity = result(world, world.alice, book)["identity"]
    assert identity == {"title": "Amazing Spider-Man", "issue_number": "300", "publisher": "Marvel", "year": 1988,
                        "gcd_issue_id": None, "name": "Amazing Spider-Man #300", "source": "cover", "read": None}
    seen = review(world, world.alice, book)
    assert seen["identity"] == identity
    assert {case["title"] for case in seen["cases"]} == {"Amazing Spider-Man"}
    assert queue_row(world, world.alice, book)["title"] == "Amazing Spider-Man #300"


def test_a_comic_the_cover_could_not_name_says_so_and_can_be_named(world):
    book = book_read_as(world, world.alice, "identity-unread", series_name=None)
    identity = result(world, world.alice, book)["identity"]
    assert (identity["source"], identity["name"], identity["title"]) == ("none", "Unidentified comic", None)
    named = correct(world, world.alice, book, title="Sea Devils", issue_number="12")
    assert named.status_code == 200, named.text
    assert named.json() == {"title": "Sea Devils", "issue_number": "12", "publisher": None, "year": None, "gcd_issue_id": None,
                            "name": "Sea Devils #12", "source": "you", "read": None}
    assert result(world, world.alice, book)["identity"]["name"] == "Sea Devils #12"
    assert queue_row(world, world.alice, book)["title"] == "Sea Devils #12"


# --- one correction, everywhere --------------------------------------------------------------------

def test_one_correction_reaches_the_audit_the_result_the_queue_and_the_collection_entry(world):
    book = book_read_as(world, world.alice, "identity-fixed")
    answer = correct(world, world.alice, book, **RIGHT)
    assert answer.status_code == 200, answer.text
    identity = answer.json()
    assert identity["name"] == "The Amazing Spider-Man #301" and identity["source"] == "you"
    assert identity["read"] == {"title": "Amazing Spider-Man", "issue_number": "300"}      # what the cover said is kept
    assert (identity["publisher"], identity["year"], identity["gcd_issue_id"]) == ("Marvel", 1988, 44701)

    seen = review(world, world.alice, book)
    assert seen["identity"] == identity
    assert {(case["title"], case["issue"], case["gcdIssueId"]) for case in seen["cases"]} == {("The Amazing Spider-Man", "301", 44701)}
    assert result(world, world.alice, book)["identity"] == identity
    assert queue_row(world, world.alice, book)["title"] == "The Amazing Spider-Man #301"

    complete(world, world.alice, book)
    assert result(world, world.alice, book)["title"] == "The Amazing Spider-Man #301"
    entry = collection_entry(world, world.alice, book)
    assert (entry["title"], entry["issue_number"], entry["publisher"], entry["year"], entry["gcd_issue_id"]) == (
        "The Amazing Spider-Man", "301", "Marvel", 1988, 44701)


def test_a_browser_that_saves_the_audit_with_the_old_name_does_not_undo_the_correction(world):
    book = book_read_as(world, world.alice, "identity-stale-draft")
    stale = world.review_body(world.alice, book.id)                    # the audit page was open before the correction
    assert {case["title"] for case in stale["cases"]} == {"Amazing Spider-Man"}
    assert correct(world, world.alice, book, **RIGHT).status_code == 200
    world.ok(world.alice, "PUT", f"{SUBMISSIONS}/{book.id}/review", json=stale)
    assert {case["title"] for case in review(world, world.alice, book)["cases"]} == {"The Amazing Spider-Man"}
    assert queue_row(world, world.alice, book)["title"] == "The Amazing Spider-Man #301"
    complete(world, world.alice, book)
    assert collection_entry(world, world.alice, book)["title"] == "The Amazing Spider-Man"


def test_a_correction_after_the_grade_is_locked_fixes_the_collection_entry_and_nothing_else_on_it(world):
    book = book_read_as(world, world.alice, "identity-late")
    complete(world, world.alice, book)
    entry = collection_entry(world, world.alice, book)
    assert (entry["title"], entry["issue_number"]) == ("Amazing Spider-Man", "300")
    with world.factory() as db:
        row = db.get(db_models.Collection, entry["id"])
        row.notes, row.purchase_price = "bought at the show", 40
        db.commit()

    assert correct(world, world.alice, book, **RIGHT).status_code == 200
    with world.factory() as db:
        row = db.get(db_models.Collection, entry["id"])
        assert (row.title, row.issue_number, row.publisher, row.year, row.gcd_issue_id) == ("The Amazing Spider-Man", "301", "Marvel", 1988, 44701)
        assert row.notes == "bought at the show" and float(row.purchase_price) == 40.0     # the owner's own entries stay
        assert row.state == "owned"
    listed = world.ok(world.alice, "GET", f"/api/collection/{entry['id']}").json()
    assert (listed["title"], listed["issue_number"]) == ("The Amazing Spider-Man", "301")


# --- what is kept ----------------------------------------------------------------------------------

def test_what_the_cover_said_is_never_overwritten_and_every_change_is_recorded(world):
    book = book_read_as(world, world.alice, "identity-ledger")
    with world.factory() as db:
        before = db.get(db_models.CaptureSubmission, book.id).identity_snapshot
    fingerprint = hashlib.sha256(json.dumps(before, sort_keys=True).encode()).hexdigest()

    assert correct(world, world.alice, book, title="Amazing Spiderman", issue_number="300").status_code == 200
    assert correct(world, world.alice, book, **RIGHT).status_code == 200
    with world.factory() as db:
        submission = db.get(db_models.CaptureSubmission, book.id)
        assert hashlib.sha256(json.dumps(submission.identity_snapshot, sort_keys=True).encode()).hexdigest() == fingerprint
        edits = submission.identity_correction["edits"]
    title_edits = [edit for edit in edits if edit["field"] == "identity.series_name"]
    assert [(e["original_value"], e["original_source"], e["new_value"]) for e in title_edits] == [
        ("Amazing Spider-Man", "cover_ocr", "Amazing Spiderman"), ("Amazing Spiderman", "user", "The Amazing Spider-Man")]
    issue_edits = [edit for edit in edits if edit["field"] == "identity.issue_number"]
    assert [(e["original_value"], e["new_value"]) for e in issue_edits] == [("300", "301")]      # unchanged the first time: not an edit
    assert all(edit["edited_by"] == "user" and edit["edited_at"] for edit in edits)
    # The same correction sent again changes nothing and records nothing.
    assert correct(world, world.alice, book, **RIGHT).status_code == 200
    with world.factory() as db:
        assert db.get(db_models.CaptureSubmission, book.id).identity_correction["edits"] == edits


def test_a_dash_saved_by_the_web_for_a_missing_issue_is_not_an_issue_number(world):
    """The web saves "-" as the issue of a comic that has none. In the collection that is no issue,
    or the one the cover was read as; it is never the issue number "-"."""
    def entry_after_an_audit_saved_with_a_dash(name, issue_read):
        book = book_read_as(world, world.alice, name, series_name="Giant-Size Synthetic", issue_number=issue_read)
        body = world.review_body(world.alice, book.id)
        for case in body["cases"]:
            case["issue"] = "-"
        world.ok(world.alice, "PUT", f"{SUBMISSIONS}/{book.id}/review", json=body)
        with world.factory() as db:
            row = db.query(db_models.CaptureAuditReview).filter_by(submission_id=book.id).one()
            row.state, row.completed_at = "completed", datetime.now(timezone.utc)
            db.commit()
        return collection_entry(world, world.alice, book)

    assert entry_after_an_audit_saved_with_a_dash("identity-no-issue", None)["issue_number"] is None
    assert entry_after_an_audit_saved_with_a_dash("identity-issue-read", "7")["issue_number"] == "7"


def test_a_placeholder_title_saved_with_the_audit_does_not_hide_what_the_cover_was_read_as(world):
    book = book_read_as(world, world.alice, "identity-placeholder-title", series_name="Giant-Size Synthetic", issue_number="7")
    body = world.review_body(world.alice, book.id)
    for case in body["cases"]:
        case["title"] = "Unidentified comic"
    world.ok(world.alice, "PUT", f"{SUBMISSIONS}/{book.id}/review", json=body)
    with world.factory() as db:
        row = db.query(db_models.CaptureAuditReview).filter_by(submission_id=book.id).one()
        row.state, row.completed_at = "completed", datetime.now(timezone.utc)
        db.commit()
    assert collection_entry(world, world.alice, book)["title"] == "Giant-Size Synthetic"


# --- who may, and what is refused ------------------------------------------------------------------

@pytest.mark.parametrize("body", [
    {"title": ""}, {"title": "   "}, {"issue_number": "300"}, {"title": "T" * 301}, {"title": "T", "issue_number": "9" * 31},
    {"title": "T", "year": 1700}, {"title": "T", "year": "soon"}, {"title": "T", "gcd_issue_id": 0}, {"title": "T", "publisher": "P" * 201},
])
def test_a_correction_needs_a_title_and_values_that_can_be_stored(world, body):
    book = world.alice.graded
    before = result(world, world.alice, book)["identity"]
    assert correct(world, world.alice, book, **body).status_code == 422
    assert result(world, world.alice, book)["identity"] == before


def test_only_the_owner_can_say_what_their_comic_is(world):
    book = book_read_as(world, world.alice, "identity-owner")
    assert correct(world, world.bob, book, **RIGHT).status_code == 404
    assert correct(world, None, book, **RIGHT).status_code == 401
    assert result(world, world.alice, book)["identity"]["name"] == "Amazing Spider-Man #300"
    theirs = book_read_as(world, world.bob, "identity-bob", series_name="Batman", issue_number="404")
    assert correct(world, world.alice, book, **RIGHT).status_code == 200
    assert result(world, world.bob, theirs)["identity"]["name"] == "Batman #404"          # alice's fix touches only her comic


def test_the_ready_email_names_the_comic_as_its_owner_corrected_it(world):
    from app.services import result_email

    book = book_read_as(world, world.alice, "identity-email")
    assert correct(world, world.alice, book, **RIGHT).status_code == 200
    with world.factory() as db:
        assert result_email.comic_name(db.get(db_models.CaptureSubmission, book.id)) == "The Amazing Spider-Man #301"
