"""Collection write operations for the phone (phase 3 of docs/PLAN_20261009_one_collection_android_sync.md).

Written BEFORE the implementation. Every test is expected to fail until migration 027
(``collection_ops`` and ``collections.field_edited_at``), the model additions, the service
and ``POST /api/collection/ops`` exist.

Contract under test:

    POST /api/collection/ops   {"ops": [{"op_id", "type", "item_id"?, "ids"?, "fields"?, "edited_at"?}]}
    -> {"results": [{"op_id", "status", "item"?, "reason"?, "ignored_fields"?, "possible_duplicate"?}]}

Types: ``delete``, ``restore``, ``purge`` (ids), ``empty``, ``edit`` (item_id + fields).
Status: ``applied``, ``duplicate`` (the same op_id arrived before: the stored result comes back and nothing
changes), ``not_found``, ``rejected`` (with ``reason``). Ops run in order, each in its own transaction, so one
failure never blocks the rest. Editable fields are the user's own: ``purchase_price``, ``notes``, ``location``,
``state``, ``tags``. Newest edit wins per field, judged by the client's ``edited_at`` (clamped to server now):
an older edit than the one on record is dropped for that field and named in ``ignored_fields``.

Runs on SQLite; the Postgres migration is checked by reading it.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import JSON, create_engine, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import database
from app.models.db_models import Collection, CollectionCoverImage, CollectionEvent, FMVHistory, Scan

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
MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "027_collection_ops.py"


def iso(delta_seconds: float = 0) -> str:
    return (datetime.now(UTC) + timedelta(seconds=delta_seconds)).isoformat()


@pytest.fixture(autouse=True)
def sync_on(monkeypatch):
    # These tests exercise the gated phone routes; the gates themselves are tested in test_collection_sync_mode.py.
    monkeypatch.setenv("COLLECTION_SYNC_DEFAULT", "full")


@pytest.fixture
def factory(monkeypatch):
    from app.models import db_models

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    original_tags = Collection.__table__.c.tags.type
    Collection.__table__.c.tags.type = JSON()
    models = [Collection, Scan, FMVHistory, CollectionCoverImage, CollectionEvent,
              db_models.MarketValueMatch, db_models.MarketValueReading]
    ops_model = getattr(db_models, "CollectionOp", None)
    if ops_model is not None:
        models.append(ops_model)
    for model in models:
        model.__table__.create(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setattr(database, "_SessionLocal", session_factory)
    yield session_factory
    Collection.__table__.c.tags.type = original_tags
    engine.dispose()


def make_client(user: str):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import collection
    from app.core.auth import get_current_user

    app = FastAPI()
    app.include_router(collection.router)
    app.dependency_overrides[get_current_user] = lambda: {"sub": user}
    return TestClient(app)


@pytest.fixture
def client(factory):
    return make_client(USER)


def add_comic(factory, user=USER, title="Amazing Spider-Man", issue="129", **fields) -> str:
    with factory() as db:
        item = Collection(user_id=user, title=title, issue_number=issue, tags=[], **fields)
        db.add(item)
        db.commit()
        return item.id


def row(factory, item_id):
    with factory() as db:
        return db.execute(
            select(Collection).where(Collection.id == item_id).execution_options(include_deleted=True)
        ).scalars().first()


def events(factory, user=USER):
    with factory() as db:
        return [e.event for e in db.execute(
            select(CollectionEvent).where(CollectionEvent.user_id == user).order_by(CollectionEvent.change_seq)
        ).scalars()]


def post(client, *ops, expect=200):
    response = client.post("/api/collection/ops", json={"ops": list(ops)})
    assert response.status_code == expect, response.text
    return response.json() if expect == 200 else response


def one(client, op):
    return post(client, op)["results"][0]


def delete_op(op_id, item_id):
    return {"op_id": op_id, "type": "delete", "item_id": item_id}


def edit_op(op_id, item_id, fields, edited_at=None):
    op = {"op_id": op_id, "type": "edit", "item_id": item_id, "fields": fields}
    if edited_at is not None:
        op["edited_at"] = edited_at
    return op


# ---------------------------------------------------------------- delete / restore / purge / empty


def test_delete_moves_the_comic_to_recently_deleted_and_returns_the_tombstone(client, factory):
    item = add_comic(factory)
    result = one(client, delete_op("op-1", item))
    assert result["op_id"] == "op-1" and result["status"] == "applied"
    assert result["item"]["id"] == item and result["item"]["deleted_at"] is not None
    assert row(factory, item).deleted_at is not None
    assert events(factory) == ["deleted"]


def test_a_delete_shows_up_in_the_change_feed_as_a_tombstone(client, factory):
    item = add_comic(factory)
    cursor = client.get("/api/collection/changes").json()["cursor"]
    one(client, delete_op("op-1", item))
    feed = client.get("/api/collection/changes", params={"cursor": cursor}).json()
    assert [i["id"] for i in feed["items"]] == [item] and feed["items"][0]["deleted_at"] is not None


def test_delete_of_an_already_deleted_comic_is_not_found_not_an_error(client, factory):
    item = add_comic(factory)
    one(client, delete_op("op-1", item))
    assert one(client, delete_op("op-2", item))["status"] == "not_found"


def test_restore_brings_it_back_and_reports_a_possible_duplicate(client, factory):
    first = add_comic(factory, certification_number="CERT-1")
    second = add_comic(factory, title="Other copy", certification_number="cert-1")
    one(client, delete_op("op-1", second))
    result = one(client, {"op_id": "op-2", "type": "restore", "item_id": second})
    assert result["status"] == "applied"
    assert result["item"]["deleted_at"] is None
    assert result["possible_duplicate"] is True
    assert row(factory, first).deleted_at is None


def test_restore_of_a_live_comic_is_not_found(client, factory):
    item = add_comic(factory)
    assert one(client, {"op_id": "op-1", "type": "restore", "item_id": item})["status"] == "not_found"


def test_purge_removes_only_comics_already_in_recently_deleted(client, factory):
    gone = add_comic(factory, title="Gone")
    live = add_comic(factory, title="Live")
    one(client, delete_op("op-1", gone))
    result = one(client, {"op_id": "op-2", "type": "purge", "ids": [gone, live]})
    assert result["status"] == "applied"
    assert result["purged"] == [gone]
    assert row(factory, gone) is None and row(factory, live) is not None
    assert "deleted_forever" in events(factory)


def test_empty_purges_every_deleted_comic_of_the_caller_only(client, factory):
    mine = [add_comic(factory, title=f"Mine {n}") for n in range(2)]
    theirs = add_comic(factory, user=OTHER, title="Theirs")
    for n, item in enumerate(mine):
        one(client, delete_op(f"d{n}", item))
    make_client(OTHER).post("/api/collection/ops", json={"ops": [delete_op("o1", theirs)]})
    result = one(client, {"op_id": "op-e", "type": "empty"})
    assert result["status"] == "applied" and sorted(result["purged"]) == sorted(mine)
    assert row(factory, theirs) is not None and row(factory, theirs).deleted_at is not None


# ---------------------------------------------------------------------------------- idempotency


def test_the_same_op_id_twice_changes_nothing_the_second_time(client, factory):
    item = add_comic(factory)
    first = one(client, edit_op("op-1", item, {"notes": "signed"}))
    seq = row(factory, item).change_seq
    second = one(client, edit_op("op-1", item, {"notes": "something else"}))
    assert first["status"] == "applied" and second["status"] == "duplicate"
    assert second["item"]["notes"] == "signed"
    assert row(factory, item).notes == "signed" and row(factory, item).change_seq == seq


def test_a_replayed_delete_does_not_log_a_second_event(client, factory):
    item = add_comic(factory)
    one(client, delete_op("op-1", item))
    assert one(client, delete_op("op-1", item))["status"] == "duplicate"
    assert events(factory) == ["deleted"]


def test_op_ids_are_scoped_to_the_account(factory):
    mine = add_comic(factory, title="Mine")
    theirs = add_comic(factory, user=OTHER, title="Theirs")
    assert one(make_client(USER), edit_op("same-id", mine, {"notes": "a"}))["status"] == "applied"
    assert one(make_client(OTHER), edit_op("same-id", theirs, {"notes": "b"}))["status"] == "applied"
    assert row(factory, theirs).notes == "b"


def test_a_duplicate_of_a_failed_op_is_the_same_failure(client, factory):
    result = one(client, delete_op("op-1", "no-such-id"))
    assert result["status"] == "not_found"
    assert one(client, delete_op("op-1", "no-such-id"))["status"] in ("duplicate", "not_found")


# ------------------------------------------------------------------------------------- edits


def test_edit_applies_the_users_own_fields(client, factory):
    item = add_comic(factory)
    result = one(client, edit_op("op-1", item, {
        "purchase_price": 12.5, "notes": "bought at a show", "location": "Box 4", "state": "owned", "tags": ["key", "run"],
    }))
    assert result["status"] == "applied"
    stored = row(factory, item)
    assert float(stored.purchase_price) == 12.5 and stored.notes == "bought at a show"
    assert stored.state_details["location"] == "Box 4"
    assert list(stored.tags) == ["key", "run"]
    assert result["item"]["notes"] == "bought at a show" and result["item"]["purchase_price"] == 12.5


def test_an_edit_moves_the_row_forward_in_the_change_feed(client, factory):
    item = add_comic(factory)
    before = row(factory, item).change_seq
    one(client, edit_op("op-1", item, {"notes": "x"}))
    assert row(factory, item).change_seq > before


@pytest.mark.parametrize("field", ["grade", "grade_source", "fmv_value", "title", "job_id", "id", "deleted_at", "change_seq", "user_id"])
def test_server_owned_fields_are_never_editable(client, factory, field):
    item = add_comic(factory, grade=8.0, fmv_value=100)
    before = (row(factory, item).title, row(factory, item).grade)
    result = one(client, edit_op("op-1", item, {field: "hacked"}))
    assert result["status"] == "rejected" and result["reason"] == "field_not_editable"
    assert (row(factory, item).title, row(factory, item).grade) == before


def test_an_edit_with_no_fields_is_rejected(client, factory):
    item = add_comic(factory)
    assert one(client, edit_op("op-1", item, {}))["reason"] == "no_fields"


def test_bad_values_are_rejected_without_changing_the_row(client, factory):
    item = add_comic(factory, notes="keep")
    assert one(client, edit_op("a", item, {"purchase_price": -1}))["reason"] == "invalid_value"
    assert one(client, edit_op("b", item, {"state": "sold-to-the-moon"}))["reason"] == "invalid_value"
    assert one(client, edit_op("c", item, {"tags": "not-a-list"}))["reason"] == "invalid_value"
    assert row(factory, item).notes == "keep"


def test_an_edit_on_a_deleted_comic_is_rejected_delete_wins(client, factory):
    item = add_comic(factory)
    one(client, delete_op("op-1", item))
    result = one(client, edit_op("op-2", item, {"notes": "too late"}))
    assert result["status"] == "rejected" and result["reason"] == "deleted"
    assert row(factory, item).notes is None


# ---------------------------------------------------------------------------- newest edit wins


def test_an_older_edit_arriving_late_is_dropped_for_that_field(client, factory):
    item = add_comic(factory)
    one(client, edit_op("new", item, {"notes": "newer text"}, edited_at=iso(-10)))
    result = one(client, edit_op("old", item, {"notes": "older text"}, edited_at=iso(-60)))
    assert result["status"] == "applied" and result["ignored_fields"] == ["notes"]
    assert row(factory, item).notes == "newer text"
    assert result["item"]["notes"] == "newer text"


def test_a_newer_edit_replaces_an_older_one(client, factory):
    item = add_comic(factory)
    one(client, edit_op("old", item, {"notes": "older text"}, edited_at=iso(-60)))
    result = one(client, edit_op("new", item, {"notes": "newer text"}, edited_at=iso(-10)))
    assert result["status"] == "applied" and not result.get("ignored_fields")
    assert row(factory, item).notes == "newer text"


def test_fields_are_judged_one_at_a_time(client, factory):
    item = add_comic(factory)
    one(client, edit_op("a", item, {"notes": "n1"}, edited_at=iso(-10)))
    result = one(client, edit_op("b", item, {"notes": "n0", "location": "Shelf"}, edited_at=iso(-60)))
    assert result["ignored_fields"] == ["notes"]
    stored = row(factory, item)
    assert stored.notes == "n1" and stored.state_details["location"] == "Shelf"


def test_a_future_edited_at_is_clamped_to_server_time(client, factory):
    item = add_comic(factory)
    one(client, edit_op("future", item, {"notes": "from the future"}, edited_at="2099-01-01T00:00:00+00:00"))
    result = one(client, edit_op("normal", item, {"notes": "now"}, edited_at=iso(+1)))
    # a poisoned timestamp must not freeze the field: a normal edit made after it still wins
    assert result["status"] == "applied" and not result.get("ignored_fields")
    assert row(factory, item).notes == "now"


def test_a_missing_edited_at_means_now(client, factory):
    item = add_comic(factory)
    one(client, edit_op("a", item, {"notes": "first"}))
    one(client, edit_op("b", item, {"notes": "second"}))
    assert row(factory, item).notes == "second"


# --------------------------------------------------------------------------- batches, owners, input


def test_a_batch_runs_in_order_and_each_op_stands_alone(client, factory):
    item = add_comic(factory)
    results = post(
        client,
        edit_op("1", item, {"notes": "a"}),
        delete_op("2", "nope"),
        edit_op("3", item, {"grade": 10}),
        delete_op("4", item),
    )["results"]
    assert [r["op_id"] for r in results] == ["1", "2", "3", "4"]
    assert [r["status"] for r in results] == ["applied", "not_found", "rejected", "applied"]


def test_another_users_comic_is_not_found_and_untouched(factory):
    theirs = add_comic(factory, user=OTHER, title="Theirs", notes="private")
    mine = make_client(USER)
    assert one(mine, delete_op("1", theirs))["status"] == "not_found"
    assert one(mine, edit_op("2", theirs, {"notes": "hijack"}))["status"] == "not_found"
    assert one(mine, {"op_id": "3", "type": "purge", "ids": [theirs]})["purged"] == []
    stored = row(factory, theirs)
    assert stored.deleted_at is None and stored.notes == "private"


def test_more_than_a_hundred_ops_in_one_request_is_refused(client, factory):
    ops = [delete_op(f"op-{n}", "x") for n in range(101)]
    assert post(client, *ops, expect=422).status_code == 422


@pytest.mark.parametrize("bad", [
    {"type": "delete", "item_id": "x"},
    {"op_id": "", "type": "delete", "item_id": "x"},
    {"op_id": "a" * 65, "type": "delete", "item_id": "x"},
    {"op_id": "1", "type": "explode", "item_id": "x"},
    {"op_id": "1", "type": "delete"},
    {"op_id": "1", "type": "edit", "item_id": "x"},
])
def test_malformed_ops_are_refused_before_anything_runs(client, factory, bad):
    assert post(client, bad, expect=422).status_code == 422


def test_the_ops_route_requires_authentication():
    from app.api import collection
    from app.core.auth import get_current_user

    route = next(r for r in collection.router.routes if getattr(r, "path", "") == "/api/collection/ops")
    assert get_current_user in [d.call for d in route.dependant.dependencies]


def test_ops_is_not_mistaken_for_an_item_id(client, factory):
    assert client.post("/api/collection/ops", json={"ops": []}).status_code == 200


# --------------------------------------------------------------------------------- migration


def test_migration_027_adds_the_ops_table_and_the_edit_clock():
    assert MIGRATION.exists(), "migration 027_collection_ops.py is missing"
    text = MIGRATION.read_text()
    assert 'revision = "027_collection_ops"' in text
    assert 'down_revision = "026_collection_change_feed"' in text
    assert "collection_ops" in text and "field_edited_at" in text
    assert re.search(r"primary_key|PrimaryKeyConstraint", text)
    assert "user_id" in text and "op_id" in text
    downgrade = text.split("def downgrade", 1)[1]
    assert "drop_table" in downgrade and "drop_column" in downgrade


# ------------------------------------------------- the service also takes ISO strings (internal callers)


def test_the_service_accepts_an_iso_string_for_edited_at(factory):
    from app.services.collection_ops import apply_ops

    item = add_comic(factory)
    result = apply_ops(USER, [edit_op("s1", item, {"notes": "via service"}, edited_at=iso(-5))])[0]
    assert result["status"] == "applied" and row(factory, item).notes == "via service"


def test_an_unparseable_edited_at_is_rejected_not_a_server_error(factory):
    from app.services.collection_ops import apply_ops

    item = add_comic(factory)
    result = apply_ops(USER, [edit_op("s1", item, {"notes": "x"}, edited_at="yesterday-ish")])[0]
    assert result["status"] == "rejected" and result["reason"] == "invalid_value"
    assert row(factory, item).notes is None
