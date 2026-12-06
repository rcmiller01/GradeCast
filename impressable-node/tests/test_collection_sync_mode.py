"""Server-delivered collection sync mode (docs/PLAN_20261009_one_collection_android_sync.md, section 6b).

Written BEFORE the implementation. Every test fails until ``app/services/collection_sync_mode.py``,
``GET /api/collection/sync-mode`` and the gates on the feed and ops routes exist.

Mode for an account, strongest first: ``COLLECTION_SYNC_OFF_USER_IDS`` (a per-account kill switch), then
``COLLECTION_SYNC_FULL_USER_IDS``, then ``COLLECTION_SYNC_READONLY_USER_IDS``, then ``COLLECTION_SYNC_DEFAULT``
(``off`` when unset or unreadable). Read from the environment on every request, so a change needs no restart.

``off``: neither the feed nor ops answer (403 ``collection_sync_disabled``). ``read_only``: the feed answers, ops do not.
``full``: both answer. The phone asks ``GET /api/collection/sync-mode`` and never decides on its own.
"""

from __future__ import annotations

import pytest
from sqlalchemy import JSON, create_engine
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import database
from app.models import db_models
from app.models.db_models import Collection, CollectionCoverImage, CollectionEvent, CollectionOp, FMVHistory, Scan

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


USER = "user-1"
ENV = ("COLLECTION_SYNC_DEFAULT", "COLLECTION_SYNC_FULL_USER_IDS", "COLLECTION_SYNC_READONLY_USER_IDS", "COLLECTION_SYNC_OFF_USER_IDS")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    original_tags = Collection.__table__.c.tags.type
    Collection.__table__.c.tags.type = JSON()
    for model in (Collection, Scan, FMVHistory, CollectionCoverImage, CollectionEvent, CollectionOp):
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


def mode(client) -> str:
    response = client.get("/api/collection/sync-mode")
    assert response.status_code == 200, response.text
    return response.json()["mode"]


def add_comic(factory) -> str:
    with factory() as db:
        item = Collection(user_id=USER, title="Hulk", issue_number="181", tags=[])
        db.add(item)
        db.commit()
        return item.id


def ops(client, *items):
    return client.post("/api/collection/ops", json={"ops": list(items)})


# ----------------------------------------------------------------------------------- resolving the mode


def test_the_default_is_off(client):
    assert mode(client) == "off"


@pytest.mark.parametrize("value, expected", [
    ("full", "full"), ("FULL", "full"), (" read_only ", "read_only"), ("off", "off"),
    ("turbo", "off"), ("", "off"), ("read-only", "off"),
])
def test_the_default_comes_from_the_environment_and_unreadable_values_mean_off(client, monkeypatch, value, expected):
    monkeypatch.setenv("COLLECTION_SYNC_DEFAULT", value)
    assert mode(client) == expected


def test_named_accounts_get_their_own_mode(client, monkeypatch):
    monkeypatch.setenv("COLLECTION_SYNC_FULL_USER_IDS", "someone, user-1 ,other")
    assert mode(client) == "full"
    monkeypatch.delenv("COLLECTION_SYNC_FULL_USER_IDS")
    monkeypatch.setenv("COLLECTION_SYNC_READONLY_USER_IDS", "user-1")
    assert mode(client) == "read_only"


def test_precedence_off_then_full_then_read_only_then_the_default(client, monkeypatch):
    monkeypatch.setenv("COLLECTION_SYNC_DEFAULT", "read_only")
    assert mode(client) == "read_only"
    monkeypatch.setenv("COLLECTION_SYNC_READONLY_USER_IDS", "user-1")
    monkeypatch.setenv("COLLECTION_SYNC_FULL_USER_IDS", "user-1")
    assert mode(client) == "full"
    monkeypatch.setenv("COLLECTION_SYNC_OFF_USER_IDS", "user-1")
    assert mode(client) == "off"


def test_a_change_takes_effect_on_the_next_request_without_a_restart(client, monkeypatch):
    assert mode(client) == "off"
    monkeypatch.setenv("COLLECTION_SYNC_FULL_USER_IDS", "user-1")
    assert mode(client) == "full"
    monkeypatch.setenv("COLLECTION_SYNC_OFF_USER_IDS", "user-1")
    assert mode(client) == "off"


def test_other_accounts_are_unaffected_by_a_named_account(client, monkeypatch):
    monkeypatch.setenv("COLLECTION_SYNC_FULL_USER_IDS", "somebody-else")
    assert mode(client) == "off"


def test_the_answer_says_what_the_mode_allows_and_is_never_cached(client, monkeypatch):
    monkeypatch.setenv("COLLECTION_SYNC_FULL_USER_IDS", "user-1")
    response = client.get("/api/collection/sync-mode")
    body = response.json()
    assert body == {"mode": "full", "reads": True, "writes": True}
    assert response.headers["cache-control"] == "no-store"
    monkeypatch.delenv("COLLECTION_SYNC_FULL_USER_IDS")
    monkeypatch.setenv("COLLECTION_SYNC_READONLY_USER_IDS", "user-1")
    assert client.get("/api/collection/sync-mode").json() == {"mode": "read_only", "reads": True, "writes": False}
    monkeypatch.delenv("COLLECTION_SYNC_READONLY_USER_IDS")
    assert client.get("/api/collection/sync-mode").json() == {"mode": "off", "reads": False, "writes": False}


def test_the_mode_route_requires_authentication():
    from app.api import collection
    from app.core.auth import get_current_user

    route = next(r for r in collection.router.routes if getattr(r, "path", "") == "/api/collection/sync-mode")
    assert get_current_user in [d.call for d in route.dependant.dependencies]


def test_sync_mode_is_not_mistaken_for_an_item_id(client):
    assert client.get("/api/collection/sync-mode").status_code == 200


# --------------------------------------------------------------------------------------- the gates


def test_the_feed_is_refused_while_off(client):
    response = client.get("/api/collection/changes")
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "collection_sync_disabled"
    assert response.json()["detail"]["mode"] == "off"


@pytest.mark.parametrize("who", ["COLLECTION_SYNC_READONLY_USER_IDS", "COLLECTION_SYNC_FULL_USER_IDS"])
def test_the_feed_answers_in_read_only_and_full(client, monkeypatch, who):
    monkeypatch.setenv(who, "user-1")
    assert client.get("/api/collection/changes").status_code == 200


def test_ops_are_refused_while_off_and_read_only_and_change_nothing(client, factory, monkeypatch):
    item = add_comic(factory)
    delete = {"op_id": "1", "type": "delete", "item_id": item}
    response = ops(client, delete)
    assert response.status_code == 403 and response.json()["detail"]["code"] == "collection_sync_disabled"
    monkeypatch.setenv("COLLECTION_SYNC_READONLY_USER_IDS", "user-1")
    response = ops(client, delete)
    assert response.status_code == 403 and response.json()["detail"]["mode"] == "read_only"
    with factory() as db:
        from sqlalchemy import select

        row = db.execute(select(Collection).where(Collection.id == item).execution_options(include_deleted=True)).scalars().one()
        assert row.deleted_at is None
        assert db.query(CollectionOp).count() == 0


def test_ops_work_in_full(client, factory, monkeypatch):
    item = add_comic(factory)
    monkeypatch.setenv("COLLECTION_SYNC_FULL_USER_IDS", "user-1")
    response = ops(client, {"op_id": "1", "type": "delete", "item_id": item})
    assert response.status_code == 200 and response.json()["results"][0]["status"] == "applied"


def test_a_malformed_request_is_still_a_422_not_a_403_when_allowed(client, monkeypatch):
    monkeypatch.setenv("COLLECTION_SYNC_FULL_USER_IDS", "user-1")
    assert ops(client, {"type": "delete"}).status_code == 422


def test_the_older_collection_routes_are_not_gated(client, factory):
    # the web app keeps working whatever the phone's sync mode is
    add_comic(factory)
    assert client.get("/api/collection/").status_code == 200
    assert client.get("/api/collection/deleted").status_code == 200
