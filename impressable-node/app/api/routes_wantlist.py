"""
Wantlist & Deal Alert API routes.

Phase 2.5+: Premium deal sniper feature.
"""

import hashlib
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from pydantic import BaseModel

from app.models.wantlist import (
    TIER_LIMITS,
    AlertDigest,
    AlertFrequency,
    ConditionFloor,
    DealMatch,
    ListingType,
    MarketplaceProvider,
    QueryFingerprint,
    WantlistFilters,
    WantlistRule,
)
from app.core.type_guards import FloatNotBool

router = APIRouter(prefix="/wantlist", tags=["Wantlist"])

# In-memory stores (would be database in production)
_wantlist_rules: Dict[str, WantlistRule] = {}
_query_fingerprints: Dict[str, QueryFingerprint] = {}
_deal_matches: Dict[str, DealMatch] = {}
_alert_digests: Dict[str, AlertDigest] = {}


# =============================================================================
# Request/Response Models
# =============================================================================


class CreateWantlistRuleRequest(BaseModel):
    """Request to create a wantlist rule."""

    user_id: str
    issue_id: str
    series_name: str
    issue_number: str
    publisher: Optional[str] = None
    variant_type: Optional[str] = None
    variant_flags: List[str] = []
    max_buy_price: FloatNotBool
    currency: str = "USD"
    include_shipping: bool = True
    filters: Optional[WantlistFilters] = None
    marketplaces: List[MarketplaceProvider] = [MarketplaceProvider.ebay]
    alert_frequency: AlertFrequency = AlertFrequency.instant
    notes: Optional[str] = None


class UpdateWantlistRuleRequest(BaseModel):
    """Request to update a wantlist rule."""

    max_buy_price: Optional[FloatNotBool] = None
    include_shipping: Optional[bool] = None
    filters: Optional[WantlistFilters] = None
    marketplaces: Optional[List[MarketplaceProvider]] = None
    tracking_enabled: Optional[bool] = None
    alert_frequency: Optional[AlertFrequency] = None
    notes: Optional[str] = None


class WantlistStats(BaseModel):
    """Statistics for user's wantlist."""

    total_rules: int
    active_rules: int
    total_matches: int
    unread_matches: int
    potential_savings: float


# =============================================================================
# Helper Functions
# =============================================================================


def generate_query_fingerprint_id(
    provider: MarketplaceProvider, issue_id: str, filters: WantlistFilters
) -> str:
    """Generate a canonical fingerprint ID for query deduplication."""
    # Create a normalized string of key filter values
    filter_parts = [
        provider.value,
        issue_id,
        filters.condition_floor.value,
        filters.listing_type.value,
        str(filters.exclude_lots),
        str(filters.exclude_international),
    ]
    fingerprint_str = "|".join(filter_parts)
    return hashlib.sha256(fingerprint_str.encode()).hexdigest()[:16]


def get_user_tier(user_id: str) -> str:
    """Get user's subscription tier. Would check subscription status in production."""
    # For now, return 'pro' for demo purposes
    return "pro"


def check_tier_limits(user_id: str, current_rules: int) -> bool:
    """Check if user can create more wantlist rules."""
    tier = get_user_tier(user_id)
    limits = TIER_LIMITS.get(tier, TIER_LIMITS["free"])
    return current_rules < limits.max_active_rules


# =============================================================================
# Wantlist Rule Endpoints
# =============================================================================


@router.post("/rules", response_model=WantlistRule, summary="Create wantlist rule")
async def create_wantlist_rule(request: CreateWantlistRuleRequest):
    """
    Create a new wantlist rule.

    The system will start watching for matching listings
    below your max buy price.
    """
    # Check tier limits
    user_rules = [r for r in _wantlist_rules.values() if r.user_id == request.user_id]
    if not check_tier_limits(request.user_id, len(user_rules)):
        tier = get_user_tier(request.user_id)
        limits = TIER_LIMITS.get(tier, TIER_LIMITS["free"])
        raise HTTPException(
            status_code=403,
            detail=f"Wantlist limit reached ({limits.max_active_rules} rules for {tier} tier)",
        )

    rule_id = str(uuid.uuid4())
    filters = request.filters or WantlistFilters()

    rule = WantlistRule(
        id=rule_id,
        user_id=request.user_id,
        issue_id=request.issue_id,
        series_name=request.series_name,
        issue_number=request.issue_number,
        publisher=request.publisher,
        variant_type=request.variant_type,
        variant_flags=request.variant_flags,
        max_buy_price=request.max_buy_price,
        currency=request.currency,
        include_shipping=request.include_shipping,
        filters=filters,
        marketplaces=request.marketplaces,
        alert_frequency=request.alert_frequency,
        notes=request.notes,
    )

    _wantlist_rules[rule_id] = rule

    # Create/update query fingerprints for each marketplace
    for marketplace in request.marketplaces:
        fp_id = generate_query_fingerprint_id(marketplace, request.issue_id, filters)

        if fp_id not in _query_fingerprints:
            _query_fingerprints[fp_id] = QueryFingerprint(
                id=fp_id,
                provider=marketplace,
                issue_id=request.issue_id,
                query_params={
                    "condition_floor": filters.condition_floor.value,
                    "listing_type": filters.listing_type.value,
                },
                subscriber_count=1,
                tightest_threshold=request.max_buy_price,
            )
        else:
            fp = _query_fingerprints[fp_id]
            fp.subscriber_count += 1
            if (
                fp.tightest_threshold is None
                or request.max_buy_price < fp.tightest_threshold
            ):
                fp.tightest_threshold = request.max_buy_price

    return rule


@router.get("/rules", response_model=List[WantlistRule], summary="List wantlist rules")
async def list_wantlist_rules(
    user_id: str = Query(..., description="User ID"),
    tracking_enabled: Optional[bool] = Query(None),
    limit: int = Query(50, le=100),
    offset: int = Query(0),
):
    """List all wantlist rules for a user."""
    rules = [r for r in _wantlist_rules.values() if r.user_id == user_id]

    if tracking_enabled is not None:
        rules = [r for r in rules if r.tracking_enabled == tracking_enabled]

    rules.sort(key=lambda x: x.created_at, reverse=True)
    return rules[offset : offset + limit]


@router.get(
    "/rules/{rule_id}", response_model=WantlistRule, summary="Get wantlist rule"
)
async def get_wantlist_rule(rule_id: str):
    """Get a specific wantlist rule."""
    if rule_id not in _wantlist_rules:
        raise HTTPException(status_code=404, detail="Wantlist rule not found")
    return _wantlist_rules[rule_id]


@router.patch(
    "/rules/{rule_id}", response_model=WantlistRule, summary="Update wantlist rule"
)
async def update_wantlist_rule(rule_id: str, request: UpdateWantlistRuleRequest):
    """Update a wantlist rule."""
    if rule_id not in _wantlist_rules:
        raise HTTPException(status_code=404, detail="Wantlist rule not found")

    rule = _wantlist_rules[rule_id]
    rule_dict = rule.dict()

    # Apply updates
    updates = request.dict(exclude_unset=True)
    for key, value in updates.items():
        if value is not None:
            rule_dict[key] = value

    rule_dict["updated_at"] = datetime.utcnow()
    _wantlist_rules[rule_id] = WantlistRule(**rule_dict)
    return _wantlist_rules[rule_id]


@router.delete("/rules/{rule_id}", summary="Delete wantlist rule")
async def delete_wantlist_rule(rule_id: str):
    """Delete a wantlist rule."""
    if rule_id not in _wantlist_rules:
        raise HTTPException(status_code=404, detail="Wantlist rule not found")

    rule = _wantlist_rules[rule_id]

    # Update query fingerprint subscriber counts
    for marketplace in rule.marketplaces:
        fp_id = generate_query_fingerprint_id(marketplace, rule.issue_id, rule.filters)
        if fp_id in _query_fingerprints:
            fp = _query_fingerprints[fp_id]
            fp.subscriber_count -= 1
            if fp.subscriber_count <= 0:
                del _query_fingerprints[fp_id]

    del _wantlist_rules[rule_id]
    return {"status": "deleted", "id": rule_id}


@router.post(
    "/rules/{rule_id}/toggle", response_model=WantlistRule, summary="Toggle tracking"
)
async def toggle_wantlist_tracking(rule_id: str):
    """Toggle tracking on/off for a wantlist rule."""
    if rule_id not in _wantlist_rules:
        raise HTTPException(status_code=404, detail="Wantlist rule not found")

    rule = _wantlist_rules[rule_id]
    rule_dict = rule.dict()
    rule_dict["tracking_enabled"] = not rule.tracking_enabled
    rule_dict["updated_at"] = datetime.utcnow()

    _wantlist_rules[rule_id] = WantlistRule(**rule_dict)
    return _wantlist_rules[rule_id]


# =============================================================================
# Deal Match Endpoints
# =============================================================================


@router.get("/matches", response_model=List[DealMatch], summary="List deal matches")
async def list_deal_matches(
    user_id: str = Query(..., description="User ID"),
    rule_id: Optional[str] = Query(None, description="Filter by rule"),
    unread_only: bool = Query(False),
    limit: int = Query(50, le=100),
    offset: int = Query(0),
):
    """
    List deal matches for a user.

    These are listings found below your max buy price.
    """
    matches = [m for m in _deal_matches.values() if m.user_id == user_id]

    if rule_id:
        matches = [m for m in matches if m.wantlist_rule_id == rule_id]

    if unread_only:
        matches = [m for m in matches if m.clicked_at is None]

    # Sort by savings (best deals first)
    matches.sort(key=lambda x: x.savings_percent, reverse=True)
    return matches[offset : offset + limit]


@router.post("/matches/{match_id}/click", summary="Mark match as clicked")
async def mark_match_clicked(match_id: str):
    """Mark a deal match as clicked/viewed."""
    if match_id not in _deal_matches:
        raise HTTPException(status_code=404, detail="Match not found")

    match = _deal_matches[match_id]
    match_dict = match.dict()
    match_dict["clicked_at"] = datetime.utcnow()

    _deal_matches[match_id] = DealMatch(**match_dict)
    return {"status": "clicked", "url": match.listing_url}


@router.post("/matches/{match_id}/purchased", summary="Mark match as purchased")
async def mark_match_purchased(match_id: str):
    """Mark a deal match as purchased."""
    if match_id not in _deal_matches:
        raise HTTPException(status_code=404, detail="Match not found")

    match = _deal_matches[match_id]
    match_dict = match.dict()
    match_dict["purchased"] = True

    _deal_matches[match_id] = DealMatch(**match_dict)
    return {"status": "purchased"}


# =============================================================================
# Statistics & Summary
# =============================================================================


@router.get("/stats", response_model=WantlistStats, summary="Get wantlist statistics")
async def get_wantlist_stats(user_id: str = Query(...)):
    """Get summary statistics for user's wantlist."""
    rules = [r for r in _wantlist_rules.values() if r.user_id == user_id]
    matches = [m for m in _deal_matches.values() if m.user_id == user_id]

    return WantlistStats(
        total_rules=len(rules),
        active_rules=len([r for r in rules if r.tracking_enabled]),
        total_matches=len(matches),
        unread_matches=len([m for m in matches if m.clicked_at is None]),
        potential_savings=sum(
            m.savings for m in matches if not m.purchased and not m.is_expired
        ),
    )


@router.get("/tier-limits", summary="Get tier limits")
async def get_tier_limits(user_id: str = Query(...)):
    """Get the wantlist limits for user's subscription tier."""
    tier = get_user_tier(user_id)
    limits = TIER_LIMITS.get(tier, TIER_LIMITS["free"])
    current_rules = len([r for r in _wantlist_rules.values() if r.user_id == user_id])

    return {
        "tier": tier,
        "limits": limits.dict(),
        "current_rules": current_rules,
        "rules_remaining": limits.max_active_rules - current_rules,
    }


# =============================================================================
# Polling System (Background Task)
# =============================================================================


async def poll_marketplace_for_deals(fingerprint: QueryFingerprint):
    """
    Poll a marketplace for new listings matching the fingerprint.

    This would be called by a background scheduler in production.
    """
    # In production, this would:
    # 1. Call the marketplace API (eBay Browse API, etc.)
    # 2. Filter results by price thresholds from subscribers
    # 3. Create DealMatch records for each match
    # 4. Send notifications based on user preferences
    # 5. Update fingerprint with seen_listing_ids

    # For demo, just update the last_poll_at
    fingerprint.last_poll_at = datetime.utcnow()
    fingerprint.next_poll_at = datetime.utcnow() + timedelta(
        seconds=fingerprint.poll_interval_seconds
    )


@router.post("/poll/trigger", summary="Trigger manual poll (admin)")
async def trigger_poll(background_tasks: BackgroundTasks):
    """
    Manually trigger a poll cycle for all active fingerprints.

    This is for testing/admin purposes.
    """
    active_fps = [fp for fp in _query_fingerprints.values() if fp.subscriber_count > 0]

    for fp in active_fps:
        background_tasks.add_task(poll_marketplace_for_deals, fp)

    return {"status": "polling_triggered", "fingerprints_queued": len(active_fps)}


@router.get("/poll/status", summary="Get polling status")
async def get_polling_status():
    """Get the current polling status for all fingerprints."""
    return {
        "total_fingerprints": len(_query_fingerprints),
        "active_fingerprints": len(
            [fp for fp in _query_fingerprints.values() if fp.subscriber_count > 0]
        ),
        "fingerprints": [
            {
                "id": fp.id,
                "provider": fp.provider.value,
                "issue_id": fp.issue_id,
                "subscribers": fp.subscriber_count,
                "last_poll": fp.last_poll_at.isoformat() if fp.last_poll_at else None,
                "next_poll": fp.next_poll_at.isoformat() if fp.next_poll_at else None,
                "poll_interval_seconds": fp.poll_interval_seconds,
            }
            for fp in _query_fingerprints.values()
        ],
    }


@router.get("/scheduler/status", summary="Get background scheduler status")
async def get_scheduler_status():
    """Get the status of the background polling scheduler."""
    try:
        from app.services.wantlist_scheduler import get_scheduler_status

        return get_scheduler_status()
    except ImportError:
        return {
            "running": False,
            "jobs": [],
            "status": "Scheduler module not available",
        }
    except Exception as e:
        return {"running": False, "jobs": [], "status": f"Error: {str(e)}"}


# =============================================================================
# Demo: Create Sample Match
# =============================================================================


@router.post("/demo/create-match/{rule_id}", summary="Create demo match")
async def create_demo_match(rule_id: str):
    """
    Create a demo deal match for testing.

    This simulates finding a deal below the user's max price.
    """
    if rule_id not in _wantlist_rules:
        raise HTTPException(status_code=404, detail="Rule not found")

    rule = _wantlist_rules[rule_id]

    # Create a match below the user's max price
    listing_price = rule.max_buy_price * 0.7  # 30% savings
    shipping = 5.99
    total = listing_price + shipping

    match_id = str(uuid.uuid4())
    match = DealMatch(
        id=match_id,
        wantlist_rule_id=rule_id,
        user_id=rule.user_id,
        provider=(
            rule.marketplaces[0] if rule.marketplaces else MarketplaceProvider.ebay
        ),
        listing_id=f"demo_{match_id[:8]}",
        listing_url=f"https://www.ebay.com/itm/demo_{match_id[:8]}",
        listing_title=f"{rule.series_name} #{rule.issue_number} - Great Deal!",
        price=listing_price,
        shipping_cost=shipping,
        total_cost=total,
        user_max_price=rule.max_buy_price,
        savings=rule.max_buy_price - total,
        savings_percent=((rule.max_buy_price - total) / rule.max_buy_price) * 100,
        seller_name="demo_seller_99",
        seller_feedback=1250,
        listing_type=ListingType.buy_it_now,
        condition_description="Near Mint condition",
        notified_at=datetime.utcnow(),
        notification_channel="in_app",
        listing_ends_at=datetime.utcnow() + timedelta(days=7),
    )

    _deal_matches[match_id] = match
    return match
