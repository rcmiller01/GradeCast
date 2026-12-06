"""The collection on the web (alpha plan M2.4): a full export from the server, and edits that reach it.

G20 (Robert, 14 Oct 2026): the web app uses the server's full export. Until now ``/api/export/csv`` and
``/json`` read the old shared store, not the caller's collection, and were closed to ordinary accounts.

G6: an edit made on the web was kept in the browser only. The list's "Paid" and grade edits were never
sent, and the next list fetch overwrote them. The phone already has a server edit with rules (the
caller's own fields only, newest edit wins per field, safe to send twice). The web now uses the same
one through ``PATCH /api/collection/{item_id}``, and the list hands back what was saved.
"""
import csv
import io
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from tests.two_account_world import build_world

COLLECTION = "/api/collection"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    try:
        yield build_world(tmp_path_factory.mktemp("collection-web"), patch)
    finally:
        patch.undo()


def exported(world, who, **params):
    response = world.ok(who, "GET", "/api/export/csv", params=params)
    return response, list(csv.DictReader(io.StringIO(response.text)))


def edit(world, who, item_id, fields, **more):
    return world.call(who, "PATCH", f"{COLLECTION}/{item_id}", json={"fields": fields, **more})


def listed(world, who, item_id):
    rows = world.ok(who, "GET", f"{COLLECTION}/", params={"limit": 1000}).json()["items"]
    return next(row for row in rows if row["id"] == item_id)


# --- the export -----------------------------------------------------------------------------------

def test_the_export_holds_every_comic_of_the_caller_and_none_of_anyone_elses(world):
    from app.services.postgres_collection_adapter import get_collection_service

    service = get_collection_service()
    for number in range(1, 206):                                       # more than any one page the web loads
        service.add_item(title="ALICE-ONLY Long Box", issue_number=str(number), user_id=world.alice.sub)
    total = world.ok(world.alice, "GET", f"{COLLECTION}/", params={"limit": 5}).json()["total"]
    assert total >= 207                                                # the 205, plus what the account already had

    response, rows = exported(world, world.alice)
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"].startswith('attachment; filename="gradecast-collection-')
    assert response.headers["cache-control"] == "no-store"
    assert len(rows) == total
    assert {row["issue_number"] for row in rows if row["title"] == "ALICE-ONLY Long Box"} == {str(n) for n in range(1, 206)}
    assert world.alice.owned in {row["id"] for row in rows}
    assert world.alice.deleted not in {row["id"] for row in rows}      # Recently deleted is not part of the collection
    assert "BOB-ONLY" not in response.text and world.bob.owned not in response.text

    body = world.ok(world.alice, "GET", "/api/export/json").json()
    assert body["count"] == total == len(body["items"])
    assert {item["id"] for item in body["items"]} == {row["id"] for row in rows}
    assert "BOB-ONLY" not in str(body)


def test_the_export_carries_what_the_tester_entered_and_no_estimated_price(world):
    item_id = world.item(world.alice, "Paid Comic", notes="from the shop, bagged")
    assert edit(world, world.alice, item_id, {"purchase_price": 12.5, "location": "Box 2", "tags": ["key", "silver"]}).status_code == 200
    response, rows = exported(world, world.alice)
    row = next(row for row in rows if row["id"] == item_id)
    assert row["title"] == "ALICE-ONLY Paid Comic" and row["issue_number"] == "1" and row["state"] == "owned"
    assert row["purchase_price"] == "12.50" and row["location"] == "Box 2"
    assert row["notes"] == "from the shop, bagged" and row["tags"] == "key; silver"
    assert row["added"].startswith(str(datetime.now(timezone.utc).year))
    header = response.text.splitlines()[0]
    assert "fmv" not in header and "value" not in header               # prices are off for the alpha (2.8)
    assert "user_id" not in header

    item = next(item for item in world.ok(world.alice, "GET", "/api/export/json").json()["items"] if item["id"] == item_id)
    assert item["purchase_price"] == 12.5 and item["tags"] == ["key", "silver"]
    assert "fmv_value" not in item and "user_id" not in item


def test_a_cell_a_spreadsheet_would_run_as_a_formula_is_exported_as_plain_text(world):
    item_id = world.item(world.alice, "x", notes='=HYPERLINK("http://evil.example","click")')
    _, rows = exported(world, world.alice)
    assert next(row for row in rows if row["id"] == item_id)["notes"] == '\'=HYPERLINK("http://evil.example","click")'
    # JSON is data, not a spreadsheet: it keeps the text as it was written.
    item = next(item for item in world.ok(world.alice, "GET", "/api/export/json").json()["items"] if item["id"] == item_id)
    assert item["notes"].startswith("=HYPERLINK")


def test_the_export_can_be_limited_to_one_state_and_needs_sign_in(world):
    _, wanted = exported(world, world.alice, state="wishlist")
    assert world.alice.wanted in {row["id"] for row in wanted} and {row["state"] for row in wanted} == {"wishlist"}
    assert world.call(None, "GET", "/api/export/csv").status_code == 401
    assert world.call(None, "GET", "/api/export/json").status_code == 401
    assert world.call(world.alice, "GET", "/api/export/csv", params={"state": "stolen"}).status_code == 422


def test_the_routes_that_still_read_the_old_shared_store_stay_closed_to_ordinary_accounts(world):
    assert world.call(world.alice, "GET", "/api/export/summary").status_code == 404
    assert world.call(world.alice, "POST", "/api/export/import/csv",
                      files={"file": ("c.csv", b"title\nX\n", "text/csv")}).status_code == 404


# --- edits from the web ---------------------------------------------------------------------------

def test_an_edit_from_the_web_reaches_the_server_and_comes_back_in_the_list(world):
    item_id = world.item(world.alice, "Bought At A Show")
    response = edit(world, world.alice, item_id, {"purchase_price": 40, "location": "Shelf A", "notes": "signed"})
    assert response.status_code == 200, response.text
    saved = response.json()["item"]
    assert (saved["purchase_price"], saved["location"], saved["notes"]) == (40.0, "Shelf A", "signed")
    row = listed(world, world.alice, item_id)
    assert (row["purchase_price"], row["location"], row["notes"]) == (40.0, "Shelf A", "signed")
    assert world.ok(world.alice, "GET", f"{COLLECTION}/{item_id}").json()["purchase_price"] == 40.0

    assert edit(world, world.alice, item_id, {"purchase_price": None, "location": None}).status_code == 200   # cleared
    row = listed(world, world.alice, item_id)
    assert row["purchase_price"] is None and row["location"] is None and row["notes"] == "signed"


def test_the_same_edit_sent_twice_is_applied_once(world):
    item_id = world.item(world.alice, "Sent Twice")
    op = str(uuid4())
    first = edit(world, world.alice, item_id, {"notes": "first"}, op_id=op)
    assert first.status_code == 200
    assert edit(world, world.alice, item_id, {"notes": "changed since"}).status_code == 200
    again = edit(world, world.alice, item_id, {"notes": "first"}, op_id=op)          # the browser retried
    assert again.status_code == 200
    assert listed(world, world.alice, item_id)["notes"] == "changed since"           # not applied a second time


def test_an_older_edit_that_arrives_late_does_not_overwrite_a_newer_one(world):
    item_id = world.item(world.alice, "Two Browsers")
    now = datetime.now(timezone.utc)
    newer = edit(world, world.alice, item_id, {"notes": "newer", "location": "Box 9"},
                 edited_at=(now - timedelta(minutes=1)).isoformat())
    assert newer.status_code == 200
    older = edit(world, world.alice, item_id, {"notes": "older", "purchase_price": 3},
                 edited_at=(now - timedelta(hours=2)).isoformat())
    assert older.status_code == 200 and older.json()["ignored_fields"] == ["notes"]
    row = listed(world, world.alice, item_id)
    assert (row["notes"], row["location"], row["purchase_price"]) == ("newer", "Box 9", 3.0)


@pytest.mark.parametrize("fields, status, code", [
    ({"grade": 9.8}, 422, "field_not_editable"),                       # the grade comes from an audit, not a text box
    ({"title": "Renamed"}, 422, "field_not_editable"),
    ({"purchase_price": -4}, 422, "invalid_value"),
    ({"purchase_price": "a lot"}, 422, "invalid_value"),
    ({"notes": "n" * 10_001}, 422, "invalid_value"),
    ({}, 422, "no_fields"),
])
def test_an_edit_the_server_cannot_take_says_why_and_changes_nothing(world, fields, status, code):
    item_id = world.item(world.alice, f"Refused {code}", notes="as it was")
    response = edit(world, world.alice, item_id, fields)
    assert response.status_code == status and response.json()["detail"]["code"] == code
    assert listed(world, world.alice, item_id)["notes"] == "as it was"


def test_an_edit_to_a_deleted_or_unknown_comic_says_so(world):
    gone = world.deleted_item(world.alice, "Edited After Delete")
    refused = edit(world, world.alice, gone, {"notes": "too late"})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "deleted"
    assert edit(world, world.alice, str(uuid4()), {"notes": "no such comic"}).status_code == 404
    assert edit(world, world.bob, world.alice.owned, {"notes": "not mine"}).status_code == 404
    assert edit(world, None, world.alice.owned, {"notes": "no one"}).status_code == 401
    assert "not mine" not in str(listed(world, world.alice, world.alice.owned))


# --- duplicates (G22) -----------------------------------------------------------------------------

def test_both_comics_with_the_same_cert_number_are_marked_after_a_restore(world):
    from app.models import db_models

    first, second = world.item(world.alice, "Slab One"), world.item(world.alice, "Slab Two")
    with world.factory() as db:
        for item_id in (first, second):
            db.get(db_models.Collection, item_id).certification_number = "4001-555-001"
        db.commit()
    world.ok(world.alice, "POST", f"{COLLECTION}/delete", json={"ids": [first]})
    assert listed(world, world.alice, second)["possible_duplicate"] is False       # alone while the other is deleted
    restored = world.ok(world.alice, "POST", f"{COLLECTION}/deleted/restore", json={"ids": [first]}).json()["results"]
    assert restored[first] == {"restored": True, "possible_duplicate": True}
    assert listed(world, world.alice, first)["possible_duplicate"] is True
    assert listed(world, world.alice, second)["possible_duplicate"] is True
    assert world.ok(world.alice, "GET", f"{COLLECTION}/{second}").json()["possible_duplicate"] is True
    assert listed(world, world.alice, first)["certification_number"] == "4001-555-001"
