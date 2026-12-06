"""
Collection Service.

Business logic for managing comic collections.
Provides in-memory storage for now, can be migrated to database later.

This is the LEGACY JSON/in-memory backend. The canonical write path is
``PostgresCollectionService`` (see ``postgres_collection_service.py``) and is
selected by ``COLLECTION_STORAGE_BACKEND=postgres`` (the default). This module
stays as a dev fallback behind ``COLLECTION_STORAGE_BACKEND=legacy`` and as a
read-only logging stub in production. Write methods emit a DeprecationWarning.
"""

import json
import logging
import os
import warnings
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.models.collection_models import (
    AcquisitionSource,
    CollectionItem,
    CollectionState,
    CollectionStats,
    DispositionDetails,
    OwnedItemDetails,
    SaleChannel,
    WishlistDetails,
)

logger = logging.getLogger(__name__)

LEGACY_DEPRECATION_MSG = (
    "CollectionService (legacy JSON/in-memory) is deprecated for writes. "
    "Set COLLECTION_STORAGE_BACKEND=postgres (the default) and use "
    "PostgresCollectionService for canonical collection writes."
)


def _legacy_writes_disabled() -> bool:
    """True when the canonical Postgres backend is active (default)."""
    return os.getenv("COLLECTION_STORAGE_BACKEND", "postgres").lower() != "legacy"


def _warn_legacy_write() -> None:
    """Emit a deprecation warning for legacy write paths."""
    if _legacy_writes_disabled():
        warnings.warn(LEGACY_DEPRECATION_MSG, DeprecationWarning, stacklevel=3)
    logger.warning("Legacy collection write path used: %s", LEGACY_DEPRECATION_MSG)


class CollectionService:
    """
    Service for managing comic collections.

    Currently uses file-based storage (JSON).
    Can be migrated to PostgreSQL later.
    """

    def __init__(self, storage_path: Optional[str] = None):
        self.storage_path = Path(storage_path or "data/collection.json")
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)

        # In-memory storage
        self._items: Dict[int, CollectionItem] = {}
        self._owned_details: Dict[int, OwnedItemDetails] = {}
        self._wishlist_details: Dict[int, WishlistDetails] = {}
        self._disposition_details: Dict[int, DispositionDetails] = {}
        self._next_id: int = 1

        # Load existing data
        self._load()

    def _load(self):
        """Load collection from file."""
        if not self.storage_path.exists():
            return

        try:
            with open(self.storage_path, "r") as f:
                data = json.load(f)

            # Reconstruct items
            for item_data in data.get("items", []):
                item = CollectionItem(
                    id=item_data["id"],
                    user_id=item_data.get("user_id"),
                    title=item_data["title"],
                    issue_number=item_data.get("issue_number", ""),
                    publisher=item_data.get("publisher", ""),
                    year=item_data.get("year"),
                    volume=item_data.get("volume"),
                    variant=item_data.get("variant"),
                    gcd_issue_id=item_data.get("gcd_issue_id"),
                    state=CollectionState(item_data.get("state", "owned")),
                    notes=item_data.get("notes"),
                    tags=item_data.get("tags", []),
                )
                self._items[item.id] = item
                self._next_id = max(self._next_id, item.id + 1)

            # Load owned details
            for details_data in data.get("owned_details", []):
                details = OwnedItemDetails(
                    collection_item_id=details_data["collection_item_id"],
                    acquisition_cost=(
                        Decimal(str(details_data["acquisition_cost"]))
                        if details_data.get("acquisition_cost")
                        else None
                    ),
                    acquisition_source=AcquisitionSource(
                        details_data.get("acquisition_source", "other")
                    ),
                    location=details_data.get("location"),
                    raw_grade=details_data.get("raw_grade"),
                    is_slabbed=details_data.get("is_slabbed", False),
                    slab_grade=details_data.get("slab_grade"),
                    slab_company=details_data.get("slab_company"),
                    slab_cert_number=details_data.get("slab_cert_number"),
                    slab_service=details_data.get("slab_service"),
                    cert_no=details_data.get("cert_no"),
                    label_grade=details_data.get("label_grade"),
                    label_page_quality=details_data.get("label_page_quality"),
                    label_restoration=details_data.get("label_restoration"),
                    label_variant_notes=details_data.get("label_variant_notes", []),
                    label_raw_lines=details_data.get("label_raw_lines", []),
                    label_confidence=details_data.get("label_confidence"),
                    metadata_source=details_data.get("metadata_source"),
                    grade_mismatch=details_data.get("grade_mismatch", False),
                )
                self._owned_details[details.collection_item_id] = details

            # Load wishlist details
            for details_data in data.get("wishlist_details", []):
                details = WishlistDetails(
                    collection_item_id=details_data["collection_item_id"],
                    target_grade_min=details_data.get("target_grade_min"),
                    target_grade_max=details_data.get("target_grade_max"),
                    target_price_max=(
                        Decimal(str(details_data["target_price_max"]))
                        if details_data.get("target_price_max")
                        else None
                    ),
                    priority=details_data.get("priority", 5),
                    alert_enabled=details_data.get("alert_enabled", True),
                )
                self._wishlist_details[details.collection_item_id] = details

            # Load disposition details
            for details_data in data.get("disposition_details", []):
                details = DispositionDetails(
                    collection_item_id=details_data["collection_item_id"],
                    sale_price=(
                        Decimal(str(details_data["sale_price"]))
                        if details_data.get("sale_price")
                        else None
                    ),
                    sale_channel=SaleChannel(details_data.get("sale_channel", "other")),
                    original_acquisition_cost=(
                        Decimal(str(details_data["original_acquisition_cost"]))
                        if details_data.get("original_acquisition_cost")
                        else None
                    ),
                )
                self._disposition_details[details.collection_item_id] = details

        except Exception as e:
            print(f"Error loading collection: {e}")

    def _save(self):
        """Save collection to file."""
        data = {
            "items": [item.to_dict() for item in self._items.values()],
            "owned_details": [d.to_dict() for d in self._owned_details.values()],
            "wishlist_details": [d.to_dict() for d in self._wishlist_details.values()],
            "disposition_details": [
                d.to_dict() for d in self._disposition_details.values()
            ],
        }

        with open(self.storage_path, "w") as f:
            json.dump(data, f, indent=2, default=str)

    # ========================================================================
    # CRUD Operations
    # ========================================================================

    def add_item(
        self,
        title: str,
        issue_number: str = "",
        publisher: str = "",
        year: Optional[int] = None,
        volume: Optional[int] = None,
        variant: Optional[str] = None,
        gcd_issue_id: Optional[int] = None,
        state: CollectionState = CollectionState.OWNED,
        notes: Optional[str] = None,
        tags: Optional[List[str]] = None,
    ) -> CollectionItem:
        """Add a new item to the collection.

        Deprecated: use PostgresCollectionService.add_item (or
        upsert_by_job_id for finalize auto-save) instead.
        """
        _warn_legacy_write()
        item = CollectionItem(
            id=self._next_id,
            title=title,
            issue_number=issue_number,
            publisher=publisher,
            year=year,
            volume=volume,
            variant=variant,
            gcd_issue_id=gcd_issue_id,
            state=state,
            notes=notes,
            tags=tags or [],
        )

        self._items[item.id] = item
        self._next_id += 1

        # Create default state details
        if state == CollectionState.OWNED:
            self._owned_details[item.id] = OwnedItemDetails(collection_item_id=item.id)
        elif state == CollectionState.WISHLIST:
            self._wishlist_details[item.id] = WishlistDetails(
                collection_item_id=item.id
            )

        self._save()
        return item

    def get_item(self, item_id: int) -> Optional[CollectionItem]:
        """Get an item by ID."""
        return self._items.get(item_id)

    def get_item_with_details(self, item_id: int) -> Optional[Dict[str, Any]]:
        """Get an item with its state-specific details."""
        item = self._items.get(item_id)
        if not item:
            return None

        result = {
            "item": item.to_dict(),
            "owned_details": None,
            "wishlist_details": None,
            "disposition_details": None,
        }

        if item.state == CollectionState.OWNED:
            details = self._owned_details.get(item_id)
            if details:
                result["owned_details"] = details.to_dict()
        elif item.state == CollectionState.WISHLIST:
            details = self._wishlist_details.get(item_id)
            if details:
                result["wishlist_details"] = details.to_dict()
        elif item.state == CollectionState.DISPOSED:
            details = self._disposition_details.get(item_id)
            if details:
                result["disposition_details"] = details.to_dict()

        return result

    def update_item(self, item_id: int, **updates) -> Optional[CollectionItem]:
        """Update an item's fields.

        Deprecated: use PostgresCollectionService.update_item instead.
        """
        _warn_legacy_write()
        item = self._items.get(item_id)
        if not item:
            return None

        for key, value in updates.items():
            if hasattr(item, key) and value is not None:
                setattr(item, key, value)

        item.updated_at = datetime.now()
        self._save()
        return item

    def delete_item(self, item_id: int) -> bool:
        """Delete an item from the collection.

        Deprecated: use PostgresCollectionService.delete_item instead.
        """
        _warn_legacy_write()
        if item_id not in self._items:
            return False

        del self._items[item_id]
        self._owned_details.pop(item_id, None)
        self._wishlist_details.pop(item_id, None)
        self._disposition_details.pop(item_id, None)

        self._save()
        return True

    def list_items(
        self,
        state: Optional[CollectionState] = None,
        publisher: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[CollectionItem]:
        """List items with optional filters."""
        items = list(self._items.values())

        # Filter by state
        if state:
            items = [i for i in items if i.state == state]

        # Filter by publisher
        if publisher:
            items = [i for i in items if publisher.lower() in i.publisher.lower()]

        # Search in title
        if search:
            items = [i for i in items if search.lower() in i.title.lower()]

        # Sort by title then issue number
        items.sort(key=lambda i: (i.title.lower(), i.issue_number))

        # Paginate
        return items[offset : offset + limit]

    # ========================================================================
    # State Transitions
    # ========================================================================

    def transition_to_owned(
        self,
        item_id: int,
        acquisition_cost: Optional[float] = None,
        acquisition_source: AcquisitionSource = AcquisitionSource.OTHER,
        location: Optional[str] = None,
    ) -> Optional[CollectionItem]:
        """Transition an item to owned state.

        Deprecated: use PostgresCollectionService.transition_to_owned instead.
        """
        _warn_legacy_write()
        item = self._items.get(item_id)
        if not item:
            return None

        # Remove old state details
        self._wishlist_details.pop(item_id, None)

        # Update state
        item.state = CollectionState.OWNED
        item.updated_at = datetime.now()

        # Create owned details
        self._owned_details[item_id] = OwnedItemDetails(
            collection_item_id=item_id,
            acquisition_cost=(
                Decimal(str(acquisition_cost)) if acquisition_cost else None
            ),
            acquisition_source=acquisition_source,
            location=location,
        )

        self._save()
        return item

    def transition_to_disposed(
        self,
        item_id: int,
        sale_price: Optional[float] = None,
        sale_channel: SaleChannel = SaleChannel.OTHER,
        buyer_info: Optional[str] = None,
    ) -> Optional[CollectionItem]:
        """Transition an owned item to disposed state.

        Deprecated: use PostgresCollectionService.transition_to_disposed instead.
        """
        _warn_legacy_write()
        item = self._items.get(item_id)
        if not item:
            return None

        # Get original acquisition cost from owned details
        original_cost = None
        if item_id in self._owned_details:
            original_cost = self._owned_details[item_id].acquisition_cost

        # Remove owned details
        self._owned_details.pop(item_id, None)

        # Update state
        item.state = CollectionState.DISPOSED
        item.updated_at = datetime.now()

        # Create disposition details
        self._disposition_details[item_id] = DispositionDetails(
            collection_item_id=item_id,
            sale_price=Decimal(str(sale_price)) if sale_price else None,
            sale_channel=sale_channel,
            buyer_info=buyer_info,
            original_acquisition_cost=original_cost,
        )

        self._save()
        return item

    # ========================================================================
    # Update Details
    # ========================================================================

    def update_owned_details(
        self, item_id: int, **updates
    ) -> Optional[OwnedItemDetails]:
        """Update owned item details.

        Deprecated: use PostgresCollectionService.update_owned_details instead.
        """
        _warn_legacy_write()
        details = self._owned_details.get(item_id)
        if not details:
            return None

        for key, value in updates.items():
            if hasattr(details, key) and value is not None:
                if key in ["acquisition_cost", "insured_value"]:
                    value = Decimal(str(value))
                setattr(details, key, value)

        self._save()
        return details

    def update_wishlist_details(
        self, item_id: int, **updates
    ) -> Optional[WishlistDetails]:
        """Update wishlist item details.

        Deprecated: use PostgresCollectionService.update_wishlist_details instead.
        """
        _warn_legacy_write()
        details = self._wishlist_details.get(item_id)
        if not details:
            return None

        for key, value in updates.items():
            if hasattr(details, key) and value is not None:
                if key == "target_price_max":
                    value = Decimal(str(value))
                setattr(details, key, value)

        self._save()
        return details

    # ========================================================================
    # Statistics
    # ========================================================================

    def get_stats(self) -> CollectionStats:
        """Get portfolio statistics."""
        owned = [i for i in self._items.values() if i.state == CollectionState.OWNED]
        wishlist = [
            i for i in self._items.values() if i.state == CollectionState.WISHLIST
        ]
        disposed = [
            i for i in self._items.values() if i.state == CollectionState.DISPOSED
        ]

        # Calculate totals
        total_cost = sum(
            float(self._owned_details[i.id].acquisition_cost or 0)
            for i in owned
            if i.id in self._owned_details
        )

        total_revenue = sum(
            float(self._disposition_details[i.id].sale_price or 0)
            for i in disposed
            if i.id in self._disposition_details
        )

        total_profit = sum(
            float(self._disposition_details[i.id].profit_loss or 0)
            for i in disposed
            if i.id in self._disposition_details
            and self._disposition_details[i.id].profit_loss
        )

        return CollectionStats(
            total_items=len(self._items),
            owned_count=len(owned),
            wishlist_count=len(wishlist),
            disposed_count=len(disposed),
            total_acquisition_cost=total_cost,
            total_sale_revenue=total_revenue,
            total_profit_loss=total_profit,
        )


# Singleton instance
_collection_service: Optional[CollectionService] = None


def get_collection_service() -> CollectionService:
    """Get the singleton collection service instance."""
    global _collection_service
    if _collection_service is None:
        _collection_service = CollectionService()
    return _collection_service
