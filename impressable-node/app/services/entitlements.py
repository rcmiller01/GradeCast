"""Account entitlements: the tier and the hosted-book allowance of one account (alpha plan M1.2).

- The tier lives in ``user_accounts`` and lapses to Free when ``tier_expires_at`` has passed.
- "Hosted books" are books an account may grade on our model key. They live in
  ``hosted_book_ledger`` as grants, consumptions and refunds; the balance is computed, never
  stored. A new account gets one first-run grant (``HOSTED_FIRST_RUN_BOOKS``, default 10).
- Operators (``route_policy.operator_ids``) are Pro+ and have no allowance to run out.
- In strict mode an unreachable account store is a 503, never a default tier. Development with no
  database keeps the old behaviour (Pro) so local work needs no setup.

Counting a book when a job delivers, and refusing a submit with nothing left, is in
``hosted_limits`` (M1.3).
"""
import os
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import database
from app.core.auth_policy import auth_strict_enabled
from app.core.route_policy import operator_ids
from app.models import db_models
from app.models.subscription import SubscriptionTier, UserAccount

FIRST_RUN_REASON = "first_run"


def first_run_books() -> int:
    try:
        return max(0, int(os.getenv("HOSTED_FIRST_RUN_BOOKS", "10")))
    except ValueError:
        return 10


def database_configured() -> bool:
    return bool(os.getenv("DATABASE_URL")) or database._SessionLocal is not None


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def ensure_account(db: Session, user_id: str, email: Optional[str] = None) -> db_models.UserAccount:
    """The account row, created Free on first sight, with its one first-run grant. Safe to repeat.

    The inserts run in a savepoint. Losing a race to another request undoes only those inserts, so
    a caller that already holds locks in this transaction (a submission row, the admission lock in
    ``hosted_limits``) keeps them.
    """
    books = first_run_books()
    for attempt in (1, 2):
        row = db.query(db_models.UserAccount).filter_by(user_id=user_id).one_or_none()
        granted = db.query(db_models.HostedBookLedger.id).filter_by(
            user_id=user_id, reason=FIRST_RUN_REASON).first()
        if row is not None and (granted is not None or not books):
            return row
        try:
            with db.begin_nested():
                if row is None:
                    row = db_models.UserAccount(user_id=user_id, email=email, tier=SubscriptionTier.FREE.value)
                    db.add(row)
                if books and granted is None:
                    db.add(db_models.HostedBookLedger(user_id=user_id, kind="grant", books=books,
                                                      reason=FIRST_RUN_REASON, created_at=datetime.now(timezone.utc)))
                db.flush()
            return row
        except IntegrityError:  # another request created the row or the grant first
            if attempt == 2:
                raise
    raise AssertionError("unreachable")


def effective_tier(row: db_models.UserAccount, now: Optional[datetime] = None) -> SubscriptionTier:
    tier = SubscriptionTier(row.tier or SubscriptionTier.FREE.value)
    if tier != SubscriptionTier.FREE and row.tier_expires_at is not None:
        if _utc(row.tier_expires_at) <= (now or datetime.now(timezone.utc)):
            return SubscriptionTier.FREE
    return tier


def hosted_books(db: Session, user_id: str) -> dict:
    totals = dict(db.query(db_models.HostedBookLedger.kind, func.coalesce(func.sum(db_models.HostedBookLedger.books), 0))
                  .filter(db_models.HostedBookLedger.user_id == user_id)
                  .group_by(db_models.HostedBookLedger.kind).all())
    granted = int(totals.get("grant", 0))
    used = int(totals.get("consume", 0)) - int(totals.get("refund", 0))
    return {"granted": granted, "used": used, "remaining": granted - used}


def summary(db: Session, user_id: str, email: Optional[str] = None) -> dict:
    """What an account may do, for its own Settings screen."""
    from app.services import own_key      # here, not at the top: own_key reads the books from this module

    if user_id in operator_ids():
        return {"tier": SubscriptionTier.PRO_PLUS.value, "tier_expires_at": None, "operator": True,
                "hosted_books": None, "next_book": own_key.next_book(db, user_id)}
    row = ensure_account(db, user_id, email)
    expires = _utc(row.tier_expires_at).isoformat() if row.tier_expires_at else None
    # Whose key the next book runs on, the account's own key if it has one, and what a book on it is
    # expected to cost (plan M2.10).
    return {"tier": effective_tier(row).value, "tier_expires_at": expires, "operator": False,
            "hosted_books": hosted_books(db, user_id), "own_key": own_key.status(db, user_id),
            "next_book": own_key.next_book(db, user_id), "cost_estimate": own_key.cost_estimate(db, user_id)}


def resolve_account(user_info: dict) -> UserAccount:
    """The tier-carrying account for a signed-in user. Used by ``core/permissions``."""
    user_id = user_info.get("user_id") or "unknown"
    email = user_info.get("email")
    if user_id in operator_ids():
        return UserAccount(user_id=user_id, email=email, tier=SubscriptionTier.PRO_PLUS)
    strict = auth_strict_enabled()
    if not database_configured():
        if strict:
            raise HTTPException(status_code=503, detail="Account service unavailable")
        return UserAccount(user_id=user_id, email=email, tier=SubscriptionTier.PRO)
    try:
        with database.get_db_session() as db:
            row = ensure_account(db, user_id, email)
            return UserAccount(user_id=user_id, email=email, tier=effective_tier(row),
                               tier_expires_at=row.tier_expires_at)
    except HTTPException:
        raise
    except Exception as exc:
        if strict:
            raise HTTPException(status_code=503, detail="Account service unavailable") from exc
        return UserAccount(user_id=user_id, email=email, tier=SubscriptionTier.PRO)
