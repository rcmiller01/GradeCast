"""
Wantlist & Deal Alert Models

Phase 2.5+: Premium deal sniper feature.
Watches marketplaces for deals below user's buy price.
"""

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field
from app.core.type_guards import FloatNotBool, IntNotBool

# =============================================================================
# Enums
# =============================================================================


class AlertFrequency(str, Enum):
    """How often to notify user of matches."""

    instant = "instant"  # Push immediately
    hourly = "hourly"  # Hourly digest
    daily = "daily"  # Daily digest


class ListingType(str, Enum):
    """Type of listing to match."""

    any = "any"
    buy_it_now = "buy_it_now"
    auction = "auction"


class ConditionFloor(str, Enum):
    """Minimum condition to match."""

    any = "any"
    graded_only = "graded_only"  # CGC/CBCS only
    nm_plus = "nm_plus"  # 9.4+
    nm = "nm"  # 9.0+
    vf = "vf"  # 7.0+
    fine = "fine"  # 5.0+


class MarketplaceProvider(str, Enum):
    """Supported marketplace sources."""

    ebay = "ebay"
    mercari = "mercari"
    whatnot = "whatnot"
    mycomicshop = "mycomicshop"


# =============================================================================
# Wantlist Rule
# =============================================================================


class WantlistFilters(BaseModel):
    """Optional filters for a wantlist rule."""

    condition_floor: ConditionFloor = ConditionFloor.any
    listing_type: ListingType = ListingType.any
    exclude_lots: bool = True  # Exclude multi-comic lots
    include_lots: bool = False  # Include only lots
    max_shipping: Optional[FloatNotBool] = None  # Max shipping cost
    seller_feedback_min: Optional[IntNotBool] = None  # Minimum seller feedback score
    exclude_international: bool = False
    keywords_include: List[str] = []  # Must contain these words
    keywords_exclude: List[str] = []  # Must NOT contain these words


class WantlistRule(BaseModel):
    """
    A wantlist rule defining what the user wants to buy.

    When tracking is enabled, the system polls marketplaces
    and alerts the user when matches are found below their max price.
    """

    id: str
    user_id: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)

    # What to watch for
    issue_id: str  # Normalized GCD/canonical ID
    series_name: str
    issue_number: str
    publisher: Optional[str] = None

    # Variant preferences
    variant_type: Optional[str] = None  # None = any variant
    variant_flags: List[str] = []  # Specific flags to match

    # Price threshold
    max_buy_price: float  # User's maximum price
    currency: str = "USD"
    include_shipping: bool = True  # Include shipping in max price check

    # Filters
    filters: WantlistFilters = Field(default_factory=WantlistFilters)

    # Which marketplaces to watch
    marketplaces: List[MarketplaceProvider] = [MarketplaceProvider.ebay]

    # Tracking settings
    tracking_enabled: bool = True
    alert_frequency: AlertFrequency = AlertFrequency.instant

    # Priority (for polling scheduler)
    priority: int = 1  # 1=high, 2=medium, 3=low

    # Notes
    notes: Optional[str] = None

    class Config:
        json_encoders = {datetime: lambda v: v.isoformat()}


# =============================================================================
# Query Fingerprint (for deduplication)
# =============================================================================


class QueryFingerprint(BaseModel):
    """
    Canonical query fingerprint for polling deduplication.

    Multiple users watching the same issue get consolidated
    into a single query to respect rate limits.
    """

    id: str  # Hash of provider + issue_id + key filters
    provider: MarketplaceProvider
    issue_id: str
    created_at: datetime = Field(default_factory=datetime.utcnow)

    # Normalized query parameters
    query_params: Dict[str, Any] = {}

    # Polling state
    last_poll_at: Optional[datetime] = None
    next_poll_at: Optional[datetime] = None
    poll_interval_seconds: int = 300  # Adaptive: 5 min default

    # Seen listings (to avoid re-alerting)
    seen_listing_ids: List[str] = []
    seen_listing_ids_updated_at: Optional[datetime] = None

    # Demand tracking (for adaptive polling)
    subscriber_count: int = 0
    tightest_threshold: Optional[float] = None  # Lowest max_buy_price among subscribers

    # Rate limit state
    last_rate_limit_at: Optional[datetime] = None
    backoff_until: Optional[datetime] = None
    error_count: int = 0


# =============================================================================
# Deal Alert
# =============================================================================


class DealMatch(BaseModel):
    """
    A matched listing that meets a user's wantlist criteria.

    Created when polling finds a deal below the user's max price.
    """

    id: str
    wantlist_rule_id: str
    user_id: str
    created_at: datetime = Field(default_factory=datetime.utcnow)

    # Listing details
    provider: MarketplaceProvider
    listing_id: str
    listing_url: str
    listing_title: str

    # Pricing
    price: float
    shipping_cost: Optional[float] = None
    total_cost: float
    currency: str = "USD"

    # How good is the deal?
    user_max_price: float
    savings: float  # user_max_price - total_cost
    savings_percent: float

    # Listing metadata
    seller_name: Optional[str] = None
    seller_feedback: Optional[int] = None
    listing_type: ListingType = ListingType.buy_it_now
    condition_description: Optional[str] = None
    image_url: Optional[str] = None

    # Auction specifics
    auction_end_time: Optional[datetime] = None
    current_bid_count: Optional[int] = None

    # Alert state
    notified_at: Optional[datetime] = None
    notification_channel: Optional[str] = None  # push, email, in_app
    clicked_at: Optional[datetime] = None
    purchased: bool = False

    # Expiry
    listing_ends_at: Optional[datetime] = None
    is_expired: bool = False


# =============================================================================
# Alert Digest
# =============================================================================


class AlertDigest(BaseModel):
    """
    A digest of deal alerts (for hourly/daily frequency).
    """

    id: str
    user_id: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
    period_start: datetime
    period_end: datetime
    frequency: AlertFrequency

    # Matches in this digest
    match_ids: List[str] = []
    match_count: int = 0
    total_potential_savings: float = 0.0

    # Delivery state
    sent_at: Optional[datetime] = None
    sent_via: Optional[str] = None  # email, push
    opened_at: Optional[datetime] = None


# =============================================================================
# User Tier Limits
# =============================================================================


class WantlistTierLimits(BaseModel):
    """
    Limits based on subscription tier.
    """

    tier: str  # free, pro, pro_plus
    max_active_rules: int
    instant_alerts_enabled: bool
    instant_alert_cap_per_day: Optional[int] = None
    polling_priority: int  # 1=high, 2=medium, 3=low
    supported_marketplaces: List[MarketplaceProvider]


# Default tier limits
TIER_LIMITS = {
    "free": WantlistTierLimits(
        tier="free",
        max_active_rules=3,
        instant_alerts_enabled=False,
        polling_priority=3,
        supported_marketplaces=[MarketplaceProvider.ebay],
    ),
    "pro": WantlistTierLimits(
        tier="pro",
        max_active_rules=25,
        instant_alerts_enabled=True,
        instant_alert_cap_per_day=50,
        polling_priority=2,
        supported_marketplaces=[MarketplaceProvider.ebay, MarketplaceProvider.mercari],
    ),
    "pro_plus": WantlistTierLimits(
        tier="pro_plus",
        max_active_rules=100,
        instant_alerts_enabled=True,
        instant_alert_cap_per_day=None,  # Unlimited
        polling_priority=1,
        supported_marketplaces=[
            MarketplaceProvider.ebay,
            MarketplaceProvider.mercari,
            MarketplaceProvider.whatnot,
            MarketplaceProvider.mycomicshop,
        ],
    ),
}
