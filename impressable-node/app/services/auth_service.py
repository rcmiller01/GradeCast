"""
Auth Service - Supabase JWT Verification.

DEPRECATED: This module is superseded by Cognito authentication via
app.services.cognito_service and app.core.auth. It remains for backwards
compatibility but will be removed in a future release.

Configuration:
    Set SUPABASE_JWT_SECRET in .env (get from Supabase dashboard > Settings > API > JWT Secret)
"""

import os
import warnings
from datetime import datetime
from functools import lru_cache
from typing import Optional

warnings.warn(
    "auth_service (Supabase JWT) is deprecated. Use cognito_service + core/auth instead.",
    DeprecationWarning,
    stacklevel=2,
)

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.auth_policy import (
    auth_required,
    dev_auth_fallbacks_allowed,
    env_bool,
    x_user_id_allowed,
)
from app.models.subscription import SubscriptionTier, UserAccount

try:
    import jwt

    JWT_AVAILABLE = True
except ImportError:
    JWT_AVAILABLE = False
    jwt = None


# =============================================================================
# Configuration
# =============================================================================

SUPABASE_JWT_SECRET = os.getenv("SUPABASE_JWT_SECRET", "")
SUPABASE_JWT_ALGORITHM = "HS256"


# =============================================================================
# Security Scheme
# =============================================================================

security = HTTPBearer(auto_error=False)


# =============================================================================
# JWT Verification
# =============================================================================


def verify_supabase_jwt(token: str) -> Optional[dict]:
    """
    Verify a Supabase-issued JWT and return the decoded payload.

    Returns None if verification fails.
    """
    if not JWT_AVAILABLE:
        print("WARNING: PyJWT not installed. 'pip install pyjwt' for JWT support.")
        return None

    if not SUPABASE_JWT_SECRET:
        print("WARNING: SUPABASE_JWT_SECRET not configured. Set in .env file.")
        return None

    try:
        payload = jwt.decode(
            token,
            SUPABASE_JWT_SECRET,
            algorithms=[SUPABASE_JWT_ALGORITHM],
            audience="authenticated",
        )
        return payload
    except jwt.ExpiredSignatureError:
        print("JWT expired")
        return None
    except jwt.InvalidTokenError as e:
        print(f"JWT invalid: {e}")
        return None


def extract_user_from_jwt(payload: dict) -> UserAccount:
    """
    Extract user account info from Supabase JWT payload.

    The JWT contains:
    - sub: user UUID
    - email: user email
    - user_metadata: custom metadata (e.g., tier)
    - app_metadata: app-specific metadata
    """
    user_id = payload.get("sub", "anonymous")
    email = payload.get("email")

    # Tier comes from user_metadata or app_metadata
    user_metadata = payload.get("user_metadata", {})
    app_metadata = payload.get("app_metadata", {})

    tier_str = user_metadata.get("tier") or app_metadata.get("tier") or "free"

    tier_map = {
        "free": SubscriptionTier.FREE,
        "pro": SubscriptionTier.PRO,
        "pro_plus": SubscriptionTier.PRO_PLUS,
        "pro+": SubscriptionTier.PRO_PLUS,
    }
    tier = tier_map.get(tier_str.lower(), SubscriptionTier.FREE)

    # Check for tier expiry in metadata
    tier_expires_str = app_metadata.get("tier_expires_at")
    tier_expires = None
    if tier_expires_str:
        try:
            tier_expires = datetime.fromisoformat(tier_expires_str)
        except:
            pass

    return UserAccount(
        user_id=user_id, email=email, tier=tier, tier_expires_at=tier_expires
    )


# =============================================================================
# FastAPI Dependency
# =============================================================================


async def get_current_user_from_jwt(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> UserAccount:
    """
    FastAPI dependency to get the current user from Supabase JWT.

    Falls back to anonymous Free tier if no valid token.
    """
    # Check for token in Authorization header
    if credentials:
        payload = verify_supabase_jwt(credentials.credentials)
        if payload:
            return extract_user_from_jwt(payload)
        if not dev_auth_fallbacks_allowed():
            raise auth_required("Invalid authentication token")

    # Check for token in X-Access-Token header (alternative)
    access_token = request.headers.get("X-Access-Token")
    if access_token:
        payload = verify_supabase_jwt(access_token)
        if payload:
            return extract_user_from_jwt(payload)
        if not dev_auth_fallbacks_allowed():
            raise auth_required("Invalid authentication token")

    # Check for manual tier override (development only)
    if env_bool("ALLOW_TIER_OVERRIDE") and x_user_id_allowed():
        tier_override = request.headers.get("X-User-Tier", "free")
        tier_map = {
            "free": SubscriptionTier.FREE,
            "pro": SubscriptionTier.PRO,
            "pro_plus": SubscriptionTier.PRO_PLUS,
        }
        return UserAccount(
            user_id=request.headers.get("X-User-Id", "dev-user"),
            tier=tier_map.get(tier_override.lower(), SubscriptionTier.FREE),
        )

    if dev_auth_fallbacks_allowed():
        # Default: anonymous Free user
        return UserAccount(user_id="anonymous", tier=SubscriptionTier.FREE)

    raise auth_required()


async def require_authenticated_user(
    user: UserAccount = Depends(get_current_user_from_jwt),
) -> UserAccount:
    """
    Require an authenticated user (not anonymous).
    """
    if user.user_id == "anonymous":
        raise HTTPException(
            status_code=401, detail="Authentication required. Please log in."
        )
    return user


# =============================================================================
# Status Check
# =============================================================================


def get_auth_status() -> dict:
    """Check the auth configuration status."""
    return {
        "jwt_library_available": JWT_AVAILABLE,
        "supabase_secret_configured": bool(SUPABASE_JWT_SECRET),
        "tier_override_enabled": os.getenv("ALLOW_TIER_OVERRIDE", "false").lower()
        == "true",
    }
