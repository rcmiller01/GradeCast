"""What `verify_access_token` accepts and refuses, independent of the JWT library behind it.

Tokens here are built with PyJWT directly, so the same cases hold whichever
library `local_auth_service` uses to sign and verify.
"""

from datetime import datetime, timedelta, timezone

import jwt as pyjwt
import pytest
from fastapi import HTTPException

from app.services import local_auth_service

SECRET = "test-secret-with-at-least-32-bytes"
PREVIOUS_SECRET = "previous-secret-with-at-least-32-bytes"


@pytest.fixture(autouse=True)
def _jwt_env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", SECRET)
    monkeypatch.setenv("JWT_KEY_ID", "beta-2")
    monkeypatch.setenv("JWT_PREVIOUS_KEY_ID", "beta-1")
    monkeypatch.setenv("JWT_PREVIOUS_SECRET_KEY", PREVIOUS_SECRET)
    monkeypatch.setenv("JWT_ISSUER", "test-issuer")
    monkeypatch.setenv("JWT_AUDIENCE", "test-audience")
    monkeypatch.setenv("BETA_AUTH_STRICT", "false")
    monkeypatch.setenv("APP_ENV", "development")


def _claims(**overrides):
    now = datetime.now(timezone.utc)
    claims = {
        "sub": "user-sub-1",
        "email": "primary@example.test",
        "iss": "test-issuer",
        "aud": "test-audience",
        "exp": now + timedelta(minutes=5),
        "iat": now,
        "nbf": now,
        "jti": "jti-1",
        "type": "access",
        "token_version": 0,
    }
    claims.update(overrides)
    return {key: value for key, value in claims.items() if value is not None}


def _token(secret=SECRET, kid="beta-2", **overrides):
    return pyjwt.encode(_claims(**overrides), secret, algorithm="HS256", headers={"kid": kid})


def _refused(token):
    with pytest.raises(HTTPException) as caught:
        local_auth_service.verify_access_token(token)
    return caught.value.status_code


def test_own_token_round_trips_with_current_key_id():
    token = local_auth_service.create_access_token("user-sub-1", "primary@example.test")
    assert pyjwt.get_unverified_header(token)["kid"] == "beta-2"
    payload = local_auth_service.verify_access_token(token)
    assert payload["sub"] == "user-sub-1"
    assert payload["type"] == "access"
    assert payload["token_version"] == 0
    assert payload["jti"]
    assert isinstance(payload["exp"], int)


def test_previous_key_still_verifies():
    payload = local_auth_service.verify_access_token(_token(PREVIOUS_SECRET, kid="beta-1"))
    assert payload["sub"] == "user-sub-1"


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(_token(kid="someone-else"), id="unknown-key-id"),
        pytest.param(_token(secret=PREVIOUS_SECRET), id="current-key-id-wrong-secret"),
        pytest.param(_token(secret=SECRET, kid="beta-1"), id="previous-key-id-current-secret"),
        pytest.param("not-a-token", id="malformed"),
        pytest.param(_token(iss="other-issuer"), id="wrong-issuer"),
        pytest.param(_token(aud="other-audience"), id="wrong-audience"),
        pytest.param(_token(exp=datetime.now(timezone.utc) - timedelta(minutes=1)), id="expired"),
        pytest.param(_token(nbf=datetime.now(timezone.utc) + timedelta(minutes=5)), id="not-yet-valid"),
        pytest.param(_token(exp=None), id="missing-exp"),
        pytest.param(_token(iat=None), id="missing-iat"),
        pytest.param(_token(nbf=None), id="missing-nbf"),
    ],
)
def test_bad_tokens_are_refused_with_401(token):
    assert _refused(token) == 401


def test_other_algorithms_are_refused():
    none_token = pyjwt.encode(_claims(), None, algorithm="none", headers={"kid": "beta-2"})
    assert _refused(none_token) == 401
    hs512 = pyjwt.encode(_claims(), SECRET, algorithm="HS512", headers={"kid": "beta-2"})
    assert _refused(hs512) == 401


def test_refresh_type_and_missing_claims_are_refused():
    assert _refused(_token(type="refresh")) == 401
    assert _refused(_token(jti=None)) == 401
    assert _refused(_token(token_version=None)) == 401
