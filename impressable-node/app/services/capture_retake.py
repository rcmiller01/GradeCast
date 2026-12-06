"""Durable, owner-scoped replacement of server-rejected capture views."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.slot_plans import capture_api_plan, capture_submission_required_slots
from app.core.guide_strings import get_guide_string
from app.models.capture import (
    CaptureCompleteResponse,
    CaptureRetakeBeginRequest,
    CaptureRetakePlanView,
)
from app.models.db_models import (
    CaptureAsset,
    CaptureAuditReview,
    CaptureEvent,
    CaptureJob,
    CaptureSubmission,
)
from app.services import hosted_limits, job_store, own_key
from app.services.capture_execution import protocol_for_new_capture_job
from app.services.capture_intake import archive_receipt, asset_provenance, utcnow
from app.services.capture_object_store import CaptureObjectStore
from app.services.capture_quality import CaptureInputQualityError, inspect_capture_quality, read_failure
from app.services.upload_quality_gate import get_upload_quality_gate


PLAN_EVENT = "capture_retake_plan_started_v1"
COMPLETED_EVENT = "capture_retake_plan_completed_v1"


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _latest_failed_quality_job(db: Session, user_id: str, submission_id: str, job_id: str | None) -> CaptureJob:
    query = db.query(CaptureJob).filter(
        CaptureJob.submission_id == submission_id,
        CaptureJob.user_id == user_id,
    ).order_by(CaptureJob.created_at.desc(), CaptureJob.id.desc())
    latest = query.first()
    if latest is None:
        raise HTTPException(409, "submission has no capture job")
    if job_id is not None and latest.id != job_id:
        raise HTTPException(409, "source job is stale")
    if latest.state not in {"failed", "dead_letter"}:
        raise HTTPException(409, "latest capture job is not terminally failed")
    failure = read_failure(latest.error_message)
    if failure is None or failure.code != "input_quality":
        raise HTTPException(409, "latest failure is not recoverable by targeted retake")
    return latest


def _owned_submission(db: Session, user_id: str, submission_id: str, *, lock: bool = False) -> CaptureSubmission:
    query = db.query(CaptureSubmission).filter(
        CaptureSubmission.id == submission_id, CaptureSubmission.user_id == user_id,
    )
    if lock:
        query = query.populate_existing().with_for_update()
    item = query.first()
    if item is None:
        raise HTTPException(404, "capture submission not found")
    return item


def _assert_retake_allowed(db: Session, submission: CaptureSubmission) -> None:
    if submission.state == "protected" or submission.protected_at is not None:
        raise HTTPException(409, "protected captures cannot be retaken")
    if submission.retention_state != "unreviewed" or db.query(CaptureAuditReview).filter(
        CaptureAuditReview.submission_id == submission.id,
        CaptureAuditReview.user_id == submission.user_id,
    ).first() is not None:
        raise HTTPException(409, "capture review already exists")


def _current_assets(db: Session, submission: CaptureSubmission) -> list[CaptureAsset]:
    return db.query(CaptureAsset).filter(
        CaptureAsset.submission_id == submission.id,
        CaptureAsset.user_id == submission.user_id,
        CaptureAsset.state == "current",
    ).order_by(CaptureAsset.slot).all()


def _current_issues(store: CaptureObjectStore, manifest: dict) -> list:
    manifest = dict(manifest)
    manifest["quality_acknowledgments"] = {}
    try:
        inspect_capture_quality(manifest, store)
    except CaptureInputQualityError as exc:
        return exc.failure.issues
    return []


def _completed_event(db: Session, submission_id: str, plan_id: str) -> CaptureEvent | None:
    events = db.query(CaptureEvent).filter(
        CaptureEvent.submission_id == submission_id,
        CaptureEvent.event_type == COMPLETED_EVENT,
    ).order_by(CaptureEvent.sequence.desc()).all()
    return next((event for event in events if event.payload.get("plan_id") == plan_id), None)


def _plan_event(db: Session, submission_id: str, plan_id: str) -> CaptureEvent | None:
    events = db.query(CaptureEvent).filter(
        CaptureEvent.submission_id == submission_id,
        CaptureEvent.event_type == PLAN_EVENT,
    ).order_by(CaptureEvent.sequence.desc()).all()
    return next((event for event in events if event.payload.get("plan_id") == plan_id), None)


def _plan_event_for_source(db: Session, submission_id: str, source_job_id: str) -> CaptureEvent | None:
    events = db.query(CaptureEvent).filter(
        CaptureEvent.submission_id == submission_id,
        CaptureEvent.event_type == PLAN_EVENT,
    ).order_by(CaptureEvent.sequence.desc()).all()
    return next((event for event in events if event.payload.get("source_job_id") == source_job_id), None)


def _started_event(db: Session, submission_id: str, plan_id: str | None = None) -> CaptureEvent | None:
    events = db.query(CaptureEvent).filter(
        CaptureEvent.submission_id == submission_id,
        CaptureEvent.event_type == PLAN_EVENT,
    ).order_by(CaptureEvent.sequence.desc()).all()
    for event in events:
        event_plan_id = event.payload.get("plan_id")
        if plan_id is not None and event_plan_id != plan_id:
            continue
        if _completed_event(db, submission_id, event_plan_id) is None:
            return event
    return None


def active_plan_payload(db: Session, submission_id: str) -> dict | None:
    event = _started_event(db, submission_id)
    if event is None:
        return None
    return dict(event.payload)


def _manifest_with_assets(manifest: dict, assets: list[CaptureAsset]) -> dict:
    current = dict(manifest)
    current["assets"] = [{
        "asset_id": asset.id, "slot": asset.slot, "revision": asset.revision,
        "object_key": asset.object_key, "sha256": asset.sha256,
        "byte_size": asset.byte_size, "mime_type": asset.mime_type,
    } for asset in assets]
    return current


def _asset_views(submission_id: str, assets: list[CaptureAsset]) -> list[dict]:
    return [archive_receipt(asset).model_dump() | {
        "state": asset.state, "mime_type": asset.mime_type,
        "raw_width": asset.raw_width, "raw_height": asset.raw_height,
        "exif_orientation": asset.exif_orientation,
        **asset_provenance(asset),
        "download_url": f"/capture-submissions/{submission_id}/assets/{asset.id}",
    } for asset in assets]


def _slot_plan(name: str) -> dict:
    plan = capture_api_plan(name)
    slots = []
    for slot in plan.get("slots", []):
        key = slot.get("guide_text_key", "")
        entry = get_guide_string(key)
        guide = {"key": key, **entry} if entry is not None else {
            "key": key, "title": key, "body": "",
        }
        slots.append({**slot, "guide": guide})
    return {"name": name, **plan, "slots": slots}


def _completed_plan_view(
    db: Session, store: CaptureObjectStore, submission: CaptureSubmission,
    source_job_id: str,
) -> CaptureRetakePlanView | None:
    started = _plan_event_for_source(db, submission.id, source_job_id)
    if started is None:
        return None
    payload = dict(started.payload)
    completed = _completed_event(db, submission.id, payload["plan_id"])
    if completed is None:
        return None
    child_id = completed.payload.get("child_job_id")
    child = db.query(CaptureJob).filter(
        CaptureJob.id == child_id, CaptureJob.submission_id == submission.id,
        CaptureJob.user_id == submission.user_id,
    ).first()
    if child is None:
        return None
    child_manifest = json.loads(store.read(child.manifest_object_key))
    asset_ids = [item["asset_id"] for item in child_manifest.get("assets", [])]
    assets_by_id = {
        asset.id: asset for asset in db.query(CaptureAsset).filter(
            CaptureAsset.submission_id == submission.id,
            CaptureAsset.user_id == submission.user_id,
            CaptureAsset.id.in_(asset_ids),
        ).all()
    }
    if set(assets_by_id) != set(asset_ids):
        raise HTTPException(409, "completed retake assets are unavailable")
    assets = [assets_by_id[asset_id] for asset_id in asset_ids]
    selected = list(payload["selected_slots"])
    return CaptureRetakePlanView(
        plan_id=payload["plan_id"], plan_hash=payload["plan_hash"], status="completed",
        submission_id=submission.id, client_submission_id=submission.client_submission_id, source_job_id=source_job_id,
        source_manifest_sha256=payload["source_manifest_sha256"],
        capture_plan=submission.capture_plan, slot_plan=payload["slot_plan"],
        current_policy_version=payload["current_policy_version"],
        issues=payload.get("planned_issues", []),
        required_block_slots=payload.get("required_block_slots", []),
        warning_slots=sorted(
            issue["slot"] for issue in payload.get("planned_issues", [])
            if issue.get("verdict") == "warn"
        ),
        selected_slots=selected,
        kept_slots=sorted(set(payload["baseline_assets"]) - set(selected)),
        current_assets=_asset_views(submission.id, assets), child_job_id=child.id,
    )


def _preview(
    db: Session, store: CaptureObjectStore, user_id: str, submission_id: str,
    job_id: str | None = None,
) -> tuple[CaptureSubmission, CaptureJob, dict, list[CaptureAsset], list, str, str]:
    submission = _owned_submission(db, user_id, submission_id)
    _assert_retake_allowed(db, submission)
    source = _latest_failed_quality_job(db, user_id, submission_id, job_id)
    manifest_bytes = store.read(source.manifest_object_key)
    manifest_sha = _sha(manifest_bytes)
    manifest = json.loads(manifest_bytes)
    assets = _current_assets(db, submission)
    manifest_assets = {item["slot"]: item for item in manifest.get("assets", [])}
    plan_id = str(uuid5(NAMESPACE_URL, f"capture-retake-v1:{source.id}:{manifest_sha}"))
    started = _started_event(db, submission_id, plan_id)
    active = dict(started.payload) if started else None
    for asset in assets:
        source_asset_id = manifest_assets.get(asset.slot, {}).get("asset_id")
        if source_asset_id == asset.id:
            continue
        if not active or asset.slot not in active.get("selected_slots", []) or active.get("baseline_assets", {}).get(asset.slot) != source_asset_id:
            raise HTTPException(409, "source job assets are no longer current")
    issues = _current_issues(store, _manifest_with_assets(manifest, assets))
    policy = get_upload_quality_gate().policy_version
    return submission, source, manifest, assets, issues, plan_id, policy


def get_plan(
    db: Session, store: CaptureObjectStore, user_id: str, submission_id: str,
    job_id: str | None = None,
) -> CaptureRetakePlanView:
    submission = _owned_submission(db, user_id, submission_id)
    if job_id is not None:
        completed_view = _completed_plan_view(db, store, submission, job_id)
        if completed_view is not None:
            return completed_view
    submission, source, _manifest, assets, issues, plan_id, policy = _preview(
        db, store, user_id, submission_id, job_id,
    )
    started = _plan_event(db, submission_id, plan_id)
    payload = dict(started.payload) if started and started.payload.get("plan_id") == plan_id else None
    issue_rows = []
    by_slot = {asset.slot: asset for asset in assets}
    for issue in issues:
        asset = by_slot.get(issue.slot)
        if asset is None or asset.sha256 != issue.sha256:
            raise HTTPException(409, "quality result does not match current asset")
        issue_rows.append({
            "slot": issue.slot,
            "verdict": issue.quality_gate.verdict,
            "reasons": [check.issue for check in issue.quality_gate.failing_checks],
            "asset_id": asset.id,
            "sha256": asset.sha256,
        })
    blocks = sorted(row["slot"] for row in issue_rows if row["verdict"] == "block")
    warnings = sorted(row["slot"] for row in issue_rows if row["verdict"] == "warn")
    selected = list(payload.get("selected_slots", [])) if payload else []
    baseline = {asset.slot: asset.id for asset in assets}
    hash_body = {
        "plan_id": plan_id, "source_job_id": source.id,
        "source_manifest_sha256": _sha(store.read(source.manifest_object_key)),
        "baseline_assets": baseline, "selected_slots": selected,
        "current_policy_version": policy,
    }
    plan_hash = payload.get("plan_hash") if payload else _sha(_canonical(hash_body))
    completed = _completed_event(db, submission_id, plan_id)
    child = completed.payload.get("child_job_id") if completed else None
    status = "completed" if child else ("started" if payload else "available")
    return CaptureRetakePlanView(
        plan_id=plan_id, plan_hash=plan_hash, status=status,
        submission_id=submission.id, client_submission_id=submission.client_submission_id, source_job_id=source.id,
        source_manifest_sha256=hash_body["source_manifest_sha256"],
        capture_plan=submission.capture_plan,
        slot_plan=_slot_plan(submission.capture_plan),
        current_policy_version=policy, issues=issue_rows,
        required_block_slots=blocks, warning_slots=warnings,
        selected_slots=selected,
        kept_slots=sorted(set(baseline) - set(selected)),
        current_assets=_asset_views(submission.id, assets),
        child_job_id=child,
    )


def begin_plan(
    db: Session, store: CaptureObjectStore, user_id: str, submission_id: str,
    request: CaptureRetakeBeginRequest,
) -> CaptureRetakePlanView:
    submission = _owned_submission(db, user_id, submission_id, lock=True)
    existing = _started_event(db, submission_id)
    if existing is not None:
        if existing.payload.get("source_job_id") != request.source_job_id:
            raise HTTPException(409, "a different retake plan already exists")
        if sorted(existing.payload.get("selected_warning_slots", [])) != sorted(set(request.selected_warning_slots)):
            raise HTTPException(409, "retake warning selection conflict")
        return get_plan(db, store, user_id, submission_id, request.source_job_id)
    _latest_failed_quality_job(db, user_id, submission_id, request.source_job_id)
    view = get_plan(db, store, user_id, submission_id, request.source_job_id)
    selected_warnings = sorted(set(request.selected_warning_slots))
    if not set(selected_warnings).issubset(view.warning_slots):
        raise HTTPException(422, "selected warning slots are not current warnings")
    selected = sorted(set(view.required_block_slots) | set(selected_warnings))
    if not selected:
        raise HTTPException(409, "current originals do not require a retake")
    baseline = {asset.slot: asset.id for asset in _current_assets(db, submission)}
    body = {
        "plan_id": view.plan_id, "source_job_id": view.source_job_id,
        "source_manifest_sha256": view.source_manifest_sha256,
        "baseline_assets": baseline, "selected_slots": selected,
        "required_block_slots": view.required_block_slots,
        "selected_warning_slots": selected_warnings,
        "current_policy_version": view.current_policy_version,
        "planned_issues": [issue.model_dump() for issue in view.issues],
        "slot_plan": view.slot_plan,
    }
    body["plan_hash"] = _sha(_canonical(body))
    max_sequence = db.query(func.max(CaptureEvent.sequence)).filter(
        CaptureEvent.submission_id == submission_id,
    ).scalar()
    sequence = int(max_sequence if max_sequence is not None else -1) + 1
    db.add(CaptureEvent(
        event_id=f"retake-plan:{view.plan_id}", submission_id=submission_id,
        user_id=user_id, sequence=sequence, event_type=PLAN_EVENT, payload=body,
        received_at=utcnow(),
    ))
    submission.state = "archived"
    submission.updated_at = utcnow()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        replay = _started_event(db, submission_id)
        if replay is None or replay.payload.get("plan_id") != view.plan_id or replay.payload.get("selected_slots") != selected:
            raise HTTPException(409, "retake plan conflict")
    return get_plan(db, store, user_id, submission_id, request.source_job_id)


def assert_retake_upload(db: Session, submission_id: str, slot: str, plan_id: str | None) -> None:
    payload = active_plan_payload(db, submission_id)
    if payload is None:
        if plan_id is not None:
            raise HTTPException(409, "retake plan is not active")
        return
    if plan_id != payload.get("plan_id"):
        raise HTTPException(409, "active retake plan id is required")
    if slot not in payload.get("selected_slots", []):
        raise HTTPException(409, "slot is retained by the retake plan")


def complete_plan(
    db: Session, store: CaptureObjectStore, user_id: str, submission_id: str,
    plan_id: str, plan_hash: str, acknowledged_warnings: dict,
) -> CaptureCompleteResponse:
    submission = _owned_submission(db, user_id, submission_id, lock=True)
    event = _plan_event(db, submission_id, plan_id)
    if event is None or event.payload.get("plan_id") != plan_id:
        raise HTTPException(409, "retake plan is not active")
    payload = dict(event.payload)
    if payload.get("plan_hash") != plan_hash:
        raise HTTPException(409, "retake plan hash is stale")
    child_id = str(uuid5(NAMESPACE_URL, f"capture-retake-child-v1:{plan_id}"))
    existing = db.query(CaptureJob).filter(CaptureJob.id == child_id).first()
    if existing is not None:
        if existing.state == "queued" and existing.dispatch_state != "dispatched":
            from app.services.capture_intake import _dispatch_committed_capture_job
            _dispatch_committed_capture_job(db, existing)
        return CaptureCompleteResponse(
            submission_id=submission_id, state=existing.state, job_id=existing.id,
            manifest_sha256=_sha(store.read(existing.manifest_object_key)),
        )
    _assert_retake_allowed(db, submission)
    source = _latest_failed_quality_job(db, user_id, submission_id, payload["source_job_id"])
    latest = db.query(CaptureJob).filter(CaptureJob.submission_id == submission_id).order_by(
        CaptureJob.created_at.desc(), CaptureJob.id.desc(),
    ).first()
    if latest is None or latest.id != source.id:
        raise HTTPException(409, "a newer capture job already exists")
    assets = _current_assets(db, submission)
    current = {asset.slot: asset for asset in assets}
    baseline = payload["baseline_assets"]
    selected = set(payload["selected_slots"])
    expected_slots = set(baseline)
    actual_slots = set(current)
    required_slots = capture_submission_required_slots(submission.capture_plan)
    if actual_slots != expected_slots or not required_slots.issubset(actual_slots):
        raise HTTPException(409, {
            "code": "retake_asset_set_changed",
            "missing_slots": sorted(expected_slots - actual_slots),
            "unexpected_slots": sorted(actual_slots - expected_slots),
            "missing_required_slots": sorted(required_slots - actual_slots),
        })
    missing = sorted(slot for slot in selected if slot not in current or current[slot].id == baseline.get(slot))
    if missing:
        raise HTTPException(422, {"missing_retake_slots": missing})
    changed_kept = sorted(slot for slot, asset_id in baseline.items() if slot not in selected and current[slot].id != asset_id)
    if changed_kept:
        raise HTTPException(409, {"retained_slots_changed": changed_kept})
    source_manifest_bytes = store.read(source.manifest_object_key)
    if _sha(source_manifest_bytes) != payload["source_manifest_sha256"]:
        raise HTTPException(409, "source manifest changed")
    manifest = json.loads(source_manifest_bytes)
    now = utcnow()
    manifest.update({
        "job_id": child_id, "parent_job_id": source.id,
        "retake_plan_id": plan_id, "retake_plan_hash": plan_hash,
        "retake_source_manifest_sha256": payload["source_manifest_sha256"],
        "retake_selected_slots": sorted(selected), "retake_completed_at": now.isoformat(),
        "assets": [{
            "asset_id": asset.id, "slot": asset.slot, "revision": asset.revision,
            "object_key": asset.object_key, "sha256": asset.sha256,
            "byte_size": asset.byte_size, "mime_type": asset.mime_type,
        } for asset in assets],
    })
    issues = _current_issues(store, manifest)
    blocked = sorted(issue.slot for issue in issues if issue.quality_gate.verdict == "block")
    if blocked:
        raise HTTPException(422, {"current_hard_block_slots": blocked})
    required_acknowledgments = {
        issue.slot: {
            "sha256": issue.sha256,
            "policy_version": issue.quality_gate.policy_version,
        }
        for issue in issues if issue.quality_gate.verdict == "warn"
    }
    supplied_acknowledgments = {
        slot: (ack.model_dump() if hasattr(ack, "model_dump") else dict(ack))
        for slot, ack in acknowledged_warnings.items()
    }
    if supplied_acknowledgments != required_acknowledgments:
        raise HTTPException(422, "explicit acknowledgment of every current warning is required")
    manifest["quality_acknowledgments"] = required_acknowledgments
    # Re-run the normal gate with exact hash/policy acknowledgments before any
    # manifest or job becomes durable.
    inspect_capture_quality(manifest, store)
    # A retake is a new paid run: admit or refuse it before the child manifest
    # is written. The book itself is still charged once (hosted_limits).
    billing_mode = hosted_limits.admit(db, user_id)
    # Whose key this run is on is said in its own manifest, not copied from the source job's (M2.10).
    manifest.pop("model_key", None)
    manifest.update(own_key.manifest_fields(billing_mode))
    key = f"users/{manifest['user_key']}/submissions/{submission_id}/pipeline/{child_id}/manifest.json"
    expected_assets = manifest["assets"]
    retained_head = store.head(key)
    if retained_head is not None:
        content = store.read(key)
        if _sha(content) != retained_head.sha256:
            raise HTTPException(409, "retained retake manifest hash mismatch")
        retained = json.loads(content)
        if (
            retained.get("parent_job_id") != source.id
            or retained.get("retake_plan_id") != plan_id
            or retained.get("retake_plan_hash") != plan_hash
            or retained.get("retake_source_manifest_sha256") != payload["source_manifest_sha256"]
            or retained.get("assets") != expected_assets
            or retained.get("quality_acknowledgments", {}) != required_acknowledgments
            or retained.get("model_key") != manifest.get("model_key")     # never run on the wrong key
        ):
            raise HTTPException(409, "retained retake manifest conflict")
        manifest = retained
        digest = _sha(content)
        now = datetime.fromisoformat(manifest["retake_completed_at"])
    else:
        content = _canonical(manifest)
        digest = _sha(content)
        handle, staged = store.staging_file()
        try:
            with handle:
                handle.write(content); handle.flush(); os.fsync(handle.fileno())
            store.put_immutable(staged, key, digest, len(content), "application/json")
        finally:
            staged.unlink(missing_ok=True)
    protocol, execution_state, generation, durable_state = protocol_for_new_capture_job()
    job = CaptureJob(
        id=child_id, submission_id=submission_id, user_id=user_id,
        job_type=source.job_type, state="queued", attempt_count=0,
        max_attempts=job_store.capture_max_attempts(), manifest_object_key=key,
        created_at=now, queued_at=now, dispatch_state="pending",
        execution_protocol=protocol, execution_state=execution_state,
        execution_generation=generation, durable_result_state=durable_state,
        billing_mode=billing_mode,
    )
    db.add(job)
    max_sequence = db.query(func.max(CaptureEvent.sequence)).filter(
        CaptureEvent.submission_id == submission_id,
    ).scalar()
    sequence = int(max_sequence if max_sequence is not None else -1) + 1
    db.add(CaptureEvent(
        event_id=f"retake-complete:{plan_id}", submission_id=submission_id,
        user_id=user_id, sequence=sequence, event_type=COMPLETED_EVENT,
        payload={"plan_id": plan_id, "plan_hash": plan_hash, "child_job_id": child_id},
        received_at=now,
    ))
    submission.state = "queued"; submission.completed_at = now; submission.updated_at = now
    db.commit()
    from app.services.capture_intake import _dispatch_committed_capture_job
    _dispatch_committed_capture_job(db, job)
    return CaptureCompleteResponse(
        submission_id=submission_id, state="queued", job_id=child_id,
        manifest_sha256=digest,
    )


def pending_plans(db: Session, store: CaptureObjectStore, user_id: str) -> list[CaptureRetakePlanView]:
    events = db.query(CaptureEvent).filter(
        CaptureEvent.user_id == user_id, CaptureEvent.event_type == PLAN_EVENT,
    ).order_by(CaptureEvent.received_at.desc()).limit(100).all()
    plans = []
    for event in events:
        active = active_plan_payload(db, event.submission_id)
        if active is None or active.get("plan_id") != event.payload.get("plan_id"):
            continue
        try:
            plans.append(get_plan(db, store, user_id, event.submission_id, event.payload.get("source_job_id")))
        except HTTPException:
            continue
    return plans
