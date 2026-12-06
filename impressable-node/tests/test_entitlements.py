"""Account entitlements (alpha plan M1.2, docs/PLAN_20261110_alpha_and_open_source.md).

Before this, ``core/permissions.py`` gave every signed-in account the Pro tier and no account
record existed. Now a new account is Free with a first-run grant of hosted books (10 by default)
in a ledger, the tier comes from the ``user_accounts`` row, operators are Pro+, and strict mode
fails closed when the account store is unreachable. Runs on SQLite; needs no Postgres server.
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import database
from app.models import db_models
from app.models.feature_flags import Feature
from app.models.subscription import SubscriptionTier

USERS = {"tok-alice": "alice", "tok-robert": "robert"}


@pytest.fixture
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    # The summary also says whose key the next book runs on and what it is expected to cost (M2.10),
    # which read the stored key and the account's own past jobs.
    for model in (db_models.UserAccount, db_models.HostedBookLedger, db_models.ProviderCredential,
                  db_models.CaptureSubmission, db_models.CaptureJob):
        model.__table__.create(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setattr(database, "_SessionLocal", session_factory)
    monkeypatch.delenv("HOSTED_FIRST_RUN_BOOKS", raising=False)
    yield session_factory
    engine.dispose()


@pytest.fixture
def strict(monkeypatch):
    for key in ("APP_ENV", "ENVIRONMENT", "ENV", "ALLOW_DEV_AUTH_FALLBACKS", "ALLOW_X_USER_ID_AUTH",
                "DEALER_USER_IDS", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BETA_AUTH_STRICT", "true")
    monkeypatch.setenv("AUTH_PROVIDER", "local")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-with-at-least-32-bytes")
    monkeypatch.setenv("OPERATOR_USER_IDS", "robert")

    from app.core import auth as core_auth
    from app.services import local_auth_service

    def verify(token):
        if token not in USERS:
            raise HTTPException(status_code=401, detail="bad token")
        return {"sub": USERS[token]}

    class User:
        def __init__(self, sub):
            self.sub, self.email, self.username, self.email_verified = sub, f"{sub}@example.com", sub, True

    for module in (core_auth.local_auth_service, local_auth_service):
        monkeypatch.setattr(module, "verify_access_token", verify)
        monkeypatch.setattr(module, "get_user_by_sub", lambda sub: User(sub))


def _svc():
    from app.services import entitlements

    return entitlements


def test_a_new_account_is_free_with_the_first_run_grant(factory):
    with factory() as db:
        got = _svc().summary(db, "alice", "alice@example.com")
        db.commit()
    assert {key: got[key] for key in ("tier", "tier_expires_at", "operator", "hosted_books")} == {
        "tier": "free", "tier_expires_at": None, "operator": False,
        "hosted_books": {"granted": 10, "used": 0, "remaining": 10}}
    assert got["own_key"]["state"] == "absent" and got["next_book"] == {"paid_by": "gradecast", "reason": None}
    assert got["cost_estimate"]["basis"] == "measured"
    with factory() as db:
        assert db.query(db_models.UserAccount).filter_by(user_id="alice").one().tier == "free"
        rows = db.query(db_models.HostedBookLedger).all()
        assert [(r.user_id, r.kind, r.books, r.reason) for r in rows] == [("alice", "grant", 10, "first_run")]


def test_the_first_run_grant_is_given_once(factory):
    for _ in range(3):
        with factory() as db:
            _svc().ensure_account(db, "alice")
            db.commit()
    with factory() as db:
        assert db.query(db_models.HostedBookLedger).count() == 1
        assert db.query(db_models.UserAccount).count() == 1


def test_an_existing_account_without_a_grant_gets_one(factory):
    with factory() as db:
        db.add(db_models.UserAccount(user_id="old", tier="free"))
        db.commit()
    with factory() as db:
        assert _svc().summary(db, "old")["hosted_books"]["remaining"] == 10


def test_first_run_size_comes_from_the_setting(factory, monkeypatch):
    monkeypatch.setenv("HOSTED_FIRST_RUN_BOOKS", "3")
    with factory() as db:
        assert _svc().summary(db, "bob")["hosted_books"] == {"granted": 3, "used": 0, "remaining": 3}


def test_ledger_arithmetic(factory):
    now = datetime.now(timezone.utc)
    with factory() as db:
        _svc().ensure_account(db, "alice")
        db.add_all([
            db_models.HostedBookLedger(user_id="alice", kind="consume", books=1, job_id="j1", reason="delivered", created_at=now),
            db_models.HostedBookLedger(user_id="alice", kind="consume", books=1, job_id="j2", reason="delivered", created_at=now),
            db_models.HostedBookLedger(user_id="alice", kind="refund", books=1, job_id="j2", reason="operator", created_at=now),
            db_models.HostedBookLedger(user_id="alice", kind="grant", books=5, reason="operator_grant", created_at=now),
            db_models.HostedBookLedger(user_id="someone-else", kind="consume", books=4, job_id="j9", reason="delivered", created_at=now),
        ])
        db.commit()
        assert _svc().hosted_books(db, "alice") == {"granted": 15, "used": 1, "remaining": 14}


def test_paid_tier_applies_until_it_expires(factory):
    now = datetime(2026, 11, 10, tzinfo=timezone.utc)
    with factory() as db:
        db.add(db_models.UserAccount(user_id="pat", tier="pro", tier_expires_at=now + timedelta(days=1)))
        db.add(db_models.UserAccount(user_id="lapsed", tier="pro", tier_expires_at=now - timedelta(days=1)))
        db.add(db_models.UserAccount(user_id="forever", tier="pro_plus"))
        db.commit()
        tier = lambda uid: _svc().effective_tier(db.query(db_models.UserAccount).filter_by(user_id=uid).one(), now)
        assert (tier("pat"), tier("lapsed"), tier("forever")) == (
            SubscriptionTier.PRO, SubscriptionTier.FREE, SubscriptionTier.PRO_PLUS)


def test_resolve_account_gives_a_new_account_free_and_an_operator_pro_plus(factory, strict):
    account = _svc().resolve_account({"user_id": "alice", "email": "alice@example.com"})
    assert account.tier == SubscriptionTier.FREE
    operator = _svc().resolve_account({"user_id": "robert"})
    assert operator.tier == SubscriptionTier.PRO_PLUS
    with factory() as db:   # an operator needs no account row
        assert [r.user_id for r in db.query(db_models.UserAccount).all()] == ["alice"]


def test_strict_mode_fails_closed_without_the_account_store(strict, monkeypatch):
    monkeypatch.setattr(database, "_SessionLocal", None)
    monkeypatch.setattr(database, "_engine", None)
    with pytest.raises(HTTPException) as err:
        _svc().resolve_account({"user_id": "alice"})
    assert err.value.status_code == 503


def test_development_without_a_database_keeps_pro(monkeypatch):
    for key in ("BETA_AUTH_STRICT", "ENVIRONMENT", "ENV", "DATABASE_URL", "OPERATOR_USER_IDS", "DEALER_USER_IDS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setattr(database, "_SessionLocal", None)
    monkeypatch.setattr(database, "_engine", None)
    assert _svc().resolve_account({"user_id": "dev"}).tier == SubscriptionTier.PRO


@pytest.mark.asyncio
async def test_permissions_no_longer_make_every_signed_in_account_pro(factory, strict):
    from starlette.requests import Request

    from app.core import permissions

    request = Request({"type": "http", "method": "GET", "path": "/", "query_string": b"",
                       "headers": [(b"authorization", b"Bearer tok-alice")]})
    account = await permissions.get_current_user(request)
    assert account.user_id == "alice" and account.tier == SubscriptionTier.FREE
    assert permissions.check_permission(account, Feature.EXPORT_RAW)
    assert not permissions.check_permission(account, Feature.GRADE_FULL)
    assert not permissions.check_permission(account, Feature.EXPORT_DERIVED)
    assert not permissions.check_permission(account, Feature.PRICING_FULL)


@pytest.mark.asyncio
async def test_a_tier_gate_without_a_request_refuses_instead_of_passing(strict):
    from app.core import permissions

    @permissions.require_feature(Feature.GRADE_FULL)
    async def handler():
        return "ran"

    with pytest.raises(RuntimeError):
        await handler()


def test_entitlement_route_reports_the_callers_own_allowance(factory, strict):
    from app.main import app

    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/account-settings/entitlement", headers={"Authorization": "Bearer tok-alice"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    mine = response.json()
    assert {key: mine[key] for key in ("tier", "tier_expires_at", "operator", "hosted_books")} == {
        "tier": "free", "tier_expires_at": None, "operator": False,
        "hosted_books": {"granted": 10, "used": 0, "remaining": 10}}
    # Since M2.10: the account's own model key, whose key its next book runs on, and the expected cost.
    assert mine["own_key"]["state"] == "absent" and mine["next_book"] == {"paid_by": "gradecast", "reason": None}
    assert set(mine["cost_estimate"]) == {"low_usd", "typical_usd", "high_usd", "basis", "books"}
    owner = client.get("/account-settings/entitlement", headers={"Authorization": "Bearer tok-robert"}).json()
    assert owner == {"tier": "pro_plus", "tier_expires_at": None, "operator": True, "hosted_books": None,
                     "next_book": {"paid_by": "gradecast", "reason": None}}
    assert client.get("/account-settings/entitlement").status_code == 401


def test_only_the_export_routes_that_read_the_callers_own_collection_are_open(strict):
    # M2.4 rebuilt the CSV and JSON export on the caller's own collection (tests/test_collection_web.py).
    # The summary and the imports still read the legacy shared store, so they stay operator-only.
    from app.core import route_policy

    for method, path in (("GET", "/api/export/csv"), ("GET", "/api/export/json")):
        assert route_policy.classify(method, path) == "user"
    for method, path in (("GET", "/api/export/summary"), ("POST", "/api/export/import/csv"),
                         ("POST", "/api/export/import/csv/validate"), ("POST", "/api/export/import/clz")):
        assert route_policy.classify(method, path) == "operator"
