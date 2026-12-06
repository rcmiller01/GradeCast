"""Market values from PriceCharting for comics in the collection (2026-11-14).

See ``app/services/market_values.py``. The paths sit under ``/api/collection``, which the route
policy opens to ordinary accounts; each route answers "not found" unless the account is listed in
``PRICECHARTING_VIEWER_IDS`` (PriceCharting's licence is internal use only) and the comic is its own.
This router is included before the collection router, so ``/market-values`` is not read as a comic id.
"""
from typing import Literal, Optional

import io

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.database import get_db
from app.core.limiter import limiter
from app.models.db_models import Collection
from app.services import market_values

router = APIRouter(prefix="/api/collection", tags=["Market values"])
UNREACHABLE = "PriceCharting could not be reached. Try again in a minute."
FRONT_COVER_SIZES = {"full": (1000, 1000), "thumb": (160, 160)}


class SearchBody(BaseModel):
    query: Optional[str] = Field(None, max_length=200)


class MatchBody(BaseModel):
    product_id: Optional[str] = Field(None, max_length=40, pattern=r"^[0-9]+$")


def _owner(user: dict) -> str:
    return user.get("sub") or user.get("user_id") or "unknown"


def _viewer(user: dict) -> None:
    if not market_values.viewer(user):
        raise HTTPException(status_code=404, detail="Not found")


def _comic(db: Session, user: dict, item_id: str) -> Collection:
    _viewer(user)
    item = db.query(Collection).filter(Collection.id == item_id, Collection.user_id == _owner(user)).one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found")
    return item


def _ask(work):
    try:
        return work()
    except market_values.ComicUnavailable:
        raise HTTPException(status_code=404, detail="Item not found") from None
    except market_values.PriceChartingError:
        raise HTTPException(status_code=502, detail=UNREACHABLE) from None


@router.get("/market-values")
def list_market_values(response: Response, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """The value of every matched comic of the account, by comic id (the collection list's column)."""
    _viewer(user)
    response.headers["Cache-Control"] = "no-store"
    values, no_price = market_values.values_for(db, _owner(user))
    return {"source": market_values.SOURCE, "values": values, "no_price": no_price}


@router.get("/{item_id}/market-value")
def get_market_value(item_id: str, response: Response, user: dict = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return market_values.describe(db, _comic(db, user, item_id))


@router.post("/{item_id}/market-value/search")
def search_market_value(item_id: str, body: SearchBody, user: dict = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    """Ask PriceCharting for the closest comics (the comic's title and issue, or the owner's words)."""
    item = _comic(db, user, item_id)
    _ask(lambda: market_values.search(db, market_values.client(), item, body.query))
    db.commit()
    return market_values.describe(db, item)


@router.put("/{item_id}/market-value/match")
def match_market_value(item_id: str, body: MatchBody, user: dict = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    """The owner's pick among the offered comics, or none (``product_id`` null). The pick's prices are kept."""
    item = _comic(db, user, item_id)
    try:
        row = _ask(lambda: market_values.choose(db, market_values.client() if body.product_id else None, item, body.product_id))
    except market_values.NotOffered:
        raise HTTPException(status_code=400, detail="Pick one of the comics offered by the last search.") from None
    db.commit()                                  # the pick is kept even if naming it fails
    named = market_values.name_from_pick(db, item, row) if body.product_id else None
    if named and named["state"] == "named":
        db.commit()
    return {**market_values.describe(db, item), "named": named}


@router.post("/{item_id}/market-value/refresh")
def refresh_market_value(item_id: str, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """Fetch today's prices for the matched item."""
    item = _comic(db, user, item_id)
    if _ask(lambda: market_values.refresh(db, market_values.client(), item)) is None:
        raise HTTPException(status_code=409, detail="Pick the PriceCharting comic first.")
    db.commit()
    return market_values.describe(db, item)


@router.get("/{item_id}/front-cover")
@limiter.limit("120/minute")
def front_cover(request: Request, item_id: str, size: Literal["full", "thumb"] = "full",
                user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """The owner's own front photo of a captured comic, at most 1000 px on its longest side, or 160 px for the
    collection list's thumbnail (``size=thumb``). Any account, its own comics only (no PriceCharting data in it)."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    item = db.query(Collection).filter(Collection.id == item_id, Collection.user_id == _owner(user)).one_or_none()
    photo = market_values.front_photo(db, item) if item is not None else None
    if photo is None:
        raise HTTPException(status_code=404, detail="No front photo")
    try:
        with Image.open(io.BytesIO(photo)) as original:
            image = ImageOps.exif_transpose(original).convert("RGB")
            image.thumbnail(FRONT_COVER_SIZES[size])
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=85)
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        raise HTTPException(status_code=503, detail="Front photo temporarily unavailable") from None
    # A list of thumbnails is fetched row by row as it scrolls; this browser may keep them an hour, nobody else.
    cache = "private, max-age=3600" if size == "thumb" else "no-store, max-age=0"
    return Response(output.getvalue(), media_type="image/jpeg", headers={"Cache-Control": cache})
