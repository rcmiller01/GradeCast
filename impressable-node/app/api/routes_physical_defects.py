"""Audit-only APIs for cross-view physical-defect identity."""

from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.database import get_db
from app.models.physical_defect import (
    PhysicalDefectGraphResponse,
    PhysicalDefectLinkEventCreate,
    PhysicalDefectLinkEventListResponse,
    PhysicalDefectLinkEventResponse,
    PhysicalLinkSuggestionRequest,
    PhysicalLinkSuggestionResponse,
)
from app.services.physical_defect_linking import (
    PhysicalDefectLinkError,
    apply_physical_defect_link_event,
    get_physical_defect_graph,
    list_physical_defect_link_events,
)
from app.services.physical_defect_link_scorer import score_physical_defect_links

router = APIRouter(prefix="/audit/physical-defects", tags=["Audit Physical Defects"])


def _user_id(user: dict) -> str:
    identity = user.get("sub") or user.get("user_id")
    if not isinstance(identity, str) or not identity.strip() or identity == "unknown":
        raise HTTPException(status_code=401, detail="Authenticated user identity is required")
    return identity


@router.post(
    "/link-suggestions",
    response_model=PhysicalLinkSuggestionResponse,
)
async def suggest_physical_defect_links(
    body: PhysicalLinkSuggestionRequest,
    _user: dict = Depends(get_current_user),
):
    """Score synthetic/audit candidates without mutating the identity graph."""

    return score_physical_defect_links(body)


@router.get(
    "/comics/{physical_comic_id}",
    response_model=PhysicalDefectGraphResponse,
)
async def read_physical_defect_graph(
    physical_comic_id: str,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List all active instances and unresolved observations for one comic."""

    return get_physical_defect_graph(
        db,
        user_id=_user_id(user),
        physical_comic_id=physical_comic_id,
    )


@router.get(
    "/comics/{physical_comic_id}/events",
    response_model=PhysicalDefectLinkEventListResponse,
)
async def read_physical_defect_link_events(
    physical_comic_id: str,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return timestamp-ordered audit history without guaranteeing causal replay."""

    return list_physical_defect_link_events(
        db,
        user_id=_user_id(user),
        physical_comic_id=physical_comic_id,
    )


@router.post(
    "/events",
    response_model=PhysicalDefectLinkEventResponse,
)
async def ingest_physical_defect_link_event(
    body: PhysicalDefectLinkEventCreate,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
):
    """Apply and append one idempotent physical-defect graph event."""

    if idempotency_key and idempotency_key != body.client_event_id:
        raise HTTPException(
            status_code=409,
            detail="Idempotency-Key must match client_event_id",
        )
    try:
        response = apply_physical_defect_link_event(
            db,
            user_id=_user_id(user),
            body=body,
        )
        db.commit()
        return response
    except PhysicalDefectLinkError as exc:
        db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Physical-defect graph event conflicts with stored state",
        ) from exc
