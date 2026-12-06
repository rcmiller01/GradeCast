"""Explicit, owner-scoped retries of retained capture originals."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.models.capture import CaptureCompleteResponse
from app.models.db_models import CaptureAsset, CaptureAuditReview, CaptureJob, CaptureSubmission, PremiumGradeRecord
from app.services.capture_intake import utcnow, _dispatch_committed_capture_job
from app.services.capture_execution import protocol_for_new_capture_job
from app.services.capture_object_store import CaptureObjectStore
from app.services.capture_quality import (
    CaptureInputQualityError,
    WarningAcknowledgment,
    inspect_capture_quality,
    read_failure,
)
from app.services.upload_quality_gate import get_upload_quality_gate
from app.services import hosted_limits, job_store, own_key


class CaptureRetryRequest(BaseModel):
    acknowledged_warnings: dict[str, WarningAcknowledgment] = Field(default_factory=dict, max_length=5)
    recheck_current_quality: bool = False


def current_quality_recovery_request(
    store: CaptureObjectStore,
    manifest: dict,
    *,
    acknowledge_warnings: bool,
) -> tuple[CaptureRetryRequest, dict]:
    """Re-evaluate retained originals without changing the historical failure.

    A current hard block remains non-overridable. Warnings are returned as
    exact hash/policy acknowledgments only when an operator or owner has
    explicitly authorized their use.
    """
    policy_version = get_upload_quality_gate().policy_version
    try:
        inspect_capture_quality(manifest, store)
        failure = None
    except CaptureInputQualityError as exc:
        failure = exc.failure

    if failure is not None and not failure.can_acknowledge:
        raise HTTPException(
            status_code=422,
            detail="retained originals still contain a current non-overridable quality block",
        )
    required = {
        issue.slot: WarningAcknowledgment(
            sha256=issue.sha256,
            policy_version=issue.quality_gate.policy_version,
        )
        for issue in (failure.issues if failure is not None else [])
    }
    if required and not acknowledge_warnings:
        raise HTTPException(
            status_code=422,
            detail="current warnings require explicit acknowledgment",
        )
    request = CaptureRetryRequest(
        acknowledged_warnings=required,
        recheck_current_quality=True,
    )
    return request, {
        "outcome": "warn" if required else "pass",
        "policy_version": policy_version,
        "warning_slots": sorted(required),
    }


def retry_capture_job(
    db: Session, store: CaptureObjectStore, user_id: str,
    job_id: str, request: CaptureRetryRequest,
) -> CaptureCompleteResponse:
    """One child per failed job; request replay never duplicates paid work.

    Originals and the parent's manifest are untouched. The new immutable
    manifest records precisely which warnings the owner chose to acknowledge.
    """
    durable = os.getenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
    if durable and not request.recheck_current_quality:
        raise HTTPException(409, "Durable execution retries require reconciled recovery")
    parent = db.query(CaptureJob).filter(CaptureJob.id == job_id, CaptureJob.user_id == user_id).first()
    if parent is None:
        raise HTTPException(status_code=404, detail="capture job not found")
    submission = db.query(CaptureSubmission).filter(
        CaptureSubmission.id == parent.submission_id, CaptureSubmission.user_id == user_id,
    ).with_for_update().one()
    db.refresh(parent)
    if parent.state not in {"failed", "dead_letter"}:
        raise HTTPException(status_code=409, detail="capture job is not terminally failed")
    failure = read_failure(parent.error_message)
    if failure is None:
        raise HTTPException(status_code=409, detail="failure needs reconciliation before retry")
    if durable and failure.code != "input_quality":
        raise HTTPException(409, "Durable execution retries require reconciled recovery")
    from app.services.capture_retake import active_plan_payload
    if active_plan_payload(db, submission.id) is not None:
        raise HTTPException(409, "finish the active retake plan before processing")
    if submission.protected_at is not None or submission.state == "protected" or submission.retention_state != "unreviewed":
        raise HTTPException(409, "reviewed or protected captures cannot be retried")
    if db.query(CaptureAuditReview).filter(
        CaptureAuditReview.submission_id == submission.id,
        CaptureAuditReview.user_id == user_id,
    ).first() is not None:
        raise HTTPException(409, "reviewed or protected captures cannot be retried")
    supplied = {slot: ack.model_dump() for slot, ack in request.acknowledged_warnings.items()}
    manifest = json.loads(store.read(parent.manifest_object_key))
    current_assets = db.query(CaptureAsset).filter(
        CaptureAsset.submission_id == submission.id, CaptureAsset.state == "current",
    ).all()
    if {asset.slot: asset.id for asset in current_assets} != {asset["slot"]: asset["asset_id"] for asset in manifest["assets"]}:
        raise HTTPException(409, "source job assets are no longer current")
    if failure.code == "input_quality":
        if request.recheck_current_quality:
            manifest["quality_acknowledgments"] = {}
            try:
                inspect_capture_quality(manifest, store)
                current_failure = None
            except CaptureInputQualityError as exc:
                current_failure = exc.failure
            if current_failure is not None and not current_failure.can_acknowledge:
                raise HTTPException(
                    status_code=422,
                    detail="retained originals still contain a current non-overridable quality block",
                )
            required = {
                issue.slot: {
                    "sha256": issue.sha256,
                    "policy_version": issue.quality_gate.policy_version,
                }
                for issue in (
                    current_failure.issues if current_failure is not None else []
                )
            }
            if supplied != required:
                raise HTTPException(
                    status_code=422,
                    detail="explicit acknowledgment of every current warning is required",
                )
        else:
            required = {
                issue.slot: {"sha256": issue.sha256, "policy_version": issue.quality_gate.policy_version}
                for issue in failure.issues
            }
            if not failure.can_acknowledge or not required or supplied != required:
                raise HTTPException(status_code=422, detail="explicit acknowledgment of every current warning is required; blocked photos require retakes")
    elif not failure.retryable or supplied:
        raise HTTPException(status_code=422, detail="this failure cannot be retried with these acknowledgments")

    child_id = str(uuid5(NAMESPACE_URL, f"capture-retry-v1:{parent.id}"))
    child = db.query(CaptureJob).filter(CaptureJob.id == child_id).first()
    if child is not None:
        manifest = json.loads(store.read(child.manifest_object_key))
        if manifest.get("recovery_acknowledgments", {}) != supplied:
            raise HTTPException(status_code=409, detail="retry acknowledgment conflict")
        if child.state == "queued":
            _dispatch_committed_capture_job(db, child)
        return CaptureCompleteResponse(
            submission_id=submission.id, state=child.state, job_id=child.id,
            manifest_sha256=hashlib.sha256(store.read(child.manifest_object_key)).hexdigest(),
        )
    latest = db.query(CaptureJob).filter(CaptureJob.submission_id == submission.id).order_by(
        CaptureJob.created_at.desc(), CaptureJob.id.desc(),
    ).first()
    if latest.id != parent.id:
        raise HTTPException(status_code=409, detail="a newer capture job already exists")
    asset_hashes = {asset["slot"]: asset["sha256"] for asset in manifest["assets"]}
    if any(asset_hashes.get(slot) != ack["sha256"] for slot, ack in supplied.items()):
        raise HTTPException(status_code=409, detail="warning does not match retained original")
    # A retry is a new paid run: admit or refuse it before the child manifest
    # is written. The book itself is still charged once (hosted_limits).
    billing_mode = hosted_limits.admit(db, user_id)
    # Whose key this run is on is said in its own manifest, not copied from the parent's (M2.10).
    manifest.pop("model_key", None)
    manifest.update(own_key.manifest_fields(billing_mode))
    now = utcnow()
    inherited = dict(manifest.get("quality_acknowledgments") or {})
    manifest.update({
        "job_id": child_id, "parent_job_id": parent.id,
        "quality_acknowledgments": {**inherited, **supplied},
        "recovery_acknowledgments": supplied,
        "recovery_requested_at": now.isoformat(),
        "recovery_requested_by": user_id,
        "recovery_quality_recheck": bool(request.recheck_current_quality),
        "recovery_quality_policy_version": (
            next(iter(supplied.values()))["policy_version"]
            if supplied and request.recheck_current_quality
            else None
        ),
    })
    key = f"users/{manifest['user_key']}/submissions/{submission.id}/pipeline/{child_id}/manifest.json"
    if store.head(key) is not None:
        # Recover a crash after immutable-object creation but before DB commit.
        retained = json.loads(store.read(key))
        if retained.get("parent_job_id") != parent.id or retained.get("recovery_acknowledgments") != supplied:
            raise HTTPException(status_code=409, detail="retained retry manifest conflict")
        # The worker reads whose key to use from the manifest. A manifest kept from an earlier try that
        # says otherwise than this admission must not run: it could put the job on the wrong key.
        if retained.get("model_key") != manifest.get("model_key"):
            raise HTTPException(status_code=409, detail="retained retry manifest conflict")
        manifest = retained
        now = datetime.fromisoformat(manifest["recovery_requested_at"])
    content = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(content).hexdigest()
    handle, staged = store.staging_file()
    try:
        with handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        store.put_immutable(staged, key, digest, len(content), "application/json")
    finally:
        staged.unlink(missing_ok=True)
    protocol, execution_state, generation, durable_state = protocol_for_new_capture_job()
    child = CaptureJob(
        id=child_id, submission_id=submission.id, user_id=user_id,
        job_type=parent.job_type, state="queued", attempt_count=0,
        max_attempts=job_store.capture_max_attempts(), manifest_object_key=key,
        created_at=now, queued_at=now,
        dispatch_state="pending", execution_protocol=protocol,
        execution_state=execution_state, execution_generation=generation,
        durable_result_state=durable_state, billing_mode=billing_mode,
    )
    db.add(child)
    submission.state = "queued"
    submission.updated_at = now
    submission.protected_at = None
    db.commit()
    _dispatch_committed_capture_job(db, child)
    return CaptureCompleteResponse(
        submission_id=submission.id, state="queued", job_id=child_id, manifest_sha256=digest,
    )


REGRADE_NAMESPACE = "capture-regrade-v1"


def _job_response(store: CaptureObjectStore, submission_id: str, job: CaptureJob) -> CaptureCompleteResponse:
    return CaptureCompleteResponse(
        submission_id=submission_id, state=job.state, job_id=job.id,
        manifest_sha256=hashlib.sha256(store.read(job.manifest_object_key)).hexdigest(),
    )


def regrade_capture_job(db: Session, store: CaptureObjectStore, user_id: str, submission_id: str,
                        replace_audit: bool = False) -> CaptureCompleteResponse:
    """Grade a finished book again from its retained originals (Robert, 14 Nov 2026: rerun books on a new worker).

    One child per finished job, its id derived from that job, so a repeated request replays it and never starts a
    second paid run; asking again while it grades returns it. The parent job and its manifest are untouched. The
    book's draft grade records are retired (``superseded``) in the same transaction as the child: the ingester
    reuses a submission's draft record (docs/verification/README.md), so the new result must find none and make its
    own. Only for an owner's unreviewed, unprotected book whose newest job is complete and whose audit, if begun,
    has no answers; a failed job is retried instead. With ``replace_audit`` (the owner confirmed it) a book whose
    audit has answers or is finished is graded again too: its audit is set aside, never deleted
    (``capture_audit_queue.set_aside_audit``), in the same transaction. A book whose audit is locked into a grade
    is still refused.
    """
    durable = os.getenv("CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
    if durable:
        raise HTTPException(409, "Grading again is not available with durable execution yet")
    submission = db.query(CaptureSubmission).filter(
        CaptureSubmission.id == submission_id, CaptureSubmission.user_id == user_id,
    ).with_for_update().first()
    if submission is None:
        raise HTTPException(status_code=404, detail="submission not found")
    latest = db.query(CaptureJob).filter(CaptureJob.submission_id == submission.id).order_by(
        CaptureJob.created_at.desc(), CaptureJob.id.desc(),
    ).first()
    if latest is None:
        raise HTTPException(409, "This comic has not been graded yet")
    if latest.state != "complete":
        manifest = json.loads(store.read(latest.manifest_object_key)) if latest.manifest_object_key else {}
        if manifest.get("regrade_requested_by") and latest.state not in {"failed", "dead_letter"}:
            if latest.state == "queued":
                _dispatch_committed_capture_job(db, latest)
            return _job_response(store, submission.id, latest)              # replay: it is already grading again
        raise HTTPException(409, "Only a comic whose grading finished can be graded again; a failed one is retried")
    allowed = {"unreviewed", "audited"} if replace_audit else {"unreviewed"}
    if submission.protected_at is not None or submission.state == "protected" or submission.retention_state not in allowed:
        raise HTTPException(409, "Only a comic you have not audited can be graded again")
    from app.services.capture_retake import active_plan_payload
    if active_plan_payload(db, submission.id) is not None:
        raise HTTPException(409, "finish the active retake plan before processing")
    review = db.query(CaptureAuditReview).filter(
        CaptureAuditReview.submission_id == submission.id, CaptureAuditReview.user_id == user_id,
    ).first()
    answered = review is not None and (review.state == "completed" or int((review.snapshot or {}).get("reviewed") or 0) > 0)
    if answered and not replace_audit:
        raise HTTPException(409, "Only a comic with no audit answers can be graded again; confirm replacing its audit")
    if db.query(PremiumGradeRecord).filter(
        PremiumGradeRecord.submission_id == submission.id, PremiumGradeRecord.user_id == user_id,
        PremiumGradeRecord.status == "confirmed",
    ).first() is not None:
        raise HTTPException(409, "Only a comic you have not audited can be graded again")

    parent = latest
    manifest = json.loads(store.read(parent.manifest_object_key))
    current_assets = db.query(CaptureAsset).filter(
        CaptureAsset.submission_id == submission.id, CaptureAsset.state == "current",
    ).all()
    if {asset.slot: asset.id for asset in current_assets} != {asset["slot"]: asset["asset_id"] for asset in manifest["assets"]}:
        raise HTTPException(409, "source job assets are no longer current")
    child_id = str(uuid5(NAMESPACE_URL, f"{REGRADE_NAMESPACE}:{parent.id}"))
    # A new paid run: admitted or refused before its manifest is written, like a retry (hosted_limits).
    billing_mode = hosted_limits.admit(db, user_id)
    manifest.pop("model_key", None)
    manifest.update(own_key.manifest_fields(billing_mode))
    for stale in ("recovery_acknowledgments", "recovery_requested_at", "recovery_requested_by",
                  "recovery_quality_recheck", "recovery_quality_policy_version"):
        manifest.pop(stale, None)
    now = utcnow()
    manifest.update({
        "job_id": child_id, "parent_job_id": parent.id,
        "regrade_requested_at": now.isoformat(), "regrade_requested_by": user_id,
    })
    key = f"users/{manifest['user_key']}/submissions/{submission.id}/pipeline/{child_id}/manifest.json"
    if store.head(key) is not None:
        # A crash after the immutable manifest was written but before the commit: reuse it if it is this re-grade.
        retained = json.loads(store.read(key))
        if retained.get("parent_job_id") != parent.id or retained.get("regrade_requested_by") != user_id \
                or retained.get("model_key") != manifest.get("model_key"):
            raise HTTPException(status_code=409, detail="retained regrade manifest conflict")
        manifest = retained
        now = datetime.fromisoformat(manifest["regrade_requested_at"])
    content = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(content).hexdigest()
    if store.head(key) is None:
        handle, staged = store.staging_file()
        try:
            with handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            store.put_immutable(staged, key, digest, len(content), "application/json")
        finally:
            staged.unlink(missing_ok=True)
    for record in db.query(PremiumGradeRecord).filter(
        PremiumGradeRecord.submission_id == submission.id, PremiumGradeRecord.user_id == user_id,
        PremiumGradeRecord.status == "draft",
    ).all():
        record.status = "superseded"
        record.telemetry_snapshot = {**(record.telemetry_snapshot or {}), "superseded_by_regrade_job": child_id}
    protocol, execution_state, generation, durable_state = protocol_for_new_capture_job()
    child = CaptureJob(
        id=child_id, submission_id=submission.id, user_id=user_id,
        job_type=parent.job_type, state="queued", attempt_count=0,
        max_attempts=job_store.capture_max_attempts(), manifest_object_key=key,
        created_at=now, queued_at=now,
        dispatch_state="pending", execution_protocol=protocol,
        execution_state=execution_state, execution_generation=generation,
        durable_result_state=durable_state, billing_mode=billing_mode,
    )
    db.add(child)
    if answered:
        from app.services.capture_audit_queue import set_aside_audit
        set_aside_audit(db, user_id, submission.id, child_job_id=child_id)
    submission.state = "queued"
    submission.updated_at = now
    db.commit()
    _dispatch_committed_capture_job(db, child)
    return CaptureCompleteResponse(submission_id=submission.id, state="queued", job_id=child_id, manifest_sha256=digest)
