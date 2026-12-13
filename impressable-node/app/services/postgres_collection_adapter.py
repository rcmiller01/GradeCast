"""
PostgreSQL Collection Service Adapter.

Implements the same interface as collection_service.py but uses PostgreSQL.
This allows swapping storage without changing API code.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import List, Optional

from app.core.database import get_db_session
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
from app.models.db_models import Collection


class PostgresCollectionService:
    """
    PostgreSQL-based collection service.

    Drop-in replacement for the JSON-based CollectionService.
    """

    def __init__(self, storage_path: Optional[str] = None):
        """Initialize service (storage_path ignored for PostgreSQL)."""
        self._default_user_id = "default_user"

    def _resolve_user_id(self, user_id: Optional[str]) -> str:
        return user_id or self._default_user_id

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
        user_id: Optional[str] = None,
    ) -> CollectionItem:
        """Add a new item to the collection."""
        owner_id = self._resolve_user_id(user_id)
        with get_db_session() as db:
            # Create database model
            db_item = Collection(
                user_id=owner_id,
                title=title,
                issue_number=issue_number,
                publisher=publisher,
                year=year,
                volume=str(volume) if volume else None,
                variant=variant,
                gcd_issue_id=gcd_issue_id,
                state=state.value,
                notes=notes,
                tags=tags or [],
            )
            db.add(db_item)
            db.commit()
            db.refresh(db_item)

            # Convert to Pydantic model
            return self._db_to_model(db_item)

    def get_item(self, item_id: str, user_id: Optional[str] = None) -> Optional[CollectionItem]:
        """Get a single item by ID."""
        owner_id = self._resolve_user_id(user_id)
        with get_db_session() as db:
            db_item = (
                db.query(Collection)
                .filter(Collection.id == str(item_id), Collection.user_id == owner_id)
                .first()
            )

            if not db_item:
                return None

            return self._db_to_model(db_item)

    def list_items(
        self,
        user_id: Optional[str] = None,
        state: Optional[CollectionState] = None,
        publisher: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[CollectionItem]:
        """List collection items with optional filters."""
        with get_db_session() as db:
            query = self._filtered(db, user_id, state, publisher, search)

            db_items = (
                query.order_by(Collection.created_at.desc())
                .limit(limit)
                .offset(offset)
                .all()
            )

            return [self._db_to_model(item) for item in db_items]

    def _filtered(self, db, user_id, state=None, publisher=None, search=None):
        query = db.query(Collection).filter(Collection.user_id == self._resolve_user_id(user_id))
        if state:
            query = query.filter(Collection.state == state.value)
        if publisher:
            query = query.filter(Collection.publisher.ilike(f"%{publisher}%"))
        if search:
            query = query.filter(Collection.title.ilike(f"%{search}%"))
        return query

    def count_items(
        self,
        user_id: Optional[str] = None,
        state: Optional[CollectionState] = None,
        publisher: Optional[str] = None,
        search: Optional[str] = None,
    ) -> int:
        """How many items the same filters match in all, whatever page is being read."""
        with get_db_session() as db:
            return self._filtered(db, user_id, state, publisher, search).count()

    def update_item(
        self, item_id: str, user_id: Optional[str] = None, **updates
    ) -> Optional[CollectionItem]:
        """Update a collection item."""
        owner_id = self._resolve_user_id(user_id)
        with get_db_session() as db:
            db_item = (
                db.query(Collection)
                .filter(Collection.id == str(item_id), Collection.user_id == owner_id)
                .first()
            )

            if not db_item:
                return None

            # Map updates to database fields
            for key, value in updates.items():
                if key == "state" and isinstance(value, CollectionState):
                    value = value.value
                if hasattr(db_item, key):
                    setattr(db_item, key, value)

            db.commit()
            db.refresh(db_item)

            return self._db_to_model(db_item)

    def delete_item(self, item_id: str, user_id: Optional[str] = None) -> bool:
        """Move an item to Recently deleted (30-day soft delete); it is not erased."""
        from app.services import recently_deleted

        owner_id = self._resolve_user_id(user_id)
        return bool(recently_deleted.soft_delete(owner_id, [str(item_id)]))

    def get_stats(self, user_id: Optional[str] = None) -> CollectionStats:
        """Get collection statistics."""
        owner_id = self._resolve_user_id(user_id)
        with get_db_session() as db:
            total = db.query(Collection).filter(Collection.user_id == owner_id).count()

            owned = (
                db.query(Collection)
                .filter(
                    Collection.user_id == owner_id,
                    Collection.state == "owned",
                )
                .count()
            )

            wishlist = (
                db.query(Collection)
                .filter(
                    Collection.user_id == owner_id,
                    Collection.state == "wishlist",
                )
                .count()
            )

            disposed = (
                db.query(Collection)
                .filter(
                    Collection.user_id == owner_id,
                    Collection.state == "disposed",
                )
                .count()
            )

            # Get top publishers
            from sqlalchemy import func

            top_publishers_query = (
                db.query(Collection.publisher, func.count(Collection.id).label("count"))
                .filter(
                    Collection.user_id == owner_id,
                    Collection.state == "owned",
                )
                .group_by(Collection.publisher)
                .order_by(func.count(Collection.id).desc())
                .limit(5)
                .all()
            )

            top_publishers = [
                {"publisher": pub, "count": count}
                for pub, count in top_publishers_query
            ]

            return CollectionStats(
                total_items=total,
                owned_count=owned,
                wishlist_count=wishlist,
                disposed_count=disposed,
                top_publishers=top_publishers,
            )

    def set_owned_details(
        self, item_id: str, details: OwnedItemDetails, user_id: Optional[str] = None
    ) -> bool:
        """Set owned-specific details for an item."""
        owner_id = self._resolve_user_id(user_id)
        with get_db_session() as db:
            db_item = (
                db.query(Collection)
                .filter(Collection.id == str(item_id), Collection.user_id == owner_id)
                .first()
            )

            if not db_item or db_item.state != "owned":
                return False

            # Store owned details in state_details JSONB
            state_details = {
                "acquisition_cost": (
                    float(details.acquisition_cost)
                    if details.acquisition_cost
                    else None
                ),
                "acquisition_source": (
                    details.acquisition_source.value
                    if details.acquisition_source
                    else None
                ),
                "location": details.location,
                "raw_grade": details.raw_grade,
                "is_slabbed": details.is_slabbed,
                "slab_grade": details.slab_grade,
                "slab_company": details.slab_company,
                "slab_cert_number": details.slab_cert_number,
                "slab_service": details.slab_service,
                "cert_no": details.cert_no,
                "label_grade": details.label_grade,
                "label_page_quality": details.label_page_quality,
                "label_restoration": details.label_restoration,
                "label_variant_notes": details.label_variant_notes,
                "label_raw_lines": details.label_raw_lines,
                "label_confidence": details.label_confidence,
                "metadata_source": details.metadata_source,
                "grade_mismatch": details.grade_mismatch,
            }

            db_item.state_details = state_details
            db.commit()
            return True

    def get_owned_details(
        self, item_id: str, user_id: Optional[str] = None
    ) -> Optional[OwnedItemDetails]:
        """Get owned-specific details for an item."""
        owner_id = self._resolve_user_id(user_id)
        with get_db_session() as db:
            db_item = (
                db.query(Collection)
                .filter(Collection.id == str(item_id), Collection.user_id == owner_id)
                .first()
            )

            if not db_item or not db_item.state_details:
                return None

            details = db_item.state_details
            return OwnedItemDetails(
                collection_item_id=0,
                acquisition_cost=(
                    Decimal(str(details.get("acquisition_cost")))
                    if details.get("acquisition_cost")
                    else None
                ),
                acquisition_source=AcquisitionSource(
                    details.get("acquisition_source", "other")
                ),
                location=details.get("location"),
                raw_grade=details.get("raw_grade"),
                is_slabbed=details.get("is_slabbed", False),
                slab_grade=details.get("slab_grade"),
                slab_company=details.get("slab_company"),
                slab_cert_number=details.get("slab_cert_number"),
                slab_service=details.get("slab_service"),
                cert_no=details.get("cert_no"),
                label_grade=details.get("label_grade"),
                label_page_quality=details.get("label_page_quality"),
                label_restoration=details.get("label_restoration"),
                label_variant_notes=details.get("label_variant_notes", []),
                label_raw_lines=details.get("label_raw_lines", []),
                label_confidence=details.get("label_confidence"),
                metadata_source=details.get("metadata_source"),
                grade_mismatch=details.get("grade_mismatch", False),
            )

    def set_wishlist_details(
        self, item_id: str, details: WishlistDetails, user_id: Optional[str] = None
    ) -> bool:
        """Set wishlist-specific details for an item."""
        owner_id = self._resolve_user_id(user_id)
        with get_db_session() as db:
            db_item = (
                db.query(Collection)
                .filter(Collection.id == str(item_id), Collection.user_id == owner_id)
                .first()
            )

            if not db_item or db_item.state != "wishlist":
                return False

            state_details = {
                "target_grade_min": details.target_grade_min,
                "target_grade_max": details.target_grade_max,
                "target_price_max": (
                    float(details.target_price_max)
                    if details.target_price_max
                    else None
                ),
                "priority": details.priority,
                "alert_enabled": details.alert_enabled,
            }

            db_item.state_details = state_details
            db.commit()
            return True

    def get_wishlist_details(
        self, item_id: str, user_id: Optional[str] = None
    ) -> Optional[WishlistDetails]:
        """Get wishlist-specific details for an item."""
        owner_id = self._resolve_user_id(user_id)
        with get_db_session() as db:
            db_item = (
                db.query(Collection)
                .filter(Collection.id == str(item_id), Collection.user_id == owner_id)
                .first()
            )

            if not db_item or not db_item.state_details:
                return None

            details = db_item.state_details
            return WishlistDetails(
                collection_item_id=0,
                target_grade_min=details.get("target_grade_min"),
                target_grade_max=details.get("target_grade_max"),
                target_price_max=(
                    Decimal(str(details.get("target_price_max")))
                    if details.get("target_price_max")
                    else None
                ),
                priority=details.get("priority", 5),
                alert_enabled=details.get("alert_enabled", True),
            )

    def set_disposition_details(
        self, item_id: str, details: DispositionDetails, user_id: Optional[str] = None
    ) -> bool:
        """Set disposition-specific details for an item."""
        owner_id = self._resolve_user_id(user_id)
        with get_db_session() as db:
            db_item = (
                db.query(Collection)
                .filter(Collection.id == str(item_id), Collection.user_id == owner_id)
                .first()
            )

            if not db_item or db_item.state != "disposed":
                return False

            state_details = {
                "sale_price": float(details.sale_price) if details.sale_price else None,
                "sale_date": (
                    details.sale_date.isoformat() if details.sale_date else None
                ),
                "sale_channel": (
                    details.sale_channel.value if details.sale_channel else None
                ),
                "buyer_info": details.buyer_info,
            }

            db_item.state_details = state_details
            db.commit()
            return True

    def get_disposition_details(
        self, item_id: str, user_id: Optional[str] = None
    ) -> Optional[DispositionDetails]:
        """Get disposition-specific details for an item."""
        owner_id = self._resolve_user_id(user_id)
        with get_db_session() as db:
            db_item = (
                db.query(Collection)
                .filter(Collection.id == str(item_id), Collection.user_id == owner_id)
                .first()
            )

            if not db_item or not db_item.state_details:
                return None

            details = db_item.state_details
            sale_date_str = details.get("sale_date")
            sale_date = (
                datetime.fromisoformat(sale_date_str).date() if sale_date_str else None
            )

            return DispositionDetails(
                collection_item_id=0,
                sale_price=(
                    Decimal(str(details.get("sale_price")))
                    if details.get("sale_price")
                    else None
                ),
                sale_date=sale_date,
                sale_channel=SaleChannel(details.get("sale_channel", "other")),
                buyer_info=details.get("buyer_info"),
            )

    def transition_to_owned(
        self,
        item_id: str,
        user_id: Optional[str] = None,
        acquisition_cost: Optional[float] = None,
        acquisition_source: AcquisitionSource = AcquisitionSource.OTHER,
        location: Optional[str] = None,
    ) -> Optional[CollectionItem]:
        """Transition a collection item into the owned state."""
        updates = {
            "state": CollectionState.OWNED,
            "state_details": {
                "acquisition_cost": acquisition_cost,
                "acquisition_source": acquisition_source.value,
                "location": location,
            },
        }
        return self.update_item(item_id, user_id=user_id, **updates)

    def transition_to_disposed(
        self,
        item_id: str,
        user_id: Optional[str] = None,
        sale_price: Optional[float] = None,
        sale_channel: SaleChannel = SaleChannel.OTHER,
        buyer_info: Optional[str] = None,
    ) -> Optional[CollectionItem]:
        """Transition a collection item into the disposed state."""
        item = self.get_item(item_id, user_id=user_id)
        existing = self.get_owned_details(item_id, user_id=user_id)
        updates = {
            "state": CollectionState.DISPOSED,
            "state_details": {
                "sale_price": sale_price,
                "sale_channel": sale_channel.value,
                "buyer_info": buyer_info,
                "original_acquisition_cost": (
                    float(existing.acquisition_cost)
                    if existing and existing.acquisition_cost
                    else None
                ),
            },
        }
        return self.update_item(item.id, user_id=user_id, **updates) if item else None

    def update_owned_details(
        self,
        item_id: str,
        user_id: Optional[str] = None,
        **updates,
    ) -> Optional[OwnedItemDetails]:
        """Patch owned-state details stored on the collection item."""
        item = self.get_item(item_id, user_id=user_id)
        if not item:
            return None

        current = self.get_owned_details(item_id, user_id=user_id) or OwnedItemDetails(
            collection_item_id=0
        )
        for key, value in updates.items():
            if key == "acquisition_source" and isinstance(value, str):
                value = AcquisitionSource(value)
            if hasattr(current, key):
                setattr(current, key, value)

        if not self.set_owned_details(item_id, current, user_id=user_id):
            return None
        return self.get_owned_details(item_id, user_id=user_id)

    def update_wishlist_details(
        self,
        item_id: str,
        user_id: Optional[str] = None,
        **updates,
    ) -> Optional[WishlistDetails]:
        """Patch wishlist-state details stored on the collection item."""
        item = self.get_item(item_id, user_id=user_id)
        if not item:
            return None

        current = self.get_wishlist_details(
            item_id, user_id=user_id
        ) or WishlistDetails(collection_item_id=0)
        for key, value in updates.items():
            if hasattr(current, key):
                setattr(current, key, value)

        if not self.set_wishlist_details(item_id, current, user_id=user_id):
            return None
        return self.get_wishlist_details(item_id, user_id=user_id)

    def _db_to_model(self, db_item: Collection) -> CollectionItem:
        """Convert database model to Pydantic model."""
        return CollectionItem(
            id=str(db_item.id),
            user_id=db_item.user_id,
            title=db_item.title,
            issue_number=db_item.issue_number or "",
            publisher=db_item.publisher or "",
            year=db_item.year,
            volume=(
                int(db_item.volume)
                if db_item.volume and db_item.volume.isdigit()
                else None
            ),
            variant=db_item.variant,
            gcd_issue_id=db_item.gcd_issue_id,
            grade=float(db_item.grade) if db_item.grade is not None else None,
            previous_grade=(db_item.extra_data or {}).get("previous_grade") if db_item.grade is None else None,
            grade_source=db_item.grade_source,
            grade_confidence=float(db_item.grade_confidence) if db_item.grade_confidence is not None else None,
            grading_state=db_item.grading_state or "fuzzy",
            job_id=db_item.job_id,
            fmv_value=None,   # prices are off for the alpha (M2.8): a stored estimate is not served
            capture_submission_id=(db_item.extra_data or {}).get("capture_submission_id"),
            purchase_price=float(db_item.purchase_price) if db_item.purchase_price is not None else None,
            purchase_date=db_item.purchase_date,
            location=(db_item.state_details or {}).get("location") if isinstance(db_item.state_details, dict) else None,
            certification_number=db_item.certification_number,
            cover_image_url=db_item.cover_image_url,
            created_at=db_item.created_at,
            updated_at=db_item.updated_at,
            state=CollectionState(db_item.state),
            notes=db_item.notes,
            tags=db_item.tags or [],
        )


# Singleton instance
_postgres_service: Optional[PostgresCollectionService] = None


def get_collection_service() -> PostgresCollectionService:
    """Get the singleton collection service (PostgreSQL-backed)."""
    global _postgres_service
    if _postgres_service is None:
        _postgres_service = PostgresCollectionService()
    return _postgres_service
