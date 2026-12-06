from __future__ import annotations

from datetime import datetime
from typing import Optional, Tuple

from sqlalchemy import JSON, Column, Float, Integer, String, select
from sqlalchemy.orm import Session

from app.core.user_config import Base, SessionLocal, engine
from app.models.pricing import PriceData, PriceSource


class PricingCacheModel(Base):
    __tablename__ = "pricing_cache"
    id = Column(Integer, primary_key=True, index=True)
    issue = Column(String, index=True)
    grade = Column(String, index=True)
    current_price = Column(Float)
    source = Column(String)
    last_updated = Column(Float)  # epoch seconds
    sources = Column(JSON)


# Ensure the table exists
Base.metadata.create_all(bind=engine)


async def normalize_key(issue: str, grade: str) -> Tuple[str, str]:
    # Simple normalization: trim and case conversion
    return (issue.strip().lower(), grade.strip().upper())


async def get_cached_price(issue: str, grade: str) -> Optional[PriceData]:
    key_issue, key_grade = await normalize_key(issue, grade)
    db: Session = SessionLocal()
    try:
        stmt = select(PricingCacheModel).where(
            PricingCacheModel.issue == key_issue,
            PricingCacheModel.grade == key_grade,
        )
        res = db.execute(stmt).scalars().first()
        if not res:
            return None

        last_updated_dt = (
            datetime.utcfromtimestamp(res.last_updated)
            if res.last_updated
            else datetime.utcnow()
        )

        return PriceData(
            issue=res.issue,
            grade=res.grade,
            current_price=float(res.current_price),
            source=PriceSource(res.source),
            last_updated=last_updated_dt,
            stale=False,
            sources=res.sources,
        )
    finally:
        db.close()


async def set_cached_price(data: PriceData) -> None:
    key_issue, key_grade = await normalize_key(data.issue, data.grade)
    db: Session = SessionLocal()
    try:
        stmt = select(PricingCacheModel).where(
            PricingCacheModel.issue == key_issue,
            PricingCacheModel.grade == key_grade,
        )
        existing = db.execute(stmt).scalars().first()
        epoch = (
            data.last_updated.timestamp()
            if isinstance(data.last_updated, datetime)
            else datetime.utcnow().timestamp()
        )
        if existing:
            existing.current_price = float(data.current_price)
            existing.source = (
                data.source.value if hasattr(data.source, "value") else str(data.source)
            )
            existing.last_updated = epoch
            existing.sources = data.sources
            db.add(existing)
            db.commit()
        else:
            new = PricingCacheModel(
                issue=key_issue,
                grade=key_grade,
                current_price=float(data.current_price),
                source=(
                    data.source.value
                    if hasattr(data.source, "value")
                    else str(data.source)
                ),
                last_updated=epoch,
                sources=data.sources,
            )
            db.add(new)
            db.commit()
    finally:
        db.close()
