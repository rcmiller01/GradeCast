"""Strict-mode route policy (alpha plan M1.1).

On 10 Nov 2026, 99 of 217 routes answered without sign-in in strict mode, among them admin
metrics, the billing demo activation, price uploads, API-key minting and the public grade
endpoint. The policy: every route is public (a short reviewed list), a service route that checks
its own secret, a user route (any signed-in account, scoped to that account), or operator-only.
A route nobody classified is operator-only, so a new route is closed until someone decides.
"""
import re

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.core import route_policy
from app.main import app

# The reviewed public surface. Adding a route here is a deliberate act.
EXPECTED_PUBLIC = {
    ("GET", "/health"),
    ("GET", "/health/readiness"),
    ("GET", "/api/auth/status"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/register"),   # in strict mode it needs an invite code (M1.5)
    ("POST", "/api/auth/refresh"),
    ("POST", "/api/auth/logout"),
    # The emailed links of a person who is not signed in (M1.5).
    ("POST", "/api/auth/verify-email"),
    ("POST", "/api/auth/resend-verification"),
    ("POST", "/api/auth/password-reset/request"),
    ("POST", "/api/auth/password-reset/confirm"),
    # The terms and the privacy notice, read before signing up (M1.6).
    ("GET", "/api/auth/legal"),
    ("GET", "/api/auth/legal/{name}"),
    # Sign in with Google and Apple, and the browser hand-off for the phones (M5b).
    ("POST", "/api/auth/provider/{provider}"),
    ("POST", "/api/auth/provider/{provider}/handoff"),
    ("POST", "/api/auth/provider/redeem"),
    ("GET", "/grading-pipeline/slot-plans"),
    ("GET", "/grading-pipeline/slot-plans/{name}"),
    ("GET", "/grading-pipeline/guide-strings"),
    ("GET", "/grading-pipeline/grade-scale"),
    ("GET", "/quality/thresholds"),
}
# Routers whose routes any signed-in account may call. Each scopes records to the caller.
# Of the export router only GET /api/export/csv and /json are open (rebuilt on the caller's own
# collection in M2.4). Its summary and import routes still read the legacy shared store and stay closed.
EXPECTED_USER_MODULES = {"auth", "collection", "routes_capture", "routes_capture_audit",
                         "routes_account_settings", "export",
                         "routes_problem_reports",     # one route: a report about the caller's own comic (M2.11)
                         "routes_market_values"}       # PriceCharting values on the caller's own comics, listed accounts only
USERS = {"tok-alice": "alice", "tok-robert": "robert", "tok-dealer": "dana"}


def routes():
    for route in app.routes:
        if isinstance(route, APIRoute):
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                yield method, route


def call(client, method, route, token=None):
    path = re.sub(r"\{[^}]+\}", "x", route.path)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.request(method, path, headers=headers, json={} if method in ("POST", "PUT", "PATCH") else None)


@pytest.fixture
def strict(monkeypatch):
    for key in ("APP_ENV", "ENVIRONMENT", "ENV", "ALLOW_DEV_AUTH_FALLBACKS", "ALLOW_X_USER_ID_AUTH",
                "OPERATOR_USER_IDS", "DEALER_USER_IDS", "CAPTURE_SYNC_TOKEN", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BETA_AUTH_STRICT", "true")
    monkeypatch.setenv("AUTH_PROVIDER", "local")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-with-at-least-32-bytes")
    monkeypatch.setenv("OPERATOR_USER_IDS", "robert")
    monkeypatch.setenv("DEALER_USER_IDS", "dana")

    from app.core import auth as core_auth

    def verify(token):
        if token not in USERS:
            raise HTTPException(status_code=401, detail="bad token")
        return {"sub": USERS[token]}

    class User:
        def __init__(self, sub):
            self.sub, self.email, self.username, self.email_verified = sub, f"{sub}@example.com", sub, True

    monkeypatch.setattr(core_auth.local_auth_service, "verify_access_token", verify)
    monkeypatch.setattr(core_auth.local_auth_service, "get_user_by_sub", lambda sub: User(sub))
    return TestClient(app, raise_server_exceptions=False)


def test_public_surface_is_exactly_the_reviewed_list():
    public = {(m, r.path) for m, r in routes() if route_policy.classify(m, r.path) == "public"}
    assert public == EXPECTED_PUBLIC


def test_user_routes_come_only_from_reviewed_routers():
    modules = {r.endpoint.__module__.rsplit(".", 1)[-1] for m, r in routes()
               if route_policy.classify(m, r.path) == "user"}
    assert modules == EXPECTED_USER_MODULES


def test_an_unclassified_route_is_operator_only():
    assert route_policy.classify("GET", "/something/new") == "operator"
    assert route_policy.classify("POST", "/admin/metrics/overview") == "operator"
    assert route_policy.classify("POST", "/subscription/demo/activate/{user_id}") == "operator"
    assert route_policy.classify("POST", "/api/v1/grade") == "operator"


def test_unsigned_requests_are_refused_outside_the_public_and_service_routes(strict):
    open_routes, checked = [], 0
    for method, route in routes():
        if route_policy.classify(method, route.path) in ("public", "service"):
            continue
        checked += 1
        status = call(strict, method, route).status_code
        if status != 401:
            open_routes.append(f"{method} {route.path} -> {status}")
    assert checked >= 190, checked            # 217 routes on 10 Nov; guards against an empty loop
    assert open_routes == []


def test_service_routes_fail_closed_without_their_secret(strict):
    seen = 0
    for method, route in routes():
        if route_policy.classify(method, route.path) != "service":
            continue
        seen += 1
        response = call(strict, method, route)
        if route.path.startswith("/capture-sync/"):
            assert response.status_code in (401, 503), (route.path, response.status_code)
        else:                                  # the Stripe webhook with no Stripe keys does nothing
            assert response.json() == {"status": "demo_mode"}
    assert seen == 9                           # 7 before the replica deletion routes (2026-12-05)


def test_an_ordinary_account_cannot_see_operator_routes(strict):
    leaked, checked = [], 0
    for method, route in routes():
        if route_policy.classify(method, route.path) != "operator":
            continue
        checked += 1
        response = call(strict, method, route, "tok-alice")
        if response.status_code != 404 or response.json() != {"detail": "Not found"}:
            leaked.append(f"{method} {route.path} -> {response.status_code}")
    assert checked >= 120, checked
    assert leaked == []


def test_operator_and_dealer_accounts_pass_the_gate(strict):
    for token in ("tok-robert", "tok-dealer"):
        assert strict.get("/admin/metrics/overview", headers={"Authorization": f"Bearer {token}"}).status_code == 200
        assert strict.get("/subscription/features", headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_any_signed_in_account_reaches_user_routes(strict):
    response = strict.get("/account-settings/capabilities", headers={"Authorization": "Bearer tok-alice"})
    assert response.status_code == 200 and response.json() == {"dealer_import": False, "support_email": None}
    assert strict.get("/account-settings/capabilities", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_the_gate_is_off_outside_strict_mode(monkeypatch):
    for key in ("BETA_AUTH_STRICT", "ENVIRONMENT", "ENV"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("APP_ENV", "development")
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/admin/metrics/overview").status_code == 200
