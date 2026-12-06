import pytest
from fastapi import HTTPException

from app.core import auth_policy


AUTH_ENV_KEYS = (
    "APP_ENV",
    "ENVIRONMENT",
    "ENV",
    "BETA_AUTH_STRICT",
    "ALLOW_DEV_AUTH_FALLBACKS",
    "ALLOW_X_USER_ID_AUTH",
    "AUTH_PROVIDER",
    "JWT_SECRET_KEY",
    "COGNITO_USER_POOL_ID",
    "COGNITO_CLIENT_ID",
    "PREMIUM_SESSION_API_ENABLED",
)


@pytest.fixture(autouse=True)
def clean_auth_env(monkeypatch):
    for key in AUTH_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("APP_ENV", "development")

    from app.services import cognito_service

    cognito_service._cognito_service = None
    yield
    cognito_service._cognito_service = None


def test_strict_profile_requires_local_jwt_secret(monkeypatch):
    monkeypatch.setenv("BETA_AUTH_STRICT", "true")
    monkeypatch.setenv("AUTH_PROVIDER", "local")

    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        auth_policy.assert_auth_configured_for_profile()

    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-with-at-least-32-bytes")
    auth_policy.assert_auth_configured_for_profile()


def test_strict_profile_requires_cognito_config(monkeypatch):
    monkeypatch.setenv("BETA_AUTH_STRICT", "true")
    monkeypatch.setenv("AUTH_PROVIDER", "cognito")

    with pytest.raises(RuntimeError, match="COGNITO_USER_POOL_ID"):
        auth_policy.assert_auth_configured_for_profile()

    monkeypatch.setenv("COGNITO_USER_POOL_ID", "pool")
    monkeypatch.setenv("COGNITO_CLIENT_ID", "client")
    auth_policy.assert_auth_configured_for_profile()


def test_core_auth_missing_credentials_uses_dev_mock_when_allowed():
    from app.core.auth import get_current_user

    user = get_current_user(None)

    assert user["user_id"] == "dev_user_123"


def test_core_auth_missing_credentials_prefers_dev_header_when_allowed():
    from app.core.auth import get_current_user

    user = get_current_user(None, "local-browser-user")

    assert user["user_id"] == "local-browser-user"


def test_core_auth_missing_credentials_rejected_when_strict(monkeypatch):
    from app.core.auth import get_current_user

    monkeypatch.setenv("BETA_AUTH_STRICT", "true")

    with pytest.raises(HTTPException) as exc:
        get_current_user(None)

    assert exc.value.status_code == 401


def test_core_auth_dev_header_rejected_when_strict(monkeypatch):
    from app.core.auth import get_current_user

    monkeypatch.setenv("BETA_AUTH_STRICT", "true")

    with pytest.raises(HTTPException) as exc:
        get_current_user(None, "local-browser-user")

    assert exc.value.status_code == 401


def test_cognito_mock_token_rejected_when_strict(monkeypatch):
    from app.services.cognito_service import CognitoService

    monkeypatch.setenv("BETA_AUTH_STRICT", "true")

    service = CognitoService()
    with pytest.raises(HTTPException) as exc:
        service.verify_token("dev-token")

    assert exc.value.status_code == 401


def test_premium_jobs_resolve_user_prefers_authenticated_user():
    from app.api.routes_premium_jobs import _resolve_user_id

    assert _resolve_user_id({"user_id": "user-123"}, "header-user") == "user-123"
    assert _resolve_user_id({"sub": "sub-123"}, None) == "sub-123"


def test_premium_jobs_resolve_user_allows_dev_header():
    from app.api.routes_premium_jobs import _resolve_user_id

    assert _resolve_user_id(None, "dev-user") == "dev-user"


def test_premium_jobs_resolve_user_rejects_dev_header_when_strict(monkeypatch):
    from app.api.routes_premium_jobs import _resolve_user_id

    monkeypatch.setenv("BETA_AUTH_STRICT", "true")

    with pytest.raises(HTTPException) as exc:
        _resolve_user_id(None, "dev-user")

    assert exc.value.status_code == 401


def test_premium_jobs_owner_check_hides_cross_user_jobs():
    from app.api.routes_premium_jobs import _assert_job_owner

    _assert_job_owner({"user_id": "owner"}, "owner")

    with pytest.raises(HTTPException) as exc:
        _assert_job_owner({"user_id": "owner"}, "other")

    assert exc.value.status_code == 404


def test_session_grading_api_follows_auth_strict_unless_overridden(monkeypatch):
    assert auth_policy.session_grading_api_enabled() is True

    monkeypatch.setenv("APP_ENV", "beta")
    assert auth_policy.session_grading_api_enabled() is False

    monkeypatch.setenv("PREMIUM_SESSION_API_ENABLED", "true")
    assert auth_policy.session_grading_api_enabled() is True

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("PREMIUM_SESSION_API_ENABLED", "false")
    assert auth_policy.session_grading_api_enabled() is False


def test_session_grading_api_require_404s_when_disabled(monkeypatch):
    monkeypatch.setenv("APP_ENV", "beta")

    with pytest.raises(HTTPException) as exc:
        auth_policy.require_session_grading_api()

    assert exc.value.status_code == 404
    assert exc.value.detail == auth_policy.SESSION_GRADING_API_DISABLED_DETAIL
