"""
Legacy Premium Grading API endpoints.

Provides the 5-image premium grading workflow:
  1. Upload individual view images
  2. Check session status (which views are uploaded)
  3. Submit premium grading job
  4. Poll job status / get results

These route handlers are mounted under both /grading-pipeline (canonical) and
/premium-grading (legacy compatibility) in app.main.
Does NOT modify any existing training or quick-grade code.
"""

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from typing import List, Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.auth_policy import require_session_grading_api
from app.core.database import get_db
from app.core.limiter import limiter
from app.core.permissions import require_feature
from app.core.premium_read_model import project_premium_payload
from app.models.feature_flags import Feature
from app.models.premium import (
    FeedbackRequest,
    FeedbackResponse,
    GradeRecordDetailResponse,
    GradeRecordResponse,
    PremiumGradeResult,
    PremiumJobStatus,
    PremiumSessionStatus,
    ViewSlot,
    ViewUploadStatus,
)
from app.services.harness_pipeline import harness_pipeline as premium_pipeline
from app.services.upload_quality_gate import quality_gate_error_detail

router = APIRouter(tags=["Premium Grading"])


def _actor_user_id(user: dict) -> str:
    return str(user.get("sub") or user.get("user_id") or "")


def _session_owner_id(session: dict) -> str:
    return str(session.get("user_id") or "")


def _assert_session_owner(session: dict, user: dict) -> None:
    owner = _session_owner_id(session)
    actor = _actor_user_id(user)
    if not owner or not actor or owner != actor:
        raise HTTPException(status_code=404, detail="Session not found")


def _require_owned_session(comic_id: str, user: dict) -> dict:
    session = premium_pipeline.get_session_if_exists(comic_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    _assert_session_owner(session, user)
    return session


def _require_owned_job(job_id: str, user: dict) -> dict:
    job = premium_pipeline.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    owner = str(job.get("user_id") or "")
    actor = _actor_user_id(user)
    if not owner or not actor or owner != actor:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


# ---------------------------------------------------------------------------
# View Upload
# ---------------------------------------------------------------------------


@router.post(
    "/upload",
    response_model=ViewUploadStatus,
    summary="Upload a view image for premium grading",
)
@limiter.limit("10/minute")
@require_feature(Feature.GRADE_FULL)  # Pro tier required
async def upload_premium_view(
    request: Request,
    user: dict = Depends(get_current_user),
    file: UploadFile = File(...),
    comic_id: str = Form(...),
    view: ViewSlot = Form(...),
    # wo20260822A: optional named slot-plan declaration. Absent = legacy
    # behavior (no plan validation). Present: locks/validates per plan rules.
    slot_plan: Optional[str] = Form(None),
    # Comic identity fields (used by Stage 3 clean cover diff)
    series_name: Optional[str] = Form(None),
    issue_number: Optional[str] = Form(None),
    publisher: Optional[str] = Form(None),
    year: Optional[int] = Form(None),
    quality_acknowledged: bool = Form(False),
):
    """
    Upload a single view image for premium grading.

    Views:
    - **front_flat** (required): Front cover, flat, square-on
    - **back_flat** (required): Back cover, flat, square-on
    - **front_angled** (optional): Front cover at ~30° angle
    - **back_angled** (optional): Back cover at ~30° angle
    - **centerfold** (optional): Centerfold/staple area

    Comic identity (optional, enables clean cover comparison):
    - **series_name**: Comic series title (e.g., "Action Comics")
    - **issue_number**: Issue number (e.g., "232")
    - **publisher**: Publisher name (e.g., "DC")
    - **year**: Publication year (e.g., 1957)

    Requirements:
    - Image format: JPEG or PNG
    - Minimum resolution: 800px on long side
    - Maximum file size: 20 MB
    - Images will be resized to 1200px long side
    """
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="File must be an image")

    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Empty file")

    require_session_grading_api()

    # wo20260822B external-audit fix + wo20260822F ordering fix: record the
    # uploading user as session owner for switch-plan authorization BEFORE
    # any metadata write. get_or_create_session is first-creator-wins, so it
    # must run ahead of set_submission_identity (which is now mutate-only
    # and would otherwise create the ownerless record first). Foreign
    # callers may not mutate an existing owned session.
    resolved_user_id = user.get("sub") or user.get("user_id")
    existing = premium_pipeline.get_session_if_exists(comic_id)
    if existing is not None:
        _assert_session_owner(existing, user)
    session = premium_pipeline.get_or_create_session(comic_id, user_id=resolved_user_id)

    # Store comic identity metadata in session (for Stage 3 diff)
    if series_name or issue_number or publisher or year:
        premium_pipeline.set_submission_identity(
            comic_id,
            series_name=series_name,
            issue_number=issue_number,
            publisher=publisher,
            year=year,
            source="user_submitted",
        )

    # wo20260822A: slot-plan declaration + validation (before any processing).
    # Absent declaration = legacy behavior, zero plan checks.
    from app.core.slot_plans import SlotPlanNotFound
    from app.services.premium_pipeline import SlotPlanConflict

    if slot_plan:
        try:
            premium_pipeline.declare_slot_plan(session, slot_plan)
        except SlotPlanNotFound:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "unknown_slot_plan",
                    "message": f"Unknown slot plan '{slot_plan}'.",
                },
            )
        except SlotPlanConflict as conflict:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "conflict_slot_plan",
                    "message": str(conflict),
                    "declared": conflict.declared,
                    "session": conflict.session,
                },
            )
    # wo20260822D fix: validate against the session's DECLARED plan on every
    # upload, not only when the form re-sends slot_plan. Omitting the field
    # no longer bypasses out-of-plan rejection.
    plan_error = premium_pipeline.validate_upload_against_plan(session, view.value)
    if plan_error:
        raise HTTPException(status_code=422, detail=plan_error)

    result = await premium_pipeline.upload_view(
        comic_id=comic_id,
        view=view,
        file_bytes=file_bytes,
        filename=file.filename or "unknown.jpg",
        quality_acknowledged=quality_acknowledged,
        quality_acknowledgment_source="premium_upload_warning",
    )

    if not result.uploaded and result.validation_errors:
        if result.quality_gate and not result.quality_gate.allowed:
            raise HTTPException(
                status_code=(422 if result.quality_gate.verdict == "block" else 409),
                detail=quality_gate_error_detail(
                    result.quality_gate,
                    view=view.value,
                ),
            )
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Image validation failed",
                "errors": result.validation_errors,
            },
        )

    return result


# ---------------------------------------------------------------------------
# Session Status
# ---------------------------------------------------------------------------


@router.get(
    "/session/{comic_id}",
    response_model=PremiumSessionStatus,
    summary="Get premium grading session status",
)
async def get_session_status(
    comic_id: str,
    user: dict = Depends(get_current_user),
):
    """
    Check which views have been uploaded and whether the comic
    is ready for premium grading.

    `ready_to_grade` is True when every slot required by the session's
    declared (or legacy default) slot plan is uploaded. For undeclared
    sessions the legacy default is front_flat + back_flat.
    """
    require_session_grading_api()
    session = premium_pipeline.get_session_if_exists(comic_id)
    if session is None:
        return premium_pipeline.get_session_status(comic_id)
    _assert_session_owner(session, user)
    return premium_pipeline.get_session_status(comic_id)


# ---------------------------------------------------------------------------
# Submit Grading Job
# ---------------------------------------------------------------------------


@router.post(
    "/grade",
    response_model=PremiumJobStatus,
    summary="Submit a premium grading job",
)
@limiter.limit("3/minute")
@require_feature(Feature.GRADE_FULL)
async def submit_premium_grade(
    request: Request,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
    comic_id: str = Form(...),
    # Comic identity (can also be set at upload time)
    series_name: Optional[str] = Form(None),
    issue_number: Optional[str] = Form(None),
    publisher: Optional[str] = Form(None),
    year: Optional[int] = Form(None),
):
    """
    Submit a premium grading job for asynchronous processing.

    Requires every view required by the session's declared (or legacy
    default) slot plan to be uploaded.
    Returns a job_id that can be polled for results.

    Comic identity fields enable the clean cover diff stage (Stage 3).
    If already provided at upload time, they don't need to be repeated here.
    """
    require_session_grading_api()
    # wo20260822F: readiness check first. get_session_status is lookup-only,
    # so a never-uploaded comic 422s with missing-required-views and never
    # materializes a session. Identity metadata is written only after the
    # readiness gate passes (session guaranteed to exist by then).
    existing = premium_pipeline.get_session_if_exists(comic_id)
    if existing is not None:
        _assert_session_owner(existing, user)
    status = premium_pipeline.get_session_status(comic_id)
    if not status.ready_to_grade:
        uploaded = [v.view.value for v in status.views if v.uploaded]
        required = [v.value for v in status.required_views]
        missing = [v for v in required if v not in uploaded]
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Missing required views",
                "missing": missing,
                "uploaded": uploaded,
            },
        )

    # Store/update comic identity metadata (session exists post-readiness).
    if series_name or issue_number or publisher or year:
        premium_pipeline.set_submission_identity(
            comic_id,
            series_name=series_name,
            issue_number=issue_number,
            publisher=publisher,
            year=year,
            source="user_submitted",
        )

    # Create job
    job_id = premium_pipeline.create_job(
        comic_id,
        user_id=_actor_user_id(user),
    )

    # Run in background
    background_tasks.add_task(premium_pipeline.run_job, job_id)

    return PremiumJobStatus(
        job_id=job_id,
        comic_id=comic_id,
        status="pending",
        message="Job submitted — processing will begin shortly",
    )


# ---------------------------------------------------------------------------
# Job Status / Results
# ---------------------------------------------------------------------------


@router.get(
    "/job/{job_id}",
    response_model=PremiumJobStatus,
    summary="Get premium grading job status",
)
async def get_job_status(
    job_id: str,
    user: dict = Depends(get_current_user),
):
    """
    Poll the status of a premium grading job.

    Status transitions: pending → processing → complete | failed.
    When complete, the `result` field contains the canonical WorkspaceReadModel
    projection, never raw pipeline output.
    """
    require_session_grading_api()
    job = _require_owned_job(job_id, user)

    return PremiumJobStatus(
        job_id=job["job_id"],
        comic_id=job["comic_id"],
        status=job["status"],
        progress=job["progress"],
        message=job.get("message"),
        result=(project_premium_payload(job["result"]) if job["result"] else None),
    )


# ---------------------------------------------------------------------------
# Direct (synchronous) grading — for testing / low-latency needs
# ---------------------------------------------------------------------------


@router.post(
    "/grade-sync",
    summary="Run premium grading synchronously (testing)",
)
@limiter.limit("1/minute")
@require_feature(Feature.GRADE_FULL)
async def grade_sync(
    request: Request,
    user: dict = Depends(get_current_user),
    comic_id: str = Form(...),
):
    """
    Run premium grading synchronously and return the WorkspaceReadModel projection.

    All five read-model views (metadata, accepted_defects, notes_and_severities,
    review_required, grade_report) are returned.  Raw pipeline output is NOT
    returned directly — it is always projected through WorkspaceReadModel so
    that acceptance / review routing is determined solely by the harness
    TrustEngine (via consensus_count) and not by caller-side ad-hoc logic.

    Useful for testing but may be slow for production use.
    Prefer the async /grade + /job/{job_id} workflow.
    """
    require_session_grading_api()
    existing = premium_pipeline.get_session_if_exists(comic_id)
    if existing is None:
        raise HTTPException(
            status_code=422,
            detail="Missing required views for session plan",
        )
    _assert_session_owner(existing, user)
    status = premium_pipeline.get_session_status(comic_id)
    if not status.ready_to_grade:
        raise HTTPException(
            status_code=422,
            detail="Missing required views for session plan",
        )

    from app.harness.usage_context import (
        end_openrouter_usage,
        ensure_openrouter_usage,
    )

    usage_token, _usage_run = ensure_openrouter_usage(
        f"sync:{comic_id}",
        _actor_user_id(user) or "system",
    )
    try:
        result = await premium_pipeline.run_pipeline(comic_id)
        return project_premium_payload(result)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if usage_token is not None:
            end_openrouter_usage(usage_token)


# ---------------------------------------------------------------------------
# Grade Records — Draft → Confirm workflow
# ---------------------------------------------------------------------------


def _record_to_response(record, feedback_count: int = 0) -> dict:
    """Convert ORM PremiumGradeRecord to GradeRecordResponse dict."""
    grade_result = record.grade_result or {}
    return {
        "id": record.id,
        "comic_id": record.comic_id,
        "status": record.status,
        "current_grade": str(record.current_grade) if record.current_grade else None,
        "potential_grade": (
            str(record.potential_grade) if record.potential_grade else None
        ),
        "grade_confidence": (
            float(record.grade_confidence) if record.grade_confidence else None
        ),
        "model_versions": record.model_versions,
        "policy_version": record.policy_version,
        "telemetry_snapshot": record.telemetry_snapshot,
        "version": record.version,
        "confirmed_at": (
            record.confirmed_at.isoformat() if record.confirmed_at else None
        ),
        "created_at": record.created_at.isoformat(),
        "feedback_count": feedback_count,
        "grading_status": grade_result.get("grading_status"),
        "audit_locked": bool(grade_result.get("audit_lock")),
    }


@router.get(
    "/grades",
    response_model=List[GradeRecordResponse],
    summary="List premium grade records",
)
async def list_grade_records(
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
    status: Optional[str] = Query(
        None, description="Filter by status: draft, confirmed, superseded"
    ),
    comic_id: Optional[str] = Query(None, description="Filter by comic ID"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """
    List the current user's premium grade records.

    Supports filtering by status (draft, confirmed, superseded) and comic_id.
    """
    from sqlalchemy import func

    from app.models.db_models import GradeFeedback, PremiumGradeRecord

    user_id = user.get("sub", user.get("user_id", "unknown"))
    query = db.query(PremiumGradeRecord).filter(
        PremiumGradeRecord.user_id == user_id,
    )
    if status:
        query = query.filter(PremiumGradeRecord.status == status)
    if comic_id:
        query = query.filter(PremiumGradeRecord.comic_id == comic_id)

    records = (
        query.order_by(PremiumGradeRecord.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    # Batch-fetch feedback counts
    record_ids = [r.id for r in records]
    feedback_counts = {}
    if record_ids:
        counts = (
            db.query(
                GradeFeedback.grade_record_id,
                func.count(GradeFeedback.id),
            )
            .filter(GradeFeedback.grade_record_id.in_(record_ids))
            .group_by(GradeFeedback.grade_record_id)
            .all()
        )
        feedback_counts = {r_id: cnt for r_id, cnt in counts}

    return [_record_to_response(r, feedback_counts.get(r.id, 0)) for r in records]


@router.get(
    "/grades/{record_id}",
    response_model=GradeRecordDetailResponse,
    summary="Get full premium grade record with result",
)
async def get_grade_record(
    record_id: str,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Retrieve a full grade record including the canonical read-model projection
    and any feedback entries.
    """
    from app.models.db_models import PremiumGradeRecord

    user_id = user.get("sub", user.get("user_id", "unknown"))
    record = (
        db.query(PremiumGradeRecord)
        .filter(
            PremiumGradeRecord.id == record_id,
            PremiumGradeRecord.user_id == user_id,
        )
        .first()
    )

    if not record:
        raise HTTPException(status_code=404, detail="Grade record not found")

    feedbacks = [
        {
            "id": f.id,
            "feedback_type": f.feedback_type,
            "defect_id": f.defect_id,
            "notes": f.notes,
            "created_at": f.created_at.isoformat(),
        }
        for f in record.feedbacks
    ]

    return {
        "id": record.id,
        "comic_id": record.comic_id,
        "status": record.status,
        "grade_result": project_premium_payload(record.grade_result),
        "model_versions": record.model_versions,
        "policy_version": record.policy_version,
        "telemetry_snapshot": record.telemetry_snapshot,
        "version": record.version,
        "confirmed_at": (
            record.confirmed_at.isoformat() if record.confirmed_at else None
        ),
        "created_at": record.created_at.isoformat(),
        "feedbacks": feedbacks,
        "grading_status": (record.grade_result or {}).get("grading_status"),
        "audit_locked": bool((record.grade_result or {}).get("audit_lock")),
    }


@router.post(
    "/grades/{record_id}/confirm",
    response_model=GradeRecordResponse,
    summary="Confirm a draft grade -> persist to collection (LEGACY)",
)
async def confirm_grade_record(
    record_id: str,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
    collection_item_id: Optional[str] = Form(None),
):
    """
    Confirm a draft grade record. DEPRECATED: use the finalize flow.

    The production persistence path is the auto-save hook in the premium jobs
    finalize flow (``POST /premium/jobs/finalize`` -> ``FINAL_COMPLETE`` ->
    ``sync_finalized_grade_to_collection``). This endpoint remains for
    back-compat with older clients and the draft->confirm grade-record
    workflow, but new clients should rely on finalize for collection
    persistence.

    This:
    1. Sets status from 'draft' to 'confirmed'
    2. Optionally links to a collection item and updates its grade
    3. Creates a scan record for audit trail

    Only draft records can be confirmed.
    """
    from sqlalchemy import func

    from app.models.db_models import (
        Collection,
        GradeFeedback,
        PremiumGradeRecord,
        Scan,
    )

    user_id = user.get("sub", user.get("user_id", "unknown"))
    record = (
        db.query(PremiumGradeRecord)
        .filter(
            PremiumGradeRecord.id == record_id,
            PremiumGradeRecord.user_id == user_id,
        )
        .first()
    )

    if not record:
        raise HTTPException(status_code=404, detail="Grade record not found")
    if record.status != "draft":
        raise HTTPException(
            status_code=409,
            detail=f"Cannot confirm record with status '{record.status}' — must be 'draft'",
        )
    if (record.grade_result or {}).get("grading_status") == "pending_audit":
        raise HTTPException(
            status_code=409,
            detail="Cannot confirm a provisional grade. Lock the audited defect inventory first.",
        )

    # Confirm the record
    record.status = "confirmed"
    record.confirmed_at = datetime.now(timezone.utc)

    # Link to collection item and update grade
    if collection_item_id:
        record.collection_item_id = collection_item_id
        collection_item = (
            db.query(Collection)
            .filter(
                Collection.id == collection_item_id,
                Collection.user_id == user_id,
            )
            .first()
        )
        if collection_item:
            collection_item.grade = record.current_grade
            collection_item.grade_source = "ai_full"
            collection_item.grading_state = "full"

    # Create a scan record for audit trail
    scan = Scan(
        user_id=user_id,
        collection_item_id=collection_item_id or record.collection_item_id,
        image_url="premium_grade",  # Sentinel — actual images are in session
        grade_result=record.grade_result,
        model_version=record.policy_version,
        mode="premium",
    )
    db.add(scan)

    try:
        db.commit()
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to confirm: {e}")

    feedback_count = (
        db.query(func.count(GradeFeedback.id))
        .filter(
            GradeFeedback.grade_record_id == record_id,
        )
        .scalar()
    )

    return _record_to_response(record, feedback_count)


@router.post(
    "/grades/{record_id}/feedback",
    response_model=FeedbackResponse,
    summary="Mark a grade or defect as incorrect",
)
async def add_grade_feedback(
    record_id: str,
    body: FeedbackRequest,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Add feedback to a grade record — gold data for future model tuning.

    Feedback types:
    - **incorrect_grade**: Overall grade is wrong
    - **incorrect_defect**: A specific defect's classification/severity is wrong
    - **missing_defect**: A real defect was not detected
    - **false_positive**: A detected defect doesn't exist
    """
    from sqlalchemy import func

    from app.models.db_models import GradeFeedback, PremiumGradeRecord

    valid_types = {
        "incorrect_grade",
        "incorrect_defect",
        "missing_defect",
        "false_positive",
    }
    if body.feedback_type not in valid_types:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid feedback_type. Must be one of: {', '.join(sorted(valid_types))}",
        )

    user_id = user.get("sub", user.get("user_id", "unknown"))

    # Verify the record exists and belongs to user
    record = (
        db.query(PremiumGradeRecord)
        .filter(
            PremiumGradeRecord.id == record_id,
            PremiumGradeRecord.user_id == user_id,
        )
        .first()
    )
    if not record:
        raise HTTPException(status_code=404, detail="Grade record not found")

    feedback = GradeFeedback(
        grade_record_id=record_id,
        user_id=user_id,
        feedback_type=body.feedback_type,
        defect_id=body.defect_id,
        notes=body.notes,
    )
    db.add(feedback)
    try:
        db.commit()
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to save feedback: {e}")

    total = (
        db.query(func.count(GradeFeedback.id))
        .filter(
            GradeFeedback.grade_record_id == record_id,
        )
        .scalar()
    )

    return {
        "id": feedback.id,
        "grade_record_id": record_id,
        "feedback_type": body.feedback_type,
        "created_at": feedback.created_at.isoformat(),
        "total_feedbacks": total,
    }
