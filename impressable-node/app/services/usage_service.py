"""
Usage Tracking Service

Tracks user activity and soft-unlock eligibility based on book uploads.
Implements the 50-book threshold mechanic for temporary Pro feature access.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Optional

from app.models.subscription import SubscriptionTier, UsageCounters, UserAccount


class UsageService:
    """Service for tracking user usage and managing soft-unlock state."""

    def __init__(self, storage_path: Path = None):
        """Initialize usage service with JSON file storage."""
        if storage_path is None:
            storage_path = Path("data/usage_tracking.json")

        self.storage_path = storage_path
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)

        # In-memory cache of usage counters by user_id
        self._counters: Dict[str, UsageCounters] = {}
        self._load()

    def _load(self):
        """Load usage counters from disk."""
        if self.storage_path.exists():
            try:
                with open(self.storage_path, "r", encoding="utf-8") as f:
                    data = json.load(f)

                for user_id, counter_data in data.items():
                    self._counters[user_id] = UsageCounters(**counter_data)
            except (json.JSONDecodeError, IOError) as e:
                print(f"[WARN] Failed to load usage tracking data: {e}")

    def _save(self):
        """Persist usage counters to disk."""
        try:
            data = {
                user_id: counter.model_dump()
                for user_id, counter in self._counters.items()
            }

            with open(self.storage_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, default=str)
        except IOError as e:
            print(f"[ERROR] Failed to save usage tracking data: {e}")

    def get_or_create_counter(self, user_id: str) -> UsageCounters:
        """Get usage counter for a user, creating if it doesn't exist."""
        if user_id not in self._counters:
            # Create new counter for current month
            current_month = datetime.now().strftime("%Y-%m")
            self._counters[user_id] = UsageCounters(
                user_id=user_id, month=current_month
            )

        return self._counters[user_id]

    def increment_book_count(self, user_id: str) -> bool:
        """
        Increment book count for a user and check for soft-unlock threshold.

        Returns:
            True if user just hit the 50-book threshold, False otherwise
        """
        counter = self.get_or_create_counter(user_id)
        hit_threshold = counter.increment_books()
        self._save()

        return hit_threshold

    def activate_soft_unlock(
        self, user: UserAccount, duration_days: int = 30
    ) -> UserAccount:
        """
        Activate soft-unlock for a user, granting temporary Pro access.

        Args:
            user: The user account to activate soft-unlock for
            duration_days: How long the soft-unlock lasts (default 30 days)

        Returns:
            Updated UserAccount with soft-unlock active
        """
        user.soft_unlock_active = True
        user.soft_unlock_expires_at = datetime.now() + timedelta(days=duration_days)

        return user

    def check_and_activate_soft_unlock(
        self, user: UserAccount, duration_days: int = 30
    ) -> tuple[UserAccount, bool]:
        """
        Check if user hit the 50-book threshold and activate soft-unlock if so.

        This should be called after incrementing book count.

        Returns:
            Tuple of (updated UserAccount, was_activated: bool)
        """
        # Only activate for Free tier users
        if user.tier != SubscriptionTier.FREE:
            return user, False

        # Check if already active and not expired
        if user.soft_unlock_active:
            if (
                user.soft_unlock_expires_at
                and datetime.now() < user.soft_unlock_expires_at
            ):
                return user, False  # Already active
            # Expired - deactivate
            user.soft_unlock_active = False
            user.soft_unlock_expires_at = None

        # Get current book count
        counter = self.get_or_create_counter(user.user_id)

        # Check if at a 50-book milestone
        if counter.books_uploaded > 0 and counter.books_uploaded % 50 == 0:
            # Activate soft-unlock
            user = self.activate_soft_unlock(user, duration_days)
            return user, True

        return user, False

    def get_book_count(self, user_id: str) -> int:
        """Get total books uploaded for a user in the current month."""
        counter = self.get_or_create_counter(user_id)
        return counter.books_uploaded

    def get_next_threshold(self, user_id: str) -> int:
        """Get the next 50-book threshold for a user."""
        current_count = self.get_book_count(user_id)
        return ((current_count // 50) + 1) * 50


# Singleton instance
_usage_service: Optional[UsageService] = None


def get_usage_service() -> UsageService:
    """Get the global usage service instance."""
    global _usage_service

    if _usage_service is None:
        _usage_service = UsageService()

    return _usage_service
