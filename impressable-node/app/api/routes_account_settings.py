"""Account-scoped settings. The account's own model key is checked, stored and used by ``services/own_key`` (plan M2.10)."""

import json
import os
import re
from datetime import datetime, timezone

from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, StrictBool
from app.core.auth import security
from app.services import local_auth_service
from app.services.cognito_service import get_cognito_service
from app.core.database import get_db
from app.core.limiter import limiter
from app.models.db_models import ProviderCredential

router = APIRouter(prefix="/account-settings")


def get_current_user(credentials: HTTPAuthorizationCredentials | None = Depends(security)):
    """Keys and entitlements must never accept development/mock identities."""
    if not credentials:
        raise HTTPException(401, "Sign in required")
    if os.getenv("JWT_SECRET_KEY"):
        try:
            payload = local_auth_service.verify_access_token(credentials.credentials)
            user = local_auth_service.get_user_by_sub(payload["sub"])
            if user:
                return {"user_id": user.sub}
        except HTTPException:
            pass
    cognito = get_cognito_service()
    if cognito.enabled:
        return cognito.get_user_from_token(credentials.credentials)
    raise HTTPException(401, "Valid account login required")


def vault():
    try:
        return Fernet(os.environ["PROVIDER_KEY_ENCRYPTION_KEY"].encode())
    except (KeyError, ValueError, TypeError):
        raise HTTPException(503, "Encrypted key storage is not configured") from None


def private(response):
    response.headers["Cache-Control"] = "no-store"


@router.get("/capabilities")
def capabilities(response: Response, user: dict = Depends(get_current_user)):
    private(response)
    from app.services import problem_reports

    dealers = {item.strip() for item in os.getenv("DEALER_USER_IDS", "").split(",") if item.strip()}
    # The one support address, for the "report a problem" form and the Help card (alpha M2.11).
    return {"dealer_import": user["user_id"] in dealers, "support_email": problem_reports.support_email()}


@router.get("/entitlement")
def entitlement(response: Response, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """The caller's own tier and how many hosted books they have left."""
    from app.services import entitlements

    private(response)
    result = entitlements.summary(db, user["user_id"], user.get("email"))
    db.commit()
    return result


class TrainingChoice(BaseModel):
    opted_in: StrictBool


@router.get("/training-choice")
def training_choice(response: Response, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """Whether the caller lets their photos and corrections improve the detectors. Off unless turned on."""
    from app.services import consent

    private(response)
    return consent.training_choice(db, user["user_id"])


@router.put("/training-choice")
def set_training_choice(body: TrainingChoice, response: Response, user: dict = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    """Change the caller's own choice. Each change is recorded; the latest one is what exports follow."""
    from app.services import consent

    private(response)
    consent.set_training_choice(db, user["user_id"], body.opted_in)
    db.commit()
    return consent.training_choice(db, user["user_id"])


class ResultEmailChoice(BaseModel):
    enabled: StrictBool


def _result_email(db: Session, user_id: str) -> dict:
    from app.services import result_email

    choice = result_email.preference(db, user_id)
    if choice is None:
        raise HTTPException(404, "Account not found")
    return choice


@router.get("/result-email")
def result_email_choice(response: Response, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """Whether the caller is emailed when a comic they uploaded is ready, and whether this server
    sends such emails at all (alpha plan M2.3). On unless the account turns it off."""
    private(response)
    return _result_email(db, user["user_id"])


@router.put("/result-email")
def set_result_email_choice(body: ResultEmailChoice, response: Response, user: dict = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    """Change the caller's own choice. It applies to books that finish from now on."""
    from app.services import result_email

    private(response)
    if not result_email.set_preference(db, user["user_id"], body.enabled):
        raise HTTPException(404, "Account not found")
    db.commit()
    return _result_email(db, user["user_id"])


@router.get("/openrouter")
def key_status(response: Response, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """The account's own model key: whether one is stored, its last four characters, and what the
    live check found. Never the key."""
    from app.services import own_key

    private(response)
    result = own_key.status(db, user["user_id"])
    db.commit()         # a key stored before keys were checked is checked once, here
    return result


@router.put("/openrouter")
@limiter.limit("10/minute")
async def save_key(request: Request, response: Response, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """Check a pasted key against the provider and store it encrypted. A rejected key is not stored."""
    from app.services import own_key

    private(response)
    vault()
    # Do not put secrets in FastAPI validation errors or exception messages.
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 1024:
            raise HTTPException(413, "Key request too large")
    try:
        body = json.loads(raw)
        key = body["key"]
    except (ValueError, TypeError, KeyError):
        key = None
    result = own_key.save(db, user["user_id"], key)
    db.commit()
    return result


@router.post("/openrouter/check")
@limiter.limit("10/minute")
def check_key(request: Request, response: Response, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """Run the live check again on the stored key, after adding credit for example."""
    from app.services import own_key

    private(response)
    result = own_key.recheck(db, user["user_id"])
    db.commit()
    return result


@router.delete("/openrouter")
@limiter.limit("10/minute")
def remove_key(request: Request, response: Response, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """Remove the stored key. Graded books stay; only new grading on the key stops."""
    from app.services import own_key

    private(response)
    result = own_key.remove(db, user["user_id"])
    db.commit()
    return result


def gcd_search(query, issue_number):
    from app.services.gcd_catalog_search import search_catalog
    return search_catalog(query, issue_number)


@router.get("/gcd-search")
@limiter.limit("30/minute")
def search_catalog(request: Request, response: Response, query: str = Query(..., min_length=2, max_length=200),
                   issue_number: str | None = Query(None, max_length=30), user: dict = Depends(get_current_user)):
    private(response)
    if len(query.strip()) < 2:
        raise HTTPException(422, "Enter at least two characters")
    try:
        return {"results": gcd_search(query.strip(), issue_number)}
    except Exception:
        raise HTTPException(503, "GCD catalog is unavailable. Please try again later.") from None
