"""
Permission System & API Gating.

Provides decorators and utilities for tier-based feature gating.
"""

from functools import wraps
from typing import Callable, Optional, Union

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.auth_policy import (
    auth_required,
    dev_auth_fallbacks_allowed,
    x_user_id_allowed,
)
from app.models.feature_flags import (
    Feature,
    get_required_tier,
    has_feature,
    is_soft_unlockable,
)
from app.models.subscription import SubscriptionTier, UserAccount

# =============================================================================
# User Context (Supabase JWT + Fallback)
# =============================================================================


async def get_current_user(request: Request) -> UserAccount:
    """
    Get the current user from the request.

    Order of precedence:
    1. Cognito JWT (Authorization: Bearer header) via core/auth dispatch
    2. X-User-Tier header (development override)
    3. Anonymous Free user
    """
    from fastapi.security import HTTPAuthorizationCredentials
    from app.core.auth import get_current_user as auth_get_user

    # Extract Bearer token from Authorization header
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:]
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        user_info = None
        try:
            user_info = auth_get_user(credentials)
        except Exception as exc:
            if not dev_auth_fallbacks_allowed():
                raise auth_required("Invalid authentication token") from exc
        if user_info is not None:
            # The tier comes from the account record (services/entitlements.py). It used to be
            # Pro for every signed-in user.
            from starlette.concurrency import run_in_threadpool

            from app.services.entitlements import resolve_account

            return await run_in_threadpool(resolve_account, user_info)

    if not dev_auth_fallbacks_allowed():
        raise auth_required()

    # Fallback: Check for tier override headers (development)
    if x_user_id_allowed():
        user_id = request.headers.get("X-User-Id", "anonymous")
        tier_header = request.headers.get("X-User-Tier", "free")
    else:
        user_id = "anonymous"
        tier_header = "free"

    # Map header to tier
    tier_map = {
        "free": SubscriptionTier.FREE,
        "pro": SubscriptionTier.PRO,
        "pro_plus": SubscriptionTier.PRO_PLUS,
        "pro+": SubscriptionTier.PRO_PLUS,
    }
    tier = tier_map.get(tier_header.lower(), SubscriptionTier.FREE)

    return UserAccount(user_id=user_id, tier=tier)


# Alias for consistency with API routes
get_user_context = get_current_user


# =============================================================================
# Permission Check Decorator
# =============================================================================


def require_tier(min_tier: SubscriptionTier):
    """
    Decorator to require a minimum subscription tier for an endpoint.

    Usage:
        @router.post("/grade/full")
        @require_tier(SubscriptionTier.PRO)
        async def full_grade(...):
            ...
    """

    def decorator(func: Callable):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            # Find the request object in args/kwargs
            request = kwargs.get("request")
            if request is None:
                for arg in args:
                    if isinstance(arg, Request):
                        request = arg
                        break

            if request is None:
                # A gate that cannot see the request must refuse, not wave the call through.
                raise RuntimeError(f"{func.__name__} is tier-gated and needs a `request` parameter")

            user = await get_current_user(request)
            effective_tier = user.effective_tier()

            if not effective_tier >= min_tier:
                required_name = min_tier.display_name
                current_name = effective_tier.display_name
                raise HTTPException(
                    status_code=403,
                    detail={
                        "error": "subscription_required",
                        "message": f"This feature requires {required_name} tier or higher.",
                        "current_tier": current_name,
                        "required_tier": required_name,
                        "upgrade_url": "/settings/subscription",
                    },
                )

            return await func(*args, **kwargs)

        return wrapper

    return decorator


def require_feature(feature: Feature):
    """
    Decorator to require a specific feature permission.

    Usage:
        @router.post("/marketplace/list")
        @require_feature(Feature.MARKETPLACE_EBAY)
        async def ebay_list(...):
            ...
    """

    def decorator(func: Callable):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            request = kwargs.get("request")
            if request is None:
                for arg in args:
                    if isinstance(arg, Request):
                        request = arg
                        break

            if request is None:
                # A gate that cannot see the request must refuse, not wave the call through.
                raise RuntimeError(f"{func.__name__} is tier-gated and needs a `request` parameter")

            user = await get_current_user(request)
            effective_tier = user.effective_tier()

            # Check if feature is accessible via soft-unlock
            if is_soft_unlockable(feature) and user.soft_unlock_active:
                return await func(*args, **kwargs)

            if not has_feature(effective_tier, feature):
                required_tier = get_required_tier(feature)
                raise HTTPException(
                    status_code=403,
                    detail={
                        "error": "feature_locked",
                        "message": f"This feature requires {required_tier.display_name} tier.",
                        "feature": feature.value,
                        "current_tier": effective_tier.display_name,
                        "required_tier": required_tier.display_name,
                        "upgrade_url": "/settings/subscription",
                    },
                )

            return await func(*args, **kwargs)

        return wrapper

    return decorator


# =============================================================================
# Permission Check Functions (non-decorator)
# =============================================================================


def check_permission(user: UserAccount, feature: Feature) -> bool:
    """
    Check if a user has permission for a feature.

    Returns True if allowed, False otherwise.
    """
    effective_tier = user.effective_tier()

    # Check soft-unlock
    if is_soft_unlockable(feature) and user.soft_unlock_active:
        return True

    return has_feature(effective_tier, feature)


def assert_permission(user: UserAccount, feature: Feature) -> None:
    """
    Assert that a user has permission for a feature.

    Raises HTTPException if not allowed.
    """
    if not check_permission(user, feature):
        required_tier = get_required_tier(feature)
        raise HTTPException(
            status_code=403,
            detail={
                "error": "feature_locked",
                "message": f"This feature requires {required_tier.display_name} tier.",
                "feature": feature.value,
                "required_tier": required_tier.display_name,
                "upgrade_url": "/settings/subscription",
            },
        )


# =============================================================================
# FastAPI Dependencies
# =============================================================================


async def require_pro(request: Request) -> UserAccount:
    """Dependency that requires Pro tier or higher."""
    user = await get_current_user(request)
    if not user.effective_tier() >= SubscriptionTier.PRO:
        raise HTTPException(status_code=403, detail="Pro subscription required")
    return user


async def require_pro_plus(request: Request) -> UserAccount:
    """Dependency that requires Pro+ tier."""
    user = await get_current_user(request)
    if not user.effective_tier() >= SubscriptionTier.PRO_PLUS:
        raise HTTPException(status_code=403, detail="Pro+ subscription required")
    return user
