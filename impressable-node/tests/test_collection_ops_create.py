"""Migration support for the phone (docs/PLAN_20261009_one_collection_android_sync.md, section 6c).

Written BEFORE the implementation. Two additions to POST /api/collection/ops:

* ``create``: the phone uploads a comic it saved locally, with an id it chose (so a repeated or interrupted upload can
  never make a second copy). ``item_id`` is the client's id; ``fields`` carries title (required), issue_number, publisher,
  year, state, grade, grade_source, notes, purchase_price, location, tags, comic_id, created_at and deleted_at.
* ``delete`` with ``deleted_at``: a comic the phone had already deleted keeps its original delete date, so the 30 days
  do not restart. Clamped to server now.

Both are idempotent by op_id, and ``create`` is also idempotent by item_id.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import JSON, create_engine, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import database
from app.models.db_models import Collection, CollectionCoverImage, CollectionEvent, CollectionOp, FMVHistory, MarketValueMatch, MarketValueReading, Scan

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


@pytest.fixture(autouse=True)
def sync_on(monkeypatch):
    monkeypatch.setenv("COLLECTION_SYNC_DEFAULT", "full")


@pytest.fixture
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    original_tags = Collection.__table__.c.tags.type
    Collection.__table__.c.tags.type = JSON()
    for model in (Collection, Scan, FMVHistory, CollectionCoverImage, CollectionEvent, CollectionOp,
                  MarketValueMatch, MarketValueReading):
        model.__table__.create(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setattr(database, "_SessionLocal", session_factory)
    yield session_factory
    Collection.__table__.c.tags.type = original_tags
    engine.dispose()


def make_client(user):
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


def row(factory, item_id):
    with factory() as db:
        return db.execute(select(Collection).where(Collection.id == item_id).execution_options(include_deleted=True)).scalars().first()


def events(factory, user=USER):
    with factory() as db:
        return [e.event for e in db.execute(select(CollectionEvent).where(CollectionEvent.user_id == user)
                                            .order_by(CollectionEvent.change_seq)).scalars()]


def one(client, op, expect=200):
    response = client.post("/api/collection/ops", json={"ops": [op]})
    assert response.status_code == expect, response.text
    return response.json()["results"][0] if expect == 200 else response


def create_op(op_id, item_id, fields, **extra):
    return {"op_id": op_id, "type": "create", "item_id": item_id, "fields": fields, **extra}


def iso(days=0, seconds=0):
    return (datetime.now(UTC) + timedelta(days=days, seconds=seconds)).isoformat()


# -------------------------------------------------------------------------------------------- create


def test_create_makes_the_comic_with_the_clients_id(client, factory):
    item_id = str(uuid4())
    result = one(client, create_op("c1", item_id, {
        "title": "Hulk", "issue_number": "181", "publisher": "Marvel", "year": 1974,
        "grade": 9.4, "grade_source": "ai_premium", "comic_id": "job-181",
    }))
    assert result["status"] == "applied" and result["item"]["id"] == item_id
    stored = row(factory, item_id)
    assert stored.user_id == USER and stored.title == "Hulk" and stored.issue_number == "181"
    assert stored.publisher == "Marvel" and stored.year == 1974 and float(stored.grade) == 9.4
    assert stored.grade_source == "ai_premium" and stored.state == "owned"
    assert (stored.extra_data or {}).get("migrated_from_phone", {}).get("comic_id") == "job-181"
    assert result["item"]["change_seq"] is not None


def test_a_created_comic_appears_in_the_change_feed(client, factory):
    cursor = client.get("/api/collection/changes").json()["cursor"]
    item_id = str(uuid4())
    one(client, create_op("c1", item_id, {"title": "Hulk"}))
    feed = client.get("/api/collection/changes", params={"cursor": cursor}).json()
    assert [i["id"] for i in feed["items"]] == [item_id]


def test_the_original_added_date_is_kept_and_a_future_one_is_clamped(client, factory):
    old, future = str(uuid4()), str(uuid4())
    one(client, create_op("c1", old, {"title": "Old", "created_at": "2026-01-15T10:00:00+00:00"}))
    one(client, create_op("c2", future, {"title": "Future", "created_at": iso(days=400)}))
    assert row(factory, old).created_at.date().isoformat() == "2026-01-15"
    assert row(factory, future).created_at.replace(tzinfo=UTC) <= datetime.now(UTC) + timedelta(seconds=5)


def test_a_comic_deleted_on_the_phone_arrives_deleted_with_its_original_date(client, factory):
    item_id = str(uuid4())
    when = iso(days=-3)
    result = one(client, create_op("c1", item_id, {"title": "Gone", "deleted_at": when}))
    assert result["status"] == "applied" and result["item"]["deleted_at"] is not None
    stored = row(factory, item_id)
    assert stored.deleted_at is not None
    assert abs((stored.deleted_at.replace(tzinfo=UTC) - datetime.fromisoformat(when)).total_seconds()) < 5
    assert "deleted" in events(factory)


def test_create_is_idempotent_by_op_id(client, factory):
    item_id = str(uuid4())
    first = one(client, create_op("c1", item_id, {"title": "Hulk"}))
    second = one(client, create_op("c1", item_id, {"title": "Hulk changed"}))
    assert first["status"] == "applied" and second["status"] == "duplicate"
    assert row(factory, item_id).title == "Hulk"


def test_create_is_idempotent_by_item_id_even_with_a_new_op_id(client, factory):
    item_id = str(uuid4())
    one(client, create_op("c1", item_id, {"title": "Hulk"}))
    again = one(client, create_op("c2", item_id, {"title": "Hulk"}))
    assert again["status"] == "duplicate" and again["item"]["id"] == item_id
    with factory() as db:
        assert db.query(Collection).filter(Collection.user_id == USER).execution_options(include_deleted=True).count() == 1


def test_an_id_belonging_to_another_account_is_refused_and_untouched(factory):
    item_id = str(uuid4())
    one(make_client(OTHER), create_op("o1", item_id, {"title": "Theirs"}))
    result = one(make_client(USER), create_op("c1", item_id, {"title": "Mine"}))
    assert result["status"] == "rejected" and result["reason"] == "id_in_use"
    assert row(factory, item_id).user_id == OTHER and row(factory, item_id).title == "Theirs"


def test_a_missing_title_or_a_bad_id_is_refused(client, factory):
    assert one(client, create_op("c1", str(uuid4()), {"issue_number": "1"}))["reason"] == "invalid_value"
    assert one(client, create_op("c2", "not-a-uuid", {"title": "X"}))["reason"] == "invalid_value"
    assert one(client, create_op("c3", str(uuid4()), {"title": "   "}))["reason"] == "invalid_value"


@pytest.mark.parametrize("fields", [
    {"title": "X", "grade": 11, "grade_source": "ai_premium"},
    {"title": "X", "grade": -1, "grade_source": "ai_premium"},
    {"title": "X", "grade": 9.0},                                  # a grade needs its source
    {"title": "X", "grade": 9.0, "grade_source": "made-up"},
    {"title": "X", "state": "sold-to-the-moon"},
    {"title": "X", "year": "nineteen"},
    {"title": "X", "created_at": "not a date"},
    {"title": "X", "tags": "key"},
    {"title": "X", "purchase_price": -4},
])
def test_unusable_values_are_refused_and_nothing_is_created(client, factory, fields):
    item_id = str(uuid4())
    assert one(client, create_op("c1", item_id, fields))["reason"] == "invalid_value"
    assert row(factory, item_id) is None


@pytest.mark.parametrize("field", ["id", "user_id", "job_id", "fmv_value", "change_seq", "extra_data", "cover_image_url"])
def test_server_owned_fields_cannot_be_set_by_create(client, factory, field):
    item_id = str(uuid4())
    result = one(client, create_op("c1", item_id, {"title": "X", field: "hacked"}))
    assert result["reason"] == "field_not_editable"
    assert row(factory, item_id) is None


def test_create_needs_item_id_and_fields_to_be_a_well_formed_request(client):
    assert one(client, {"op_id": "1", "type": "create", "fields": {"title": "X"}}, expect=422).status_code == 422
    assert one(client, {"op_id": "1", "type": "create", "item_id": str(uuid4())}, expect=422).status_code == 422


def test_create_is_refused_unless_the_account_is_full(client, factory, monkeypatch):
    monkeypatch.setenv("COLLECTION_SYNC_DEFAULT", "read_only")
    item_id = str(uuid4())
    assert one(client, create_op("c1", item_id, {"title": "X"}), expect=403).status_code == 403
    assert row(factory, item_id) is None


def test_created_comics_take_part_in_possible_duplicate_detection(client, factory):
    a, b = str(uuid4()), str(uuid4())
    one(client, create_op("c1", a, {"title": "Hulk", "grade": 9.0, "grade_source": "certified", "certification_number": "CERT-9"}))
    one(client, create_op("c2", b, {"title": "Hulk copy", "grade": 9.0, "grade_source": "certified", "certification_number": "cert-9"}))
    flags = {i["id"]: i["possible_duplicate"] for i in client.get("/api/collection/").json()["items"]}
    assert flags[a] and flags[b]


# ----------------------------------------------------------------------------- delete with a date


def add_comic(factory, user=USER) -> str:
    with factory() as db:
        item = Collection(user_id=user, title="Hulk", issue_number="181", tags=[])
        db.add(item)
        db.commit()
        return item.id


def test_a_delete_can_carry_the_time_the_user_deleted_it(client, factory):
    item = add_comic(factory)
    when = iso(days=-10)
    result = one(client, {"op_id": "d1", "type": "delete", "item_id": item, "deleted_at": when})
    assert result["status"] == "applied"
    assert abs((row(factory, item).deleted_at.replace(tzinfo=UTC) - datetime.fromisoformat(when)).total_seconds()) < 5


def test_a_future_delete_time_is_clamped_to_now(client, factory):
    item = add_comic(factory)
    one(client, {"op_id": "d1", "type": "delete", "item_id": item, "deleted_at": iso(days=30)})
    assert row(factory, item).deleted_at.replace(tzinfo=UTC) <= datetime.now(UTC) + timedelta(seconds=5)


def test_a_delete_older_than_thirty_days_is_removed_by_the_next_purge(client, factory):
    from app.services import recently_deleted

    item = add_comic(factory)
    one(client, {"op_id": "d1", "type": "delete", "item_id": item, "deleted_at": iso(days=-45)})
    assert recently_deleted.purge_expired() == 1
    assert row(factory, item) is None


def test_an_unreadable_delete_time_is_refused_and_the_comic_stays(client, factory):
    item = add_comic(factory)
    assert one(client, {"op_id": "d1", "type": "delete", "item_id": item, "deleted_at": "tuesday"}, expect=422).status_code == 422
    assert row(factory, item).deleted_at is None
