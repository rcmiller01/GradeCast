"""Owner-scoped durable mobile capture API."""

import json
import os
import tempfile
from pathlib import Path
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.database import get_db
from app.core.limiter import limiter
from app.models.capture import (
    CaptureSlot,
    CaptureArchiveReceipt,
    CaptureCompleteResponse,
    CaptureEventBatch,
    CaptureEventBatchReceipt,
    CaptureRetakeBeginRequest,
    CaptureRetakeCompleteRequest,
    CaptureRetakePendingView,
    CaptureRetakePlanView,
    CaptureSubmissionCreate,
    CaptureSubmissionView,
)
from app.models.upload_quality import UploadQualityGateEvidence
from app.services.upload_quality_gate import get_upload_quality_gate
from starlette.concurrency import run_in_threadpool
from app.services import capture_audit_queue, capture_intake
from app.services import capture_retake
from app.services.capture_object_store import CaptureObjectStore, get_capture_object_store
from app.models.db_models import CaptureAsset, CaptureJob, CaptureSubmission
from app.models.premium import PremiumJobStatus
from app.services import job_store
from app.services import produced_prices
from app.services.capture_quality import CaptureFailure, read_failure
from app.services.capture_retry import CaptureRetryRequest, retry_capture_job
from fastapi.responses import StreamingResponse


router = APIRouter(prefix="/capture-submissions", tags=["Capture Intake"])

# Register static queue routes before the submission-id catch-all below.
from app.api.routes_capture_audit import router as capture_audit_router
router.include_router(capture_audit_router)


class CaptureJobStatus(PremiumJobStatus):
    failure: CaptureFailure | None = None
    # The comic the job grades, so a phone can open its result (alpha plan M4.2).
    submission_id: str | None = None


def capture_store() -> CaptureObjectStore:
    return get_capture_object_store()


def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"


@router.post("/quality-check", response_model=UploadQualityGateEvidence)
@limiter.limit("30/minute")
async def check_capture_quality(
    request: Request, response: Response,
    view: CaptureSlot = Form(...), file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    """Preview the current gate without archiving or accepting a replacement."""
    no_store(response)
    max_bytes = int(os.getenv("CAPTURE_MAX_JPEG_BYTES", str(50 * 1024 * 1024)))
    # Use the same byte/pixel/JPEG checks as archival; never rewrite originals.
    with tempfile.TemporaryDirectory(prefix="capture-quality-") as directory:
        path = Path(directory) / "capture.jpg"
        size = 0
        with path.open("wb") as handle:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(status_code=413, detail="capture JPEG exceeds byte limit")
                handle.write(chunk)
        await run_in_threadpool(capture_intake._validate_jpeg, path)
        return await run_in_threadpool(get_upload_quality_gate().evaluate_path, path, view=view)


@router.get("/retake-plans/pending", response_model=CaptureRetakePendingView)
@limiter.limit("30/minute")
async def pending_capture_retake_plans(
    request: Request, response: Response,
    current_user: dict = Depends(get_current_user), db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(capture_store),
):
    no_store(response)
    return CaptureRetakePendingView(
        plans=capture_retake.pending_plans(db, store, current_user["user_id"])
    )


@router.get("")
@limiter.limit("60/minute")
async def lookup_capture_submission(
    request: Request, response: Response,
    client_submission_id: str = Query(min_length=1, max_length=100),
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str | None]:
    """Reconcile a create reply without creating a submission or revealing another owner's book."""
    no_store(response)
    found = db.query(CaptureSubmission.id).filter_by(
        user_id=current_user["user_id"], client_submission_id=client_submission_id,
    ).scalar()
    return {"client_submission_id": client_submission_id, "submission_id": found}


@router.post("", response_model=CaptureSubmissionView, status_code=201)
@limiter.limit("30/minute")
async def create_capture_submission(
    request: Request,
    response: Response,
    payload: CaptureSubmissionCreate,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    no_store(response)
    return capture_intake.create_submission(db, current_user["user_id"], payload)


@router.get("/audit-ready")
@limiter.limit("60/minute")
async def list_audit_ready_captures(
    request: Request,
    response: Response,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    no_store(response)
    submissions = db.query(CaptureSubmission).filter(
        CaptureSubmission.user_id == current_user["user_id"],
        CaptureSubmission.state.in_(("audit_ready", "protected")),
        CaptureSubmission.retention_state != "excluded",
        CaptureSubmission.jobs.any(CaptureJob.state == "complete"),
    ).order_by(CaptureSubmission.updated_at.asc()).limit(100).all()
    return {
        "submissions": [
            {
                "submission_id": item.id,
                "client_submission_id": item.client_submission_id,
                "updated_at": item.updated_at,
            }
            for item in submissions
        ]
    }


@router.get("/latest-job")
@limiter.limit("30/minute")
async def latest_capture_job(
    request: Request, response: Response,
    current_user: dict = Depends(get_current_user), db: Session = Depends(get_db),
):
    no_store(response)
    job = db.query(CaptureJob).join(CaptureSubmission, CaptureSubmission.id == CaptureJob.submission_id).filter(
        CaptureJob.user_id == current_user["user_id"],
        CaptureSubmission.user_id == current_user["user_id"],
        CaptureSubmission.retention_state != "excluded",
    ).order_by(
        CaptureJob.created_at.desc(), CaptureJob.id.desc(),
    ).first()
    return {"job_id": job.id if job else None}


# Where a running job is, in words for the phones (15 Nov 2026: the iPhone showed "materializing_uploads").
# The phones show the message as served and carry no phase words of their own (mobile/CLAUDE.md), so every
# stage code the workers set is said here; one with no words yet reads as the plain fallback, never as a code.
STAGE_WORDS = {
    "queued": "Waiting its turn",
    "starting": "Starting",
    "waiting_for_uploads": "Waiting for your photos",
    "materializing_uploads": "Getting your photos ready",
    "premium_pipeline": "Looking for damage",
    "retry_pending": "Trying again",
    "complete": "Finishing up",
}
STAGE_FALLBACK = "Grading your comic"


def stage_words(stage: str | None) -> str:
    """The words for a stage code; a stage with none yet gets the fallback, never the code itself."""
    if not stage:
        return "Queued for grading"
    return STAGE_WORDS.get(stage, STAGE_FALLBACK)


@router.get("/jobs/{job_id}", response_model=CaptureJobStatus)
@limiter.limit("120/minute")
async def capture_job_status(
    request: Request,
    response: Response,
    job_id: str,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Read durable owner-scoped job state; never enable session grading."""
    no_store(response)
    job = db.query(CaptureJob).filter(
        CaptureJob.id == job_id, CaptureJob.user_id == current_user["user_id"],
    ).first()
    if job is None:
        raise HTTPException(status_code=404, detail="capture job not found")
    submission = capture_intake.owned_submission(db, current_user["user_id"], job.submission_id)
    if job.state == "complete":
        # Ready for its owner's audit, and nothing more: the AI's grade before the audit is hidden
        # (decision 14, 12 Nov; for Android decision 16, 13 Nov). The result is GET /{submission_id}/result.
        return CaptureJobStatus(
            job_id=job.id, comic_id=submission.comic_id or submission.id, submission_id=submission.id,
            status="complete", progress=1.0, message="Ready for audit", result=None,
        )
    runtime = {} if job.state in {"failed", "dead_letter"} else (job_store.get_job(job.id) or {})
    failed = job.state in {"failed", "dead_letter"} or runtime.get("status_final") == "FINAL_FAILED"
    failure = read_failure(job.error_message) or read_failure(runtime.get("failure_json")) if failed else None
    return CaptureJobStatus(
        job_id=job.id, comic_id=submission.comic_id or submission.id, submission_id=submission.id,
        status="failed" if failed else ("processing" if runtime.get("status_final") == "FINAL_RUNNING" else "pending"),
        progress=max(0, min(100, float(runtime.get("progress_final") or 0))) / 100,
        message=(failure.message if failure else "Grading failed") if failed else stage_words(runtime.get("stage_final")),
        failure=failure,
    )


@router.post("/jobs/{job_id}/retry", response_model=CaptureCompleteResponse)
@limiter.limit("10/minute")
async def retry_failed_capture(
    request: Request, response: Response, job_id: str,
    payload: CaptureRetryRequest,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(capture_store),
):
    no_store(response)
    return retry_capture_job(db, store, current_user["user_id"], job_id, payload)


@router.get("/{submission_id}/audit-package")
@limiter.limit("60/minute")
async def capture_audit_package(
    request: Request,
    response: Response,
    submission_id: str,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(capture_store),
):
    no_store(response)
    submission = capture_intake.owned_submission(
        db, current_user["user_id"], submission_id
    )
    job = db.query(CaptureJob).filter(
        CaptureJob.submission_id == submission.id,
        CaptureJob.user_id == current_user["user_id"],
        CaptureJob.state == "complete",
    ).order_by(CaptureJob.completed_at.desc()).first()
    if not job or not job.result_object_key:
        raise HTTPException(status_code=409, detail="capture result is not audit ready")
    try:
        result = json.loads(store.read(job.result_object_key))
    except (KeyError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=409, detail="capture result is unavailable") from exc
    assets = db.query(CaptureAsset).filter(
        CaptureAsset.submission_id == submission.id,
        CaptureAsset.user_id == current_user["user_id"],
        CaptureAsset.state == "current",
    ).all()
    return {
        "grade_result": produced_prices.without(result),   # prices are off (M2.8)
        "import_id": capture_audit_queue.audit_import_id(db, submission.id, job),   # its own ids once an audit was set aside
        "submission_id": submission.id,
        "submitted_cover_image_uris": {
            asset.slot: f"capture_asset:{submission.id}:{asset.id}"
            for asset in assets
        },
    }


@router.get("/{submission_id}/assets/{asset_id}")
@limiter.limit("120/minute")
async def capture_asset_bytes(
    request: Request,
    submission_id: str,
    asset_id: str,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(capture_store),
):
    asset = db.query(CaptureAsset).filter(
        CaptureAsset.id == asset_id,
        CaptureAsset.submission_id == submission_id,
        CaptureAsset.user_id == current_user["user_id"],
    ).first()
    if not asset:
        raise HTTPException(status_code=404, detail="capture asset not found")
    try:
        content = store.read(asset.object_key)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="capture asset not found") from exc
    return StreamingResponse(
        iter([content]),
        media_type=asset.mime_type,
        headers={
            "Cache-Control": "no-store, max-age=0",
            "X-Content-SHA256": asset.sha256,
            "Content-Length": str(len(content)),
        },
    )


@router.put("/{submission_id}/slots/{slot}", response_model=CaptureArchiveReceipt)
@limiter.limit("60/minute")
async def upload_capture_slot(
    request: Request,
    response: Response,
    submission_id: str,
    slot: str,
    client_asset_id: str = Form(..., min_length=1, max_length=100),
    file: UploadFile = File(...),
    metadata_json: str = Form("{}", max_length=32768),
    captured_at: datetime | None = Form(None),
    retake_plan_id: str | None = Form(None, max_length=36),
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(capture_store),
):
    no_store(response)
    try:
        metadata = json.loads(metadata_json)
    except json.JSONDecodeError as exc:
        from fastapi import HTTPException

        raise HTTPException(status_code=422, detail="metadata_json is invalid") from exc
    if not isinstance(metadata, dict):
        from fastapi import HTTPException

        raise HTTPException(status_code=422, detail="metadata_json must be an object")
    return await capture_intake.archive_slot(
        db,
        store,
        current_user["user_id"],
        submission_id,
        slot,
        client_asset_id,
        file,
        metadata,
        captured_at,
        retake_plan_id,
    )


@router.get("/{submission_id}/retake-plan", response_model=CaptureRetakePlanView)
@limiter.limit("30/minute")
async def get_capture_retake_plan(
    request: Request, response: Response, submission_id: str, job_id: str | None = None,
    current_user: dict = Depends(get_current_user), db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(capture_store),
):
    no_store(response)
    return capture_retake.get_plan(db, store, current_user["user_id"], submission_id, job_id)


@router.post("/{submission_id}/retake-plan:begin", response_model=CaptureRetakePlanView)
@limiter.limit("10/minute")
async def begin_capture_retake_plan(
    request: Request, response: Response, submission_id: str,
    payload: CaptureRetakeBeginRequest,
    current_user: dict = Depends(get_current_user), db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(capture_store),
):
    no_store(response)
    return capture_retake.begin_plan(db, store, current_user["user_id"], submission_id, payload)


@router.post("/{submission_id}/retake-plan:complete", response_model=CaptureCompleteResponse)
@limiter.limit("10/minute")
async def complete_capture_retake_plan(
    request: Request, response: Response, submission_id: str,
    payload: CaptureRetakeCompleteRequest,
    current_user: dict = Depends(get_current_user), db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(capture_store),
):
    no_store(response)
    return capture_retake.complete_plan(
        db, store, current_user["user_id"], submission_id,
        payload.plan_id, payload.plan_hash, payload.acknowledged_warnings,
    )


@router.post("/{submission_id}/events:batch", response_model=CaptureEventBatchReceipt)
@limiter.limit("60/minute")
async def append_capture_events(
    request: Request,
    response: Response,
    submission_id: str,
    payload: CaptureEventBatch,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    no_store(response)
    return capture_intake.append_events(db, current_user["user_id"], submission_id, payload)


@router.post("/{submission_id}/complete", response_model=CaptureCompleteResponse)
@limiter.limit("20/minute")
async def complete_capture_submission(
    request: Request,
    response: Response,
    submission_id: str,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(capture_store),
):
    no_store(response)
    return capture_intake.complete_submission(
        db,
        store,
        current_user["user_id"],
        submission_id,
    )


@router.get("/{submission_id}", response_model=CaptureSubmissionView)
@limiter.limit("120/minute")
async def capture_submission_status(
    request: Request,
    response: Response,
    submission_id: str,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    no_store(response)
    return capture_intake.get_submission(db, current_user["user_id"], submission_id)
