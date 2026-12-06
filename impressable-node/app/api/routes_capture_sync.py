"""LAN-only, least-privilege capture replication API for the Mac replica."""

import hmac
import os
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.limiter import limiter
from app.models.capture import ReplicaDeletionReceiptInput, ReplicationReceiptInput, ReplicationReceiptView
from app.models.db_models import (
    CaptureArtifact,
    CaptureAsset,
    CaptureEvent,
    CaptureJob,
    CaptureSubmission,
)
from app.services import capture_intake, capture_replica_deletions
from app.services.capture_object_store import CaptureObjectStore, get_capture_object_store
from app.services.capture_quality import read_failure


router = APIRouter(prefix="/capture-sync", tags=["Capture Replica"])


def _sync_user(authorization: str | None = Header(None)) -> str:
    expected = os.getenv("CAPTURE_SYNC_TOKEN", "")
    user_id = os.getenv("CAPTURE_SYNC_USER_ID", "")
    if len(expected.encode()) < 32 or not user_id:
        raise HTTPException(status_code=503, detail="capture sync is not configured")
    scheme, _, supplied = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="invalid sync credentials")
    return user_id


def _store() -> CaptureObjectStore:
    return get_capture_object_store()


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"


@router.get("/submissions")
@limiter.limit("120/minute")
async def list_replica_submissions(
    request: Request,
    response: Response,
    after: datetime | None = None,
    limit: int = Query(50, ge=1, le=200),
    pending_only: bool = Query(False),
    user_id: str = Depends(_sync_user),
    db: Session = Depends(get_db),
):
    _no_store(response)
    query = db.query(CaptureSubmission).filter(
        CaptureSubmission.user_id == user_id,
        CaptureSubmission.state != "draft",
        CaptureSubmission.jobs.any(),
    )
    if pending_only:
        query = query.filter(CaptureSubmission.protected_at.is_(None))
    if after is not None:
        query = query.filter(CaptureSubmission.updated_at > after)
    submissions = query.order_by(CaptureSubmission.updated_at.asc()).limit(limit).all()
    return {
        "submissions": [
            {
                "submission_id": item.id,
                "client_submission_id": item.client_submission_id,
                "state": item.state,
                "protected_at": item.protected_at,
                "updated_at": item.updated_at,
                "bundle_path": f"/capture-sync/submissions/{item.id}/bundle",
            }
            for item in submissions
        ]
    }


@router.get("/submissions/{submission_id}/bundle")
@limiter.limit("120/minute")
async def replica_bundle(
    request: Request,
    response: Response,
    submission_id: str,
    user_id: str = Depends(_sync_user),
    db: Session = Depends(get_db),
):
    _no_store(response)
    submission = capture_intake.owned_submission(db, user_id, submission_id)
    assets = db.query(CaptureAsset).filter(
        CaptureAsset.submission_id == submission_id,
        CaptureAsset.user_id == user_id,
    ).order_by(CaptureAsset.slot, CaptureAsset.revision).all()
    jobs = db.query(CaptureJob).filter(
        CaptureJob.submission_id == submission_id,
        CaptureJob.user_id == user_id,
    ).order_by(CaptureJob.created_at).all()
    artifacts = db.query(CaptureArtifact).filter(
        CaptureArtifact.submission_id == submission_id,
        CaptureArtifact.user_id == user_id,
    ).order_by(CaptureArtifact.created_at).all()
    events = db.query(CaptureEvent).filter(
        CaptureEvent.submission_id == submission_id,
        CaptureEvent.user_id == user_id,
    ).order_by(CaptureEvent.sequence).all()
    return {
        "schema_version": "capture_replica_bundle_v1",
        "submission": capture_intake.submission_view(submission).model_dump(mode="json"),
        "assets": [
            {
                "asset_id": item.id,
                "slot": item.slot,
                "revision": item.revision,
                "state": item.state,
                "sha256": item.sha256,
                "byte_size": item.byte_size,
                "mime_type": item.mime_type,
                "download_path": f"/capture-sync/assets/{item.id}",
            }
            for item in assets
        ],
        "jobs": [
            {
                "job_id": item.id,
                "state": item.state,
                "manifest_sha256": capture_intake._manifest_sha256(_store(), item.manifest_object_key),
                "manifest_path": f"/capture-sync/jobs/{item.id}/manifest",
                "result_sha256": item.result_sha256,
                "attempt_count": item.attempt_count,
                "error_class": item.error_class,
                "failure": failure.model_dump(mode="json") if (failure := read_failure(item.error_message)) else None,
            }
            for item in jobs
        ],
        "artifacts": [
            {
                "artifact_id": item.id,
                "kind": item.kind,
                "schema_version": item.schema_version,
                "producer": item.producer,
                "producer_version": item.producer_version,
                "sha256": item.sha256,
                "byte_size": item.byte_size,
                "inline_payload": item.inline_payload,
                "download_path": (
                    f"/capture-sync/artifacts/{item.id}" if item.object_key else None
                ),
            }
            for item in artifacts
        ],
        "events": [
            {
                "event_id": item.event_id,
                "sequence": item.sequence,
                "event_type": item.event_type,
                "asset_id": item.asset_id,
                "payload": item.payload,
                "created_at_client": item.created_at_client,
                "received_at": item.received_at,
            }
            for item in events
        ],
    }


def _object_response(store: CaptureObjectStore, key: str, media_type: str, sha256: str):
    try:
        content = store.read(key)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="replica object not found") from exc
    return StreamingResponse(
        iter([content]),
        media_type=media_type,
        headers={
            "Cache-Control": "no-store, max-age=0",
            "X-Content-SHA256": sha256,
            "Content-Length": str(len(content)),
        },
    )


@router.get("/assets/{asset_id}")
@limiter.limit("120/minute")
async def replica_asset(
    request: Request,
    asset_id: str,
    user_id: str = Depends(_sync_user),
    db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(_store),
):
    asset = db.query(CaptureAsset).filter(
        CaptureAsset.id == asset_id,
        CaptureAsset.user_id == user_id,
    ).first()
    if not asset:
        raise HTTPException(status_code=404, detail="replica object not found")
    return _object_response(store, asset.object_key, asset.mime_type, asset.sha256)


@router.get("/jobs/{job_id}/manifest")
@limiter.limit("120/minute")
async def replica_manifest(
    request: Request,
    job_id: str,
    user_id: str = Depends(_sync_user),
    db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(_store),
):
    job = db.query(CaptureJob).filter(
        CaptureJob.id == job_id,
        CaptureJob.user_id == user_id,
    ).first()
    if not job:
        raise HTTPException(status_code=404, detail="replica object not found")
    digest = capture_intake._manifest_sha256(store, job.manifest_object_key)
    return _object_response(store, job.manifest_object_key, "application/json", digest)


@router.get("/artifacts/{artifact_id}")
@limiter.limit("120/minute")
async def replica_artifact(
    request: Request,
    artifact_id: str,
    user_id: str = Depends(_sync_user),
    db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(_store),
):
    artifact = db.query(CaptureArtifact).filter(
        CaptureArtifact.id == artifact_id,
        CaptureArtifact.user_id == user_id,
        CaptureArtifact.object_key.isnot(None),
    ).first()
    if not artifact:
        raise HTTPException(status_code=404, detail="replica object not found")
    return _object_response(
        store,
        artifact.object_key,
        "application/octet-stream",
        artifact.sha256 or "",
    )


@router.post(
    "/submissions/{submission_id}/replication-receipts",
    response_model=ReplicationReceiptView,
)
@limiter.limit("30/minute")
async def replica_receipt(
    request: Request,
    response: Response,
    submission_id: str,
    payload: ReplicationReceiptInput,
    user_id: str = Depends(_sync_user),
    db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(_store),
):
    _no_store(response)
    return capture_intake.record_replication_receipt(
        db, store, user_id, submission_id, payload
    )


@router.get("/deletions")
@limiter.limit("120/minute")
async def list_replica_deletions(
    request: Request,
    response: Response,
    limit: int = Query(200, ge=1, le=500),
    user_id: str = Depends(_sync_user),
    db: Session = Depends(get_db),
):
    """Books the node deleted whose replica copy is not yet confirmed gone, oldest first."""
    _no_store(response)
    return {
        "deletions": [
            {
                "deletion_id": item.id,
                "submission_id": item.submission_id,
                "reason": item.reason,
                "deleted_at": item.deleted_at,
                "receipt_path": f"/capture-sync/deletions/{item.id}/receipt",
            }
            for item in capture_replica_deletions.pending(db, user_id, limit)
        ]
    }


@router.post("/deletions/{deletion_id}/receipt")
@limiter.limit("120/minute")
async def replica_deletion_receipt(
    request: Request,
    response: Response,
    deletion_id: str,
    payload: ReplicaDeletionReceiptInput,
    user_id: str = Depends(_sync_user),
    db: Session = Depends(get_db),
):
    """The replica removed its copy. Recorded on the tombstone as the node's proof."""
    _no_store(response)
    row = capture_replica_deletions.confirm(
        db, user_id, deletion_id, payload.replica_id, payload.files_removed, payload.verified_at
    )
    return {
        "deletion_id": row.id,
        "submission_id": row.submission_id,
        "replica_id": row.replica_id,
        "files_removed": row.files_removed,
        "confirmed_at": row.confirmed_at,
    }
