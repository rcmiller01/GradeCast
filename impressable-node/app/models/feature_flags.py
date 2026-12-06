"""
Feature Flags & Permission Matrix.

Defines which features are accessible at each subscription tier.
"""

from enum import Enum, auto
from typing import Dict, Set

from app.models.subscription import SubscriptionTier


class Feature(str, Enum):
    """
    All gated features in the application.

    Naming convention: CATEGORY_ACTION
    """

    # Grading
    GRADE_FUZZY = "grade_fuzzy"
    GRADE_FULL = "grade_full"
    GRADE_BULK = "grade_bulk"
    GRADE_REGRADE = "grade_regrade"
    GRADE_INTERIOR = "grade_interior"

    # Collection
    COLLECTION_UNLIMITED = "collection_unlimited"
    COLLECTION_IMPORT_BULK = "collection_import_bulk"
    COLLECTION_MULTIPLE_COPIES = "collection_multiple_copies"

    # Pricing & ROI
    PRICING_PARTIAL = "pricing_partial"
    PRICING_FULL = "pricing_full"
    ROI_VIEW_LOCKED = "roi_view_locked"  # See panel but locked
    ROI_FULL = "roi_full"
    PRESSING_INTELLIGENCE = "pressing_intelligence"
    BEFORE_AFTER_COMPARE = "before_after_compare"

    # Alerts
    ALERT_MARKET_WATCH = "alert_market_watch"
    ALERT_ROI = "alert_roi"
    ALERT_PRESSING = "alert_pressing"
    ALERT_TREND = "alert_trend"

    # Export
    EXPORT_RAW = "export_raw"  # Raw collection data
    EXPORT_IMAGES = "export_images"
    EXPORT_DERIVED = "export_derived"  # Grades, ROI, simulations

    # Marketplace (Pro+ only)
    MARKETPLACE_EBAY = "marketplace_ebay"
    MARKETPLACE_ACCESS = "marketplace_access"
    BULK_PRICING = "bulk_pricing"
    BULK_EXPORT = "bulk_export"


# =============================================================================
# Permission Matrix
# =============================================================================

# Features available at each tier (inclusive - higher tiers include lower)
TIER_FEATURES: Dict[SubscriptionTier, Set[Feature]] = {
    SubscriptionTier.FREE: {
        # Grading (limited)
        Feature.GRADE_FUZZY,
        Feature.COLLECTION_MULTIPLE_COPIES,
        # Collection (full)
        Feature.COLLECTION_UNLIMITED,
        Feature.COLLECTION_IMPORT_BULK,  # Import only, no grading
        # Pricing (partial)
        Feature.PRICING_PARTIAL,
        Feature.ROI_VIEW_LOCKED,  # Can see panel, but locked
        # Alerts (limited)
        Feature.ALERT_MARKET_WATCH,
        # Export (raw only)
        Feature.EXPORT_RAW,
        Feature.EXPORT_IMAGES,
    },
    SubscriptionTier.PRO: {
        # All Free features +
        Feature.GRADE_FUZZY,
        Feature.COLLECTION_UNLIMITED,
        Feature.COLLECTION_IMPORT_BULK,
        Feature.COLLECTION_MULTIPLE_COPIES,
        Feature.PRICING_PARTIAL,
        Feature.ALERT_MARKET_WATCH,
        Feature.EXPORT_RAW,
        Feature.EXPORT_IMAGES,
        # Pro exclusives
        Feature.GRADE_FULL,
        Feature.GRADE_REGRADE,
        Feature.GRADE_INTERIOR,
        Feature.PRICING_FULL,
        Feature.ROI_FULL,
        Feature.PRESSING_INTELLIGENCE,
        Feature.BEFORE_AFTER_COMPARE,
        Feature.ALERT_ROI,
        Feature.ALERT_PRESSING,
        Feature.ALERT_TREND,
        Feature.EXPORT_DERIVED,
    },
    SubscriptionTier.PRO_PLUS: {
        # All Pro features +
        Feature.GRADE_FUZZY,
        Feature.GRADE_FULL,
        Feature.GRADE_REGRADE,
        Feature.GRADE_INTERIOR,
        Feature.COLLECTION_UNLIMITED,
        Feature.COLLECTION_IMPORT_BULK,
        Feature.COLLECTION_MULTIPLE_COPIES,
        Feature.PRICING_PARTIAL,
        Feature.PRICING_FULL,
        Feature.ROI_FULL,
        Feature.PRESSING_INTELLIGENCE,
        Feature.BEFORE_AFTER_COMPARE,
        Feature.ALERT_MARKET_WATCH,
        Feature.ALERT_ROI,
        Feature.ALERT_PRESSING,
        Feature.ALERT_TREND,
        Feature.EXPORT_RAW,
        Feature.EXPORT_IMAGES,
        Feature.EXPORT_DERIVED,
        # Pro+ exclusives (Marketplace tier)
        Feature.GRADE_BULK,
        Feature.MARKETPLACE_EBAY,
        Feature.MARKETPLACE_ACCESS,
        Feature.BULK_PRICING,
        Feature.BULK_EXPORT,
    },
}


# =============================================================================
# Feature Check Functions
# =============================================================================


def has_feature(tier: SubscriptionTier, feature: Feature) -> bool:
    """Check if a tier has access to a feature."""
    tier_features = TIER_FEATURES.get(tier, set())
    return feature in tier_features


def get_required_tier(feature: Feature) -> SubscriptionTier:
    """Get the minimum tier required for a feature."""
    for tier in [
        SubscriptionTier.FREE,
        SubscriptionTier.PRO,
        SubscriptionTier.PRO_PLUS,
    ]:
        if feature in TIER_FEATURES[tier]:
            return tier
    return SubscriptionTier.PRO_PLUS  # Default to highest if not found


def get_tier_features(tier: SubscriptionTier) -> Set[Feature]:
    """Get all features available for a tier."""
    return TIER_FEATURES.get(tier, set())


# =============================================================================
# Soft Unlock Features (50-book threshold)
# =============================================================================

SOFT_UNLOCK_FEATURES: Set[Feature] = {
    Feature.PRICING_FULL,
    Feature.ROI_FULL,
    Feature.PRESSING_INTELLIGENCE,
}


def is_soft_unlockable(feature: Feature) -> bool:
    """Check if a feature can be temporarily unlocked via 50-book threshold."""
    return feature in SOFT_UNLOCK_FEATURES
