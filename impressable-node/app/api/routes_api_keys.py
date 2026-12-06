"""
API Key management endpoints.

These endpoints allow users to create, list, and revoke their API keys.
"""

from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.api_auth import APIKeyInfo, create_api_key, list_user_keys, revoke_api_key

router = APIRouter(prefix="/api/keys", tags=["API Keys"])


class CreateKeyRequest(BaseModel):
    """Request to create a new API key."""

    description: Optional[str] = Field(
        None, description="Optional description for the key"
    )


class CreateKeyResponse(BaseModel):
    """Response with new API key."""

    api_key: str = Field(..., description="API key (save this - won't be shown again!)")
    key_id: str = Field(..., description="Short key ID for reference")
    tier: str = Field(..., description="Subscription tier")
    rate_limit_per_minute: int = Field(..., description="Requests per minute limit")
    rate_limit_per_month: int = Field(..., description="Monthly request limit")
    created_at: datetime = Field(..., description="Creation timestamp")


class KeyInfoResponse(BaseModel):
    """API key info (without the actual key)."""

    key_id: str = Field(..., description="Short key ID")
    tier: str = Field(..., description="Subscription tier")
    rate_limit_per_minute: int = Field(..., description="Requests per minute limit")
    rate_limit_per_month: int = Field(..., description="Monthly request limit")
    created_at: datetime = Field(..., description="Creation timestamp")
    last_used_at: Optional[datetime] = Field(None, description="Last usage timestamp")
    requests_this_month: int = Field(..., description="Requests used this month")
    enabled: bool = Field(..., description="Whether key is active")


class RevokeKeyResponse(BaseModel):
    """Response from key revocation."""

    success: bool = Field(..., description="Whether revocation succeeded")
    message: str = Field(..., description="Result message")


# TODO: Replace with real authentication
def get_current_user_id() -> str:
    """Get current authenticated user ID."""
    # Placeholder - replace with actual session/JWT auth
    return "demo_user_123"


def get_current_user_tier() -> str:
    """Get current user's subscription tier."""
    # Placeholder - replace with actual subscription lookup
    return "free"


@router.post("", response_model=CreateKeyResponse, summary="Create API key")
async def create_key(
    request: CreateKeyRequest,
    user_id: str = Depends(get_current_user_id),
    user_tier: str = Depends(get_current_user_tier),
):
    """
    Create a new API key for the authenticated user.

    **Important**: The API key will only be shown once - save it securely!

    Rate limits are based on your subscription tier:
    - Free: 10 req/min, 100 req/month
    - Pro: 60 req/min, 5,000 req/month
    - Pro+: 120 req/min, 50,000 req/month
    """
    try:
        api_key, key_info = await create_api_key(
            user_id=user_id, tier=user_tier, description=request.description
        )

        return CreateKeyResponse(
            api_key=api_key,
            key_id=key_info.key_id,
            tier=key_info.tier,
            rate_limit_per_minute=key_info.rate_limit_per_minute,
            rate_limit_per_month=key_info.rate_limit_per_month,
            created_at=key_info.created_at,
        )
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to create API key: {str(e)}"
        )


@router.get("", response_model=List[KeyInfoResponse], summary="List API keys")
async def list_keys(user_id: str = Depends(get_current_user_id)):
    """
    List all active API keys for the authenticated user.

    Returns key metadata only (not the actual keys).
    """
    try:
        keys = await list_user_keys(user_id)

        return [
            KeyInfoResponse(
                key_id=key.key_id,
                tier=key.tier,
                rate_limit_per_minute=key.rate_limit_per_minute,
                rate_limit_per_month=key.rate_limit_per_month,
                created_at=key.created_at,
                last_used_at=key.last_used_at,
                requests_this_month=key.requests_this_month,
                enabled=key.enabled,
            )
            for key in keys
        ]
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to list API keys: {str(e)}"
        )


@router.delete("/{key_id}", response_model=RevokeKeyResponse, summary="Revoke API key")
async def revoke_key(key_id: str, user_id: str = Depends(get_current_user_id)):
    """
    Revoke (disable) an API key.

    The key will immediately stop working for all requests.
    This action cannot be undone - you'll need to create a new key.
    """
    try:
        success = await revoke_api_key(key_id, user_id)

        if success:
            return RevokeKeyResponse(
                success=True, message=f"API key {key_id} has been revoked"
            )
        else:
            raise HTTPException(
                status_code=404,
                detail=f"API key {key_id} not found or you don't have permission",
            )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to revoke API key: {str(e)}"
        )


@router.get("/usage/{key_id}", summary="Get key usage stats")
async def get_key_usage(key_id: str, user_id: str = Depends(get_current_user_id)):
    """
    Get detailed usage statistics for an API key.

    Returns:
    - Requests this month
    - Rate limit status
    - Last used timestamp
    - Remaining quota
    """
    try:
        keys = await list_user_keys(user_id)
        key = next((k for k in keys if k.key_id == key_id), None)

        if not key:
            raise HTTPException(
                status_code=404,
                detail=f"API key {key_id} not found or you don't have permission",
            )

        remaining = key.rate_limit_per_month - key.requests_this_month
        percent_used = (key.requests_this_month / key.rate_limit_per_month) * 100

        return {
            "key_id": key.key_id,
            "tier": key.tier,
            "requests_this_month": key.requests_this_month,
            "rate_limit_per_month": key.rate_limit_per_month,
            "remaining_requests": remaining,
            "percent_used": round(percent_used, 2),
            "last_used_at": key.last_used_at,
            "enabled": key.enabled,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to get key usage: {str(e)}"
        )
