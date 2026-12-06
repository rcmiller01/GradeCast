"""Recently deleted: 30-day soft delete for collection items.

Written BEFORE the implementation (docs/PLAN_20261008_recently_deleted_backend.md).
Every test here is expected to fail until migration 025, the session read filter,
``app/services/recently_deleted.py``, the new endpoints and the purge job exist.

The tests run on SQLite so they need no Postgres server. Two Postgres-only column
types are swapped for portable ones inside the fixture and restored afterwards.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import JSON, create_engine, event, select
from sqlalchemy.dialects import sqlite as sqlite_dialect
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import database
from app.models import db_models
from app.models.db_models import Collection, CollectionCoverImage, FMVHistory, MarketValueMatch, MarketValueReading, Scan

try:  # pgvector is only needed to compile the cover_embedding column on SQLite
    from pgvector.sqlalchemy import Vector

    @compiles(Vector, "sqlite")
    def _vector_as_blob(_type, _compiler, **_kw):
        return "BLOB"
except ImportError:  # pragma: no cover
    pass


@compiles(ARRAY, "sqlite")
def _array_as_text(_type, _compiler, **_kw):
    return "TEXT"


UTC = timezone.utc
NOW = datetime(2026, 10, 9, 12, 0, tzinfo=UTC)
USER = "user-1"
OTHER = "user-2"


def _rd():
    """Import the new module inside each test so a missing module fails that test only."""
    from app.services import recently_deleted

    return recently_deleted


# --------------------------------------------------------------------------- fixtures


@pytest.fixture
def factory(monkeypatch):
    # StaticPool: one shared in-memory database for the TestClient's worker thread too.
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    original_tags = Collection.__table__.c.tags.type
    Collection.__table__.c.tags.type = JSON()
    tables = [Collection, Scan, FMVHistory, CollectionCoverImage, MarketValueMatch, MarketValueReading]
    event_model = getattr(db_models, "CollectionEvent", None)
    if event_model is not None:
        tables.append(event_model)
    for model in tables:
        model.__table__.create(engine)

    session_factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setattr(database, "_SessionLocal", session_factory)
    yield session_factory
    Collection.__table__.c.tags.type = original_tags
    engine.dispose()


def add_comic(factory, user=USER, title="Amazing Spider-Man", issue="129", **fields) -> str:
    with factory() as db:
        item = Collection(user_id=user, title=title, issue_number=issue, tags=[], **fields)
        db.add(item)
        db.commit()
        return item.id


def add_children(factory, item_id, user=USER):
    with factory() as db:
        db.add(Scan(user_id=user, collection_item_id=item_id, image_url="s3://scan",
                    grade_result={"grade": 8.0}))
        db.add(FMVHistory(collection_item_id=item_id, grade=Decimal("8.0"), value=Decimal("100.00"),
                          source="manual"))
        db.add(CollectionCoverImage(collection_item_id=item_id, user_id=user, side="front",
                                    image_uri="file:///cover.jpg"))
        db.commit()


def set_deleted_at(factory, item_id, when):
    with factory() as db:
        db.execute(Collection.__table__.update().where(Collection.id == item_id).values(deleted_at=when))
        db.commit()


def raw_row(factory, item_id):
    """The row as stored, soft-deleted or not (bypasses the read filter)."""
    with factory() as db:
        return db.execute(
            select(Collection).where(Collection.id == item_id).execution_options(include_deleted=True)
        ).scalars().first()


def count(factory, model) -> int:
    with factory() as db:
        return len(db.execute(select(model).execution_options(include_deleted=True)).scalars().all())


def service():
    from app.services.postgres_collection_adapter import get_collection_service

    return get_collection_service()


# ------------------------------------------------- 1. days left and labels (pure logic)


@pytest.mark.parametrize(
    "deleted, now, tz, expected",
    [
        (datetime(2026, 9, 9, 14, 0, tzinfo=UTC), datetime(2026, 9, 10, 9, 0, tzinfo=UTC), "UTC", 29),
        (datetime(2026, 9, 9, 14, 0, tzinfo=UTC), datetime(2026, 10, 8, 9, 0, tzinfo=UTC), "UTC", 1),
        (datetime(2026, 9, 9, 14, 0, tzinfo=UTC), datetime(2026, 10, 9, 1, 0, tzinfo=UTC), "UTC", 0),
        (datetime(2026, 9, 9, 14, 0, tzinfo=UTC), datetime(2026, 10, 9, 23, 0, tzinfo=UTC), "UTC", 0),
        (datetime(2026, 9, 9, 14, 0, tzinfo=UTC), datetime(2026, 10, 12, 9, 0, tzinfo=UTC), "UTC", 0),
    ],
)
def test_days_left_counts_calendar_days_to_expiry(deleted, now, tz, expected):
    assert _rd().days_left(deleted, now, ZoneInfo(tz)) == expected


def test_days_left_uses_the_node_time_zone():
    # Deleted Sep 9, 22:00 New York. It expires Oct 9, 22:00 New York = Oct 10 02:00 UTC.
    deleted = datetime(2026, 9, 10, 2, 0, tzinfo=UTC)
    now = datetime(2026, 10, 9, 16, 0, tzinfo=UTC)  # Oct 9, 12:00 New York
    assert _rd().days_left(deleted, now, ZoneInfo("America/New_York")) == 0  # expires today there
    assert _rd().days_left(deleted, now, ZoneInfo("UTC")) == 1  # but tomorrow in UTC


def test_retention_is_thirty_days_and_expiry_is_exact():
    rd = _rd()
    deleted = datetime(2026, 9, 9, 14, 0, tzinfo=UTC)
    assert rd.RETENTION_DAYS == 30
    assert rd.expires_at(deleted) == deleted + timedelta(days=30)


@pytest.mark.parametrize(
    "days, label, soon",
    [
        (24, "24 days left", False),
        (4, "4 days left", False),
        (3, "Expires in 3 days", True),
        (2, "Expires in 2 days", True),
        (1, "Expires tomorrow", True),
        (0, "Expires today", True),
    ],
)
def test_expiry_labels_never_rely_on_colour_alone(days, label, soon):
    rd = _rd()
    assert rd.expiry_label(days) == label
    assert rd.is_expiring_soon(days) is soon


# --------------------------------------- 2. the read filter is the single chokepoint


def test_delete_item_is_soft_and_the_row_keeps_its_deletion_time(factory):
    item_id = add_comic(factory)
    assert service().delete_item(item_id, user_id=USER) is True
    row = raw_row(factory, item_id)
    assert row is not None, "a deleted comic must stay in the table for 30 days"
    assert row.deleted_at is not None


def test_deleted_comic_disappears_from_get_list_stats_and_search(factory):
    keep = add_comic(factory, title="Giant-Size X-Men", issue="1", fmv_value=Decimal("900"))
    gone = add_comic(factory, title="Hulk", issue="181")
    service().delete_item(gone, user_id=USER)

    svc = service()
    assert raw_row(factory, gone) is not None, "hidden, not erased"
    assert svc.get_item(gone, user_id=USER) is None
    assert [i.id for i in svc.list_items(user_id=USER)] == [keep]
    assert svc.get_stats(user_id=USER).total_items == 1
    assert svc.list_items(user_id=USER, search="Hulk") == []


def test_hook_filters_plain_sessions_and_joins_not_just_the_service(factory):
    gone = add_comic(factory)
    add_children(factory, gone)
    set_deleted_at(factory, gone, NOW)
    with factory() as db:
        assert db.query(Collection).count() == 0
        joined = db.query(FMVHistory).join(Collection, Collection.id == FMVHistory.collection_item_id).all()
        assert joined == [], "price history of a deleted comic must not feed portfolio charts"


def test_include_deleted_option_is_the_only_way_to_see_deleted_rows(factory):
    gone = add_comic(factory)
    set_deleted_at(factory, gone, NOW)
    with factory() as db:
        assert db.execute(select(Collection)).scalars().all() == []
        rows = db.execute(select(Collection).execution_options(include_deleted=True)).scalars().all()
        assert [r.id for r in rows] == [gone]


def test_deleting_twice_reports_not_found_the_second_time(factory):
    item_id = add_comic(factory)
    assert service().delete_item(item_id, user_id=USER) is True
    assert service().delete_item(item_id, user_id=USER) is False


def test_no_raw_sql_reads_collections_without_the_deleted_filter():
    """ORM reads go through the session hook; raw SQL does not, so each use must filter itself."""
    app_dir = Path(__file__).resolve().parents[1] / "app"
    # SQL "FROM collections", not the Python "from collections import ..." / "from collections.abc".
    pattern = re.compile(r"(?:from|join)\s+collections(?![\w.])(?!\s+import)", re.IGNORECASE)
    offenders = []
    for path in app_dir.rglob("*.py"):
        if "models" in path.parts:
            continue
        text = path.read_text()
        for match in pattern.finditer(text):
            line_start = text.rfind("\n", 0, match.start()) + 1
            if text[line_start:match.start()].lstrip().startswith("#"):
                continue
            window = text[max(0, match.start() - 400): match.end() + 600]
            if "deleted_at" not in window:
                offenders.append(f"{path.relative_to(app_dir.parent)}:{text.count(chr(10), 0, match.start()) + 1}")
    assert offenders == []


# ----------------------------------------------------------------- 3. soft delete (bulk)


def test_soft_delete_bulk_is_owner_scoped_and_returns_what_it_changed(factory):
    mine_a, mine_b = add_comic(factory), add_comic(factory, title="Hulk")
    theirs = add_comic(factory, user=OTHER)
    deleted = _rd().soft_delete(USER, [mine_a, mine_b, theirs, "no-such-id"], now=NOW)
    assert sorted(deleted) == sorted([mine_a, mine_b])
    assert raw_row(factory, theirs).deleted_at is None


def test_soft_delete_stamps_the_supplied_time(factory):
    item_id = add_comic(factory)
    _rd().soft_delete(USER, [item_id], now=NOW)
    stamped = raw_row(factory, item_id).deleted_at
    assert stamped.replace(tzinfo=UTC) == NOW


# -------------------------------------------------------------------------- 4. restore


def test_restore_brings_back_children_original_added_date_and_totals(factory):
    item_id = add_comic(factory, fmv_value=Decimal("250"))
    add_children(factory, item_id)
    added = raw_row(factory, item_id).created_at
    _rd().soft_delete(USER, [item_id], now=NOW)
    assert service().get_stats(user_id=USER).total_items == 0

    result = _rd().restore(USER, [item_id])

    assert result[item_id]["restored"] is True
    row = raw_row(factory, item_id)
    assert row.deleted_at is None
    assert row.created_at == added
    assert service().get_stats(user_id=USER).total_items == 1
    assert (count(factory, Scan), count(factory, FMVHistory), count(factory, CollectionCoverImage)) == (1, 1, 1)


def test_restore_ignores_live_rows_other_owners_and_unknown_ids(factory):
    live = add_comic(factory)
    theirs = add_comic(factory, user=OTHER)
    _rd().soft_delete(OTHER, [theirs], now=NOW)
    result = _rd().restore(USER, [live, theirs, "no-such-id"])
    assert {k: v["restored"] for k, v in result.items()} == {live: False, theirs: False, "no-such-id": False}
    assert raw_row(factory, theirs).deleted_at is not None


def test_restore_flags_a_possible_duplicate_by_cert_number_but_still_restores(factory):
    first = add_comic(factory, certification_number="1234567001")
    _rd().soft_delete(USER, [first], now=NOW)
    add_comic(factory, title="Amazing Spider-Man", certification_number="1234567001")
    result = _rd().restore(USER, [first])
    assert result[first] == {"restored": True, "possible_duplicate": True}


def test_restore_without_a_cert_clash_is_not_flagged(factory):
    item_id = add_comic(factory, certification_number="1")
    _rd().soft_delete(USER, [item_id], now=NOW)
    assert _rd().restore(USER, [item_id])[item_id]["possible_duplicate"] is False


# ------------------------------------------------- 5. delete forever and empty (permanent)


@pytest.mark.parametrize("action", ["delete_forever", "empty", "expiry"])
def test_purge_removes_only_the_purged_comics_pricing(factory, action):
    gone = add_comic(factory)
    restored = add_comic(factory)
    theirs = add_comic(factory, user=OTHER)
    with factory.begin() as db:
        for owner, comic in ((USER, gone), (USER, restored), (OTHER, theirs)):
            db.add(MarketValueMatch(user_id=owner, collection_id=comic, source="pricecharting",
                                    state="matched", product_id="123"))
            for amount in (100, 200):
                db.add(MarketValueReading(user_id=owner, collection_id=comic, source="pricecharting",
                                          product_id="123", prices={"8.0": amount}, fetched_at=NOW))

    rd = _rd()
    rd.soft_delete(USER, [gone, restored], now=NOW - timedelta(days=30))
    rd.soft_delete(OTHER, [theirs], now=NOW)
    assert rd.restore(USER, [restored])[restored]["restored"]
    if action == "delete_forever":
        assert rd.purge(USER, [gone, restored, theirs]) == 1
    elif action == "empty":
        assert rd.empty(USER) == 1
    else:
        assert rd.purge_expired(now=NOW) == 1

    assert raw_row(factory, gone) is None
    assert raw_row(factory, restored).deleted_at is None
    assert rd.restore(OTHER, [theirs])[theirs]["restored"]
    with factory() as db:
        matches = {(r.user_id, r.collection_id, r.product_id) for r in db.query(MarketValueMatch)}
        readings = sorted((r.user_id, r.collection_id, r.prices["8.0"]) for r in db.query(MarketValueReading))
    survivors = [(USER, restored), (OTHER, theirs)]
    assert (matches, readings) == (
        {(owner, comic, "123") for owner, comic in survivors},
        sorted((owner, comic, amount) for owner, comic in survivors for amount in (100, 200)),
    )


def test_price_refresh_finishing_after_delete_forever_leaves_no_reading(factory):
    from app.services import market_values

    comic = add_comic(factory)
    with factory.begin() as db:
        db.add(MarketValueMatch(user_id=USER, collection_id=comic, source=market_values.SOURCE,
                                state="matched", product_id="123"))

    class Provider:
        def product(self, product_id):
            assert product_id == "123"
            _rd().soft_delete(USER, [comic])
            assert _rd().purge(USER, [comic]) == 1
            return {"loose-price": 100}

    with factory() as db:
        result = market_values.daily_refresh(db, Provider(), [USER], now=NOW)
    assert (result["refreshed"], count(factory, MarketValueReading)) == (0, 0)


def test_purge_refuses_a_comic_that_is_not_in_recently_deleted(factory):
    live = add_comic(factory)
    assert _rd().purge(USER, [live]) == 0
    assert raw_row(factory, live) is not None


def test_purge_hard_deletes_a_deleted_comic_and_its_children(factory):
    gone = add_comic(factory)
    add_children(factory, gone)
    _rd().soft_delete(USER, [gone], now=NOW)
    assert _rd().purge(USER, [gone]) == 1
    assert raw_row(factory, gone) is None
    assert (count(factory, FMVHistory), count(factory, CollectionCoverImage)) == (0, 0)


def test_purge_cannot_touch_another_owners_deleted_comic(factory):
    theirs = add_comic(factory, user=OTHER)
    _rd().soft_delete(OTHER, [theirs], now=NOW)
    assert _rd().purge(USER, [theirs]) == 0
    assert raw_row(factory, theirs) is not None


def test_empty_removes_only_this_owners_deleted_comics(factory):
    live = add_comic(factory)
    mine_gone = add_comic(factory, title="Hulk")
    theirs_gone = add_comic(factory, user=OTHER)
    _rd().soft_delete(USER, [mine_gone], now=NOW)
    _rd().soft_delete(OTHER, [theirs_gone], now=NOW)
    assert _rd().empty(USER) == 1
    assert raw_row(factory, mine_gone) is None
    assert raw_row(factory, live) is not None
    assert raw_row(factory, theirs_gone) is not None


# ------------------------------------------------------------------- 6. the deleted list


def _deleted(factory, title, days_ago, fmv=None, user=USER, issue="1"):
    item_id = add_comic(factory, user=user, title=title, issue=issue,
                        **({"fmv_value": Decimal(str(fmv))} if fmv is not None else {}))
    set_deleted_at(factory, item_id, NOW - timedelta(days=days_ago, hours=1))
    return item_id


def test_list_defaults_to_soonest_to_expire_first(factory):
    newest = _deleted(factory, "B", 2)
    oldest = _deleted(factory, "A", 20)
    middle = _deleted(factory, "C", 10)
    page = _rd().list_deleted(USER, now=NOW)
    assert [i["id"] for i in page["items"]] == [oldest, middle, newest]


@pytest.mark.parametrize(
    "sort, direction, expected",
    [
        ("deleted", "desc", ["new", "mid", "old"]),
        ("title", "asc", ["mid", "old", "new"]),  # Alpha, Omega, Zeta
        ("fmv", "desc", ["new", "mid", "old"]),  # prices are off (M2.8): an old page's sort by value falls back to the date
    ],
)
def test_list_sorts(factory, sort, direction, expected):
    ids = {
        "new": _deleted(factory, "Zeta", 1, fmv=200),
        "mid": _deleted(factory, "Alpha", 5, fmv=50),
        "old": _deleted(factory, "Omega", 9, fmv=900),
    }
    page = _rd().list_deleted(USER, sort=sort, direction=direction, now=NOW)
    assert [i["id"] for i in page["items"]] == [ids[k] for k in expected]


def test_list_reports_count_and_days_left_with_no_value_and_isolates_owners(factory):
    a = _deleted(factory, "A", 27, fmv=100)  # deleted 27d1h ago: expires on the 12th, 3 calendar days out
    _deleted(factory, "B", 3, fmv=50.5)
    _deleted(factory, "Theirs", 3, fmv=999, user=OTHER)
    add_comic(factory, title="Still live", fmv_value=Decimal("7"))
    page = _rd().list_deleted(USER, now=NOW)
    assert page["count"] == 2
    assert page["fmv_total"] == 0          # prices are off for the alpha (M2.8): stored estimates are not added up
    assert all(item["fmv_value"] is None for item in page["items"])
    first = page["items"][0]
    assert first["id"] == a
    assert first["days_left"] == 3
    assert first["expires_at"] and first["deleted_at"]


def test_list_search_and_paging(factory):
    for i in range(5):
        _deleted(factory, f"Hulk {i}", i + 1)
    _deleted(factory, "Thor", 6)
    hits = _rd().list_deleted(USER, q="hulk", page=1, size=2, now=NOW)
    assert hits["count"] == 5 and len(hits["items"]) == 2
    second = _rd().list_deleted(USER, q="hulk", page=3, size=2, now=NOW)
    assert len(second["items"]) == 1


# --------------------------------------------------------- 7. the 30-day purge job


def test_purge_expired_removes_day_30_and_never_day_29(factory):
    exactly_30 = add_comic(factory, title="Thirty")
    over_30 = add_comic(factory, title="Over")
    almost_30 = add_comic(factory, title="Almost")
    live = add_comic(factory, title="Live")
    for item_id, delta in [(exactly_30, timedelta(days=30)), (over_30, timedelta(days=45)),
                           (almost_30, timedelta(days=30) - timedelta(seconds=1))]:
        add_children(factory, item_id)
        set_deleted_at(factory, item_id, NOW - delta)

    assert _rd().purge_expired(now=NOW) == 2

    assert raw_row(factory, exactly_30) is None and raw_row(factory, over_30) is None
    assert raw_row(factory, almost_30) is not None, "never purge early"
    assert raw_row(factory, live) is not None
    assert count(factory, FMVHistory) == 1  # only the surviving comic's history remains


def test_purge_expired_catch_up_is_idempotent(factory):
    item_id = add_comic(factory)
    set_deleted_at(factory, item_id, NOW - timedelta(days=40))
    assert _rd().purge_expired(now=NOW) == 1
    assert _rd().purge_expired(now=NOW + timedelta(days=1)) == 0


def test_purge_expired_records_one_event_per_owner(factory):
    for _ in range(2):
        set_deleted_at(factory, add_comic(factory), NOW - timedelta(days=31))
    set_deleted_at(factory, add_comic(factory, user=OTHER), NOW - timedelta(days=31))
    _rd().purge_expired(now=NOW)
    events = db_models.CollectionEvent
    with factory() as db:
        rows = db.execute(select(events).where(events.event == "purged_expired")).scalars().all()
    by_user = {r.user_id: r.detail["count"] for r in rows}
    assert by_user == {USER: 2, OTHER: 1}


def test_purge_job_is_scheduled_daily_at_three_node_time():
    from apscheduler.schedulers.background import BackgroundScheduler

    rd = _rd()
    scheduler = BackgroundScheduler(timezone=rd.node_timezone())
    job = rd.register_purge_job(scheduler)
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert (fields["hour"], fields["minute"]) == ("3", "0")


# ------------------------------------------------------------------ 8. activity log


def test_restore_and_soft_delete_are_logged_and_survive_a_hard_delete(factory):
    item_id = add_comic(factory)
    _rd().soft_delete(USER, [item_id], now=NOW)
    _rd().restore(USER, [item_id])
    _rd().soft_delete(USER, [item_id], now=NOW)
    _rd().purge(USER, [item_id])
    events = db_models.CollectionEvent
    with factory() as db:
        kinds = [r.event for r in db.execute(select(events).where(events.item_id == item_id)
                                             .order_by(events.at, events.id)).scalars().all()]
    assert kinds.count("deleted") == 2 and "restored" in kinds and "deleted_forever" in kinds


# -------------------------------------------- 9. premium finalize must not resurrect


def test_finalize_upsert_skips_a_deleted_comic_instead_of_resurrecting_it(factory, monkeypatch):
    from app.services import postgres_collection_service as pcs

    monkeypatch.setattr(pcs, "insert", sqlite_dialect.insert)  # ON CONFLICT exists on SQLite too
    svc = pcs.PostgresCollectionService() if hasattr(pcs, "PostgresCollectionService") else pcs.get_collection_service()
    first = svc.upsert_by_job_id(user_id=USER, job_id="job-1", title="Original", grade=8.0)
    _rd().soft_delete(USER, [first.id], now=NOW)

    again = svc.upsert_by_job_id(user_id=USER, job_id="job-1", title="Changed by re-finalize", grade=9.0)

    assert again is None
    row = raw_row(factory, first.id)
    assert row.deleted_at is not None and row.title == "Original"
    assert count(factory, Collection) == 1, "no second row for the same job"


# ------------------------------------------------------------------ 10. HTTP surface


@pytest.fixture
def client(factory):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import collection
    from app.core.auth import get_current_user

    app = FastAPI()
    app.include_router(collection.router)
    app.dependency_overrides[get_current_user] = lambda: {"sub": USER}
    return TestClient(app)


def test_delete_endpoint_is_soft_and_returns_the_expiry(client, factory):
    item_id = add_comic(factory)
    response = client.delete(f"/api/collection/{item_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True and body["deleted_at"] and body["expires_at"]
    assert raw_row(factory, item_id).deleted_at is not None


def test_bulk_delete_endpoint(client, factory):
    a, b = add_comic(factory), add_comic(factory, title="Hulk")
    response = client.post("/api/collection/delete", json={"ids": [a, b]})
    assert response.status_code == 200
    assert sorted(response.json()["deleted"]) == sorted([a, b])


def test_deleted_list_route_is_not_swallowed_by_the_item_id_route(client, factory):
    gone = add_comic(factory, fmv_value=Decimal("40"))
    set_deleted_at(factory, gone, NOW - timedelta(days=2))
    response = client.get("/api/collection/deleted")
    assert response.status_code == 200, "GET /deleted must be registered before GET /{item_id}"
    body = response.json()
    assert body["count"] == 1 and body["fmv_total"] == 0
    assert body["items"][0]["id"] == gone and "days_left" in body["items"][0]


def test_restore_purge_and_empty_endpoints(client, factory):
    a, b, c = add_comic(factory), add_comic(factory, title="B"), add_comic(factory, title="C")
    for item_id in (a, b, c):
        set_deleted_at(factory, item_id, NOW - timedelta(days=1))

    restored = client.post("/api/collection/deleted/restore", json={"ids": [a]}).json()
    assert restored["results"][a]["restored"] is True

    purged = client.post("/api/collection/deleted/purge", json={"ids": [a, b]}).json()
    assert purged["purged"] == 1, "a is live again, so only b may be deleted forever"

    emptied = client.delete("/api/collection/deleted").json()
    assert emptied["purged"] == 1
    assert raw_row(factory, a) is not None and raw_row(factory, b) is None and raw_row(factory, c) is None
