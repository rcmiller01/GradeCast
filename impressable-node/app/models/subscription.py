"""
Subscription & User Account Models.

Defines the tier system (Free / Pro / Pro+) and usage tracking.
"""

import os
from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class SubscriptionTier(str, Enum):
    """
    Subscription tiers with ascending access levels.

    Internal names vs Display names:
    - FREE -> "Free"
    - PRO -> "Pro"
    - PRO_PLUS -> "Pro+"  (formerly "Dealer")
    """

    FREE = "free"
    PRO = "pro"
    PRO_PLUS = "pro_plus"  # Display name: "Pro+" (Marketplace tier)

    @property
    def display_name(self) -> str:
        names = {"free": "Free", "pro": "Pro", "pro_plus": "Pro+"}
        return names.get(self.value, self.value)

    @property
    def monthly_price(self) -> int:
        """Price in USD cents."""
        prices = {"free": 0, "pro": 1900, "pro_plus": 3900}  # $19/month  # $39/month
        return prices.get(self.value, 0)

    def __ge__(self, other: "SubscriptionTier") -> bool:
        """Enable tier comparison: PRO_PLUS >= PRO >= FREE."""
        order = {"free": 0, "pro": 1, "pro_plus": 2}
        return order[self.value] >= order[other.value]

    def __gt__(self, other: "SubscriptionTier") -> bool:
        order = {"free": 0, "pro": 1, "pro_plus": 2}
        return order[self.value] > order[other.value]

    def __le__(self, other: "SubscriptionTier") -> bool:
        return not self.__gt__(other)

    def __lt__(self, other: "SubscriptionTier") -> bool:
        return not self.__ge__(other)


class GradingState(str, Enum):
    """
    State of a graded item.

    - FUZZY: Quick grade (front+back only, one per book)
    - FULL: Complete AI grade (interior scans, full defect detection)
    - REGRADED: Re-graded after pressing/cleaning
    """

    FUZZY = "fuzzy"
    FULL = "full"
    REGRADED = "regraded"


class UserAccount(BaseModel):
    """
    User account with subscription information.
    """

    user_id: str = Field(description="Unique user identifier")
    email: Optional[str] = None
    tier: SubscriptionTier = SubscriptionTier.FREE
    tier_expires_at: Optional[datetime] = Field(
        default=None, description="When paid tier expires (None for Free)"
    )
    created_at: datetime = Field(default_factory=datetime.now)

    # Soft-unlock tracking
    soft_unlock_active: bool = Field(
        default=False, description="Temporary unlock from 50-book upload threshold"
    )
    soft_unlock_expires_at: Optional[datetime] = None

    def effective_tier(self) -> SubscriptionTier:
        """
        Returns the effective tier, considering soft-unlock state.
        During soft-unlock, Free users get Pro-level access temporarily.
        """
        if self.tier != SubscriptionTier.FREE:
            return self.tier

        if self.soft_unlock_active:
            if (
                self.soft_unlock_expires_at
                and datetime.now() < self.soft_unlock_expires_at
            ):
                return SubscriptionTier.PRO
            # Expired
            self.soft_unlock_active = False

        return SubscriptionTier.FREE

    def is_expired(self) -> bool:
        """Check if paid subscription has expired."""
        if self.tier == SubscriptionTier.FREE:
            return False
        if self.tier_expires_at is None:
            return False
        return datetime.now() > self.tier_expires_at


class UsageCounters(BaseModel):
    """
    Monthly usage tracking for a user.

    Resets at the start of each billing month.
    """

    user_id: str
    month: str = Field(description="Month in YYYY-MM format, e.g. '2026-01'")

    # Grading counts
    fuzzy_grades: int = 0
    full_grades: int = 0

    # Collection / upload metrics
    books_uploaded: int = 0
    collection_size: int = 0

    # Engagement tracking (for conversion nudges)
    locked_panel_views: int = Field(
        default=0, description="Times user viewed locked ROI/pressing panels"
    )

    def increment_books(self) -> bool:
        """
        Increment books_uploaded and check if soft-unlock threshold reached.
        Returns True if user just hit the 50-book threshold.
        """
        self.books_uploaded += 1
        return self.books_uploaded % 50 == 0

    def is_full_grade_limit_reached(self, tier: str = "free") -> bool:
        """Check if tier monthly full-grade limit reached."""
        return self.full_grades >= get_full_grade_limit(tier)

    def is_fuzzy_grade_limit_reached(self, tier: str = "free") -> bool:
        """Check if tier monthly fuzzy-grade limit reached."""
        return self.fuzzy_grades >= get_fuzzy_grade_limit(tier)

    @property
    def full_grade_limit_reached(self) -> bool:
        """Legacy property — uses configurable Pro limit as default."""
        return self.full_grades >= int(os.getenv("FULL_GRADE_LIMIT_PRO", "150"))


# =============================================================================
# Configurable Tier Limits
# =============================================================================

_FULL_GRADE_LIMITS = {
    "free": int(os.getenv("FULL_GRADE_LIMIT_FREE", "10")),
    "pro": int(os.getenv("FULL_GRADE_LIMIT_PRO", "150")),
    "pro_plus": int(os.getenv("FULL_GRADE_LIMIT_PRO_PLUS", "0")),  # 0 = unlimited
}

_FUZZY_GRADE_LIMITS = {
    "free": int(os.getenv("FUZZY_GRADE_LIMIT_FREE", "50")),
    "pro": int(os.getenv("FUZZY_GRADE_LIMIT_PRO", "500")),
    "pro_plus": int(os.getenv("FUZZY_GRADE_LIMIT_PRO_PLUS", "0")),
}


def get_full_grade_limit(tier: str) -> int:
    """Get full grade monthly limit for a tier. 0 in config means unlimited."""
    limit = _FULL_GRADE_LIMITS.get(tier, _FULL_GRADE_LIMITS["free"])
    return float("inf") if limit == 0 else limit


def get_fuzzy_grade_limit(tier: str) -> int:
    """Get fuzzy grade monthly limit for a tier. 0 in config means unlimited."""
    limit = _FUZZY_GRADE_LIMITS.get(tier, _FUZZY_GRADE_LIMITS["free"])
    return float("inf") if limit == 0 else limit


# =============================================================================
# Usage Counter Month Helper
# =============================================================================


def get_current_month() -> str:
    """Get current month in YYYY-MM format."""
    return datetime.now().strftime("%Y-%m")
