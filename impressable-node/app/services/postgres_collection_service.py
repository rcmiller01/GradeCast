"""PostgreSQL-based collection service - replaces JSON file storage.

Canonical write path for collection items when
``COLLECTION_STORAGE_BACKEND=postgres`` (the default). The finalize auto-save
hook in ``routes_premium_jobs`` routes through ``upsert_by_job_id`` so a
re-run of the same premium job updates the existing row instead of
duplicating it.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import List, Optional
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.database import get_db_session
from app.models.db_models import Collection, FMVHistory, Scan

logger = logging.getLogger(__name__)


class PostgresCollectionService:
    """Service for managing comic collections in PostgreSQL."""

    def add_item(
        self,
        user_id: str,
        title: str,
        issue_number: Optional[str] = None,
        publisher: Optional[str] = None,
        year: Optional[int] = None,
        volume: Optional[str] = None,
        variant: Optional[str] = None,
        gcd_issue_id: Optional[int] = None,
        state: str = "owned",
        state_details: Optional[dict] = None,
        notes: Optional[str] = None,
        tags: Optional[List[str]] = None,
    ) -> Collection:
        """Add a new item to the collection."""
        with get_db_session() as db:
            new_item = Collection(
                user_id=user_id,
                title=title,
                issue_number=issue_number,
                publisher=publisher,
                year=year,
                volume=volume,
                variant=variant,
                gcd_issue_id=gcd_issue_id,
                state=state,
                state_details=state_details or {},
                notes=notes,
                tags=tags or [],
            )
            db.add(new_item)
            db.commit()
            db.refresh(new_item)
            return new_item

    def upsert_by_job_id(
        self,
        user_id: str,
        job_id: str,
        title: str,
        issue_number: Optional[str] = None,
        publisher: Optional[str] = None,
        year: Optional[int] = None,
        volume: Optional[str] = None,
        variant: Optional[str] = None,
        gcd_issue_id: Optional[int] = None,
        grade: Optional[float] = None,
        grade_source: str = "ai_premium",
        grading_state: str = "premium",
        grade_confidence: Optional[float] = None,
        notes: Optional[str] = None,
        tags: Optional[List[str]] = None,
        extra_data: Optional[dict] = None,
    ) -> Collection:
        """Idempotent upsert keyed on ``job_id``.

        A second finalize call with the same ``job_id`` updates the existing
        Collection row in place instead of creating a duplicate. This is the
        canonical write path for the premium finalize auto-save hook.
        """
        with get_db_session() as db:
            # The unique job key arbitrates concurrent workers; a pre-insert
            # SELECT alone races when two finalization attempts finish together.
            db.execute(insert(Collection).values(
                user_id=user_id, job_id=job_id, title=title, state="owned",
                tags=tags or [], extra_data=extra_data or {},
            ).on_conflict_do_nothing(index_elements=[Collection.job_id]))
            item = db.execute(
                select(Collection).where(Collection.job_id == job_id)
                .with_for_update().execution_options(include_deleted=True)
            ).scalars().one()
            if item.user_id != user_id:
                raise ValueError("Premium job belongs to another collection owner")
            if item.deleted_at is not None:
                # In Recently deleted: re-finalizing must neither resurrect nor overwrite it.
                logger.info("[auto-save] job_id=%s is in Recently deleted; not updating", job_id)
                return None
            item.title = title
            item.grade_source = grade_source
            item.grading_state = grading_state
            for field, value in {
                "issue_number": issue_number, "publisher": publisher, "year": year,
                "volume": volume, "variant": variant, "gcd_issue_id": gcd_issue_id,
                "grade": grade, "grade_confidence": grade_confidence,
                "notes": notes, "tags": tags,
            }.items():
                if value is not None:
                    setattr(item, field, value)
            if extra_data is not None:
                item.extra_data = {**(item.extra_data or {}), **extra_data}
            db.flush()
            db.refresh(item)
            # The context manager commits on exit. Detach loaded values first
            # so callers do not receive an expired, unusable ORM object.
            db.expunge(item)
            return item

    def get_item(self, user_id: str, item_id: str) -> Optional[Collection]:
        """Get a single collection item by ID."""
        with get_db_session() as db:
            return (
                db.query(Collection)
                .filter(and_(Collection.id == item_id, Collection.user_id == user_id))
                .first()
            )

    def get_all_items(
        self,
        user_id: str,
        state: Optional[str] = None,
        limit: int = 1000,
        offset: int = 0,
    ) -> List[Collection]:
        """Get all collection items for a user, optionally filtered by state."""
        with get_db_session() as db:
            query = db.query(Collection).filter(Collection.user_id == user_id)

            if state:
                query = query.filter(Collection.state == state)

            return (
                query.order_by(Collection.created_at.desc())
                .limit(limit)
                .offset(offset)
                .all()
            )

    def update_item(
        self, user_id: str, item_id: str, **updates
    ) -> Optional[Collection]:
        """Update a collection item."""
        with get_db_session() as db:
            item = (
                db.query(Collection)
                .filter(and_(Collection.id == item_id, Collection.user_id == user_id))
                .first()
            )

            if not item:
                return None

            for key, value in updates.items():
                if hasattr(item, key):
                    setattr(item, key, value)

            db.commit()
            db.refresh(item)
            return item

    def delete_item(self, user_id: str, item_id: str) -> bool:
        """Move an item to Recently deleted (30-day soft delete); it is not erased."""
        from app.services import recently_deleted

        return bool(recently_deleted.soft_delete(user_id, [str(item_id)]))

    def search_items(
        self, user_id: str, query: str, limit: int = 50
    ) -> List[Collection]:
        """Search collection items by title, publisher, or issue number."""
        with get_db_session() as db:
            search_pattern = f"%{query}%"
            return (
                db.query(Collection)
                .filter(
                    and_(
                        Collection.user_id == user_id,
                        or_(
                            Collection.title.ilike(search_pattern),
                            Collection.publisher.ilike(search_pattern),
                            Collection.issue_number.ilike(search_pattern),
                        ),
                    )
                )
                .limit(limit)
                .all()
            )

    def add_scan(
        self,
        user_id: str,
        collection_item_id: Optional[str],
        image_url: str,
        view: str,
        grade_result: dict,
        **kwargs,
    ) -> Scan:
        """Add a scan/grading result."""
        with get_db_session() as db:
            scan = Scan(
                user_id=user_id,
                collection_item_id=collection_item_id,
                image_url=image_url,
                view=view,
                grade_result=grade_result,
                defects=kwargs.get("defects"),
                dimension_scores=kwargs.get("dimension_scores"),
                confidence_score=kwargs.get("confidence_score"),
                confidence_display=kwargs.get("confidence_display"),
                grade_range=kwargs.get("grade_range"),
                roi_data=kwargs.get("roi_data"),
                model_version=kwargs.get("model_version"),
                mode=kwargs.get("mode"),
            )
            db.add(scan)
            db.commit()
            db.refresh(scan)
            return scan

    def get_scans(
        self, user_id: str, collection_item_id: Optional[str] = None, limit: int = 100
    ) -> List[Scan]:
        """Get scan history for a user or specific collection item."""
        with get_db_session() as db:
            query = db.query(Scan).filter(Scan.user_id == user_id)

            if collection_item_id:
                query = query.filter(Scan.collection_item_id == collection_item_id)

            return query.order_by(Scan.created_at.desc()).limit(limit).all()

    def record_fmv(
        self,
        collection_item_id: str,
        grade: float,
        value: float,
        source: str,
        currency: str = "USD",
    ) -> FMVHistory:
        """Record a Fair Market Value snapshot."""
        with get_db_session() as db:
            fmv = FMVHistory(
                collection_item_id=collection_item_id,
                grade=grade,
                value=value,
                currency=currency,
                source=source,
            )
            db.add(fmv)
            db.commit()
            db.refresh(fmv)
            return fmv

    def get_fmv_history(
        self, collection_item_id: str, limit: int = 50
    ) -> List[FMVHistory]:
        """Get FMV history for a collection item."""
        with get_db_session() as db:
            return (
                db.query(FMVHistory)
                .filter(FMVHistory.collection_item_id == collection_item_id)
                .order_by(FMVHistory.recorded_at.desc())
                .limit(limit)
                .all()
            )

    def get_stats(self, user_id: str) -> dict:
        """Get collection statistics for a user."""
        with get_db_session() as db:
            total = db.query(Collection).filter(Collection.user_id == user_id).count()
            owned = (
                db.query(Collection)
                .filter(
                    and_(Collection.user_id == user_id, Collection.state == "owned")
                )
                .count()
            )
            wishlist = (
                db.query(Collection)
                .filter(
                    and_(Collection.user_id == user_id, Collection.state == "wishlist")
                )
                .count()
            )
            disposition = (
                db.query(Collection)
                .filter(
                    and_(Collection.user_id == user_id, Collection.state == "disposed")
                )
                .count()
            )

            return {
                "total": total,
                "owned": owned,
                "wishlist": wishlist,
                "disposition": disposition,
            }


# Singleton instance
_postgres_collection_service: Optional[PostgresCollectionService] = None


def get_postgres_collection_service() -> PostgresCollectionService:
    """Get the singleton PostgreSQL collection service."""
    global _postgres_collection_service
    if _postgres_collection_service is None:
        _postgres_collection_service = PostgresCollectionService()
    return _postgres_collection_service
