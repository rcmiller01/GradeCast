"""Collection change feed (phase 1 of docs/PLAN_20261009_one_collection_android_sync.md).

Written BEFORE the implementation. Every test is expected to fail until migration 026
(``change_seq`` on ``collections`` and ``collection_events``), the model columns and
``GET /api/collection/changes`` exist.

Contract under test:

    GET /api/collection/changes?cursor=<int>&limit=<1..500>
    -> {"items": [<item dict> + "change_seq" + "deleted_at"], "purged": [<item id>],
        "cursor": <int>, "has_more": <bool>}

Rows come back in ``change_seq`` order. A soft-deleted row is a tombstone (``deleted_at`` set).
A row removed for good (Delete forever, Empty, the 30-day purge) has left ``items`` and its id
is listed in ``purged``. Cursor 0 is a full sync. Only the caller's rows are ever returned.

Runs on SQLite; the Postgres trigger is checked by reading the migration.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import JSON, create_engine, event, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import database
from app.models import db_models
from app.models.db_models import Collection, CollectionCoverImage, CollectionEvent, FMVHistory, MarketValueMatch, MarketValueReading, Scan

try:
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
USER = "user-1"
OTHER = "user-2"
MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "026_collection_change_feed.py"


@pytest.fixture(autouse=True)
def sync_on(monkeypatch):
    # These tests exercise the gated phone routes; the gates themselves are tested in test_collection_sync_mode.py.
    monkeypatch.setenv("COLLECTION_SYNC_DEFAULT", "full")


@pytest.fixture
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    original_tags = Collection.__table__.c.tags.type
    Collection.__table__.c.tags.type = JSON()
    for model in (Collection, Scan, FMVHistory, CollectionCoverImage, CollectionEvent,
                  MarketValueMatch, MarketValueReading):
        model.__table__.create(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setattr(database, "_SessionLocal", session_factory)
    yield session_factory
    Collection.__table__.c.tags.type = original_tags
    engine.dispose()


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


def add_comic(factory, user=USER, title="Amazing Spider-Man", issue="129", **fields) -> str:
    with factory() as db:
        item = Collection(user_id=user, title=title, issue_number=issue, tags=[], **fields)
        db.add(item)
        db.commit()
        return item.id


def edit(factory, item_id, **fields):
    with factory() as db:
        row = db.execute(select(Collection).where(Collection.id == item_id)).scalars().one()
        for key, value in fields.items():
            setattr(row, key, value)
        db.commit()


def rd():
    from app.services import recently_deleted

    return recently_deleted


def feed(client, cursor=0, limit=500):
    response = client.get("/api/collection/changes", params={"cursor": cursor, "limit": limit})
    assert response.status_code == 200, response.text
    return response.json()


def ids(body):
    return [item["id"] for item in body["items"]]


# ------------------------------------------------------------------ the sequence itself


def test_every_row_gets_an_increasing_change_seq(factory):
    first = add_comic(factory, title="A")
    second = add_comic(factory, title="B")
    with factory() as db:
        rows = {r.id: r.change_seq for r in db.execute(select(Collection)).scalars()}
    assert rows[first] is not None and rows[second] is not None
    assert rows[second] > rows[first]


def test_an_edit_moves_the_row_to_a_newer_change_seq(factory):
    item = add_comic(factory)
    other = add_comic(factory, title="Other")
    with factory() as db:
        before = db.get(Collection, item).change_seq
    edit(factory, item, notes="signed")
    with factory() as db:
        after = db.get(Collection, item).change_seq
        untouched = db.get(Collection, other).change_seq
    assert after > before
    assert untouched < after


def test_a_bulk_core_update_also_bumps_change_seq(factory):
    item = add_comic(factory)
    with factory() as db:
        before = db.get(Collection, item).change_seq
        db.execute(Collection.__table__.update().where(Collection.id == item).values(notes="bulk"))
        db.commit()
    with factory() as db:
        assert db.get(Collection, item).change_seq > before


def test_events_share_the_same_ordering(factory):
    item = add_comic(factory)
    rd().soft_delete(USER, [item])
    rd().purge(USER, [item])
    with factory() as db:
        events = db.execute(select(CollectionEvent).order_by(CollectionEvent.change_seq)).scalars().all()
    assert [e.event for e in events] == ["deleted", "deleted_forever"]
    assert all(e.change_seq is not None for e in events)


# ---------------------------------------------------------------------- the feed


def test_cursor_zero_is_a_full_sync_in_order(client, factory):
    a = add_comic(factory, title="A")
    b = add_comic(factory, title="B")
    c = add_comic(factory, title="C")
    body = feed(client)
    assert ids(body) == [a, b, c]
    seqs = [item["change_seq"] for item in body["items"]]
    assert seqs == sorted(seqs) and len(set(seqs)) == 3
    assert body["cursor"] == seqs[-1]
    assert body["has_more"] is False and body["purged"] == []


def test_using_the_returned_cursor_returns_nothing_new(client, factory):
    add_comic(factory)
    first = feed(client)
    again = feed(client, cursor=first["cursor"])
    assert again["items"] == [] and again["purged"] == []
    assert again["cursor"] == first["cursor"] and again["has_more"] is False


def test_an_edit_shows_up_once_and_only_that_row(client, factory):
    a = add_comic(factory, title="A")
    b = add_comic(factory, title="B")
    cursor = feed(client)["cursor"]
    edit(factory, b, notes="changed")
    body = feed(client, cursor=cursor)
    assert ids(body) == [b]
    assert body["items"][0]["notes"] == "changed"
    assert a not in ids(body)
    assert feed(client, cursor=body["cursor"])["items"] == []


def test_a_new_row_after_the_cursor_is_returned(client, factory):
    add_comic(factory, title="A")
    cursor = feed(client)["cursor"]
    new = add_comic(factory, title="New")
    assert ids(feed(client, cursor=cursor)) == [new]


def test_soft_delete_is_a_tombstone_with_deleted_at(client, factory):
    item = add_comic(factory)
    cursor = feed(client)["cursor"]
    rd().soft_delete(USER, [item])
    body = feed(client, cursor=cursor)
    assert ids(body) == [item]
    assert body["items"][0]["deleted_at"] is not None
    assert body["purged"] == []


def test_restore_returns_the_row_live_again(client, factory):
    item = add_comic(factory)
    rd().soft_delete(USER, [item])
    cursor = feed(client)["cursor"]
    rd().restore(USER, [item])
    body = feed(client, cursor=cursor)
    assert ids(body) == [item]
    assert body["items"][0]["deleted_at"] is None


def test_delete_forever_lists_the_id_as_purged_and_drops_the_item(client, factory):
    item = add_comic(factory)
    keep = add_comic(factory, title="Keep")
    rd().soft_delete(USER, [item])
    cursor = feed(client)["cursor"]
    rd().purge(USER, [item])
    body = feed(client, cursor=cursor)
    assert body["purged"] == [item]
    assert item not in ids(body)
    assert keep not in ids(body)
    assert body["cursor"] > cursor


def test_empty_recently_deleted_lists_every_purged_id(client, factory):
    one = add_comic(factory, title="One")
    two = add_comic(factory, title="Two")
    rd().soft_delete(USER, [one, two])
    cursor = feed(client)["cursor"]
    rd().empty(USER)
    assert sorted(feed(client, cursor=cursor)["purged"]) == sorted([one, two])


def test_the_thirty_day_purge_lists_its_ids(client, factory):
    old = add_comic(factory, title="Old")
    now = datetime(2026, 10, 9, 12, 0, tzinfo=UTC)
    with factory() as db:
        db.execute(Collection.__table__.update().where(Collection.id == old)
                   .values(deleted_at=now - timedelta(days=31)))
        db.commit()
    cursor = feed(client)["cursor"]
    assert rd().purge_expired(now) == 1
    assert feed(client, cursor=cursor)["purged"] == [old]


def test_a_full_sync_after_a_purge_still_reports_the_purged_id(client, factory):
    gone = add_comic(factory, title="Gone")
    rd().soft_delete(USER, [gone])
    rd().purge(USER, [gone])
    body = feed(client)
    assert gone in body["purged"] and gone not in ids(body)


def test_rows_and_purges_come_back_in_one_cursor_order(client, factory):
    first = add_comic(factory, title="First")
    second = add_comic(factory, title="Second")
    rd().soft_delete(USER, [first])
    rd().purge(USER, [first])
    edit(factory, second, notes="after purge")
    page = feed(client, limit=500)
    assert page["purged"] == [first] and ids(page) == [second]
    # a client that stopped just before the purge still gets the purge and the later edit
    with factory() as db:
        purge_seq = db.execute(select(CollectionEvent.change_seq)
                               .where(CollectionEvent.event == "deleted_forever")).scalar()
    tail = feed(client, cursor=purge_seq - 1)
    assert tail["purged"] == [first] and ids(tail) == [second]
    assert feed(client, cursor=purge_seq)["purged"] == []


# --------------------------------------------------------------------- paging


def test_paging_covers_every_row_once(client, factory):
    created = [add_comic(factory, title=f"Book {n}") for n in range(7)]
    seen, cursor, pages = [], 0, 0
    while True:
        body = feed(client, cursor=cursor, limit=3)
        assert len(body["items"]) + len(body["purged"]) <= 3
        seen += ids(body)
        cursor = body["cursor"]
        pages += 1
        assert pages < 10
        if not body["has_more"]:
            break
    assert seen == created and pages == 3


def test_paging_counts_purges_against_the_limit(client, factory):
    live = [add_comic(factory, title=f"Live {n}") for n in range(3)]
    gone = [add_comic(factory, title=f"Gone {n}") for n in range(3)]
    rd().soft_delete(USER, gone)
    rd().empty(USER)
    items, purged, cursor = [], [], 0
    for _ in range(10):
        body = feed(client, cursor=cursor, limit=2)
        assert len(body["items"]) + len(body["purged"]) <= 2
        items += ids(body)
        purged += body["purged"]
        cursor = body["cursor"]
        if not body["has_more"]:
            break
    assert sorted(set(items) - set(gone)) == sorted(live)
    assert sorted(purged) == sorted(gone)


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 501}, {"cursor": -1}, {"cursor": "abc"}])
def test_bad_parameters_are_rejected(client, params):
    assert client.get("/api/collection/changes", params=params).status_code == 422


def test_default_limit_is_the_maximum_page(client, factory):
    for n in range(3):
        add_comic(factory, title=f"Book {n}")
    assert len(client.get("/api/collection/changes").json()["items"]) == 3


# -------------------------------------------------------------- ownership


def test_other_owners_rows_and_purges_never_appear(client, factory):
    mine = add_comic(factory, title="Mine")
    theirs = add_comic(factory, user=OTHER, title="Theirs")
    rd().soft_delete(OTHER, [theirs])
    rd().purge(OTHER, [theirs])
    other_live = add_comic(factory, user=OTHER, title="Their live book")
    body = feed(client)
    assert ids(body) == [mine]
    assert body["purged"] == []
    assert other_live not in ids(body)


def test_the_cursor_is_a_position_not_a_secret_about_other_users(client, factory):
    add_comic(factory, user=OTHER, title="Theirs")
    mine = add_comic(factory, title="Mine")
    body = feed(client)
    assert ids(body) == [mine]
    assert body["cursor"] >= body["items"][0]["change_seq"]


def test_the_feed_requires_authentication():
    # Dev mock auth answers anonymous calls, so check the dependency itself.
    from app.api import collection
    from app.core.auth import get_current_user

    route = next(r for r in collection.router.routes if getattr(r, "path", "") == "/api/collection/changes")
    assert get_current_user in [d.call for d in route.dependant.dependencies]


# ----------------------------------------------------------------- the payload


def test_the_payload_has_what_the_phone_needs(client, factory):
    add_comic(factory, title="Payload", issue="7", publisher="Marvel", year=1975,
              fmv_value=123.45, gcd_issue_id=99)
    item = feed(client)["items"][0]
    for key in ("id", "title", "issue_number", "publisher", "year", "state", "grade",
                "fmv_value", "fmv_last_updated", "change_seq", "deleted_at", "updated_at"):
        assert key in item, key
    assert item["title"] == "Payload" and item["publisher"] == "Marvel"


def test_changes_is_not_mistaken_for_an_item_id(client, factory):
    add_comic(factory)
    # /{item_id} must not swallow the literal path
    response = client.get("/api/collection/changes")
    assert response.status_code == 200 and "items" in response.json()


# ------------------------------------------------------------------- migration


def test_migration_026_adds_the_sequence_columns_and_trigger():
    assert MIGRATION.exists(), "migration 026_collection_change_feed.py is missing"
    text = MIGRATION.read_text()
    assert 'revision = "026_collection_change_feed"' in text
    assert 'down_revision = "025_collection_soft_delete"' in text
    assert "CREATE SEQUENCE" in text.upper() and "collection_change_seq" in text
    for table in ("collections", "collection_events"):
        assert table in text
    assert re.search(r"CREATE (OR REPLACE )?TRIGGER|CREATE TRIGGER", text, re.I)
    assert "BEFORE INSERT OR UPDATE" in text.upper()
    assert "nextval" in text
    assert "ix_collections_user_change_seq" in text and "ix_collection_events_user_change_seq" in text
    # existing rows must be numbered so a first sync sees them
    assert re.search(r"UPDATE collections", text, re.I)
    assert "def downgrade" in text


def test_migration_026_downgrade_removes_what_upgrade_adds():
    text = MIGRATION.read_text()
    downgrade = text.split("def downgrade", 1)[1]
    assert "DROP TRIGGER" in downgrade.upper() and "DROP SEQUENCE" in downgrade.upper()
    assert "drop_column" in downgrade
