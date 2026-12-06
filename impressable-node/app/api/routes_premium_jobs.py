"""
Premium Jobs API — presign, finalize, and status endpoints.

DEPRECATED surface (wo20260822C): slot semantics no longer live here. The
canonical source of truth is app/config/slot_plans.json consumed through
app/core/slot_plans.py and served from /grading-pipeline (see
app/api/routes_slot_plans.py). This /premium/* router remains ONLY for
existing premium-jobs clients.

Compatibility contract:
  - Sessions created WITHOUT a declared slot_plan run an implicit default
    plan (legacy_premium_v1 for premium_grade mode, audit_single_v1 for
    audit_single mode) and keep returning LEGACY slot names
    (front_cover / back_cover / angled_front) in every response field via a
    canonical->legacy projection applied at serialization.
  - LEGACY_SLOT_ALIASES below is the single translation point between the
    vocabularies: incoming legacy names are aliased to canonical ViewSlot
    ids at the route boundary and sessions store canonical ids only.
  - Sessions created WITH a declared slot_plan return canonical names and
    reject mixed vocabulary.

REMOVAL CRITERIA: once no production consumer sends legacy names and every
live session declares a slot_plan, drop LEGACY_SLOT_ALIASES, the legacy
response projection, and this router in favor of the /grading-pipeline
surface (mobile/CLAUDE.md).

Flow:
  1. Frontend calls POST /premium/uploads/presign → gets per-slot presigned PUT URLs
  2. Frontend PUTs images directly to S3 (or dev proxy) using presigned URLs
  3. Frontend calls POST /premium/jobs/finalize → triggers VLM worker
  4. Frontend polls GET /jobs/{job_id} until status = FINAL_COMPLETE | FINAL_FAILED

Auth:
  Designed for Cognito (get_current_user).  Falls back to X-User-Id header
  in dev so the full flow can be exercised without auth configured.

S3 key convention:
  uploads/{user_id}/{job_id}/{comic_key}__{slot}__{timestamp}.jpg
  results/{user_id}/{job_id}/final_result.json
"""

import asyncio
import io
import json
import logging
import math
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    File,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from PIL import Image
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import get_current_user_optional
from app.core.auth_policy import (
    auth_required,
    dev_auth_fallbacks_allowed,
    x_user_id_allowed,
)
from app.core.database import get_db
from app.core.premium_read_model import project_premium_payload
from app.core.slot_plans import (
    SlotPlanNotFound,
    finalize_required_slots,
    get_slot_plan,
    plan_slot_ids,
)
from app.models.db_models import AuditSession, Scan
from app.services import job_store, s3_client
from app.services.postgres_collection_service import (
    get_postgres_collection_service,
)
from app.services.premium_vlm_worker import (
    load_uploaded_image_bytes,
    run_finalization_worker,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/premium", tags=["Premium Jobs"])

# ---------------------------------------------------------------------------
# Slot plans (wo20260822C) — slot semantics live in app/config/slot_plans.json
# ---------------------------------------------------------------------------

# DEPRECATED vocabulary map (wo20260822C): legacy premium-jobs slot names ->
# canonical ViewSlot ids. This is the SINGLE translation point between the
# vocabularies. Incoming legacy names are aliased to canonical ids at the
# route boundary; sessions store canonical ids only (no dual write). Responses
# for sessions WITHOUT a declared plan project canonical ids back through
# CANONICAL_TO_LEGACY so existing clients never see a new name.
# Removal criteria: no production consumer sends legacy names AND every live
# session declares a slot_plan — see the module header.
LEGACY_SLOT_ALIASES: Dict[str, str] = {
    "front_cover": "front_flat",
    "back_cover": "back_flat",
    "angled_front": "front_angled",
}
CANONICAL_TO_LEGACY: Dict[str, str] = {
    canonical: legacy for legacy, canonical in LEGACY_SLOT_ALIASES.items()
}

LEGACY_PREMIUM_SLOT_PLAN = "legacy_premium_v1"
AUDIT_SINGLE_SLOT_PLAN = "audit_single_v1"

PREMIUM_JOB_MODE = "premium_grade"
AUDIT_SINGLE_JOB_MODE = "audit_single"
VALID_JOB_MODES = {PREMIUM_JOB_MODE, AUDIT_SINGLE_JOB_MODE}
PIPELINE_ACTION_GRADING = "grading"
PIPELINE_ACTION_AUDITING = "auditing"
VALID_PIPELINE_ACTIONS = {PIPELINE_ACTION_GRADING, PIPELINE_ACTION_AUDITING}
MAX_DEV_UPLOAD_BYTES = 25 * 1024 * 1024

# ---------------------------------------------------------------------------
# Finalize auto-save hook (wo20260917A) — idempotent Collection + Scan upsert
# ---------------------------------------------------------------------------


def _is_grade_eligible_final_result(result: Optional[Dict]) -> bool:
    """Return True when a final result is a confirmed premium grade.

    The plan specifies ``grading_status == 'final'``. Pending-audit or
    provisional results are NOT auto-saved to the collection.
    """
    if not isinstance(result, dict):
        return False
    return (
        str(result.get("grading_status") or "").lower() == "final"
        and _final_result_grade(result) is not None
    )


def _final_result_grade(result: Dict) -> Optional[float]:
    """Extract a numeric grade from a final result payload."""
    raw = result.get("current_grade")
    if raw is None:
        raw = result.get("final_grade")
    if raw is None:
        raw = result.get("grade")
    if raw is None:
        return None
    try:
        value = float(raw)
        return value if math.isfinite(value) and 0.5 <= value <= 10 else None
    except (TypeError, ValueError):
        return None


def _final_result_confidence(result: Dict) -> Optional[float]:
    raw = result.get("grade_confidence")
    if raw is None:
        raw = result.get("confidence")
    if raw is None:
        return None
    try:
        value = float(raw)
        return value if math.isfinite(value) and 0 <= value <= 1 else None
    except (TypeError, ValueError):
        return None


def _final_result_title(job: Dict, result: Dict) -> str:
    """Resolve a display title for the collection row."""
    identity = result.get("identity") if isinstance(result, dict) else None
    if isinstance(identity, dict):
        series = identity.get("series_name") or identity.get("title")
        if series:
            return str(series)
    title = job.get("comic_title") or ""
    return title or "Unidentified comic"


def sync_finalized_grade_to_collection(job_id: str) -> Optional[str]:
    """Idempotent auto-save of a finalized premium grade to the collection.

    Called after a job reaches ``FINAL_COMPLETE``. Creates or updates a
    ``Collection`` row keyed on ``job_id`` (so a re-run updates in place
    instead of duplicating) and a ``Scan`` row referencing the job.

    Skipped for audit jobs (``pipeline_action == 'auditing'`` or
    ``job_mode == 'audit_single'``) and for non-final / pending-audit grades.

    Returns the collection item id on success, ``None`` when skipped or on
    failure (errors are logged and never propagated — finalize must not fail
    because the collection write failed).
    """
    try:
        job = job_store.get_job(job_id)
        if not job:
            logger.warning(
                "[auto-save] job_id=%s not found; skipping collection sync",
                job_id,
            )
            return None

        job_mode = job.get("job_mode") or PREMIUM_JOB_MODE
        pipeline_action = job.get("pipeline_action", _default_pipeline_action(job_mode))
        if (
            job_mode == AUDIT_SINGLE_JOB_MODE
            or pipeline_action == PIPELINE_ACTION_AUDITING
        ):
            logger.info(
                "[auto-save] job_id=%s is an audit job; skipping collection sync",
                job_id,
            )
            return None

        if job.get("status_final") != job_store.FinalStatus.FINAL_COMPLETE:
            logger.info(
                "[auto-save] job_id=%s not FINAL_COMPLETE; skipping collection sync",
                job_id,
            )
            return None

        user_id = job.get("user_id") or "anonymous"
        raw_result = s3_client.load_result(user_id, job_id)
        if not _is_grade_eligible_final_result(raw_result):
            logger.info(
                "[auto-save] job_id=%s final result not grade-eligible (grading_status != 'final'); skipping",
                job_id,
            )
            return None

        result = raw_result or {}
        title = _final_result_title(job, result)
        grade = _final_result_grade(result)
        confidence = _final_result_confidence(result)

        raw_identity = result.get("identity")
        identity = raw_identity if isinstance(raw_identity, dict) else {}
        issue_number = identity.get("issue_number") or job.get("issue_number") or None
        publisher = identity.get("publisher") or None
        year = identity.get("year") or None
        gcd_issue_id = identity.get("gcd_issue_id") or None

        collection_svc = get_postgres_collection_service()
        collection_item = collection_svc.upsert_by_job_id(
            user_id=user_id,
            job_id=job_id,
            title=title,
            issue_number=issue_number,
            publisher=publisher,
            year=year,
            gcd_issue_id=gcd_issue_id,
            grade=grade,
            grade_source="ai_premium",
            grading_state="premium",
            grade_confidence=confidence,
            extra_data={
                "premium_job_id": job_id,
                "pipeline_version": job.get("pipeline_version"),
            },
        )

        if collection_item is None:
            # The comic is in Recently deleted: finalize must not resurrect or rewrite it.
            logger.info(
                "[auto-save] job_id=%s maps to a comic in Recently deleted; skipping scan sync",
                job_id,
            )
            return None

        # Idempotent scan row: re-running finalize replaces the prior scan
        # only if the collection_item_id changed. We upsert by looking up an
        # existing scan for this job via extra_data on the scan — but the
        # canonical Scan table has no job_id column, so we persist a marker
        # image_url sentinel and dedupe by (user_id, image_url).
        from app.core.database import get_db_session

        sentinel = f"premium_job:{job_id}"
        with get_db_session() as db:
            # Serialize scan creation on the canonical collection row.
            from app.models.db_models import Collection
            db.query(Collection).filter(Collection.id == str(collection_item.id)).with_for_update().one()
            existing_scan = (
                db.query(Scan)
                .filter(Scan.user_id == user_id, Scan.image_url == sentinel)
                .first()
            )
            if existing_scan is None:
                scan = Scan(
                    user_id=user_id,
                    collection_item_id=str(collection_item.id),
                    image_url=sentinel,
                    view="front_flat",
                    grade_result=result,
                    grade_range=result.get("grade_range"),
                    confidence_score=confidence,
                    model_version=job.get("pipeline_version"),
                    mode="premium",
                )
                db.add(scan)
            else:
                existing_scan.collection_item_id = str(collection_item.id)
                existing_scan.grade_result = result
                existing_scan.grade_range = result.get("grade_range")
                existing_scan.confidence_score = confidence
                existing_scan.model_version = job.get("pipeline_version")
            db.commit()

        logger.info(
            "[auto-save] job_id=%s synced to collection_item_id=%s",
            job_id,
            collection_item.id,
        )
        return str(collection_item.id)
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "[auto-save] failed to sync job_id=%s to collection: %s",
            job_id,
            exc,
        )
        return None


# ---------------------------------------------------------------------------
# Auth shim: Cognito-ready but dev-friendly
# ---------------------------------------------------------------------------


def _resolve_user_id(
    user: Optional[dict],
    x_user_id: Optional[str],
) -> str:
    """
    Return the canonical user_id for the request.
    Priority: 1) JWT claim, 2) X-User-Id header (dev only), 3) anonymous dev user.
    """
    if user:
        user_id = user.get("sub") or user.get("user_id")
        if user_id:
            return str(user_id)

    if x_user_id and x_user_id_allowed():
        return x_user_id

    if dev_auth_fallbacks_allowed():
        return "anonymous"

    raise auth_required()


def _assert_job_owner(job: Dict, user_id: str) -> None:
    """Prevent cross-user premium job access once a job has an owner."""
    owner_id = str(job.get("user_id") or "")
    if owner_id and owner_id != user_id:
        raise HTTPException(status_code=404, detail="Job not found")


def _canonical_slot(slot: str) -> str:
    """Alias a legacy slot name to its canonical ViewSlot id (identity for
    canonical input). The single vocabulary entry point."""
    return LEGACY_SLOT_ALIASES.get(slot, slot)


def _default_slot_plan(job_mode: str) -> str:
    """Implicit plan for sessions created without a declared slot_plan."""
    return (
        AUDIT_SINGLE_SLOT_PLAN
        if job_mode == AUDIT_SINGLE_JOB_MODE
        else LEGACY_PREMIUM_SLOT_PLAN
    )


def _plan_slot_ids_or_400(plan_name: str) -> List[str]:
    try:
        return plan_slot_ids(plan_name)
    except SlotPlanNotFound:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "unknown_slot_plan",
                "message": f"Unknown slot plan {plan_name!r}.",
            },
        ) from None


def _resolve_slot_declaration(declared: Optional[str], current: Optional[str]) -> str:
    """Validate a client-declared plan against the session's existing one.

    Unknown name -> 400 unknown_slot_plan; different from the session's
    declared plan -> 409 conflict_slot_plan; same/first declaration -> the
    plan name.
    """
    if not declared:
        return current or ""
    try:
        get_slot_plan(declared)
    except SlotPlanNotFound:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "unknown_slot_plan",
                "message": f"Unknown slot plan {declared!r}.",
            },
        ) from None
    if current and current != declared:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "conflict_slot_plan",
                "message": (
                    f"Session already declares slot plan {current!r}; "
                    f"got {declared!r}."
                ),
                "declared": declared,
                "session": current,
            },
        )
    return declared


def _effective_slot_plan(job: Optional[Dict], job_mode: str) -> str:
    """The session's declared plan, or the mode's implicit default."""
    declared = (job or {}).get("slot_plan")
    return declared or _default_slot_plan(job_mode)


def _response_slot_name(slot: str, *, plan_declared: bool) -> str:
    """Project a canonical slot id into the response vocabulary.

    Sessions WITHOUT a declared plan keep returning legacy names so existing
    clients never see a new name; plan-declared sessions are new-contract and
    return canonical names.
    """
    if plan_declared:
        return slot
    return CANONICAL_TO_LEGACY.get(slot, slot)


def _project_image_keys(
    job: Optional[Dict], image_keys: Dict[str, str]
) -> Dict[str, str]:
    if not image_keys:
        return {}
    plan_declared = bool((job or {}).get("slot_plan"))
    if plan_declared:
        return dict(image_keys)
    return {
        CANONICAL_TO_LEGACY.get(slot, slot): key for slot, key in image_keys.items()
    }


def _validate_slots(
    slots: List[str], plan_name: str, *, enforce_canonical: bool = False
) -> List[str]:
    """Validate requested presign slots against a plan; returns canonical ids."""
    if not slots:
        raise HTTPException(
            status_code=400, detail="At least one upload slot is required"
        )

    allowed = set(_plan_slot_ids_or_400(plan_name))
    unknown: List[str] = []
    duplicates: List[str] = []
    canonical: List[str] = []
    for slot in slots:
        raw = str(slot)
        canon = _canonical_slot(raw)
        if enforce_canonical and canon != raw:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "mixed_slot_vocabulary",
                    "message": (
                        f"Slot {raw!r} uses the deprecated legacy vocabulary; "
                        f"plan-declared sessions must use canonical slot names."
                    ),
                    "slot": raw,
                    "canonical": canon,
                },
            )
        if canon not in allowed:
            unknown.append(raw)
            continue
        if canon in canonical:
            duplicates.append(canon)
            continue
        canonical.append(canon)

    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown slots: {unknown}. Valid: {_plan_slot_ids_or_400(plan_name)}",
        )
    if duplicates:
        raise HTTPException(
            status_code=400, detail=f"Duplicate slots: {sorted(set(duplicates))}"
        )

    return canonical


def _validate_job_mode(job_mode: str) -> str:
    clean = (job_mode or PREMIUM_JOB_MODE).strip()
    if clean not in VALID_JOB_MODES:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown premium job mode: {job_mode!r}. Valid: {sorted(VALID_JOB_MODES)}",
        )
    return clean


def _default_pipeline_action(job_mode: str) -> str:
    return (
        PIPELINE_ACTION_AUDITING
        if job_mode == AUDIT_SINGLE_JOB_MODE
        else PIPELINE_ACTION_GRADING
    )


def _validate_pipeline_action(pipeline_action: Optional[str], job_mode: str) -> str:
    clean = (pipeline_action or _default_pipeline_action(job_mode)).strip()
    if clean not in VALID_PIPELINE_ACTIONS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unknown pipeline action: {pipeline_action!r}. "
                f"Valid: {sorted(VALID_PIPELINE_ACTIONS)}"
            ),
        )
    if job_mode == AUDIT_SINGLE_JOB_MODE and clean != PIPELINE_ACTION_AUDITING:
        raise HTTPException(
            status_code=400,
            detail="audit_single jobs must use pipeline_action='auditing'",
        )
    return clean


def _validate_upload_key(key: str) -> str:
    clean = (key or "").strip()
    parts = clean.split("/")
    if (
        not clean.startswith("uploads/")
        or "\\" in clean
        or len(parts) < 4
        or any(part in {"", ".", ".."} for part in parts)
    ):
        raise HTTPException(
            status_code=400,
            detail="Invalid upload object key",
        )
    return clean


def _validate_finalize_image_keys(
    image_s3_keys: Dict[str, str],
    user_id: str,
    job_id: str,
    job_mode: str = PREMIUM_JOB_MODE,
    plan_name: Optional[str] = None,
    enforce_canonical: bool = False,
) -> Dict[str, str]:
    """Validate finalize slot keys against the session's effective slot plan.

    Returns a mapping keyed by CANONICAL slot ids (legacy names are aliased at
    this boundary; sessions store canonical ids only).
    """
    if not image_s3_keys:
        raise HTTPException(
            status_code=400,
            detail="No uploaded images were supplied for finalization",
        )

    mode = _validate_job_mode(job_mode)
    resolved_plan = plan_name or _default_slot_plan(mode)
    allowed_ids = _plan_slot_ids_or_400(resolved_plan)

    canonical: Dict[str, str] = {}
    collisions: List[str] = []
    for slot, key in image_s3_keys.items():
        raw = str(slot)
        canon = _canonical_slot(raw)
        if enforce_canonical and canon != raw:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "mixed_slot_vocabulary",
                    "message": (
                        f"Slot {raw!r} uses the deprecated legacy vocabulary; "
                        f"plan-declared sessions must use canonical slot names."
                    ),
                    "slot": raw,
                    "canonical": canon,
                },
            )
        if canon in canonical:
            collisions.append(canon)
        canonical[canon] = key
    if collisions:
        raise HTTPException(
            status_code=400,
            detail=f"Duplicate slots: {sorted(set(collisions))}",
        )

    slots = list(canonical)
    unknown = [slot for slot in slots if slot not in set(allowed_ids)]
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown slots: {unknown}. Valid: {allowed_ids}",
        )

    if mode == AUDIT_SINGLE_JOB_MODE:
        # audit_single keeps its exact-one-flat-cover cardinality rule; the
        # uploadable flat-cover set comes from the session's plan.
        if len(slots) != 1:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Single-cover audit finalization requires exactly one flat "
                    f"cover slot ({allowed_ids})."
                ),
            )
    else:
        required = finalize_required_slots(resolved_plan)
        missing = sorted(slot for slot in required if not canonical.get(slot))
        if missing:
            raise HTTPException(
                status_code=400,
                detail=f"Missing required cover image slots: {missing}",
            )

    expected_prefix = f"uploads/{user_id}/{job_id}/"
    validated: Dict[str, str] = {}
    for slot, key in canonical.items():
        clean = _validate_upload_key(key)
        if not clean.startswith(expected_prefix):
            raise HTTPException(
                status_code=400,
                detail=f"Upload key for slot {slot!r} does not belong to this job",
            )
        validated[slot] = clean
    return validated


def _content_type_for_upload_key(key: str) -> str:
    lower = key.lower()
    if lower.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if lower.endswith(".png"):
        return "image/png"
    if lower.endswith(".webp"):
        return "image/webp"
    if lower.endswith(".heic"):
        return "image/heic"
    if lower.endswith(".heif"):
        return "image/heif"
    return "application/octet-stream"


def _load_job_image_bytes(image_key: str) -> bytes:
    return load_uploaded_image_bytes(image_key)


def _validate_dev_upload_body(
    body: bytes,
    content_type: str,
    content_length: Optional[str],
) -> None:
    media_type = content_type.split(";", 1)[0].strip().lower()
    if content_length:
        try:
            declared_size = int(content_length)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="Invalid Content-Length header"
            ) from exc
        if declared_size > MAX_DEV_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413, detail="Image upload exceeds the 25 MB beta limit"
            )

    if not body:
        raise HTTPException(status_code=400, detail="Empty image upload")
    if len(body) > MAX_DEV_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413, detail="Image upload exceeds the 25 MB beta limit"
        )
    if not media_type.startswith("image/"):
        raise HTTPException(
            status_code=415, detail="Upload content type must be an image"
        )

    try:
        image = Image.open(io.BytesIO(body))
        image.verify()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="Invalid image payload") from exc


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class PresignRequest(BaseModel):
    """Request a batch of presigned PUT URLs for a job's image slots."""

    job_id: Optional[str] = Field(
        None,
        description="Existing job_id. If omitted a new UUID is generated.",
    )
    comic_title: str = Field(
        "", description="Comic series title (used in S3 key naming)"
    )
    issue_number: str = Field("", description="Issue number (used in S3 key naming)")
    slot_plan: Optional[str] = Field(
        None,
        description=(
            "Optional named capture plan (see /grading-pipeline/slot-plans). "
            "First declaration sets the job's plan; sessions without one run "
            "the implicit legacy default."
        ),
    )
    slots: Optional[List[str]] = Field(
        None,
        description=(
            "Slot names to presign (defaults to the full session plan; legacy "
            "names accepted and aliased for undeclared sessions)"
        ),
    )


class SlotPresignInfo(BaseModel):
    url: str
    s3_key: str
    method: str = "PUT"
    content_type: str = "image/jpeg"
    expires_in: int = s3_client.PRESIGN_EXPIRY_SECONDS


class PresignResponse(BaseModel):
    job_id: str
    presigned_urls: Dict[str, SlotPresignInfo]
    comic_key: str
    required_slots: Optional[List[str]] = None
    slot_plan: Optional[str] = None


class FinalizeRequest(BaseModel):
    """Trigger server-side finalization of a premium job."""

    job_id: str = Field(..., description="Job ID previously returned by /presign")
    comic_title: str = ""
    issue_number: str = ""
    image_s3_keys: Dict[str, str] = Field(
        default_factory=dict,
        description="Mapping of slot → S3 key for images already uploaded",
    )
    quality_acknowledgments: Dict[str, bool] = Field(
        default_factory=dict,
        description="Per-slot acknowledgment of upload-time moderate quality warnings",
    )
    local_summary: Optional[Dict] = Field(
        None,
        description="Optional on-device inference summary (stored but not used in server pipeline)",
    )
    job_mode: str = Field(
        PREMIUM_JOB_MODE,
        description="premium_grade for paired grading; audit_single for one-cover proposal generation",
    )
    slot_plan: Optional[str] = Field(
        None,
        description=(
            "Optional named capture plan (see /grading-pipeline/slot-plans). "
            "First declaration sets the job's plan; re-declaring the same plan "
            "is idempotent; a different one is a 409 conflict."
        ),
    )
    pipeline_action: Optional[str] = Field(
        None,
        description="grading computes grade/pressability; auditing detects defects/severities for review",
    )
    pipeline_version: Optional[str] = Field(
        None,
        description="Client pipeline label to persist on the job record",
    )


class FinalizeResponse(BaseModel):
    job_id: str
    status: str
    message: str = ""


class JobStatusResponse(BaseModel):
    job_id: str
    user_id: str
    status_final: str
    stage_final: str
    progress_final: int
    triage_stage: Optional[str] = None
    triage_candidates_total: Optional[int] = None
    triage_candidates_remaining: Optional[int] = None
    error: str
    comic_title: str
    issue_number: str
    image_s3_keys: Dict[str, str]
    result_s3_key: str
    grade_record_id: Optional[str] = None
    pipeline_version: str
    job_mode: str = PREMIUM_JOB_MODE
    pipeline_action: str = PIPELINE_ACTION_GRADING
    created_at: int
    updated_at: int
    # Populated when status_final == FINAL_COMPLETE
    final_result: Optional[Dict] = None


class JobImportSourceRef(BaseModel):
    relative_path: Optional[str] = None
    original_filename: Optional[str] = None
    sha256: Optional[str] = None
    size_bytes: Optional[int] = None
    mime_type: Optional[str] = None
    side: Optional[str] = None
    s3_key: Optional[str] = None


class JobImportHistoryEntry(BaseModel):
    job_id: str
    user_id: str
    status_final: str
    image_s3_keys: Dict[str, str]
    source_image_refs: Dict[str, JobImportSourceRef] = Field(default_factory=dict)
    pipeline_version: str
    job_mode: str = PREMIUM_JOB_MODE
    pipeline_action: str = PIPELINE_ACTION_GRADING
    created_at: int
    updated_at: int


class JobImportHistoryResponse(BaseModel):
    items: List[JobImportHistoryEntry]


class JobImportReadyResultsResponse(BaseModel):
    items: List[JobStatusResponse]


def _safe_json_dict(raw: Optional[str]) -> Dict[str, str]:
    try:
        loaded = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    if not isinstance(loaded, dict):
        return {}
    return {str(key): str(value) for key, value in loaded.items() if key and value}


def _safe_json_object(raw: Optional[str]) -> Dict[str, Any]:
    try:
        loaded = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _int_field(job: Dict, name: str) -> int:
    try:
        return int(job.get(name, "0") or "0")
    except (TypeError, ValueError):
        return 0


def _optional_nonnegative_int(value: object) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _is_audit_single_job(job: Dict) -> bool:
    job_mode = job.get("job_mode", PREMIUM_JOB_MODE)
    pipeline_version = job.get("pipeline_version", "")
    return job_mode == AUDIT_SINGLE_JOB_MODE or pipeline_version.startswith(
        "audit_single"
    )


def _is_full_grade_audit_job(job: Dict) -> bool:
    """Return whether a completed full-grade job may enter human QA."""
    return (
        job.get("job_mode") == PREMIUM_JOB_MODE
        and job.get("pipeline_action", "grading") == "grading"
        and job.get("status_final") == job_store.FinalStatus.FINAL_COMPLETE
    )


def _is_audit_import_candidate_job(job: Dict) -> bool:
    return _is_audit_single_job(job) or _is_full_grade_audit_job(job)


def _is_pending_full_grade_audit_result(job: Dict, result: Optional[Dict]) -> bool:
    """Fail closed unless a premium result explicitly requests full-book QA."""
    if _is_audit_single_job(job):
        return True
    if not _is_full_grade_audit_job(job) or not isinstance(result, dict):
        return False
    return (
        result.get("grade_scope") == "full_book"
        and result.get("grading_status") == "pending_audit"
    )


def _expected_audit_session_ids(job: Dict) -> set[str]:
    """Return the durable cover-session IDs required to consider a job audited."""
    job_id = str(job.get("job_id") or "").strip()
    if not job_id:
        return set()

    if _is_full_grade_audit_job(job):
        # wo20260822D fix: audit expectations must follow the job's DECLARED
        # plan, not the legacy default. A declared five-slot job is only
        # audited once every required slot in that plan has an audit session.
        views = finalize_required_slots(_effective_slot_plan(job, PREMIUM_JOB_MODE))
    elif _is_audit_single_job(job):
        image_keys = _safe_json_dict(job.get("image_s3_keys_json"))
        view = None
        # Plan-ordered flat covers; stored keys may use either vocabulary
        # (pre-migration records keep legacy names).
        for slot_id in plan_slot_ids(_effective_slot_plan(job, AUDIT_SINGLE_JOB_MODE)):
            legacy = CANONICAL_TO_LEGACY.get(slot_id, slot_id)
            if image_keys.get(slot_id) or image_keys.get(legacy):
                view = slot_id
                break
        views = {view} if view else set()
    else:
        return set()

    return {f"audit:{job_id}:{view}" for view in views}


def _load_audited_session_ids(db: Session, jobs: List[Dict]) -> set[str]:
    expected_ids = sorted(
        session_id for job in jobs for session_id in _expected_audit_session_ids(job)
    )
    if not expected_ids:
        return set()
    return {
        str(row[0])
        for row in db.query(AuditSession.audit_session_id)
        .filter(AuditSession.audit_session_id.in_(expected_ids))
        .all()
    }


def _local_dev_all_users_allowed(include_dev_all_users: bool) -> bool:
    return (
        include_dev_all_users and dev_auth_fallbacks_allowed() and x_user_id_allowed()
    )


def _assert_job_access(
    job: Dict,
    user_id: str,
    *,
    include_dev_all_users: bool = False,
) -> None:
    owner_id = str(job.get("user_id") or "")
    if not owner_id or owner_id == user_id:
        return
    if _local_dev_all_users_allowed(
        include_dev_all_users
    ) and _is_audit_import_candidate_job(job):
        return
    raise HTTPException(status_code=404, detail="Job not found")


def _optional_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_int(value: Any) -> Optional[int]:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _source_ref_from_raw(raw: Any) -> Optional[JobImportSourceRef]:
    if not isinstance(raw, dict):
        return None
    ref = JobImportSourceRef(
        relative_path=_optional_str(raw.get("relative_path")),
        original_filename=_optional_str(raw.get("original_filename")),
        sha256=_optional_str(raw.get("sha256")),
        size_bytes=_optional_int(raw.get("size_bytes")),
        mime_type=_optional_str(raw.get("mime_type")),
        side=_optional_str(raw.get("side")),
        s3_key=_optional_str(raw.get("s3_key")),
    )
    if not any(
        (
            ref.relative_path,
            ref.original_filename,
            ref.sha256,
            ref.s3_key,
        )
    ):
        return None
    return ref


def _job_source_image_refs(
    job: Dict, image_s3_keys: Dict[str, str]
) -> Dict[str, JobImportSourceRef]:
    local_summary = _safe_json_object(job.get("local_summary_json"))
    raw_refs = local_summary.get("cover_import_source_refs")
    refs: Dict[str, JobImportSourceRef] = {}
    if isinstance(raw_refs, dict):
        for slot, raw_ref in raw_refs.items():
            ref = _source_ref_from_raw(raw_ref)
            if not ref:
                continue
            slot_key = str(slot)
            if not ref.s3_key:
                ref.s3_key = image_s3_keys.get(slot_key)
            refs[slot_key] = ref

    if refs:
        return refs

    # Older audit-single runs predate browser-sent source refs. Their comic
    # title is derived from the source file stem, so expose it as a conservative
    # fallback to keep folder re-imports from replaying completed windows.
    title = _optional_str(job.get("comic_title"))
    if not title:
        return refs
    for slot, s3_key in image_s3_keys.items():
        refs[slot] = JobImportSourceRef(
            relative_path=title,
            original_filename=f"{title}.jpg",
            s3_key=s3_key,
        )
    return refs


def _job_import_history_entry(job: Dict) -> Optional[JobImportHistoryEntry]:
    # Retired jobs (blocked-state reconciliation) are hidden from the
    # default history listing.
    if job.get("retired"):
        return None
    image_s3_keys_raw = _safe_json_dict(job.get("image_s3_keys_json"))
    if not image_s3_keys_raw:
        return None

    # Legacy (undeclared-plan) sessions keep legacy slot names in every
    # response field, including import history and source refs.
    image_s3_keys = _project_image_keys(job, image_s3_keys_raw)

    job_mode = job.get("job_mode", PREMIUM_JOB_MODE)
    pipeline_version = job.get("pipeline_version", "")
    if job_mode not in {AUDIT_SINGLE_JOB_MODE, PREMIUM_JOB_MODE}:
        return None

    source_refs = _job_source_image_refs(job, image_s3_keys_raw)
    if source_refs and not job.get("slot_plan"):
        source_refs = {
            CANONICAL_TO_LEGACY.get(slot, slot): ref
            for slot, ref in source_refs.items()
        }

    return JobImportHistoryEntry(
        job_id=job.get("job_id", ""),
        user_id=job.get("user_id", ""),
        status_final=job.get("status_final", ""),
        image_s3_keys=image_s3_keys,
        source_image_refs=source_refs,
        pipeline_version=pipeline_version,
        job_mode=job_mode,
        pipeline_action=job.get(
            "pipeline_action",
            _default_pipeline_action(job_mode),
        ),
        created_at=_int_field(job, "created_at"),
        updated_at=_int_field(job, "updated_at"),
    )


def _job_status_response(
    job: Dict,
    user_id: str,
    raw_result: Optional[Dict] = None,
) -> JobStatusResponse:
    final_result = None
    job_id = job.get("job_id", "")
    if job.get("status_final") == job_store.FinalStatus.FINAL_COMPLETE:
        if raw_result is None:
            raw_result = s3_client.load_result(job.get("user_id", user_id), job_id)
        final_result = project_premium_payload(raw_result)

    return JobStatusResponse(
        job_id=job_id,
        user_id=job.get("user_id", ""),
        status_final=job.get("status_final", ""),
        stage_final=job.get("stage_final", ""),
        progress_final=int(job.get("progress_final", "0") or "0"),
        triage_stage=job.get("triage_stage") or None,
        triage_candidates_total=_optional_nonnegative_int(job.get("triage_candidates_total")),
        triage_candidates_remaining=_optional_nonnegative_int(job.get("triage_candidates_remaining")),
        error=job.get("error", ""),
        comic_title=job.get("comic_title", ""),
        issue_number=job.get("issue_number", ""),
        image_s3_keys=_project_image_keys(
            job, _safe_json_dict(job.get("image_s3_keys_json"))
        ),
        result_s3_key=job.get("result_s3_key", ""),
        grade_record_id=job.get("grade_record_id") or None,
        pipeline_version=job.get("pipeline_version", ""),
        job_mode=job.get("job_mode", PREMIUM_JOB_MODE),
        pipeline_action=job.get(
            "pipeline_action",
            _default_pipeline_action(job.get("job_mode", PREMIUM_JOB_MODE)),
        ),
        created_at=_int_field(job, "created_at"),
        updated_at=_int_field(job, "updated_at"),
        final_result=final_result,
    )


# ---------------------------------------------------------------------------
# POST /premium/uploads/presign
# ---------------------------------------------------------------------------


@router.post(
    "/uploads/presign",
    response_model=PresignResponse,
    response_model_exclude_none=True,
    summary="Generate presigned PUT URLs for direct S3 image upload",
)
async def presign_uploads(
    body: PresignRequest,
    user: Optional[dict] = Depends(get_current_user_optional),
    x_user_id: Optional[str] = Header(None, alias="X-User-Id"),
) -> PresignResponse:
    """
    Returns one presigned S3 PUT URL per requested slot.

    The client should PUT each captured image directly to its URL.
    Falls back to a local dev-proxy URL when S3 is not configured.
    """
    user_id = _resolve_user_id(user, x_user_id)
    job_id = (body.job_id or "").strip() or str(uuid.uuid4())

    # Plan resolution: an explicit declaration wins (validated against any
    # existing declaration); otherwise the session keeps whatever it already
    # declares; otherwise it runs the implicit legacy default.
    existing = job_store.get_job(job_id)
    current_plan = (existing or {}).get("slot_plan")
    declared_plan = _resolve_slot_declaration(body.slot_plan, current_plan) or None
    plan_name = declared_plan or current_plan or _default_slot_plan(PREMIUM_JOB_MODE)
    plan_declared = bool(declared_plan or current_plan)

    requested_slots = (
        body.slots if body.slots is not None else _plan_slot_ids_or_400(plan_name)
    )
    slots = _validate_slots(
        requested_slots,
        plan_name,
        enforce_canonical=plan_declared,
    )

    comic_key = s3_client.build_comic_key(body.comic_title, body.issue_number)
    ts = int(time.time())

    # Create or refresh job record
    if existing:
        _assert_job_owner(existing, user_id)
        refresh: Dict[str, str] = {
            "comic_title": body.comic_title,
            "issue_number": body.issue_number,
        }
        if declared_plan:
            refresh["slot_plan"] = declared_plan
        job_store.update_job(job_id, **refresh)
    else:
        job_store.create_job(
            job_id=job_id,
            user_id=user_id,
            comic_title=body.comic_title,
            issue_number=body.issue_number,
            slots=slots,
        )
        if declared_plan:
            job_store.update_job(job_id, slot_plan=declared_plan)

    # Generate presigned URLs. Undeclared (legacy) sessions keep LEGACY slot
    # names in both the mapping keys and the S3 keys so byte-level client
    # behavior is unchanged; storage stays canonical via aliasing at finalize.
    presigned: Dict[str, SlotPresignInfo] = {}
    for slot in slots:
        response_name = _response_slot_name(slot, plan_declared=plan_declared)
        key = s3_client.build_image_s3_key(
            user_id, job_id, comic_key, response_name, ts
        )
        url = s3_client.presign_put(key)
        presigned[response_name] = SlotPresignInfo(url=url, s3_key=key)

    return PresignResponse(
        job_id=job_id,
        presigned_urls=presigned,
        comic_key=comic_key,
        required_slots=[
            _response_slot_name(slot, plan_declared=plan_declared)
            for slot in _plan_slot_ids_or_400(plan_name)
        ],
        slot_plan=(declared_plan or current_plan),
    )


# ---------------------------------------------------------------------------
# POST /premium/jobs/finalize
# ---------------------------------------------------------------------------


@router.post(
    "/jobs/finalize",
    response_model=FinalizeResponse,
    summary="Trigger server-side VLM finalization for a job",
)
async def finalize_job(
    body: FinalizeRequest,
    background_tasks: BackgroundTasks,
    user: Optional[dict] = Depends(get_current_user_optional),
    x_user_id: Optional[str] = Header(None, alias="X-User-Id"),
) -> FinalizeResponse:
    """
    Accepts the set of S3 keys (images already uploaded) and kicks off
    the VLM finalization worker as a background task.

    The client should poll GET /jobs/{job_id} for progress.
    """
    user_id = _resolve_user_id(user, x_user_id)
    job_id = body.job_id
    job_mode = _validate_job_mode(body.job_mode)
    pipeline_action = _validate_pipeline_action(body.pipeline_action, job_mode)

    # Plan declaration (wo20260822C): first declaration sets the session's
    # plan; same-plan re-declaration is idempotent; a different one conflicts.
    existing = job_store.get_job(job_id)
    current_plan = (existing or {}).get("slot_plan")
    declared_plan = _resolve_slot_declaration(body.slot_plan, current_plan) or None
    if (
        declared_plan
        and job_mode == AUDIT_SINGLE_JOB_MODE
        and declared_plan != AUDIT_SINGLE_SLOT_PLAN
    ):
        raise HTTPException(
            status_code=400,
            detail="audit_single jobs require slot_plan='audit_single_v1'",
        )

    image_s3_keys = _validate_finalize_image_keys(
        body.image_s3_keys,
        user_id,
        job_id,
        job_mode=job_mode,
        plan_name=(declared_plan or current_plan),
        enforce_canonical=bool(declared_plan or current_plan),
    )

    if existing:
        _assert_job_owner(existing, user_id)
    else:
        # Create a new record if client skipped presign (e.g. S3 keys already known)
        job_store.create_job(
            job_id=job_id,
            user_id=user_id,
            comic_title=body.comic_title,
            issue_number=body.issue_number,
        )
    if declared_plan:
        job_store.update_job(job_id, slot_plan=declared_plan)

    # Record S3 keys
    for slot, key in image_s3_keys.items():
        job_store.set_image_s3_key(job_id, slot, key)

    # Store optional local summary for audit / future hybrid use
    if body.local_summary:
        job_store.update_job(
            job_id,
            local_summary_json=json.dumps(body.local_summary)[:4096],
        )

    update_fields = {
        "job_mode": job_mode,
        "pipeline_action": pipeline_action,
        "user_id": user_id,
        "upload_quality_acknowledgments_json": json.dumps(
            {
                str(slot): bool(acknowledged)
                for slot, acknowledged in body.quality_acknowledgments.items()
            },
            sort_keys=True,
        ),
    }
    if body.pipeline_version:
        update_fields["pipeline_version"] = body.pipeline_version
    job_store.update_job(job_id, **update_fields)

    # Check if already completed / running (idempotent)
    current_status = (job_store.get_job(job_id) or {}).get("status_final", "")
    if current_status in job_store.TERMINAL_STATUSES:
        return FinalizeResponse(
            job_id=job_id,
            status=current_status,
            message="Job already in terminal state — use GET /jobs/{job_id} for results.",
        )
    if current_status == job_store.FinalStatus.FINAL_RUNNING:
        return FinalizeResponse(
            job_id=job_id,
            status=current_status,
            message="Job is already running.",
        )

    # Mark as submitted and dispatch finalization work.
    job_store.update_job(
        job_id,
        status_final=job_store.FinalStatus.SYNC_SUBMITTED,
        stage_final="queued",
        progress_final="0",
    )
    if job_store.queue_mode() == "redis":
        job_store.enqueue_finalization_job(job_id, user_id)
        message = f"Job queued for {pipeline_action}."
    else:
        background_tasks.add_task(run_finalization_worker, job_id, user_id)
        message = f"Job queued for {pipeline_action} in the API background task runner."

    return FinalizeResponse(
        job_id=job_id,
        status=job_store.FinalStatus.SYNC_SUBMITTED,
        message=message,
    )


# ---------------------------------------------------------------------------
# GET /premium/jobs/import-history
# ---------------------------------------------------------------------------


@router.get(
    "/jobs/import-history",
    response_model=JobImportHistoryResponse,
    summary="List uploaded cover-import images used for duplicate checks",
)
async def get_job_import_history(
    limit: int = Query(1000, ge=1, le=5000),
    include_dev_all_users: bool = Query(False),
    user: Optional[dict] = Depends(get_current_user_optional),
    x_user_id: Optional[str] = Header(None, alias="X-User-Id"),
) -> JobImportHistoryResponse:
    """
    Return audit-single and paired premium upload keys already seen by the job store.

    The PWA uses these S3 keys as durable skip history for bulk imports. In
    development only, include_dev_all_users can bridge local dev-user-id churn
    between rebuilds; production auth policy keeps the list owner scoped.
    """
    user_id = _resolve_user_id(user, x_user_id)
    include_all_local_dev_history = _local_dev_all_users_allowed(include_dev_all_users)

    if include_all_local_dev_history:
        jobs = job_store.list_recent_jobs(limit=5000)
    else:
        job_ids = job_store.list_user_jobs(user_id, limit=5000)
        jobs = []
        for job_id in job_ids:
            job = job_store.get_job(job_id)
            if not job:
                continue
            _assert_job_owner(job, user_id)
            jobs.append(job)

    entries = [
        entry for job in jobs if (entry := _job_import_history_entry(job)) is not None
    ]
    entries.sort(key=lambda entry: (entry.created_at, entry.updated_at), reverse=True)
    return JobImportHistoryResponse(items=entries[:limit])


# ---------------------------------------------------------------------------
# GET /premium/jobs/import-ready-results
# ---------------------------------------------------------------------------


@router.get(
    "/jobs/import-ready-results",
    response_model=JobImportReadyResultsResponse,
    summary="List completed audit-ready jobs with projected final results",
)
async def get_job_import_ready_results(
    limit: int = Query(10, ge=1, le=100),
    include_dev_all_users: bool = Query(False),
    exclude_audited: bool = Query(True),
    user: Optional[dict] = Depends(get_current_user_optional),
    x_user_id: Optional[str] = Header(None, alias="X-User-Id"),
    db: Session = Depends(get_db),
) -> JobImportReadyResultsResponse:
    """
    Return completed audit-single jobs and full-grade results awaiting human QA.

    This endpoint powers local audit recovery when the browser no longer has
    IndexedDB `premiumJobs` rows. Cross-dev-user reads are allowed only under the
    same local development fallback gate used by import history.
    """
    user_id = _resolve_user_id(user, x_user_id)
    include_all_local_dev_history = _local_dev_all_users_allowed(include_dev_all_users)

    if include_all_local_dev_history:
        jobs = job_store.list_recent_jobs(
            limit=5000,
            status_final=job_store.FinalStatus.FINAL_COMPLETE,
        )
    else:
        job_ids = job_store.list_user_jobs(user_id, limit=5000)
        jobs = []
        for job_id in job_ids:
            job = job_store.get_job(job_id)
            if not job:
                continue
            _assert_job_owner(job, user_id)
            jobs.append(job)

    ready_jobs = [
        job
        for job in jobs
        if job.get("status_final") == job_store.FinalStatus.FINAL_COMPLETE
        and _is_audit_import_candidate_job(job)
        and _safe_json_dict(job.get("image_s3_keys_json"))
    ]
    ready_jobs.sort(
        key=lambda job: (_int_field(job, "created_at"), _int_field(job, "updated_at")),
        reverse=True,
    )

    if exclude_audited and ready_jobs:
        audited_session_ids = _load_audited_session_ids(db, ready_jobs)
        ready_jobs = [
            job
            for job in ready_jobs
            if not (expected_ids := _expected_audit_session_ids(job))
            or not expected_ids.issubset(audited_session_ids)
        ]

    items: List[JobStatusResponse] = []
    for job in ready_jobs:
        if len(items) >= limit:
            break
        try:
            raw_result = s3_client.load_result(
                job.get("user_id", user_id),
                str(job.get("job_id") or ""),
            )
            if not _is_pending_full_grade_audit_result(job, raw_result):
                continue
            response = _job_status_response(job, user_id, raw_result=raw_result)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Skipping import-ready job=%s because final result could not load: %s",
                job.get("job_id", ""),
                exc,
            )
            continue
        if response.final_result:
            items.append(response)

    return JobImportReadyResultsResponse(items=items)


# ---------------------------------------------------------------------------
# GET /jobs/{job_id}
# ---------------------------------------------------------------------------


@router.get(
    "/jobs/{job_id}",
    response_model=JobStatusResponse,
    summary="Poll premium job status and results",
)
async def get_job_status(
    job_id: str,
    user: Optional[dict] = Depends(get_current_user_optional),
    x_user_id: Optional[str] = Header(None, alias="X-User-Id"),
) -> JobStatusResponse:
    """
    Returns current job state and, when complete, the canonical read-model
    projection derived from the stored final_result payload.
    Poll every 1–2 seconds until status_final is FINAL_COMPLETE or FINAL_FAILED.
    """
    user_id = _resolve_user_id(user, x_user_id)
    job = job_store.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id!r} not found")
    _assert_job_owner(job, user_id)

    return _job_status_response(job, user_id)


@router.post("/jobs/{job_id}/collection", summary="Retry saving a finalized grade to collection")
def save_job_to_collection(
    job_id: str,
    user: Optional[dict] = Depends(get_current_user_optional),
    x_user_id: Optional[str] = Header(None, alias="X-User-Id"),
):
    user_id = _resolve_user_id(user, x_user_id)
    job = job_store.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    _assert_job_owner(job, user_id)
    if (job.get("status_final") != job_store.FinalStatus.FINAL_COMPLETE
            or job.get("job_mode") == AUDIT_SINGLE_JOB_MODE
            or job.get("pipeline_action") == PIPELINE_ACTION_AUDITING):
        raise HTTPException(status_code=409, detail="A final premium grade is required")
    try:
        result = s3_client.load_result(user_id, job_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Collection retry could not load job_id=%s: %s", job_id, exc)
        raise HTTPException(
            status_code=503,
            detail="Final result is temporarily unavailable; retry is safe",
        ) from exc
    if not _is_grade_eligible_final_result(result):
        raise HTTPException(status_code=409, detail="A final premium grade is required")
    item_id = sync_finalized_grade_to_collection(job_id)
    if item_id is None:
        raise HTTPException(status_code=503, detail="Collection save failed; retry is safe")
    return {"collection_item_id": item_id, "user_id": user_id}


@router.get(
    "/jobs/{job_id}/images/{slot}",
    summary="Fetch an uploaded premium job image slot",
)
async def get_job_image(
    job_id: str,
    slot: str,
    include_dev_all_users: bool = Query(False),
    user: Optional[dict] = Depends(get_current_user_optional),
    x_user_id: Optional[str] = Header(None, alias="X-User-Id"),
) -> Response:
    """Return uploaded cover bytes for audit display fallbacks."""
    user_id = _resolve_user_id(user, x_user_id)
    job = job_store.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job {job_id!r} not found")
    _assert_job_access(job, user_id, include_dev_all_users=include_dev_all_users)

    # Slot membership is plan-driven; legacy and canonical slot names are both
    # accepted (aliased) so pre-migration clients and records keep working.
    job_mode = job.get("job_mode") or PREMIUM_JOB_MODE
    canonical_slot = _canonical_slot(slot)
    allowed_slots = _plan_slot_ids_or_400(_effective_slot_plan(job, job_mode))
    if canonical_slot not in allowed_slots:
        raise HTTPException(status_code=400, detail=f"Unknown slot: {slot}")

    image_keys = json.loads(job.get("image_s3_keys_json") or "{}")
    image_key = (
        image_keys.get(canonical_slot)
        or image_keys.get(slot)
        or image_keys.get(CANONICAL_TO_LEGACY.get(canonical_slot, ""))
    )
    if not image_key:
        raise HTTPException(
            status_code=404, detail=f"No uploaded image for slot {slot!r}"
        )

    try:
        data = await asyncio.to_thread(_load_job_image_bytes, image_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to load image for job=%s slot=%s: %s", job_id, slot, exc)
        raise HTTPException(status_code=404, detail="Uploaded image not found") from exc

    return Response(content=data, media_type=_content_type_for_upload_key(image_key))


@router.get(
    "/uploads/object/{full_path:path}",
    include_in_schema=False,
    summary="Fetch an uploaded image object by validated key",
)
async def get_uploaded_object(
    full_path: str,
    user: Optional[dict] = Depends(get_current_user_optional),
    x_user_id: Optional[str] = Header(None, alias="X-User-Id"),
) -> Response:
    """
    Return uploaded cover bytes by object key.

    This is a local-resilience fallback for browser audit hydration: the PWA
    persists each uploaded object's key on the cover blob record, while the
    dev job store may be in-memory and lost across backend restarts.
    """
    user_id = _resolve_user_id(user, x_user_id)
    image_key = _validate_upload_key(full_path)
    expected_prefix = f"uploads/{user_id}/"
    if not image_key.startswith(expected_prefix):
        raise HTTPException(status_code=404, detail="Uploaded image not found")

    try:
        data = await asyncio.to_thread(_load_job_image_bytes, image_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to load uploaded object %s: %s", image_key, exc)
        raise HTTPException(status_code=404, detail="Uploaded image not found") from exc

    return Response(content=data, media_type=_content_type_for_upload_key(image_key))


# ---------------------------------------------------------------------------
# Dev-only: local PUT proxy (used when S3 is not configured)
# ---------------------------------------------------------------------------

_DEV_UPLOAD_DIR = Path(
    __import__("os").getenv(
        "PREMIUM_UPLOAD_DIR",
        str(Path(__file__).resolve().parents[2] / "data" / "premium_uploads"),
    )
)


@router.put(
    "/dev-upload/{full_path:path}",
    include_in_schema=False,  # hide from OpenAPI docs
    summary="Dev S3 proxy — receives PUT requests from presigned stub URLs",
)
async def dev_upload_proxy(full_path: str, request: Request) -> Response:
    """
    Receives raw image data for the local-dev presigned URL proxy.
    When RustFS/S3 is configured, this writes to the object store; otherwise it
    falls back to local disk so development can still exercise the flow.
    """
    full_path = _validate_upload_key(full_path)
    content_type = request.headers.get("content-type") or "application/octet-stream"
    content_length = request.headers.get("content-length")
    body = await request.body()
    _validate_dev_upload_body(body, content_type, content_length)

    if s3_client.S3_BUCKET:
        try:
            s3_client.put_bytes(full_path, body, content_type=content_type)
            logger.info(
                "[upload-proxy] wrote %d bytes to s3://%s/%s",
                len(body),
                s3_client.S3_BUCKET,
                full_path,
            )
            return Response(status_code=200)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[upload-proxy] object-store write failed; falling back to disk: %s",
                exc,
            )

    dest = _DEV_UPLOAD_DIR / full_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(body)
    logger.info("[dev-proxy] wrote %d bytes to %s", len(body), dest)
    return Response(status_code=200)
