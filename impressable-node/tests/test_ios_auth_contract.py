"""Native iOS uses explicit native token delivery, without changing web cookies."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import auth


@pytest.fixture
def client(monkeypatch):
    # Route/serialization coverage only: no credentials, database, or JWT issuer.
    calls = []

    def login(email, password, device_id):
        calls.append(("login", email, password, device_id))
        return {
            "access_token": "synthetic-access",
            "refresh_token": "synthetic-refresh",
            "expires_in": 900,
            "user": {"sub": "synthetic-owner"},
        }

    def refresh(token):
        calls.append(("refresh", token))
        return {
            "access_token": "synthetic-access-rotated",
            "refresh_token": "synthetic-refresh-rotated",
            "expires_in": 900,
        }

    monkeypatch.setattr(auth.local_auth_service, "login", login)
    monkeypatch.setattr(auth.local_auth_service, "refresh_access_token", refresh)
    monkeypatch.setattr(auth.limiter, "enabled", False)
    monkeypatch.setenv("BETA_AUTH_STRICT", "true")
    app = FastAPI()
    app.include_router(auth.router)
    with TestClient(app, base_url="https://testserver") as value:
        yield value, calls


@pytest.mark.parametrize("client_type", ["ios", "android", "web"])
def test_login_delivers_native_tokens_and_preserves_web_cookie_contract(client, client_type):
    browser, calls = client
    response = browser.post("/api/auth/login", json={
        "email": "reader@example.com", "password": "synthetic-password",
        "device_id": "synthetic-install", "client_type": client_type,
    })
    assert response.status_code == 200
    assert calls == [("login", "reader@example.com", "synthetic-password", "synthetic-install")]
    assert response.headers["cache-control"] == "no-store"
    payload = response.json()
    assert payload["user"]["sub"] == "synthetic-owner"
    assert payload["access_token"] == "synthetic-access"
    assert payload["token_type"] == "bearer"
    assert payload["expires_in"] == 900
    if client_type == "web":
        assert payload["refresh_token"] is None
        cookie = response.headers["set-cookie"].lower()
        assert "cg_refresh=" in cookie and "httponly" in cookie and "secure" in cookie
    else:
        assert payload["refresh_token"] == "synthetic-refresh"
        assert "set-cookie" not in response.headers


@pytest.mark.parametrize("client_type", ["ios", "android", "web"])
def test_refresh_delivers_rotated_native_tokens_and_preserves_web_cookie_contract(client, client_type):
    browser, calls = client
    response = browser.post("/api/auth/refresh", json={
        "refresh_token": "synthetic-refresh", "client_type": client_type,
    })
    assert response.status_code == 200
    assert calls == [("refresh", "synthetic-refresh")]
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["access_token"] == "synthetic-access-rotated"
    if client_type == "web":
        assert response.json()["refresh_token"] is None
        assert "cg_refresh=synthetic-refresh-rotated" in response.headers["set-cookie"]
    else:
        assert response.json()["refresh_token"] == "synthetic-refresh-rotated"
        assert "set-cookie" not in response.headers


@pytest.mark.parametrize("endpoint", ["login", "refresh"])
def test_unknown_client_type_is_rejected_before_authentication(client, endpoint):
    browser, calls = client
    payload = {"client_type": "unknown", "email": "reader@example.com",
               "password": "synthetic-password", "refresh_token": "synthetic-refresh"}
    assert browser.post(f"/api/auth/{endpoint}", json=payload).status_code == 422
    assert calls == []
