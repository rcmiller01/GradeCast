"""Transactional service for durable, owner-scoped mobile capture intake."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import HTTPException, UploadFile, status
from PIL import ExifTags, Image, UnidentifiedImageError
from sqlalchemy import and_, func, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.capture import (
    CaptureArchiveReceipt,
    CaptureAssetView,
    CaptureCompleteResponse,
    CaptureEventBatch,
    CaptureEventBatchReceipt,
    CaptureJobView,
    CaptureSubmissionCreate,
    CaptureSubmissionView,
    ReplicationReceiptInput,
    ReplicationReceiptView,
)
from app.models.db_models import (
    CaptureAsset,
    CaptureEvent,
    CaptureJob,
    CaptureReplicationReceipt,
    CaptureSubmission,
)
from app.core.slot_plans import (
    SlotPlanNotFound,
    capture_api_plan,
    capture_submission_required_slots,
    plan_slot_ids,
)
from app.services import hosted_limits, job_store, own_key
from app.services.capture_execution import (
    DURABLE_EXECUTION_PROTOCOL,
    protocol_for_new_capture_job,
)
from app.services.capture_object_store import CaptureObjectStore


FORBIDDEN_TELEMETRY_KEYS = {
    "authorization",
    "access_token",
    "refresh_token",
    "password",
    "ssid",
    "bssid",
    "carrier",
    "gps",
    "latitude",
    "longitude",
    "ocr_text",
    "image_bytes",
    "filesystem_path",
}
def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def create_submission(
    db: Session,
    user_id: str,
    request: CaptureSubmissionCreate,
) -> CaptureSubmissionView:
    existing = db.query(CaptureSubmission).filter(
        CaptureSubmission.user_id == user_id,
        CaptureSubmission.client_submission_id == request.client_submission_id,
    ).first()
    if existing:
        if (
            existing.capture_plan != request.capture_plan
            or existing.contract_version != request.contract_version
        ):
            raise HTTPException(status_code=409, detail="client submission contract conflict")
        return submission_view(existing)

    try:
        capture_api_plan(request.capture_plan)
    except SlotPlanNotFound:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "capture_plan_not_accepted",
                "message": "This plan is not accepted by the mobile capture archive.",
                "capture_plan": request.capture_plan,
            },
        )
    submission = CaptureSubmission(
        id=str(uuid4()),
        user_id=user_id,
        client_submission_id=request.client_submission_id,
        capture_plan=request.capture_plan,
        contract_version=request.contract_version,
        device_metadata=_bounded_json(request.device_metadata, 16_384),
        dataset_use_allowed=request.dataset_use_allowed,
        state="draft",
        retention_state="unreviewed",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db.add(submission)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.query(CaptureSubmission).filter(
            CaptureSubmission.user_id == user_id,
            CaptureSubmission.client_submission_id == request.client_submission_id,
        ).one()
        return submission_view(existing)
    db.refresh(submission)
    return submission_view(submission)


async def archive_slot(
    db: Session,
    store: CaptureObjectStore,
    user_id: str,
    submission_id: str,
    slot: str,
    client_asset_id: str,
    upload: UploadFile,
    metadata: dict[str, Any],
    captured_at: datetime | None,
    retake_plan_id: str | None = None,
) -> CaptureArchiveReceipt:
    submission = owned_submission(db, user_id, submission_id)
    if submission.state not in {"draft", "archived"}:
        raise HTTPException(status_code=409, detail="submission no longer accepts assets")
    if slot not in plan_slot_ids(submission.capture_plan):
        raise HTTPException(status_code=422, detail="unsupported capture slot")
    from app.services.capture_retake import assert_retake_upload
    assert_retake_upload(db, submission_id, slot, retake_plan_id)
    if not client_asset_id or len(client_asset_id) > 100:
        raise HTTPException(status_code=422, detail="invalid client asset id")

    staged_handle, staged_path = store.staging_file()
    try:
        digest = hashlib.sha256()
        byte_size = 0
        max_bytes = int(os.getenv("CAPTURE_MAX_JPEG_BYTES", str(50 * 1024 * 1024)))
        with staged_handle:
            while chunk := await upload.read(1024 * 1024):
                byte_size += len(chunk)
                if byte_size > max_bytes:
                    raise HTTPException(status_code=413, detail="capture JPEG exceeds byte limit")
                digest.update(chunk)
                staged_handle.write(chunk)
            staged_handle.flush()
            os.fsync(staged_handle.fileno())

        if byte_size == 0:
            raise HTTPException(status_code=422, detail="empty capture upload")
        _assert_storage_floor(staged_path)
        sha256 = digest.hexdigest()
        width, height, exif_orientation = _validate_jpeg(staged_path)
        # Photo-library clients may not parse EXIF. Read the retained original,
        # without rewriting it or borrowing the upload device's time zone.
        photo_captured_at = captured_at if captured_at is not None else _exif_capture_time(staged_path)

        # Uploading the body is intentionally outside the DB transaction. Lock
        # and revalidate only after all awaits so retake completion cannot
        # commit against an asset set that this request changes afterward.
        submission = db.query(CaptureSubmission).filter(
            CaptureSubmission.id == submission_id,
            CaptureSubmission.user_id == user_id,
        ).populate_existing().with_for_update().one()
        if submission.state not in {"draft", "archived"}:
            raise HTTPException(status_code=409, detail="submission no longer accepts assets")
        assert_retake_upload(db, submission_id, slot, retake_plan_id)

        duplicate = db.query(CaptureAsset).filter(
            CaptureAsset.submission_id == submission_id,
            CaptureAsset.client_asset_id == client_asset_id,
        ).first()
        if duplicate:
            if duplicate.slot != slot:
                raise HTTPException(status_code=409, detail="client asset slot conflict")
            if duplicate.sha256 != sha256 or duplicate.byte_size != byte_size:
                raise HTTPException(status_code=409, detail="client asset bytes conflict")
            return archive_receipt(duplicate)

        current = db.query(CaptureAsset).filter(
            CaptureAsset.submission_id == submission_id,
            CaptureAsset.slot == slot,
            CaptureAsset.state == "current",
        ).order_by(CaptureAsset.revision.desc()).first()
        revision = (current.revision + 1) if current else 1
        asset_id = str(uuid4())
        object_key = (
            f"users/{_opaque_user_key(user_id)}/submissions/{submission_id}/"
            f"originals/{slot}/{asset_id}.jpg"
        )
        stored = store.put_immutable(
            staged_path,
            object_key,
            sha256,
            byte_size,
            "image/jpeg",
        )
        if current:
            current.state = "superseded"
        asset = CaptureAsset(
            id=asset_id,
            submission_id=submission_id,
            user_id=user_id,
            slot=slot,
            revision=revision,
            client_asset_id=client_asset_id,
            predecessor_asset_id=current.id if current else None,
            state="current",
            object_key=stored.key,
            sha256=stored.sha256,
            byte_size=stored.byte_size,
            mime_type="image/jpeg",
            raw_width=width,
            raw_height=height,
            exif_orientation=exif_orientation,
            capture_metadata=_bounded_json(metadata, 32_768),
            captured_at=photo_captured_at,
            uploaded_at=utcnow(),
        )
        db.add(asset)
        submission.state = "archived"
        submission.updated_at = utcnow()
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            duplicate = db.query(CaptureAsset).filter(
                CaptureAsset.submission_id == submission_id,
                CaptureAsset.client_asset_id == client_asset_id,
            ).first()
            if duplicate and duplicate.slot == slot and duplicate.sha256 == sha256 and duplicate.byte_size == byte_size:
                return archive_receipt(duplicate)
            raise HTTPException(status_code=409, detail="capture asset conflict") from exc
        db.refresh(asset)
        return archive_receipt(asset)
    finally:
        staged_path.unlink(missing_ok=True)
        await upload.close()


def complete_submission(
    db: Session,
    store: CaptureObjectStore,
    user_id: str,
    submission_id: str,
) -> CaptureCompleteResponse:
    # Locked to the end of this transaction, so overlapping calls for the same
    # submission take turns and the later one finds the first one's job.
    submission = owned_submission(db, user_id, submission_id, lock=True)
    from app.services.capture_retake import active_plan_payload
    if active_plan_payload(db, submission_id) is not None:
        raise HTTPException(409, "active retake plan requires dedicated completion")
    existing_job = db.query(CaptureJob).filter(
        CaptureJob.submission_id == submission_id,
        CaptureJob.user_id == user_id,
    ).order_by(CaptureJob.created_at.asc()).first()
    if existing_job:
        if (
            existing_job.state == "queued"
            and existing_job.dispatch_state != "dispatched"
        ):
            _dispatch_committed_capture_job(db, existing_job)
        return CaptureCompleteResponse(
            submission_id=submission_id,
            state=submission.state,
            job_id=existing_job.id,
            manifest_sha256=_manifest_sha256(store, existing_job.manifest_object_key),
        )

    assets = db.query(CaptureAsset).filter(
        CaptureAsset.submission_id == submission_id,
        CaptureAsset.user_id == user_id,
        CaptureAsset.state == "current",
    ).all()
    slots = {asset.slot for asset in assets}
    # Capture files arrive here only after the client accepts their saved
    # stills.  Enforce the declared plan again at the durable handoff so a
    # stale or bypassed client cannot queue an incomplete acquisition.
    missing = sorted(capture_submission_required_slots(submission.capture_plan) - slots)
    if missing:
        raise HTTPException(status_code=422, detail={"missing_required_slots": missing})

    # Admit or refuse before anything is written. The job must be created in
    # this transaction: its commit releases the admission lock.
    billing_mode = hosted_limits.admit(db, user_id)
    job_id = str(uuid4())
    manifest = {
        "schema_version": "capture_manifest_v1",
        "submission_id": submission_id,
        "user_key": _opaque_user_key(user_id),
        "capture_plan": submission.capture_plan,
        "job_id": job_id,
        **own_key.manifest_fields(billing_mode),
        "assets": [
            {
                "asset_id": asset.id,
                "slot": asset.slot,
                "revision": asset.revision,
                "object_key": asset.object_key,
                "sha256": asset.sha256,
                "byte_size": asset.byte_size,
                "mime_type": asset.mime_type,
            }
            for asset in sorted(assets, key=lambda item: item.slot)
        ],
    }
    manifest_bytes = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    manifest_key = (
        f"users/{_opaque_user_key(user_id)}/submissions/{submission_id}/"
        f"pipeline/{job_id}/manifest.json"
    )
    handle, staged_path = store.staging_file()
    try:
        with handle:
            handle.write(manifest_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        store.put_immutable(
            staged_path,
            manifest_key,
            manifest_sha,
            len(manifest_bytes),
            "application/json",
        )
    finally:
        staged_path.unlink(missing_ok=True)

    now = utcnow()
    execution_protocol, execution_state, execution_generation, durable_result_state = (
        protocol_for_new_capture_job()
    )
    job = CaptureJob(
        id=job_id,
        submission_id=submission_id,
        user_id=user_id,
        job_type="premium_grade",
        state="queued",
        attempt_count=0,
        max_attempts=job_store.capture_max_attempts(),
        manifest_object_key=manifest_key,
        created_at=now,
        queued_at=now,
        dispatch_state="pending",
        execution_protocol=execution_protocol,
        execution_state=execution_state,
        execution_generation=execution_generation,
        durable_result_state=durable_result_state,
        billing_mode=billing_mode,
    )
    db.add(job)
    submission.state = "queued"
    submission.completed_at = now
    submission.updated_at = now
    db.commit()

    _dispatch_committed_capture_job(db, job)
    return CaptureCompleteResponse(
        submission_id=submission_id,
        state="queued",
        job_id=job_id,
        manifest_sha256=manifest_sha,
    )


def _dispatch_committed_capture_job(db: Session, job: CaptureJob):
    """Record each post-commit dispatch attempt so retry/reconciliation is safe.

    The manifest and job have already committed.  Therefore a strict Redis
    failure is reported to the caller but intentionally does not roll back the
    recoverable queued job.
    """
    from app.services.job_store import dispatch_capture_job

    now = utcnow()
    stale_before = now.timestamp() - max(
        1, int(os.getenv("CAPTURE_DISPATCH_LEASE_SECONDS", "300"))
    )
    stale_before_at = datetime.fromtimestamp(stale_before, timezone.utc)
    # Claim before touching Redis.  The compare-and-set makes repeated client
    # completion calls and concurrent reconcilers observers rather than a
    # second publisher.  A process crash after the claim becomes reclaimable
    # only after the bounded lease.
    claimed = db.execute(
        update(CaptureJob)
        .where(
            CaptureJob.id == job.id,
            CaptureJob.state == "queued",
            or_(
                CaptureJob.dispatch_state.in_(("pending", "failed")),
                and_(
                    CaptureJob.dispatch_state == "dispatching",
                    or_(
                        CaptureJob.dispatch_last_attempt_at.is_(None),
                        CaptureJob.dispatch_last_attempt_at < stale_before_at,
                    ),
                ),
            ),
        )
        .values(
            dispatch_state="dispatching",
            dispatch_attempt_count=func.coalesce(CaptureJob.dispatch_attempt_count, 0) + 1,
            dispatch_last_attempt_at=now,
            dispatch_last_error=None,
        )
        .execution_options(synchronize_session=False)
    ).rowcount
    db.commit()
    if not claimed:
        return None
    db.refresh(job)
    claim_attempt_count = int(job.dispatch_attempt_count or 0)
    try:
        # A job on its owner's model key: the key goes to the worker sealed for this job (M2.10).
        own_key.seal_for_job(db, job)
        if job.execution_protocol == DURABLE_EXECUTION_PROTOCOL:
            receipt = dispatch_capture_job(
                job.id,
                job.user_id,
                job.manifest_object_key,
                execution_protocol=job.execution_protocol,
                execution_generation=job.execution_generation,
                submission_id=job.submission_id,
            )
        else:
            # Preserve the legacy transport payload and mocked-call contract.
            receipt = dispatch_capture_job(job.id, job.user_id, job.manifest_object_key)
    except Exception as exc:
        db.execute(
            update(CaptureJob)
            .where(
                CaptureJob.id == job.id,
                CaptureJob.dispatch_state == "dispatching",
                CaptureJob.dispatch_attempt_count == claim_attempt_count,
            )
            .values(
                dispatch_state="failed",
                dispatch_last_error=type(exc).__name__[:100],
            )
            .execution_options(synchronize_session=False)
        )
        db.commit()
        raise
    if receipt.outcome == "unavailable":
        values = {
            "dispatch_state": "pending",
            "dispatch_last_error": (receipt.error or "dispatch_unavailable")[:100],
        }
    elif receipt.outcome == "terminal":
        # The ingester committed a terminal state after this claim and marked
        # the guard terminal; the Lua published nothing (#150). The row is not
        # queued any more, so it is not recorded as dispatched. The reconciler
        # selects only queued rows, so the dispatching state is inert.
        values = {"dispatch_last_error": "job_terminal"}
    else:
        # `already_enqueued` is a successful idempotent retry: the stream
        # still owns the original message, so publishing it again is unsafe.
        values = {"dispatch_state": "dispatched", "dispatched_at": now}
    db.execute(
        update(CaptureJob)
        .where(
            CaptureJob.id == job.id,
            CaptureJob.dispatch_state == "dispatching",
            CaptureJob.dispatch_attempt_count == claim_attempt_count,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return receipt


def get_submission(db: Session, user_id: str, submission_id: str) -> CaptureSubmissionView:
    return submission_view(owned_submission(db, user_id, submission_id))


def append_events(
    db: Session,
    user_id: str,
    submission_id: str,
    batch: CaptureEventBatch,
) -> CaptureEventBatchReceipt:
    owned_submission(db, user_id, submission_id)
    accepted: list[str] = []
    for item in batch.events:
        if (
            item.event_type.startswith("capture_retake_plan_")
            or item.event_id.startswith("retake-plan:")
            or item.event_id.startswith("retake-complete:")
        ):
            raise HTTPException(status_code=422, detail="reserved service event type")
        _reject_sensitive_telemetry(item.payload)
        existing = db.query(CaptureEvent).filter(CaptureEvent.event_id == item.event_id).first()
        if existing:
            if existing.submission_id != submission_id or existing.user_id != user_id:
                raise HTTPException(status_code=404, detail="submission not found")
            # A replay is idempotent only when it is byte-for-byte the same
            # contract fact.  Reusing an id to amend an earlier event would
            # otherwise silently corrupt the acquisition timeline.
            if not _is_exact_acquisition_replay(existing, item):
                raise HTTPException(status_code=409, detail="telemetry id replay conflict")
            accepted.append(item.event_id)
            continue
        sequence_conflict = db.query(CaptureEvent).filter(
            CaptureEvent.submission_id == submission_id,
            CaptureEvent.sequence == item.sequence,
        ).first()
        if sequence_conflict:
            raise HTTPException(status_code=409, detail="telemetry sequence conflict")
        db.add(
            CaptureEvent(
                id=str(uuid4()),
                event_id=item.event_id,
                submission_id=submission_id,
                asset_id=item.asset_id,
                user_id=user_id,
                sequence=item.sequence,
                event_type=item.event_type,
                payload=_bounded_json(item.payload, 16_384),
                created_at_client=item.created_at_client,
                received_at=utcnow(),
            )
        )
        accepted.append(item.event_id)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # A concurrent exact retry may win the unique event-id race after our
        # initial lookup. Re-read after rollback and ACK only a fully identical
        # acquisition batch; sequence collisions or changed facts stay 409.
        raced = []
        for item in batch.events:
            existing = db.query(CaptureEvent).filter(CaptureEvent.event_id == item.event_id).first()
            if existing is None:
                raise HTTPException(status_code=409, detail="telemetry idempotency conflict") from exc
            if existing.submission_id != submission_id or existing.user_id != user_id:
                raise HTTPException(status_code=404, detail="submission not found") from exc
            if not _is_exact_acquisition_replay(existing, item):
                raise HTTPException(status_code=409, detail="telemetry id replay conflict") from exc
            raced.append(item.event_id)
        return CaptureEventBatchReceipt(accepted_event_ids=raced)
    return CaptureEventBatchReceipt(accepted_event_ids=accepted)


def _is_exact_acquisition_replay(existing: CaptureEvent, item: Any) -> bool:
    existing_is_acquisition = (
        isinstance(existing.payload, dict)
        and existing.payload.get("contract_version") == "acquisition_event_v1"
    )
    incoming_is_acquisition = item.payload.get("contract_version") == "acquisition_event_v1"
    if existing_is_acquisition != incoming_is_acquisition:
        return False
    if not existing_is_acquisition:
        return True
    return (
        existing.sequence == item.sequence
        and existing.event_type == item.event_type
        and existing.asset_id == item.asset_id
        and existing.created_at_client == item.created_at_client
        and existing.payload == item.payload
    )


def record_replication_receipt(
    db: Session,
    store: CaptureObjectStore,
    user_id: str,
    submission_id: str,
    request: ReplicationReceiptInput,
) -> ReplicationReceiptView:
    submission = owned_submission(db, user_id, submission_id)
    # Serialize receipt validation with result ingestion, which grows the
    # immutable inventory and invalidates its previous protection marker.
    db.refresh(submission, with_for_update=True)
    expected_replica_id = os.getenv("CAPTURE_REPLICA_ID")
    if expected_replica_id and request.replica_id != expected_replica_id:
        raise HTTPException(status_code=403, detail="replica id is not authorized")
    assets = db.query(CaptureAsset).filter(
        CaptureAsset.submission_id == submission_id,
        CaptureAsset.user_id == user_id,
    ).all()
    jobs = db.query(CaptureJob).filter(
        CaptureJob.submission_id == submission_id,
        CaptureJob.user_id == user_id,
    ).all()
    from app.models.db_models import CaptureArtifact

    artifacts = db.query(CaptureArtifact).filter(
        CaptureArtifact.submission_id == submission_id,
        CaptureArtifact.user_id == user_id,
        CaptureArtifact.object_key.isnot(None),
    ).all()
    manifest_objects = [
        store.head(job.manifest_object_key)
        for job in jobs
    ]
    if request.manifest_sha256 not in {
        item.sha256 for item in manifest_objects if item is not None
    }:
        raise HTTPException(status_code=409, detail="replica manifest hash mismatch")
    artifact_objects = [store.head(item.object_key) for item in artifacts]
    if any(item is None for item in manifest_objects + artifact_objects):
        raise HTTPException(status_code=409, detail="replica source inventory is incomplete")
    expected_count = len(assets) + len(manifest_objects) + len(artifact_objects)
    expected_bytes = (
        sum(int(item.byte_size) for item in assets)
        + sum(int(item.byte_size) for item in manifest_objects if item is not None)
        + sum(int(item.byte_size) for item in artifact_objects if item is not None)
    )
    if request.object_count != expected_count or request.total_bytes != expected_bytes:
        raise HTTPException(status_code=409, detail="replica inventory totals mismatch")
    existing = db.query(CaptureReplicationReceipt).filter(
        CaptureReplicationReceipt.submission_id == submission_id,
        CaptureReplicationReceipt.replica_id == request.replica_id,
    ).first()
    if existing and (
        existing.manifest_sha256 != request.manifest_sha256
        or existing.object_count > request.object_count
        or existing.total_bytes > request.total_bytes
    ):
        raise HTTPException(status_code=409, detail="replication receipt conflict")
    if existing:
        # A later pipeline result legitimately extends the same manifest's
        # inventory. The exact current totals were verified above.
        existing.object_count = request.object_count
        existing.total_bytes = request.total_bytes
        existing.verified_at = request.verified_at
    else:
        db.add(
            CaptureReplicationReceipt(
                id=str(uuid4()),
                submission_id=submission_id,
                user_id=user_id,
                replica_id=request.replica_id,
                manifest_sha256=request.manifest_sha256,
                object_count=request.object_count,
                total_bytes=request.total_bytes,
                verified_at=request.verified_at,
                created_at=utcnow(),
            )
        )
    # Protection is orthogonal to queued/audit_ready workflow state.
    if submission.protected_at is None:
        submission.protected_at = utcnow()
        submission.updated_at = submission.protected_at
    db.commit()
    return ReplicationReceiptView(
        submission_id=submission_id,
        state="protected",
        protected_at=submission.protected_at,
    )


def owned_submission(
    db: Session, user_id: str, submission_id: str, *, lock: bool = False,
) -> CaptureSubmission:
    query = db.query(CaptureSubmission).filter(
        CaptureSubmission.id == submission_id,
        CaptureSubmission.user_id == user_id,
    )
    if lock:
        # A row lock held to the end of the caller's transaction.
        query = query.populate_existing().with_for_update()
    submission = query.first()
    if not submission:
        raise HTTPException(status_code=404, detail="submission not found")
    return submission


def submission_view(submission: CaptureSubmission) -> CaptureSubmissionView:
    return CaptureSubmissionView(
        submission_id=submission.id,
        client_submission_id=submission.client_submission_id,
        capture_plan=submission.capture_plan,
        contract_version=submission.contract_version,
        state=submission.state,
        comic_id=submission.comic_id,
        retention_state=submission.retention_state,
        created_at=submission.created_at,
        completed_at=submission.completed_at,
        protected_at=submission.protected_at,
        assets=[
            CaptureAssetView(
                **archive_receipt(asset).model_dump(),
                state=asset.state,
                mime_type=asset.mime_type,
                raw_width=asset.raw_width,
                raw_height=asset.raw_height,
                exif_orientation=asset.exif_orientation,
                **asset_provenance(asset),
            )
            for asset in sorted(submission.assets, key=lambda item: (item.slot, item.revision))
        ],
        jobs=[
            CaptureJobView(
                job_id=job.id,
                state=job.state,
                attempt_count=job.attempt_count,
                max_attempts=job.max_attempts,
            )
            for job in sorted(submission.jobs, key=lambda item: item.created_at)
        ],
    )


def asset_provenance(asset: CaptureAsset) -> dict[str, Any]:
    """Expose only photographic source/time fields, never arbitrary telemetry.

    Source and selection time are client reports, not authenticated capture
    claims. Older records without these fields remain explicitly unknown.
    """
    metadata = asset.capture_metadata or {}
    source = metadata.get("capture_source")
    known_sources = {
        "web_photo_library", "android_photo_library", "ios_photo_library",
        "android_stock_camera_selected_photo", "android_stock_camera",
        "ios_camera",  # the iPhone app's own camera (alpha plan M5.2)
    }
    if not isinstance(source, str) or source not in known_sources:
        source = "unknown"
    selected_at = None
    try:
        value = metadata.get("selected_at")
        if isinstance(value, str):
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is not None:
                selected_at = parsed.astimezone(timezone.utc)
        elif type(metadata.get("selected_at_ms")) is int:
            selected_at = datetime.fromtimestamp(metadata["selected_at_ms"] / 1000, timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass  # Invalid or ambiguous client times stay unknown.
    return {
        "capture_source": source,
        "captured_at": asset.captured_at,
        "selected_at": selected_at,
        "uploaded_at": asset.uploaded_at,
    }


def archive_receipt(asset: CaptureAsset) -> CaptureArchiveReceipt:
    return CaptureArchiveReceipt(
        submission_id=asset.submission_id,
        asset_id=asset.id,
        client_asset_id=asset.client_asset_id,
        slot=asset.slot,
        revision=asset.revision,
        byte_size=asset.byte_size,
        sha256=asset.sha256,
        archived_at=asset.uploaded_at,
    )


def _exif_capture_time(path: Path) -> datetime | None:
    """Only an EXIF original timestamp with an explicit offset is an instant."""
    try:
        with Image.open(path) as image:
            fields = image.getexif().get_ifd(ExifTags.IFD.Exif)
        original = fields.get(36867)  # DateTimeOriginal
        offset = fields.get(36881)  # OffsetTimeOriginal
        if not isinstance(original, str) or not isinstance(offset, str):
            return None
        original, offset = original.rstrip("\x00"), offset.rstrip("\x00")
        if not re.fullmatch(r"\d{4}:\d{2}:\d{2} \d{2}:\d{2}:\d{2}", original):
            return None
        if not re.fullmatch(r"[+-]\d{2}:\d{2}", offset):
            return None
        return datetime.strptime(original + offset, "%Y:%m:%d %H:%M:%S%z").astimezone(timezone.utc)
    except Exception:
        # JPEG validation already passed. Optional malformed metadata must not
        # force a retake; the original remains archived for future inspection.
        return None


def _validate_jpeg(path: Path) -> tuple[int, int, int | None]:
    try:
        with path.open("rb") as handle:
            if handle.read(3) != b"\xff\xd8\xff":
                raise HTTPException(status_code=422, detail="upload is not a JPEG")
        with Image.open(path) as image:
            # MPO is a JPEG whose first frame is the photo (iPhones append an HDR gain map).
            if image.format not in ("JPEG", "MPO"):
                raise HTTPException(status_code=422, detail="upload is not a JPEG")
            width, height = image.size
            orientation = image.getexif().get(274)
            max_pixels = int(os.getenv("CAPTURE_MAX_IMAGE_PIXELS", "100000000"))
            if width < 800 or height < 800 or width * height > max_pixels:
                raise HTTPException(status_code=422, detail="capture dimensions are outside limits")
            image.verify()
        return width, height, int(orientation) if orientation is not None else None
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="invalid JPEG") from exc


def _assert_storage_floor(staged_path: Path) -> None:
    required = int(os.getenv("CAPTURE_MIN_FREE_BYTES", str(512 * 1024 * 1024)))
    if shutil.disk_usage(staged_path.parent).free < required:
        raise HTTPException(status_code=507, detail="capture storage safety floor reached")


def _opaque_user_key(user_id: str) -> str:
    return hashlib.sha256(user_id.encode()).hexdigest()[:32]


def _bounded_json(value: dict[str, Any], max_bytes: int) -> dict[str, Any]:
    encoded = json.dumps(value, separators=(",", ":"), sort_keys=True).encode()
    if len(encoded) > max_bytes:
        raise HTTPException(status_code=422, detail="metadata payload exceeds limit")
    return value


def _reject_sensitive_telemetry(value: Any) -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            if str(key).lower() in FORBIDDEN_TELEMETRY_KEYS:
                raise HTTPException(status_code=422, detail="telemetry contains forbidden field")
            _reject_sensitive_telemetry(nested)
    elif isinstance(value, list):
        for nested in value:
            _reject_sensitive_telemetry(nested)


def _manifest_sha256(store: CaptureObjectStore, key: str) -> str:
    head = store.head(key)
    if head is None or not head.sha256:
        return hashlib.sha256(store.read(key)).hexdigest()
    return head.sha256
