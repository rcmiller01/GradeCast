from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.api.dependencies import get_settings
from app.core.limiter import limiter

# Tier-based permissions for pricing features
from app.core.permissions import check_permission, get_user_context, require_feature
from app.models.feature_flags import Feature
from app.services.pricing_cache import get_cached_price, normalize_key, set_cached_price
from app.services.pricing_providers import get_composite_price

router = APIRouter(prefix="/pricing", tags=["pricing"])


@router.get("")
@limiter.limit("100/minute")
@require_feature(Feature.PRICING_PARTIAL)  # Free tier gets partial pricing
async def get_pricing(
    request: Request,
    issue: str = Query(...),
    grade: str = Query(...),
    year: str = Query(None),
    publisher: str = Query(None),
):
    """
    Get pricing data for a comic issue at a specific grade.

    Free tier: PRICING_PARTIAL - basic price point only
    Pro tier: PRICING_FULL - full price curves and historical data
    Pro tier (soft-unlock): PRICING_FULL unlocks at 50 books uploaded
    """
    settings = get_settings()

    # Check if user has access to full pricing data
    user_ctx = await get_user_context(request)
    has_full_pricing = check_permission(user_ctx, Feature.PRICING_FULL)

    if not settings.live_pricing_enabled:
        return JSONResponse(
            status_code=200,
            content={
                "enabled": False,
                "reason": "live pricing disabled",
                "price": None,
            },
        )

    # Normalize keys (lowercasing etc)
    n_issue, n_grade = await normalize_key(issue, grade)
    cached = await get_cached_price(n_issue, n_grade)

    now = datetime.now(timezone.utc)

    # If cached and not stale according to TTL
    def _price_to_json(p):
        d = p.model_dump()
        if isinstance(d.get("last_updated"), (str,)):
            # already serialized
            pass
        elif d.get("last_updated") is not None:
            d["last_updated"] = d["last_updated"].isoformat()
        return d

    if cached:
        # cached.last_updated is timezone naive in our cache, ensure aware
        last_update = cached.last_updated
        if last_update.tzinfo is None:
            # Make UTC aware
            last_update = last_update.replace(tzinfo=timezone.utc)

        delta_seconds = (now - last_update).total_seconds()
        if delta_seconds < settings.pricing_cache_ttl_seconds:
            cached.stale = False
            price_data = _price_to_json(cached)

            # Filter response based on tier
            if not has_full_pricing:
                # Free tier: Return only basic price point
                price_data = {
                    "current_price": price_data.get("current_price"),
                    "last_updated": price_data.get("last_updated"),
                    "locked": True,
                    "upgrade_for": "full price curves and historical data",
                }

            return JSONResponse(
                status_code=200,
                content={
                    "enabled": True,
                    "price": price_data,
                },
            )

    # Otherwise, try to get live price
    live_price = await get_composite_price(
        n_issue, n_grade, year=year, publisher=publisher
    )
    if live_price:
        # Save to cache
        await set_cached_price(live_price)
        live_price.stale = False
        price_data = _price_to_json(live_price)

        # Filter response based on tier
        if not has_full_pricing:
            # Free tier: Return only basic price point
            price_data = {
                "current_price": price_data.get("current_price"),
                "last_updated": price_data.get("last_updated"),
                "locked": True,
                "upgrade_for": "full price curves and historical data",
            }

        return JSONResponse(
            status_code=200,
            content={
                "enabled": True,
                "price": price_data,
            },
        )

    # Live price failure
    if cached:
        cached.stale = True
        return JSONResponse(
            status_code=200,
            content={
                "enabled": True,
                "price": _price_to_json(cached),
            },
        )

    # No cached and no live price
    raise HTTPException(
        status_code=502,
        detail={"error": "NO_LIVE_PRICE", "issue": issue, "grade": grade},
    )
