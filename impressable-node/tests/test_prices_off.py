"""Prices are off for the alpha (alpha plan M2.8, docs/PLAN_20261110_alpha_and_open_source.md).

"Prices off for the alpha. Remove the made-up price fallback. Show only what the tester enters. Done
when: no price appears that did not come from the tester or a licensed source."

There is no licensed source yet. So the only money an account is shown is what it typed itself (what
it paid). Everything the app produces is kept back on the routes an account can reach, whatever the
worker wrote and whatever an older release stored:

- the worker's result, on the job status and in the audit package: the value before and after
  pressing, the return, and the two fixed costs every result carries (a 15.00 press, a 45.00 grading
  fee);
- the collection: an estimated value on a row, in the list, the phone's change feed, Recently
  deleted and the portfolio.

The worker's stored result is evidence and is not changed; the values are left out on the way to the
account. No test here needs a real price source.
"""
import asyncio
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.models import db_models
from app.models.premium import PremiumGradeResult, PressingAnalysis
from tests.two_account_world import build_world

SUBMISSIONS = "/capture-submissions"
COLLECTION = "/api/collection"
APP = Path(__file__).resolve().parents[1] / "app"
# Every name under which the app hands out money it produced itself.
PRODUCED = {"estimated_current_value", "estimated_pressed_value", "estimated_pressing_cost", "estimated_grading_fee",
            "roi_percentage", "pressing_roi_percentage", "fmv_value", "fmv_total", "fmv_last_updated", "fmv_current",
            "fmv_potential", "total_value"}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    try:
        yield build_world(tmp_path_factory.mktemp("prices"), patch)
    finally:
        patch.undo()


def produced_money(payload, path=""):
    """Every produced money value in a response that is not empty, as ``path = value``."""
    found = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            here = f"{path}.{key}" if path else key
            if key in PRODUCED and value not in (None, 0, 0.0, [], ""):
                found.append(f"{here} = {value!r}")
            found += produced_money(value, here)
    elif isinstance(payload, list):
        for index, value in enumerate(payload):
            found += produced_money(value, f"{path}[{index}]")
    return found


def priced_book(world, who, name):
    """A graded book whose worker result carries a value before and after pressing and a return."""
    from app.services.capture_result_ingester import ingest_capture_result

    book = world.book(who, name, "ready")
    book.job = world.submit(who, book.id)
    pressing = PressingAnalysis(estimated_current_value=120.0, estimated_pressed_value=200.0, roi_percentage=33.3)
    body = json.dumps(PremiumGradeResult(comic_id=f"{who.name.upper()}-ONLY priced comic", current_grade="8.5",
                                         potential_grade="9.0", grade_confidence=0.9, pressing=pressing,
                                         ).model_dump(mode="json"), sort_keys=True).encode()
    digest = hashlib.sha256(body).hexdigest()
    with world.factory() as db:
        folder = db.get(db_models.CaptureJob, book.job).manifest_object_key.rsplit("/", 1)[0]
    key = f"{folder}/result-{digest}.json"
    handle, path = world.store.staging_file()
    with handle:
        handle.write(body)
    world.store.put_immutable(path, key, digest, len(body), "application/json")
    path.unlink(missing_ok=True)
    with world.factory() as db:
        assert ingest_capture_result(db, world.store, book.job, key, digest, attempt_count=1)
    book.result_key = key
    return book


def stored_estimate(world, item_id, value=250.0):
    """An estimated value on a row, as an older release could have left one."""
    with world.factory() as db:
        row = db.query(db_models.Collection).filter_by(id=item_id).execution_options(include_deleted=True).one()
        row.fmv_value, row.fmv_last_updated = value, datetime.now(timezone.utc)
        db.add(db_models.FMVHistory(collection_item_id=item_id, value=value, recorded_at=datetime.now(timezone.utc)))
        db.commit()


# --- the worker's result ---------------------------------------------------------------------------

def test_the_job_status_carries_no_money_the_app_produced(world):
    book = priced_book(world, world.alice, "prices-status")
    status = world.ok(world.alice, "GET", f"{SUBMISSIONS}/jobs/{book.job}").json()
    # Since M4.2 the status hands out no result at all (no AI grade before the audit, decision 16), so no money.
    assert status["status"] == "complete" and status["result"] is None
    assert produced_money(status) == []


def test_the_audit_package_carries_no_money_the_app_produced(world):
    book = priced_book(world, world.alice, "prices-package")
    package = world.ok(world.alice, "GET", f"{SUBMISSIONS}/{book.id}/audit-package").json()
    assert package["grade_result"]["current_grade"] == "8.5"                # the rest of the result is as the worker wrote it
    assert "recommendation" in package["grade_result"]["pressing"]
    assert produced_money(package) == []


def test_the_stored_result_is_left_as_the_worker_wrote_it(world):
    book = priced_book(world, world.alice, "prices-stored")
    world.ok(world.alice, "GET", f"{SUBMISSIONS}/jobs/{book.job}")
    world.ok(world.alice, "GET", f"{SUBMISSIONS}/{book.id}/audit-package")
    stored = json.loads(world.store.read(book.result_key))["pressing"]
    assert (stored["estimated_current_value"], stored["estimated_pressed_value"], stored["estimated_pressing_cost"]) == (120.0, 200.0, 15.0)


# --- the collection --------------------------------------------------------------------------------

def test_a_comic_is_filed_with_no_estimated_value(world):
    from app.services.capture_collection import sync_completed_capture_collection

    book = priced_book(world, world.alice, "prices-filed")
    world.ok(world.alice, "PUT", f"{SUBMISSIONS}/{book.id}/review", json=world.review_body(world.alice, book.id))
    with world.factory() as db:
        row = db.query(db_models.CaptureAuditReview).filter_by(submission_id=book.id).one()
        row.state, row.completed_at = "completed", datetime.now(timezone.utc)
        db.commit()
    with world.factory() as db:
        item = sync_completed_capture_collection(db, world.store, submission_id=book.id, user_id=world.alice.sub)
        db.commit()
        assert item.fmv_value is None
        assert (item.extra_data or {}).get("valuation_source") is None


def test_an_estimate_an_older_release_stored_is_not_served(world):
    kept = world.item(world.alice, "Priced by an older release")
    stored_estimate(world, kept)
    binned = world.deleted_item(world.alice, "Priced, then binned")
    stored_estimate(world, binned, 75.0)

    listing = world.ok(world.alice, "GET", f"{COLLECTION}/", params={"limit": 200}).json()
    assert any(item["id"] == kept for item in listing["items"])
    assert produced_money(listing) == []
    assert produced_money(world.ok(world.alice, "GET", f"{COLLECTION}/{kept}").json()) == []
    edited = world.ok(world.alice, "PATCH", f"{COLLECTION}/{kept}", json={
        "op_id": "prices-off-edit-1", "edited_at": datetime.now(timezone.utc).isoformat(), "fields": {"purchase_price": 12.5}}).json()
    assert produced_money(edited) == []
    feed = world.ok(world.alice, "GET", f"{COLLECTION}/changes").json()
    assert any(row.get("id") == kept for row in feed["items"])
    assert produced_money(feed) == []

    deleted = world.ok(world.alice, "GET", f"{COLLECTION}/deleted").json()
    assert any(row["id"] == binned for row in deleted["items"])
    assert produced_money(deleted) == []
    by_value = world.call(world.alice, "GET", f"{COLLECTION}/deleted", params={"sort": "fmv"})
    assert by_value.status_code == 200 and produced_money(by_value.json()) == []     # an older page's sort still answers

    portfolio = world.ok(world.alice, "GET", f"{COLLECTION}/portfolio").json()
    assert produced_money(portfolio) == []
    assert (portfolio["history"], portfolio["gainers"], portfolio["losers"]) == ([], [], [])


def test_what_the_owner_paid_is_still_theirs_to_see(world):
    item = world.item(world.alice, "Paid for")
    world.ok(world.alice, "PATCH", f"{COLLECTION}/{item}", json={
        "op_id": "prices-off-paid-1", "edited_at": datetime.now(timezone.utc).isoformat(), "fields": {"purchase_price": 40}})
    assert world.ok(world.alice, "GET", f"{COLLECTION}/{item}").json()["purchase_price"] == 40
    feed = world.ok(world.alice, "GET", f"{COLLECTION}/changes").json()["items"]
    assert next(row for row in feed if row.get("id") == item)["purchase_price"] == 40


# --- no made-up price ------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["stub", "real"])
def test_no_price_comes_out_when_no_source_answers(monkeypatch, mode):
    from app.api.dependencies import get_settings
    from app.services import pricing_providers

    settings = get_settings()
    monkeypatch.setattr(settings, "live_pricing_mode", mode, raising=False)
    monkeypatch.setattr(settings, "pricing_provider_key", None, raising=False)
    monkeypatch.setattr(settings, "ebay_sbx_app_id", None, raising=False)

    async def nothing(*_args, **_kwargs):
        return None
    monkeypatch.setattr(pricing_providers, "get_gocollect_price", nothing)
    assert asyncio.run(pricing_providers.get_composite_price("Amazing Spider-Man #300", "9.4")) is None


def test_the_made_up_price_tables_are_gone():
    """A price curve by grade and a number hashed from the title were kept "as a fallback". Nothing read
    them; they are removed so nothing can start to."""
    assert "GRADE_PRICE_CURVE" not in (APP / "core" / "roi_simulation.py").read_text()
    providers = (APP / "services" / "pricing_providers.py").read_text()
    assert "_deterministic_base" not in providers and "fake values" not in providers


def test_a_listing_draft_is_not_given_a_price_nobody_set(monkeypatch):
    from fastapi import HTTPException

    from app.api import routes_inventory
    from app.models.inventory import InventoryItem, ListingPricing

    item = InventoryItem(id="item-1", user_id="dealer", issue_id="gcd:1", series_name="Synthetic", issue_number="4", publisher="Example")
    monkeypatch.setitem(routes_inventory._inventory_items, item.id, item)
    ask = routes_inventory.CreateListingDraftRequest(inventory_item_id=item.id, provider="ebay")
    with pytest.raises(HTTPException) as refused:
        asyncio.run(routes_inventory.create_listing_draft(ask))
    assert refused.value.status_code == 422 and "price" in str(refused.value.detail).lower()

    priced = routes_inventory.CreateListingDraftRequest(inventory_item_id=item.id, provider="ebay", pricing=ListingPricing(price=80.0))
    assert asyncio.run(routes_inventory.create_listing_draft(priced)).pricing.price == 80.0
