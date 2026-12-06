"""
Authentication dependencies for FastAPI.

Provides user extraction from JWT tokens:
- Local JWT auth (self-hosted)
- Cognito JWT tokens (AWS production)
- Mock authentication (development fallback)
"""

from __future__ import annotations

import os
from typing import Optional

from fastapi import Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.auth_policy import (
    auth_required,
    dev_auth_fallbacks_allowed,
    x_user_id_allowed,
)
from app.services import local_auth_service
from app.services.cognito_service import get_cognito_service

# HTTP Bearer token extraction
security = HTTPBearer(auto_error=False)


def get_current_user_optional(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> Optional[dict]:
    """
    Get current user from JWT token (optional).

    Returns user dict if token is valid, None otherwise.
    Does not raise errors - useful for endpoints that work for both auth'd and unauth'd users.
    """
    if not credentials:
        return None

    try:
        # Try local JWT auth first
        if os.getenv("JWT_SECRET_KEY"):
            try:
                payload = local_auth_service.verify_access_token(
                    credentials.credentials
                )
                user = local_auth_service.get_user_by_sub(payload["sub"])
                if user:
                    return {
                        "user_id": user.sub,
                        "sub": user.sub,
                        "email": user.email,
                        "username": user.username,
                        "email_verified": user.email_verified,
                    }
            except HTTPException:
                pass  # Fall through to Cognito

        # Fall back to Cognito
        cognito = get_cognito_service()
        user = cognito.get_user_from_token(credentials.credentials)
        return user
    except HTTPException:
        # Token invalid - return None instead of raising
        return None


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    x_user_id: Optional[str] = Header(None, alias="X-User-Id"),
) -> dict:
    """
    Get current user from JWT token (required).

    Tries local JWT first, then falls back to Cognito.
    Raises 401 if token is missing or invalid.
    Use this for endpoints that require authentication.
    """
    dev_header_user_id = x_user_id.strip() if isinstance(x_user_id, str) else None

    if not credentials:
        if dev_header_user_id and x_user_id_allowed():
            return {
                "user_id": dev_header_user_id,
                "username": "dev_user",
                "email": "dev@localhost",
                "email_verified": True,
            }

        # Development-only convenience for local unauthenticated workflows.
        cognito = get_cognito_service()
        if (
            dev_auth_fallbacks_allowed()
            and not cognito.enabled
            and not os.getenv("JWT_SECRET_KEY")
        ):
            return {
                "user_id": "dev_user_123",
                "username": "dev_user",
                "email": "dev@localhost",
                "email_verified": True,
            }

        raise auth_required("Missing authentication token")

    # Try local JWT auth first
    if os.getenv("JWT_SECRET_KEY"):
        try:
            payload = local_auth_service.verify_access_token(credentials.credentials)
            user = local_auth_service.get_user_by_sub(payload["sub"])
            if user:
                return {
                    "user_id": user.sub,
                    "sub": user.sub,
                    "email": user.email,
                    "username": user.username,
                    "email_verified": user.email_verified,
                }
        except HTTPException:
            pass  # Fall through to Cognito

    # Fall back to Cognito
    cognito = get_cognito_service()
    user = cognito.get_user_from_token(credentials.credentials)
    return user


def get_current_user_id(user: dict = Depends(get_current_user)) -> str:
    """
    Get just the user ID from the current user.

    Convenience dependency for endpoints that only need user_id.
    """
    return user["user_id"]
