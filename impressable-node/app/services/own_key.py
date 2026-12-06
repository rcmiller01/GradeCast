"""Grading on the account's own model key (alpha plan M2.10).

An account's included books are graded on GradeCast's key. After them a book is graded on the
account's own provider key, if it has stored one. This module is the control plane's side of that:

- **The key.** ``save`` checks a pasted key against the provider and stores it encrypted
  (``provider_credentials``, Fernet, ``PROVIDER_KEY_ENCRYPTION_KEY``). A key the provider rejects is
  not stored. ``recheck`` runs the check again on the stored key. The key is never returned, never
  put in an error and never logged; a response carries its last four characters only.
- **Admission.** ``admission`` is called by ``hosted_limits.admit`` once an account has no included
  books left: it answers ``own_key`` or refuses with the reason.
- **The worker.** ``seal_for_job`` hands the key to ``job_model_key`` for one job, and
  ``manifest_fields`` marks the job's manifest so the worker knows it must not use GradeCast's key.
- **A pause.** ``pause_failure`` is what the worker publishes when a job's key fails: an ordinary
  failed job that its owner can start again with one press ("resume"), not a new job state.
- **Cost.** ``cost_estimate`` is what a book is expected to cost, and ``next_book`` says whose key
  the account's next book will run on.

The check is ``GET https://openrouter.ai/api/v1/key`` (their documented key-information call, read
11 Nov 2026). It costs nothing. It proves the provider accepts the key; it cannot see the account's
balance, so a key with no credit can check as valid and then pause its first book.
"""

from __future__ import annotations

import logging
import os
import re
import statistics
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.auth_policy import auth_strict_enabled
from app.core.route_policy import operator_ids
from app.models.db_models import CaptureJob, ProviderCredential
from app.services import job_model_key

logger = logging.getLogger(__name__)

PROVIDER = "openrouter"
OWN_KEY = "own_key"
KEY_SHAPE = re.compile(r"sk-or-v1-[A-Za-z0-9_-]{16,256}")
PROBE_URL = "https://openrouter.ai/api/v1/key"
PROBE_TIMEOUT_SECONDS = 10.0

# States a stored key can be in, plus "absent" and "invalid" (an invalid key is stored only when a
# key that used to work stops being accepted).
USABLE = frozenset({"valid", "rate_limited", "unreachable"})      # a job may start on it
MESSAGES = {
    "absent": "No key is stored.",
    "valid": "The provider accepts this key.",
    "invalid": "The provider does not accept this key. Check that you copied all of it, or make a new one.",
    "no_credit": "This key's account has no credit left. Add credit with the provider, then check the key again.",
    "limit_reached": "This key has reached the spending limit set on it. Raise the limit with the provider, then check the key again.",
    "rate_limited": "The provider is limiting requests right now, so the key could not be checked. It is stored; check it again in a minute.",
    "unreachable": "The provider could not be reached, so the key could not be checked. It is stored; check it again later.",
}
_SAVED = "Your photos are saved."
_PAUSES = {
    "invalid": f"Paused: the provider no longer accepts your model key. Replace it in Settings, then resume. {_SAVED}",
    "no_credit": f"Paused: your model key's account ran out of credit. Add credit with the provider, then resume. {_SAVED}",
    "limit_reached": f"Paused: your model key reached the spending limit set on it. Raise the limit with the provider, then resume. {_SAVED}",
    "unavailable": f"Paused: your model key could not be read for this comic. Check it in Settings, then resume. {_SAVED}",
}
# What a five-view book has cost on the current models (25 Oct 2026 measurements, which Robert
# accepted). Used until an account has enough books of its own to go by.
MEASURED = {"low_usd": 0.97, "typical_usd": 1.40, "high_usd": 2.18}
ESTIMATE_FROM_OWN_AFTER = 1          # Robert, 12 Nov: a running average from the account's own key
ESTIMATE_OVER_LAST = 20


@dataclass(frozen=True)
class Check:
    """What the provider said about a key."""
    state: str
    limit_remaining: Optional[float] = None
    never_paid: bool = False


def _refusal(status: int, code: str, message: str, **facts) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **facts})


# --- the live check --------------------------------------------------------------------------------

def _number(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def probe(key: str, transport: Optional[httpx.BaseTransport] = None) -> Check:
    """Ask the provider about ``key``. Never raises, never logs the key."""
    try:
        with httpx.Client(timeout=PROBE_TIMEOUT_SECONDS, transport=transport) as client:
            answer = client.get(PROBE_URL, headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as exc:
        logger.info("own-key check could not reach the provider (%s)", type(exc).__name__)
        return Check("unreachable")
    try:
        body = answer.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    status = answer.status_code
    if status == 200:
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        remaining = _number(data.get("limit_remaining"))
        budget = data.get("effective_budget") if isinstance(data.get("effective_budget"), dict) else {}
        budget_left = _number(budget.get("remaining_usd"))
        if (remaining is not None and remaining <= 0) or (budget_left is not None and budget_left <= 0):
            return Check("limit_reached", remaining)
        return Check("valid", remaining, never_paid=bool(data.get("is_free_tier")))
    error = body.get("error") if isinstance(body.get("error"), dict) else {}
    metadata = error.get("metadata") if isinstance(error.get("metadata"), dict) else {}
    if status == 401:
        return Check("invalid")
    if status == 402:
        return Check("no_credit")
    if status == 403:
        return Check("limit_reached" if str(metadata.get("limit_source") or "").startswith("openrouter_") else "invalid")
    if status == 429:
        return Check("rate_limited")
    return Check("unreachable")


# --- the stored key --------------------------------------------------------------------------------

def _vault() -> Fernet:
    try:
        return Fernet(os.environ["PROVIDER_KEY_ENCRYPTION_KEY"].encode())
    except (KeyError, ValueError, TypeError):
        raise HTTPException(503, "Encrypted key storage is not configured") from None


def storage_available() -> bool:
    try:
        _vault()
        return True
    except HTTPException:
        return False


def _row(db: Session, user_id: str) -> Optional[ProviderCredential]:
    return db.get(ProviderCredential, (user_id, PROVIDER))


def stored_key(db: Session, user_id: str) -> Optional[str]:
    """The account's key in the clear, for sealing or checking. None when there is none to read."""
    row = _row(db, user_id)
    if row is None:
        return None
    try:
        return _vault().decrypt(row.ciphertext.encode()).decode()
    except (HTTPException, InvalidToken, ValueError):
        logger.error("a stored model key could not be decrypted for an account (storage key missing or changed)")
        return None


def _record(row: ProviderCredential, check: Check) -> None:
    row.state = check.state
    row.checked_at = datetime.now(timezone.utc)
    row.detail = {"limit_remaining": check.limit_remaining, "never_paid": check.never_paid}


def status(db: Session, user_id: str) -> dict:
    """What the account is told about its key. Never the key itself."""
    row = _row(db, user_id)
    if row is not None and row.state is None:
        # Stored before keys were checked (M2.10): check it once, now.
        key = stored_key(db, user_id)
        if key is not None:
            _record(row, probe(key))
            db.flush()
    state = (row.state or "unreachable") if row is not None else "absent"
    detail = (row.detail or {}) if row is not None else {}
    return {
        "storage_available": storage_available(), "configured": row is not None,
        "suffix": row.suffix if row is not None else None, "state": state, "message": MESSAGES[state],
        "checked_at": row.checked_at.isoformat() if row is not None and row.checked_at else None,
        "limit_remaining": detail.get("limit_remaining"), "never_paid": bool(detail.get("never_paid")),
        "usable": state in USABLE, "runtime_enabled": True,
    }


def save(db: Session, user_id: str, key: Any) -> dict:
    """Check a pasted key and store it. A key the provider rejects is not stored. Never commits."""
    cipher = _vault()
    if not isinstance(key, str) or not KEY_SHAPE.fullmatch(key):
        raise _refusal(422, "key_format", "That is not an OpenRouter API key. One starts with sk-or-v1- and is one line.")
    check = probe(key)
    if check.state == "invalid":
        raise _refusal(422, "key_invalid", MESSAGES["invalid"])
    row = _row(db, user_id)
    if row is None:
        row = ProviderCredential(user_id=user_id, provider=PROVIDER)
        db.add(row)
    row.ciphertext = cipher.encrypt(key.encode()).decode()
    row.suffix = key[-4:]
    row.updated_at = datetime.now(timezone.utc)
    _record(row, check)
    db.flush()
    return status(db, user_id)


def recheck(db: Session, user_id: str) -> dict:
    """Run the live check again on the stored key. Never commits."""
    row = _row(db, user_id)
    if row is None:
        raise _refusal(404, "key_absent", MESSAGES["absent"])
    key = stored_key(db, user_id)
    if key is None:
        raise HTTPException(503, "Encrypted key storage is not configured")
    _record(row, probe(key))
    db.flush()
    return status(db, user_id)


def remove(db: Session, user_id: str) -> dict:
    """Remove the stored key. Graded books are untouched; only new grading on it stops. Never commits."""
    row = _row(db, user_id)
    if row is not None:
        db.delete(row)
        db.flush()
    return status(db, user_id)


# --- whose key a book runs on ----------------------------------------------------------------------

def admission(db: Session, user_id: str, books: dict) -> str:
    """For an account with no included books left: ``own_key``, or a refusal that says what to do."""
    row = _row(db, user_id)
    state = (row.state or "unreachable") if row is not None else "absent"
    if state in USABLE:
        return OWN_KEY
    if state == "absent":
        raise _refusal(
            402, "hosted_books_used_up",
            f"Your included books are used. Add your own model key in Settings to keep grading. {_SAVED}",
            hosted_books=books, own_key=state)
    raise _refusal(
        402, f"own_key_{state}",
        f"Your included books are used, and your own model key cannot be used yet. {MESSAGES[state]} {_SAVED}",
        hosted_books=books, own_key=state)


def manifest_fields(billing_mode: Optional[str]) -> dict:
    """What a job's manifest says about its key. Nothing at all for a job on GradeCast's key."""
    return {"model_key": "own"} if billing_mode == OWN_KEY else {}


def seal_for_job(db: Session, job: CaptureJob) -> None:
    """Before a job is dispatched: put its owner's key where the worker can read it. Never raises.

    If it cannot be done the job is dispatched all the same and the worker pauses it, which the owner
    sees and can resume. It must never run on GradeCast's key instead.
    """
    if job.billing_mode != OWN_KEY:
        return
    try:
        key = stored_key(db, job.user_id)
    except Exception as exc:  # noqa: BLE001
        logger.error("own key could not be read for job %s (%s)", job.id, type(exc).__name__)
        return
    if key is not None:
        job_model_key.seal(job.id, key)


def pause_failure(kind: str) -> dict:
    """The failure a worker publishes when a job's own key fails. The owner can resume it."""
    kind = kind if kind in _PAUSES else "unavailable"
    return {"code": f"own_key_{kind}", "message": _PAUSES[kind], "retryable": True}


# --- cost ------------------------------------------------------------------------------------------

def _setting(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.getenv(name, str(default))))
    except ValueError:
        return default


def cost_estimate(db: Session, user_id: str) -> dict:
    """What a book is expected to cost on the account's own key.

    A running average of the account's own comics on its own key, from the first one (the last
    ``ESTIMATE_OVER_LAST``), with the cheapest and dearest of them as the range (Robert, 12 Nov: "average
    cost measurements will be different per user depending on model choices once we offer more models").
    Before the first one, our 25 Oct measurement, which three settings can change.
    """
    rows = (db.query(CaptureJob.model_usage)
            .filter(CaptureJob.user_id == user_id, CaptureJob.billing_mode == OWN_KEY, CaptureJob.state == "complete")
            .order_by(CaptureJob.created_at.desc()).limit(ESTIMATE_OVER_LAST).all())
    costs = sorted(float(usage["cost_usd"]) for (usage,) in rows
                   if isinstance(usage, dict) and usage.get("paid_by") == "you" and (usage.get("cost_usd") or 0) > 0)
    if len(costs) >= ESTIMATE_FROM_OWN_AFTER:
        return {"low_usd": round(costs[0], 2), "typical_usd": round(statistics.fmean(costs), 2),
                "high_usd": round(costs[-1], 2), "basis": "your_books", "books": len(costs)}
    return {"low_usd": _setting("OWN_KEY_COST_LOW_USD", MEASURED["low_usd"]),
            "typical_usd": _setting("OWN_KEY_COST_TYPICAL_USD", MEASURED["typical_usd"]),
            "high_usd": _setting("OWN_KEY_COST_HIGH_USD", MEASURED["high_usd"]), "basis": "measured", "books": 0}


def next_book(db: Session, user_id: str) -> dict:
    """Whose key the account's next book runs on: GradeCast's, the account's own, or nobody's yet."""
    from app.services import entitlements

    if not auth_strict_enabled() or user_id in operator_ids():
        return {"paid_by": "gradecast", "reason": None}
    entitlements.ensure_account(db, user_id)          # a new account gets its included books here
    if entitlements.hosted_books(db, user_id)["remaining"] > 0:
        return {"paid_by": "gradecast", "reason": None}
    row = _row(db, user_id)
    state = (row.state or "unreachable") if row is not None else "absent"
    if state in USABLE:
        return {"paid_by": "you", "reason": None}
    return {"paid_by": "nobody", "reason": f"own_key_{state}"}
