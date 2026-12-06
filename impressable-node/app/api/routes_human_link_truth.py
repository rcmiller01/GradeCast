"""Disabled-default authenticated research collection; no receipt-attestor route."""

import os

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, security
from app.core.auth_policy import auth_strict_enabled, assert_auth_configured_for_profile
from app.core.database import get_db
from app.models.human_link_truth import CopyRegistration, EnrollmentFreeze, SnapshotCommand, SubmissionBinding, TruthDecision
from app.services import human_link_truth as service

router = APIRouter(prefix="/research/human-link-truth", tags=["Human Link Truth Research"])


def research_actor(credentials: HTTPAuthorizationCredentials | None = Depends(security)):
    if os.getenv("HUMAN_LINK_TRUTH_ENABLED", "").lower() != "true":
        raise HTTPException(404, "Human-link truth collection is disabled")
    if not auth_strict_enabled():
        raise HTTPException(403, "Human-link truth requires strict authentication")
    try:
        assert_auth_configured_for_profile()
    except RuntimeError as exc:
        raise HTTPException(503, "Strict authentication provider is not configured") from exc
    if not credentials or credentials.scheme.lower() != "bearer" or not credentials.credentials.strip():
        raise HTTPException(401, "Verified bearer authentication is required")
    # Never pass the development X-User-Id header; strict mode also disables mocks.
    user = get_current_user(credentials=credentials, x_user_id=None)
    identity = user.get("sub") or user.get("user_id")
    allowed = {value.strip() for value in os.getenv("HUMAN_LINK_TRUTH_USER_ALLOWLIST", "").split(",") if value.strip()}
    if not identity or identity not in allowed:
        raise HTTPException(403, "User is not authorized for human-link research")
    return identity


def _run(db, fn, *args):
    try:
        result = fn(db, *args)
        db.commit()
        return result
    except service.HumanLinkError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Concurrent or immutable human-link evidence conflict") from exc


@router.post("/copies")
def register(body: CopyRegistration, user_id: str = Depends(research_actor), db: Session = Depends(get_db)):
    return _run(db, service.register_copy, user_id, body)


@router.get("/copies/{copy_id}")
def read(copy_id: str, user_id: str = Depends(research_actor), db: Session = Depends(get_db)):
    return _run(db, service.read_copy, user_id, copy_id)


@router.post("/copies/{copy_id}/bindings")
def bind(copy_id: str, body: SubmissionBinding, user_id: str = Depends(research_actor), db: Session = Depends(get_db)):
    return _run(db, service.bind_submission, user_id, copy_id, body)


@router.post("/copies/{copy_id}/snapshots")
def snapshot(copy_id: str, body: SnapshotCommand, user_id: str = Depends(research_actor), db: Session = Depends(get_db)):
    return _run(db, service.snapshot_submission, user_id, copy_id, body)


@router.post("/copies/{copy_id}/decisions")
def decide(copy_id: str, body: TruthDecision, user_id: str = Depends(research_actor), db: Session = Depends(get_db)):
    return _run(db, service.record_truth, user_id, copy_id, body)


@router.post("/enrollments")
def enroll(body: EnrollmentFreeze, user_id: str = Depends(research_actor), db: Session = Depends(get_db)):
    return _run(db, service.freeze_enrollment, user_id, body)
