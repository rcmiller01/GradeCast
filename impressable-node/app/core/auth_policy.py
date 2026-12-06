"""Authentication profile policy for development and beta deployments."""

from __future__ import annotations

import os

from fastapi import HTTPException, status


STRICT_ENV_NAMES = ("beta", "production", "prod")


def env_bool(name: str, default: bool = False) -> bool:
    """Read common boolean environment values."""
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def app_env() -> str:
    """Return the normalized application environment name."""
    return (
        os.getenv("APP_ENV")
        or os.getenv("ENVIRONMENT")
        or os.getenv("ENV")
        or "development"
    ).strip().lower()


def auth_strict_enabled() -> bool:
    """True when beta/production auth must fail closed."""
    return env_bool("BETA_AUTH_STRICT") or app_env() in STRICT_ENV_NAMES


def dev_auth_fallbacks_allowed() -> bool:
    """True when mock users and anonymous dev identities may be used."""
    if auth_strict_enabled():
        return False
    return env_bool("ALLOW_DEV_AUTH_FALLBACKS", True)


def x_user_id_allowed() -> bool:
    """True when X-User-Id can stand in for a real authenticated user."""
    if auth_strict_enabled():
        return False
    return env_bool("ALLOW_X_USER_ID_AUTH", dev_auth_fallbacks_allowed())


SESSION_GRADING_API_DISABLED_DETAIL = (
    "Session grading API is disabled outside lab environments"
)


def session_grading_api_enabled() -> bool:
    """True when the in-memory Path A session grading API may be served.

    Beta/production fail closed (disabled) unless
    ``PREMIUM_SESSION_API_ENABLED`` is explicitly true. Lab/development
    stays on unless that env is explicitly false.
    """
    if os.getenv("PREMIUM_SESSION_API_ENABLED") is not None:
        return env_bool("PREMIUM_SESSION_API_ENABLED")
    return not auth_strict_enabled()


def require_session_grading_api() -> None:
    """404 the in-memory session API when it is disabled for this profile."""
    if not session_grading_api_enabled():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=SESSION_GRADING_API_DISABLED_DETAIL,
        )


def auth_required(detail: str = "Authentication required") -> HTTPException:
    """Standard 401 for fail-closed auth paths."""
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def assert_auth_configured_for_profile() -> None:
    """Fail startup when strict auth is enabled without a real auth provider."""
    if not auth_strict_enabled():
        return

    provider = os.getenv("AUTH_PROVIDER", "local").strip().lower()
    if provider == "cognito":
        missing = [
            name
            for name in ("COGNITO_USER_POOL_ID", "COGNITO_CLIENT_ID")
            if not os.getenv(name)
        ]
        if missing:
            raise RuntimeError(
                "Strict auth is enabled but Cognito is missing: "
                + ", ".join(missing)
            )
        return

    if provider == "local":
        secret = os.getenv("JWT_SECRET_KEY", "")
        if not secret:
            raise RuntimeError(
                "Strict auth is enabled but JWT_SECRET_KEY is not configured."
            )
        if len(secret.encode("utf-8")) < 32:
            raise RuntimeError(
                "Strict auth requires JWT_SECRET_KEY to contain at least 256 bits."
            )
        if os.getenv("JWT_ALGORITHM", "HS256") != "HS256":
            raise RuntimeError("Strict self-hosted auth supports HS256 only.")
        return

    raise RuntimeError(
        f"Strict auth is enabled but AUTH_PROVIDER={provider!r} is not supported."
    )
