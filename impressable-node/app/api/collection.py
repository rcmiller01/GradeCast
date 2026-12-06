"""
Collection Manager API endpoints.

CRUD operations for managing comic collections with three states:
- Owned: Comics in inventory
- Wishlist: Comics wanted for acquisition
- Disposition: Comics that have been sold/traded
"""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import text

from app.core.auth import get_current_user
from app.core.database import get_db_session
from app.models.collection_models import (
    AcquisitionSource,
    CollectionItemCreate,
    CollectionItemResponse,
    CollectionItemUpdate,
    CollectionState,
    CollectionStats,
    DispositionDetailsCreate,
    OwnedDetailsCreate,
    SaleChannel,
    WishlistDetailsCreate,
)
from app.models.subscription import UserAccount

# Use PostgreSQL-backed collection service
from app.services import collection_changes as collection_changes_service
from app.services import collection_ops as collection_ops_service
from app.services import collection_sync_mode
from app.services import recently_deleted
from app.services import wanted_comics
from app.services.postgres_collection_adapter import get_collection_service
from app.services.usage_service import get_usage_service
from app.core.type_guards import IntNotBool

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/collection", tags=["collection"])


def _user_id(user: dict) -> str:
    return user.get("sub") or user.get("user_id") or "unknown"


# ============================================================================
# Collection CRUD
# ============================================================================


def _with_keys(row: dict) -> dict:
    """What makes the comic a key, from the GCD key list (alpha plan M2.13). [] when nothing sure is known."""
    from app.services import key_issues

    row["keys"] = key_issues.keys_for(row)
    return row


@router.get("/")
async def list_collection(
    user: dict = Depends(get_current_user),
    state: Optional[CollectionState] = Query(
        default=None, description="Filter by state"
    ),
    publisher: Optional[str] = Query(default=None, description="Filter by publisher"),
    search: Optional[str] = Query(default=None, description="Search in title"),
    limit: int = Query(default=100, description="Max results"),
    offset: int = Query(default=0, description="Offset for pagination"),
):
    """
    List collection items with optional filters.
    """
    svc = get_collection_service()
    user_id = _user_id(user)
    items = svc.list_items(
        user_id=user_id,
        state=state,
        publisher=publisher,
        search=search,
        limit=limit,
        offset=offset,
    )

    duplicates = recently_deleted.user_duplicate_ids(user_id)
    return {
        "items": [_with_keys({**item.to_dict(), "possible_duplicate": item.id in duplicates}) for item in items],
        "count": len(items),
        # Every comic the filters match, so a client that reads one page knows there are more.
        "total": svc.count_items(user_id=user_id, state=state, publisher=publisher, search=search),
        "limit": limit,
        "offset": offset,
    }


@router.post("/")
async def add_collection_item(
    item: CollectionItemCreate, user: dict = Depends(get_current_user)
):
    """
    Add a new item to the collection.

    Tracks usage for soft-unlock (every 50 books unlocks Pro features temporarily).
    """
    svc = get_collection_service()
    usage_svc = get_usage_service()

    # Add item to collection
    user_id = _user_id(user)
    new_item = svc.add_item(
        title=item.title,
        issue_number=item.issue_number,
        publisher=item.publisher,
        year=item.year,
        volume=item.volume,
        variant=item.variant,
        gcd_issue_id=item.gcd_issue_id,
        state=item.state,
        notes=item.notes,
        tags=item.tags,
        user_id=user_id,
    )

    # Track usage and check for soft-unlock threshold
    hit_threshold = usage_svc.increment_book_count(user_id)

    response = {
        "success": True,
        "item": new_item.to_dict(),
        "message": f"Added {new_item.display_name} to collection",
    }

    # Check if user hit the 50-book milestone
    if hit_threshold:
        account = UserAccount.model_validate({**user, "user_id": user_id})
        _, was_activated = usage_svc.check_and_activate_soft_unlock(account)

        if was_activated:
            response["soft_unlock_activated"] = True
            response[
                "message"
            ] += " - Congratulations! You've unlocked Pro features for 30 days!"
            response["unlocked_features"] = [
                "Full price curves and historical data",
                "Complete ROI analysis panels",
                "Pressing intelligence recommendations",
            ]

    return response


# ============================================================================
# Wantlist (alpha plan M2.5): a wanted comic is a collection row in the state "wishlist".
# It is listed with GET /?state=wishlist, edited with PATCH /{item_id} and removed with DELETE.
# ============================================================================


class WantedComic(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    issue_number: str = Field(default="", max_length=30)
    publisher: str = Field(default="", max_length=200)
    year: Optional[IntNotBool] = Field(default=None, ge=1800, le=2100)
    variant: Optional[str] = Field(default=None, max_length=200)
    gcd_issue_id: Optional[IntNotBool] = Field(default=None, ge=1)
    notes: Optional[str] = Field(default=None, max_length=10_000)

    @field_validator("title")
    @classmethod
    def _has_words(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("a wanted comic needs a title")
        return value


@router.post("/wantlist")
async def add_wanted_comic(comic: WantedComic, user: dict = Depends(get_current_user)):
    """
    Put a comic on the caller's wantlist.

    The same issue added again, from this device or another, is the same entry: the answer carries it
    unchanged with ``created`` false.
    """
    item, created = wanted_comics.add(
        _user_id(user), title=comic.title, issue_number=comic.issue_number, publisher=comic.publisher,
        year=comic.year, variant=comic.variant, gcd_issue_id=comic.gcd_issue_id, notes=comic.notes,
    )
    return {"item": item, "created": created}


@router.get("/changes")
async def collection_changes(
    user: dict = Depends(get_current_user),
    cursor: int = Query(default=0, ge=0, description="Position from the previous response; 0 is a full sync"),
    limit: int = Query(default=collection_changes_service.MAX_LIMIT, ge=1, le=collection_changes_service.MAX_LIMIT),
):
    """Change feed for the phone: rows and tombstones after the cursor, plus ids removed for good."""
    collection_sync_mode.require_reads(_user_id(user))
    return collection_changes_service.changes_since(_user_id(user), cursor, limit)


@router.get("/sync-mode")
async def sync_mode(response: Response, user: dict = Depends(get_current_user)):
    """What this account's phone may do with the collection: off, read_only or full. Never cached."""
    response.headers["Cache-Control"] = "no-store"
    return collection_sync_mode.describe(_user_id(user))


class CollectionOpIn(BaseModel):
    op_id: str = Field(min_length=1, max_length=64)
    type: Literal["delete", "restore", "purge", "empty", "edit", "create"]
    item_id: Optional[str] = Field(default=None, max_length=36)
    ids: Optional[List[str]] = Field(default=None, max_length=500)
    fields: Optional[Dict[str, Any]] = None
    edited_at: Optional[datetime] = None
    # delete only: when the user deleted it on the phone (so the 30 days do not restart); clamped to now
    deleted_at: Optional[datetime] = None

    @model_validator(mode="after")
    def _shape(self):
        if self.type in ("delete", "restore", "edit", "create") and not self.item_id:
            raise ValueError(f"{self.type} needs item_id")
        if self.type == "purge" and self.ids is None:
            raise ValueError("purge needs ids")
        if self.type in ("edit", "create") and self.fields is None:
            raise ValueError(f"{self.type} needs fields")
        return self


class CollectionOpsBody(BaseModel):
    ops: List[CollectionOpIn] = Field(max_length=collection_ops_service.MAX_OPS)


@router.post("/ops")
async def collection_ops(body: CollectionOpsBody, user: dict = Depends(get_current_user)):
    """Write operations from the phone: delete, restore, purge, empty and edit, each idempotent by op_id."""
    collection_sync_mode.require_writes(_user_id(user))
    ops = [op.model_dump(exclude_none=False) for op in body.ops]
    return {"results": collection_ops_service.apply_ops(_user_id(user), ops)}


@router.get("/stats")
async def get_collection_stats(user: dict = Depends(get_current_user)):
    """
    Get portfolio statistics.
    """
    svc = get_collection_service()
    stats = svc.get_stats(user_id=_user_id(user))
    return stats.model_dump()


# ============================================================================
# Portfolio value endpoint (wo20260917A)
# ============================================================================


def _load_hot_new_comics() -> List[dict]:
    """Pull trending comics from CGC/CBCS census data if available.

    The census tables (``cgc_census_data``, ``cbcs_census_data``) live in the
    GCD database, which is a separate Postgres instance from the app DB. When
    they are not reachable from the app session, return an empty list rather
    than failing the portfolio endpoint.
    """
    try:
        with get_db_session() as db:
            # Attempt to read from the census tables. These may not exist in
            # the app DB; the query is best-effort and failures return [].
            rows = db.execute(
                text(
                    "SELECT gcd_issue_id, title, issue_number, publisher, "
                    "population_total "
                    "FROM cgc_census_data "
                    "ORDER BY population_total DESC LIMIT 10"
                )
            ).fetchall()
            return [
                {
                    "gcd_issue_id": row[0],
                    "title": row[1],
                    "issue_number": row[2],
                    "publisher": row[3],
                    "population_total": row[4],
                }
                for row in rows
            ]
    except Exception as exc:  # noqa: BLE001
        logger.info("[portfolio] hot_new census query unavailable: %s", exc)
        return []


@router.get("/portfolio")
async def get_portfolio_value(user: dict = Depends(get_current_user)):
    """
    The portfolio summary. Prices are off for the alpha (plan M2.8), so it carries no value.

    The value keys stay, empty, for a page built before this: ``total_value`` 0, no ``history``,
    no ``gainers`` and no ``losers``. ``app.services.portfolio.build_portfolio`` adds up stored
    value snapshots and is not called while there is no licensed source to fill them.

    - ``hot_new``: trending comics from CGC/CBCS census data (counts, not prices; empty if
      unavailable).
    """
    _user_id(user)
    return {"total_value": 0.0, "is_estimate": False, "history": [], "gainers": [], "losers": [],
            "hot_new": _load_hot_new_comics()}


# ============================================================================
# Recently deleted (30-day soft delete)
#
# These routes MUST stay above /{item_id}: "deleted" would otherwise be read as an id.
# ============================================================================


class IdsBody(BaseModel):
    ids: List[str]


@router.get("/deleted")
async def list_recently_deleted(
    user: dict = Depends(get_current_user),
    q: Optional[str] = Query(default=None, description="Search title"),
    sort: str = Query(default="expires", pattern="^(expires|deleted|title|fmv)$"),
    dir: str = Query(default="asc", pattern="^(asc|desc)$"),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=50, ge=1, le=200),
):
    """Comics deleted in the last 30 days, soonest to expire first by default."""
    return recently_deleted.list_deleted(
        _user_id(user), q=q, sort=sort, direction=dir, page=page, size=size
    )


@router.post("/delete")
async def delete_collection_items(body: IdsBody, user: dict = Depends(get_current_user)):
    """Bulk delete into Recently deleted."""
    return {"deleted": recently_deleted.soft_delete(_user_id(user), body.ids)}


@router.post("/deleted/restore")
async def restore_deleted(body: IdsBody, user: dict = Depends(get_current_user)):
    return {"results": recently_deleted.restore(_user_id(user), body.ids)}


@router.post("/deleted/purge")
async def purge_deleted(body: IdsBody, user: dict = Depends(get_current_user)):
    """Delete forever. Only comics already in Recently deleted are affected."""
    return {"purged": recently_deleted.purge(_user_id(user), body.ids)}


@router.delete("/deleted")
async def empty_recently_deleted(user: dict = Depends(get_current_user)):
    """Empty Recently deleted (permanent)."""
    return {"purged": recently_deleted.empty(_user_id(user))}


@router.get("/{item_id}")
async def get_collection_item(item_id: str, user: dict = Depends(get_current_user)):
    """
    Get a specific collection item with its details.
    """
    svc = get_collection_service()
    item = svc.get_item(item_id, user_id=_user_id(user))

    if not item:
        raise HTTPException(status_code=404, detail="Item not found")

    duplicates = recently_deleted.user_duplicate_ids(_user_id(user))
    return _with_keys({**item.to_dict(), "possible_duplicate": item.id in duplicates})


@router.put("/{item_id}")
async def update_collection_item(
    item_id: str, updates: CollectionItemUpdate, user: dict = Depends(get_current_user)
):
    """
    Update a collection item.
    """
    svc = get_collection_service()

    # Convert to dict and remove None values
    update_dict = {k: v for k, v in updates.model_dump().items() if v is not None}

    item = svc.update_item(item_id, user_id=_user_id(user), **update_dict)

    if not item:
        raise HTTPException(status_code=404, detail="Item not found")

    return {
        "success": True,
        "item": item.to_dict(),
        "message": f"Updated {item.display_name}",
    }


class CollectionEdit(BaseModel):
    """An edit of the caller's own fields: purchase_price, notes, location, tags, state."""

    fields: Dict[str, Any]
    # When the person made the edit; the newest edit wins per field. Clamped to the server's clock.
    edited_at: Optional[datetime] = None
    # Chosen by the client and sent again on a retry, so one edit is applied once.
    op_id: Optional[str] = Field(default=None, min_length=1, max_length=64)


_EDIT_REFUSALS = {
    "field_not_editable": (422, "Only the price you paid, your notes, the location, tags and the state can be changed here."),
    "invalid_value": (422, "One of the values cannot be stored. Check the price and the length of the text."),
    "no_fields": (422, "Nothing to change."),
    "deleted": (409, "This comic is in Recently deleted. Restore it to change it."),
}


@router.patch("/{item_id}")
async def edit_collection_item(item_id: str, body: CollectionEdit, user: dict = Depends(get_current_user)):
    """
    Save the caller's own fields on one comic (alpha plan M2.4).

    The same edit the phone sends through ``/ops``, without the phone's sync switch: applied once per
    ``op_id``, the newest edit wins per field, and grade, identity and value cannot be changed here.
    """
    user_id = _user_id(user)
    op = {"op_id": body.op_id or f"web-{uuid4()}", "type": "edit", "item_id": item_id,
          "fields": body.fields, "edited_at": body.edited_at}
    result = collection_ops_service.apply_ops(user_id, [op])[0]
    status = result["status"]
    if status == "not_found":
        raise HTTPException(status_code=404, detail="Item not found")
    if status == "rejected":
        code = result.get("reason") or "rejected"
        http_status, message = _EDIT_REFUSALS.get(code, (500 if code == "server_error" else 409, "The change was not saved."))
        raise HTTPException(status_code=http_status, detail={"code": code, "message": message})
    item = get_collection_service().get_item(item_id, user_id=user_id)
    if not item:                        # deleted between the edit and this read
        raise HTTPException(status_code=404, detail="Item not found")
    duplicates = recently_deleted.user_duplicate_ids(user_id)
    return {"item": {**item.to_dict(), "possible_duplicate": item.id in duplicates},
            "ignored_fields": result.get("ignored_fields", [])}


@router.delete("/{item_id}")
async def delete_collection_item(item_id: str, user: dict = Depends(get_current_user)):
    """
    Move an item to Recently deleted. It stays restorable for 30 days.
    """
    svc = get_collection_service()

    # Get item name for message
    item = svc.get_item(item_id, user_id=_user_id(user))
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")

    display_name = item.display_name
    stamp = datetime.now(timezone.utc)
    deleted = recently_deleted.soft_delete(_user_id(user), [item_id], now=stamp)

    return {
        "success": bool(deleted),
        "message": f"Deleted {display_name}",
        "deleted_at": stamp.isoformat(),
        "expires_at": recently_deleted.expires_at(stamp).isoformat(),
    }


# ============================================================================
# State Transitions
# ============================================================================


@router.post("/{item_id}/transition/owned")
async def transition_to_owned(
    item_id: str,
    user: dict = Depends(get_current_user),
    acquisition_cost: Optional[float] = Query(default=None),
    acquisition_source: AcquisitionSource = Query(default=AcquisitionSource.OTHER),
    location: Optional[str] = Query(default=None),
):
    """
    Transition a wishlist item to owned state.

    Used when you acquire a comic from your wishlist.
    """
    svc = get_collection_service()

    item = svc.transition_to_owned(
        item_id=item_id,
        user_id=_user_id(user),
        acquisition_cost=acquisition_cost,
        acquisition_source=acquisition_source,
        location=location,
    )

    if not item:
        raise HTTPException(status_code=404, detail="Item not found")

    return {
        "success": True,
        "item": item.to_dict(),
        "message": f"{item.display_name} is now owned",
    }


@router.post("/{item_id}/transition/disposed")
async def transition_to_disposed(
    item_id: str,
    user: dict = Depends(get_current_user),
    sale_price: Optional[float] = Query(default=None),
    sale_channel: SaleChannel = Query(default=SaleChannel.OTHER),
    buyer_info: Optional[str] = Query(default=None),
):
    """
    Transition an owned item to disposed state.

    Used when you sell or trade a comic.
    """
    svc = get_collection_service()

    item = svc.transition_to_disposed(
        item_id=item_id,
        user_id=_user_id(user),
        sale_price=sale_price,
        sale_channel=sale_channel,
        buyer_info=buyer_info,
    )

    if not item:
        raise HTTPException(status_code=404, detail="Item not found")

    # Get disposition details for profit/loss
    disposition_details = svc.get_disposition_details(item_id, user_id=_user_id(user))
    disposition = disposition_details.to_dict() if disposition_details else {}

    message = f"{item.display_name} has been disposed"
    if disposition.get("profit_loss"):
        pl = disposition["profit_loss"]
        message += f" (P/L: ${pl:+.2f})"

    return {
        "success": True,
        "item": item.to_dict(),
        "disposition_details": disposition,
        "message": message,
    }


# ============================================================================
# Update Details
# ============================================================================


@router.put("/{item_id}/owned-details")
async def update_owned_details(
    item_id: str, details: OwnedDetailsCreate, user: dict = Depends(get_current_user)
):
    """
    Update owned item details (acquisition, condition, location).
    """
    svc = get_collection_service()

    update_dict = {k: v for k, v in details.model_dump().items() if v is not None}
    result = svc.update_owned_details(item_id, user_id=_user_id(user), **update_dict)

    if not result:
        raise HTTPException(status_code=404, detail="Owned details not found")

    return {"success": True, "details": result.to_dict()}


@router.put("/{item_id}/wishlist-details")
async def update_wishlist_details(
    item_id: str, details: WishlistDetailsCreate, user: dict = Depends(get_current_user)
):
    """
    Update wishlist item details (target grade, price, alerts).
    """
    svc = get_collection_service()

    update_dict = {k: v for k, v in details.model_dump().items() if v is not None}
    result = svc.update_wishlist_details(item_id, user_id=_user_id(user), **update_dict)

    if not result:
        raise HTTPException(status_code=404, detail="Wishlist details not found")

    return {"success": True, "details": result.to_dict()}


# ============================================================================
# Quick Add with GCD
# ============================================================================


@router.post("/quick-add")
async def quick_add_from_gcd(
    user: dict = Depends(get_current_user),
    title: str = Query(..., description="Comic title/series"),
    issue_number: str = Query(..., description="Issue number"),
    publisher: Optional[str] = Query(default=None),
    state: CollectionState = Query(default=CollectionState.OWNED),
    acquisition_cost: Optional[float] = Query(default=None),
    location: Optional[str] = Query(default=None),
):
    """
    Quick add a comic by searching GCD and adding to collection.

    Attempts to match the comic in GCD first for canonical data.
    """
    try:
        from app.services.gcd_lookup import get_gcd_service

        gcd = get_gcd_service()

        # Try to match in GCD
        match = gcd.match_comic(title, issue_number, publisher)

        svc = get_collection_service()

        if match:
            # Use GCD data
            item = svc.add_item(
                title=match.series_name,
                issue_number=match.number,
                publisher=match.publisher_name,
                year=match.year,
                variant=match.variant_name,
                gcd_issue_id=match.id,
                state=state,
                user_id=_user_id(user),
            )
        else:
            # Use provided data
            item = svc.add_item(
                title=title,
                issue_number=issue_number,
                publisher=publisher or "Unknown",
                state=state,
                user_id=_user_id(user),
            )

        # Update owned details if applicable
        if state == CollectionState.OWNED and (acquisition_cost or location):
            svc.update_owned_details(
                item.id,
                user_id=_user_id(user),
                acquisition_cost=acquisition_cost,
                location=location,
            )

        return {
            "success": True,
            "item": item.to_dict(),
            "gcd_matched": match is not None,
            "message": f"Added {item.display_name}"
            + (" (matched in GCD)" if match else ""),
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Quick add failed: {str(e)}")
