"""Bounded identity-only backfill for completed mobile captures."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.models.db_models import CaptureAsset, CaptureJob, CaptureSubmission
from app.models.premium import (
    ComicIssueIdentity,
    CoverIdentityEvidence,
    IdentityMatchVerdict,
    MetadataFieldEdit,
    PremiumGradeResult,
)
from app.services.capture_identity_projection import (
    identity_snapshot_from_components,
    identity_snapshot_from_result,
)
from app.services.capture_object_store import CaptureObjectStore
from app.services.cover_identity_ocr import extract_cover_identity


def _latest_complete_job(db: Session, submission: CaptureSubmission) -> CaptureJob | None:
    return db.query(CaptureJob).filter_by(
        submission_id=submission.id,
        user_id=submission.user_id,
        state="complete",
    ).order_by(CaptureJob.created_at.desc(), CaptureJob.id.desc()).first()


def _front_asset(db: Session, submission: CaptureSubmission) -> CaptureAsset | None:
    return db.query(CaptureAsset).filter_by(
        submission_id=submission.id,
        user_id=submission.user_id,
        slot="front_flat",
        state="current",
    ).order_by(CaptureAsset.revision.desc()).first()


def _needs_ocr(snapshot: dict[str, Any]) -> bool:
    return snapshot.get("status") != "identified"


async def backfill_capture_identities(
    db: Session,
    store: CaptureObjectStore,
    *,
    user_id: str,
    apply: bool,
    run_ocr: bool,
    limit: int = 20,
    submission_id: str | None = None,
    provider: Any = None,
    pipeline: Any = None,
) -> dict[str, Any]:
    """Project saved results and optionally OCR only the retained front image.

    This function does not enqueue work, invoke a detector, calculate a grade,
    or rewrite an immutable result object. Dry-run never calls OCR.
    """
    if run_ocr and not apply:
        raise ValueError("--run-ocr requires --apply so paid calls are not discarded")
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")

    query = db.query(CaptureSubmission).filter(
        CaptureSubmission.user_id == user_id,
        CaptureSubmission.state.in_(("audit_ready", "protected", "failed")),
    )
    if submission_id:
        query = query.filter(CaptureSubmission.id == submission_id)
    submissions = query.order_by(CaptureSubmission.created_at.asc()).limit(limit).all()
    summary: dict[str, Any] = {
        "scanned": len(submissions),
        "already_identified": 0,
        "result_projected": 0,
        "ocr_attempted": 0,
        "ocr_identified": 0,
        "unidentified": 0,
        "missing_result": 0,
        "missing_front": 0,
        "errors": [],
        "applied": apply,
        "detector_runs": 0,
        "grade_runs": 0,
    }

    for submission in submissions:
        current = dict(submission.identity_snapshot or {})
        if current.get("status") == "identified":
            summary["already_identified"] += 1
            continue
        job = _latest_complete_job(db, submission)
        try:
            result = None
            if job is not None and job.result_object_key:
                result = PremiumGradeResult.model_validate(json.loads(store.read(job.result_object_key)))
                snapshot = identity_snapshot_from_result(result, source="result_backfill")
            else:
                summary["missing_result"] += 1
                snapshot = identity_snapshot_from_components(
                    identity=None,
                    evidence=None,
                    source="failed_capture_backfill",
                )
            if not _needs_ocr(snapshot):
                summary["result_projected"] += 1
            elif run_ocr:
                asset = _front_asset(db, submission)
                if asset is None:
                    summary["missing_front"] += 1
                else:
                    summary["ocr_attempted"] += 1
                    handle, staged_path = store.staging_file()
                    try:
                        with handle:
                            handle.write(store.read(asset.object_key))
                        evidence = await extract_cover_identity(staged_path, provider=provider)
                    finally:
                        Path(staged_path).unlink(missing_ok=True)
                    if pipeline is None:
                        from app.services.harness_pipeline import harness_pipeline

                        pipeline = harness_pipeline
                    session = {
                        "comic_id": result.comic_id if result else submission.comic_id or submission.id,
                        "identity": result.identity.model_dump(mode="json") if result and result.identity else None,
                        "metadata_edits": [item.model_dump(mode="json") for item in result.metadata_edits] if result else [],
                        "intake_route_source": "unified_vlm",
                        "cover_identity_evidence": evidence.model_dump(mode="json"),
                    }
                    pipeline._apply_cover_identity_evidence(
                        session,
                        evidence,
                        replace_existing=False,
                    )
                    await pipeline._maybe_confirm_identity_with_gcd(session)
                    snapshot = identity_snapshot_from_components(
                        identity=ComicIssueIdentity.model_validate(session["identity"]) if session.get("identity") else None,
                        evidence=CoverIdentityEvidence.model_validate(session["cover_identity_evidence"]),
                        verdict=IdentityMatchVerdict.model_validate(session["identity_match_verdict"]) if session.get("identity_match_verdict") else None,
                        metadata_edits=[MetadataFieldEdit.model_validate(item) for item in session.get("metadata_edits") or []],
                        source="identity_backfill_ocr",
                    )
                    if snapshot["status"] == "identified":
                        summary["ocr_identified"] += 1
            if snapshot["status"] not in {"identified", "partial"}:
                summary["unidentified"] += 1
            if apply:
                submission.identity_snapshot = snapshot
                db.commit()
        except Exception as exc:  # bounded maintenance report; continue other rows
            db.rollback()
            summary["errors"].append({
                "submission_id": submission.id,
                "error_class": type(exc).__name__,
            })
    return summary
