"""Premium finalization worker for uploaded cover jobs.

This module runs after browser uploads land in object storage. It materializes
the uploaded slots, feeds them into the same harness-backed premium pipeline
used by `/premium-grading`, persists the raw premium output, and lets the API
project that result into the canonical audit read model.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict

from app.harness.cancellation import as_call_failure
from app.harness.lanes import CANDIDATE_PROGRESS_CALLBACK
from app.harness.usage_context import begin_openrouter_usage, end_openrouter_usage
from app.models.premium import PremiumGradeResult, ViewSlot
from app.services import job_store, s3_client
from app.services.harness_pipeline import harness_pipeline as premium_pipeline

logger = logging.getLogger(__name__)

_SLOT_TO_VIEW = {
    # Canonical slot-plan ids - what routes_premium_jobs persists into
    # image_s3_keys_json after legacy-name aliasing at the route boundary.
    "front_flat": ViewSlot.FRONT_FLAT,
    "back_flat": ViewSlot.BACK_FLAT,
    "front_angled": ViewSlot.FRONT_ANGLED,
    "back_angled": ViewSlot.BACK_ANGLED,
    "centerfold": ViewSlot.CENTERFOLD,
    # wo20260822B external-audit fix: raw_premium_v1 declares a "spine" slot.
    # Without this entry the jobs worker silently skipped it ("skipping
    # unsupported slot"), so raw_premium_v1 sessions could never finalize.
    # Spine rides the same generic single-view intake/lane path as
    # front_angled/centerfold; spine-stress defects are already routed
    # downstream by the existing spine_stress family lanes.
    "spine": ViewSlot.SPINE,
    # Legacy vocabulary aliases for jobs recorded before canonical-only
    # storage (kept so old queued jobs still materialize).
    "front_cover": ViewSlot.FRONT_FLAT,
    "back_cover": ViewSlot.BACK_FLAT,
    "angled_front": ViewSlot.FRONT_ANGLED,
}

_AUDIT_SINGLE_MODE = "audit_single"
_PIPELINE_ACTION_GRADING = "grading"
_PIPELINE_ACTION_AUDITING = "auditing"
_SINGLE_AUDIT_VIEWS = {ViewSlot.FRONT_FLAT.value, ViewSlot.BACK_FLAT.value}
_NO_USABLE_VIEWS_ERROR = "No usable views were processed for this comic"


class _JobTriageProgress:
    """Project candidate events into bounded, retry-safe job status updates."""

    def __init__(self, job_id: str, *, interval_seconds: float = 5.0) -> None:
        self.job_id = job_id
        self.interval_seconds = interval_seconds
        self.total = 0
        self.completed: set[str] = set()
        self.view = ""
        self.last_write = 0.0

    def __call__(self, row: Dict[str, Any]) -> None:
        event = str(row.get("event") or "")
        if event in {"view_started", "scheduled_view_started"}:
            if row.get("scheduled_chunk"):
                return
            self.view = str(row.get("view") or "")
            self.total = max(0, int(row.get("candidate_count") or 0))
            self.completed.clear()
            self._write(force=True)
            return
        if event in {"candidate_completed", "candidate_resumed"}:
            candidate_id = str(row.get("detection_id") or "")
            if candidate_id:
                self.completed.add(candidate_id)
            self._write(force=False)
        elif event in {"view_completed", "scheduled_view_completed"}:
            if row.get("scheduled_chunk"):
                return
            self._write(force=True, remaining=0)

    def _write(self, *, force: bool, remaining: int | None = None) -> None:
        now = time.monotonic()
        if not force and now - self.last_write < self.interval_seconds:
            return
        job_store.update_job(
            self.job_id,
            triage_stage=f"visual_review:{self.view}",
            triage_candidates_total=str(self.total),
            triage_candidates_remaining=str(
                max(0, self.total - len(self.completed)) if remaining is None else remaining
            ),
        )
        self.last_write = now
_FINALIZATION_UPLOAD_RETRY_LIMIT_ENV = "PREMIUM_FINALIZATION_UPLOAD_RETRY_LIMIT"
_FINALIZATION_UPLOAD_RETRY_DELAY_SEC_ENV = "PREMIUM_FINALIZATION_UPLOAD_RETRY_DELAY_SEC"
_FINALIZATION_DERIVED_SESSION_KEYS = (
    "identity",
    "metadata_edits",
    "slab_metadata",
    "slab_metadata_authority_view",
    "slab_label_crop_paths",
    "slab_book_windows",
    "intake_evidence_by_view",
    "intake_book_format",
    "intake_route_source",
    "cover_identity_evidence",
    "identity_match_verdict",
    "identity_validation_tried_variants",
    "gcd_identity_match",
    "matched_reference",
    "clean_reference_paths",
    "clean_reference_image_uris",
    "cleanReferenceImageUris",
    "clean_reference_source_by_view",
    "cover_footprints",
    # Legacy identity aliases are still consumed by a few reference helpers.
    "series_name",
    "issue_number",
    "publisher",
    "year",
)

_LOCAL_UPLOAD_DIRS = [
    Path(
        os.getenv(
            "PREMIUM_UPLOAD_DIR",
            str(Path(__file__).resolve().parents[2] / "data" / "premium_uploads"),
        )
    ),
    Path(__file__).resolve().parents[3] / "data" / "premium_uploads",
]


# ---------------------------------------------------------------------------
# Public entry point — called by FastAPI BackgroundTasks
# ---------------------------------------------------------------------------

async def run_finalization_worker(
    job_id: str,
    user_id: str,
    *,
    propagate_failure: bool = False,
) -> None:
    """
    Entry point for the finalization background task.
    Safe to run inside FastAPI's BackgroundTasks pool.

    ``propagate_failure`` (used by the Redis stream worker) re-raises after the
    job is recorded as FINAL_FAILED so the stream message is failed or
    dead-lettered instead of acknowledged.
    """
    retry_limit = _finalization_upload_retry_limit()
    retry_delay_sec = _finalization_upload_retry_delay_sec()
    attempt = 0
    usage_token, usage_run = begin_openrouter_usage(job_id, user_id)

    try:
        while True:
            logger.info("[worker] starting finalization job_id=%s attempt=%d", job_id, attempt + 1)
            job_store.update_job(
                job_id,
                status_final=job_store.FinalStatus.FINAL_RUNNING,
                stage_final="starting",
                progress_final="5",
                final_retry_count=str(attempt),
                intake_failure_evidence_json="",
            )
            try:
                result = await _run_finalization(job_id, user_id)
                usage_snapshot = usage_run.snapshot()
                result["telemetry_snapshot"] = {
                    **dict(result.get("telemetry_snapshot") or {}),
                    "openrouter_usage": usage_snapshot,
                }
                grade_record_id = _persist_provisional_grade_record(
                    job_id=job_id,
                    user_id=user_id,
                    result=result,
                )
                if grade_record_id:
                    result["grade_record_id"] = grade_record_id
                result_key = s3_client.save_result(user_id, job_id, result)
                completion_fields = {
                    "status_final": job_store.FinalStatus.FINAL_COMPLETE,
                    "stage_final": "complete",
                    "progress_final": "100",
                    "result_s3_key": result_key,
                    "openrouter_usage_json": json.dumps(usage_snapshot, sort_keys=True),
                }
                if grade_record_id:
                    completion_fields["grade_record_id"] = grade_record_id
                job_store.update_job(
                    job_id,
                    **completion_fields,
                )
                logger.info("[worker] FINAL_COMPLETE job_id=%s", job_id)
                # wo20260917A: idempotent auto-save to the user's collection.
                # Failures are logged inside the helper and never propagated
                # so a collection write issue cannot fail the finalize job.
                from app.api.routes_premium_jobs import (
                    sync_finalized_grade_to_collection,
                )

                sync_finalized_grade_to_collection(job_id)
                return
            except (Exception, asyncio.CancelledError) as caught:
                # A cancelled call under the job (a model call its client dropped) is the job's
                # failure, not the worker's; only a cancellation of this task itself passes
                # through, re-raised by as_call_failure.
                exc = as_call_failure(caught, "finalization")
                retryable, diagnostics = await _empty_views_retry_diagnostics(job_id, exc)
                if retryable and attempt < retry_limit:
                    attempt += 1
                    diagnostic_text = json.dumps(diagnostics, sort_keys=True)
                    logger.warning(
                        "[worker] retrying finalization after empty usable views job_id=%s "
                        "attempt=%d/%d delay=%.1fs diagnostics=%s",
                        job_id,
                        attempt,
                        retry_limit,
                        retry_delay_sec,
                        diagnostic_text,
                    )
                    job_store.update_job(
                        job_id,
                        status_final=job_store.FinalStatus.SYNC_SUBMITTED,
                        stage_final="waiting_for_uploads",
                        progress_final="10",
                        final_retry_count=str(attempt),
                        final_retry_reason=diagnostic_text[:500],
                        error=str(exc)[:500],
                        openrouter_usage_json=json.dumps(usage_run.snapshot(), sort_keys=True),
                    )
                    await asyncio.sleep(retry_delay_sec)
                    continue

                logger.exception("[worker] FINAL_FAILED job_id=%s: %s", job_id, exc)
                error_text = _finalization_error_text(job_id, exc, diagnostics)
                failure_fields = {
                    "status_final": job_store.FinalStatus.FINAL_FAILED,
                    "stage_final": "error",
                    "progress_final": "0",
                    "final_retry_count": str(attempt),
                    "error": error_text,
                    "openrouter_usage_json": json.dumps(
                        usage_run.snapshot(), sort_keys=True
                    ),
                }
                intake_evidence_json = _intake_failure_evidence_json(job_id)
                if intake_evidence_json:
                    failure_fields["intake_failure_evidence_json"] = (
                        intake_evidence_json
                    )
                job_store.update_job(
                    job_id,
                    **failure_fields,
                )
                if propagate_failure:
                    raise exc
                return
    finally:
        end_openrouter_usage(usage_token)


# ---------------------------------------------------------------------------
# Real finalization
# ---------------------------------------------------------------------------

def _intake_failure_evidence_json(job_id: str) -> str:
    """Serialize the failed session's intake decision for later diagnosis."""

    try:
        session = premium_pipeline.get_or_create_session(f"bulk:{job_id}")
    except Exception:  # noqa: BLE001
        return ""

    intake_by_view = dict(session.get("intake_evidence_by_view") or {})
    slab_metadata = session.get("slab_metadata")
    if not intake_by_view and not slab_metadata:
        return ""

    original_filenames = {
        str(view_name): str(view_data.get("original_filename") or "")
        for view_name, view_data in dict(session.get("views") or {}).items()
        if isinstance(view_data, dict) and view_data.get("original_filename")
    }
    payload = {
        "schema_version": "intake_failure_evidence.v1",
        "intake_book_format": session.get("intake_book_format"),
        "intake_route_source": session.get("intake_route_source"),
        "intake_evidence_by_view": intake_by_view,
        "slab_metadata": slab_metadata,
        "original_filenames_by_view": original_filenames,
    }
    try:
        return json.dumps(payload, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return ""


def _persist_provisional_grade_record(
    *,
    job_id: str,
    user_id: str,
    result: Dict[str, Any],
) -> str | None:
    """Persist a full-book result so audit lock can create a grade revision.

    Audit-single jobs intentionally remain proposal-only. Failures are non-fatal
    because the S3 result is still the durable recovery source for the job.
    """
    if result.get("pipeline_action") != _PIPELINE_ACTION_GRADING:
        return None
    if result.get("grading_status") != "pending_audit":
        return None

    existing_job = job_store.get_job(job_id) or {}
    existing_record_id = str(existing_job.get("grade_record_id") or "").strip()
    try:
        from app.core.database import get_db_session
        from app.models.db_models import PremiumGradeRecord

        with get_db_session() as db:
            if existing_record_id:
                existing = (
                    db.query(PremiumGradeRecord)
                    .filter(
                        PremiumGradeRecord.id == existing_record_id,
                        PremiumGradeRecord.user_id == user_id,
                    )
                    .first()
                )
                if existing is not None:
                    return existing.id

            premium_result = PremiumGradeResult.model_validate(result)
            record = PremiumGradeRecord(
                user_id=user_id,
                comic_id=premium_result.comic_id,
                status="draft",
                grade_result={**premium_result.model_dump(mode="json"), "job_id": job_id},
                current_grade=Decimal(premium_result.current_grade),
                potential_grade=Decimal(premium_result.potential_grade),
                grade_confidence=Decimal(str(premium_result.grade_confidence)) if premium_result.grade_confidence is not None else None,
                model_versions=premium_result.model_versions or {},
                policy_version=premium_result.policy_version or "premium_v1",
                telemetry_snapshot=premium_result.telemetry_snapshot,
            )
            db.add(record)
            db.flush()
            return record.id
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Could not persist provisional grade record for job_id=%s: %s",
            job_id,
            exc,
        )
        return None


def _premium_readiness_failure_message(status: Any, session: Dict[str, Any]) -> str:
    """Expose the exact blocked view and intake/window evidence to retries."""

    uploaded = [view.view.value for view in status.views if view.uploaded]
    crop_paths = dict(session.get("slab_label_crop_paths") or {})
    blocked_views: list[Dict[str, Any]] = []
    for view in status.views:
        if not view.uploaded or view.grading_ready:
            continue
        window = view.slab_book_window
        intake = view.intake_evidence
        blocked_views.append(
            {
                "view": view.view.value,
                "errors": list(view.validation_errors),
                "book_window_state": window.state if window else None,
                "book_window_reason": window.reason if window else None,
                "available_anchors": sorted(
                    dict(crop_paths.get(view.view.value) or {}).keys()
                ),
                "intake_format": intake.book_format.value if intake else None,
                "intake_rejections": list(intake.rejection_reasons) if intake else [],
            }
        )

    front = next(
        (view.intake_evidence for view in status.views if view.view == ViewSlot.FRONT_FLAT),
        None,
    )
    front_route = None
    if front is not None:
        front_route = {
            "format": front.book_format.value,
            "confidence": front.format_confidence,
            "holder_present": front.holder_present,
            "slab_label_present": front.slab_label_present,
            "decision_reasons": list(front.decision_reasons),
            "rejection_reasons": list(front.rejection_reasons),
            "error": front.error,
        }
    diagnostics = {
        "uploaded": uploaded,
        "blocked_views": blocked_views,
        "front_routing_evidence": front_route,
    }
    return (
        "Premium views are not grading-ready after materializing uploads: "
        + json.dumps(diagnostics, sort_keys=True)
    )


async def _run_finalization(job_id: str, user_id: str) -> Dict[str, Any]:
    """Run uploaded job images through the harness-backed premium pipeline."""
    job = job_store.get_job(job_id) or {}
    image_keys = json.loads(job.get("image_s3_keys_json") or "{}")
    comic_title = job.get("comic_title", "Unknown")
    issue_number = job.get("issue_number", "Unknown")
    job_mode = job.get("job_mode", "premium_grade")
    pipeline_action = job.get("pipeline_action") or _default_pipeline_action(job_mode)
    try:
        local_summary = json.loads(job.get("local_summary_json") or "{}")
    except (TypeError, json.JSONDecodeError):
        local_summary = {}
    if not isinstance(local_summary, dict):
        local_summary = {}
    cover_import_source_refs = local_summary.get("cover_import_source_refs") or {}
    if not isinstance(cover_import_source_refs, dict):
        cover_import_source_refs = {}
    try:
        quality_acknowledgments = json.loads(
            job.get("upload_quality_acknowledgments_json") or "{}"
        )
    except (TypeError, json.JSONDecodeError):
        quality_acknowledgments = {}
    if not isinstance(quality_acknowledgments, dict):
        quality_acknowledgments = {}

    if not image_keys:
        raise ValueError("No uploaded image keys are recorded for this job")

    comic_id = f"bulk:{job_id}"
    session = premium_pipeline.get_or_create_session(comic_id)
    _reset_finalization_session(session)
    session["job_mode"] = job_mode
    if comic_title or issue_number:
        identity_source = "user_submitted"
        if cover_import_source_refs:
            identity_source = "filename"
        premium_pipeline.set_submission_identity(
            comic_id,
            series_name=comic_title or None,
            issue_number=issue_number or None,
            source=identity_source,
        )

    job_store.update_job(job_id, stage_final="materializing_uploads", progress_final="15")
    for slot, key in image_keys.items():
        view = _SLOT_TO_VIEW.get(slot)
        if view is None:
            logger.info("[worker] skipping unsupported slot=%s job_id=%s", slot, job_id)
            continue
        source_ref = cover_import_source_refs.get(slot) or {}
        if not isinstance(source_ref, dict):
            source_ref = {}
        original_filename = str(source_ref.get("original_filename") or "").strip()
        file_bytes = await asyncio.to_thread(load_uploaded_image_bytes, key)
        upload_status = await premium_pipeline.upload_view(
            comic_id=comic_id,
            view=view,
            file_bytes=file_bytes,
            filename=original_filename or Path(key).name or f"{slot}.jpg",
            allow_low_resolution=job_mode == _AUDIT_SINGLE_MODE,
            quality_acknowledged=bool(quality_acknowledgments.get(slot, False)),
            quality_acknowledgment_source="premium_offline_finalize",
        )
        if (
            upload_status is not None
            and not upload_status.uploaded
            and upload_status.quality_gate is not None
            and not upload_status.quality_gate.allowed
        ):
            quality = upload_status.quality_gate
            failed = ", ".join(
                issue.issue for issue in quality.failing_checks
            ) or quality.verdict
            raise ValueError(
                f"Upload quality gate rejected {slot}: "
                f"verdict={quality.verdict}; checks={failed}"
            )

    status = premium_pipeline.get_session_status(comic_id)
    uploaded = [v.view.value for v in status.views if v.uploaded]
    if job_mode == _AUDIT_SINGLE_MODE:
        if not any(view in _SINGLE_AUDIT_VIEWS for view in uploaded):
            raise ValueError(
                "Single-cover audit finalization requires one uploaded flat cover view: "
                f"uploaded={uploaded}"
            )
    elif not status.ready_to_grade:
        raise ValueError(_premium_readiness_failure_message(status, session))

    job_store.update_job(job_id, stage_final="premium_pipeline", progress_final="30")
    progress_token = CANDIDATE_PROGRESS_CALLBACK.set(_JobTriageProgress(job_id))
    try:
        result = await premium_pipeline.run_pipeline(comic_id)
    finally:
        CANDIDATE_PROGRESS_CALLBACK.reset(progress_token)
    try:
        job_store.update_job(
            job_id, triage_stage="complete", triage_candidates_remaining="0"
        )
    except Exception:
        # The paid run is finished. A status line that cannot be written (Redis
        # dropped while the models ran) must not throw its result away.
        logger.warning(
            "[worker] status write failed after the pipeline finished; keeping the result job_id=%s",
            job_id, exc_info=True,
        )

    payload = result.model_dump(mode="json")
    warnings = list(payload.get("warnings") or [])
    if job_mode == _AUDIT_SINGLE_MODE:
        warnings.append(
            "Single-cover audit run: proposals are generated for human review; "
            "grading and pressing recommendations are not requested until a grading action is run."
        )
    pipeline_version = (
        job.get("pipeline_version")
        if job_mode == _AUDIT_SINGLE_MODE
        else result.policy_version or job.get("pipeline_version")
    ) or "premium_v1"
    slab_label_bypass = payload.get("grading_status") == "slab_label_authoritative"
    payload.update(
        {
            "schema_version": "premium_v1",
            "job_id": job_id,
            "pipeline": (
                "slab_label_intake"
                if slab_label_bypass
                else (
                    "audit_single_rfdetr_yolo_vlm_harness"
                    if job_mode == _AUDIT_SINGLE_MODE
                    else "rfdetr_yolo_vlm_harness"
                )
            ),
            "pipeline_version": pipeline_version,
            "generated_at": int(time.time()),
            "comic_title": comic_title,
            "issue_number": issue_number,
            "slots_processed": list(image_keys.keys()),
            "job_mode": job_mode,
            "pipeline_action": payload.get("pipeline_action") or pipeline_action,
            "grade_scope": (
                payload.get("grade_scope")
                or (
                    "audit_only"
                    if pipeline_action == _PIPELINE_ACTION_AUDITING
                    else "full_book"
                )
            ),
            "grading_status": (
                payload.get("grading_status")
                or (
                    "not_requested"
                    if pipeline_action == _PIPELINE_ACTION_AUDITING
                    else "pending_audit"
                )
            ),
            "warnings": warnings,
            "is_stub": False,
        }
    )
    return payload


def _reset_finalization_session(session: Dict[str, Any]) -> None:
    """Clear one job's derived intake state before a fresh materialization.

    Bulk jobs have distinct comic IDs, but a retry reuses the same in-memory
    session. Re-reading both slots must therefore reproduce slab/raw intake
    metadata from the current uploads rather than retaining an earlier attempt.
    """

    session["views"] = {}
    for key in _FINALIZATION_DERIVED_SESSION_KEYS:
        session.pop(key, None)


def load_uploaded_image_bytes(s3_key: str) -> bytes:
    """Read an uploaded image from object storage, with local-dev fallback."""
    clean_key = _object_key_from_uri(s3_key)
    try:
        return s3_client.get_bytes(clean_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[worker] object read failed for %s: %s", clean_key, exc)

    for root in _LOCAL_UPLOAD_DIRS:
        local_path = root / clean_key
        if local_path.exists():
            return local_path.read_bytes()
    raise FileNotFoundError(f"Uploaded image not found: {s3_key}")


_load_image_bytes = load_uploaded_image_bytes


def _finalization_upload_retry_limit() -> int:
    raw = os.getenv(_FINALIZATION_UPLOAD_RETRY_LIMIT_ENV, "3")
    try:
        return max(0, int(raw))
    except ValueError:
        logger.warning("Invalid %s=%r; using 3", _FINALIZATION_UPLOAD_RETRY_LIMIT_ENV, raw)
        return 3


def _finalization_upload_retry_delay_sec() -> float:
    raw = os.getenv(_FINALIZATION_UPLOAD_RETRY_DELAY_SEC_ENV, "10")
    try:
        return max(0.0, float(raw))
    except ValueError:
        logger.warning("Invalid %s=%r; using 10", _FINALIZATION_UPLOAD_RETRY_DELAY_SEC_ENV, raw)
        return 10.0


def _safe_json_dict(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return dict(value) if isinstance(value, dict) else {}


def _safe_json_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item) for item in raw if str(item or "").strip()]
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item or "").strip()]


def _expected_slots_for_retry(job: Dict[str, Any], image_keys: Dict[str, Any]) -> list[str]:
    required = _safe_json_list(job.get("required_slots_json"))
    if required:
        return required
    if str(job.get("job_mode") or "premium_grade") == _AUDIT_SINGLE_MODE:
        return list(image_keys.keys())
    return ["front_cover", "back_cover"]


def _view_state_validation_errors(view_state: Dict[str, Any]) -> list[str]:
    raw_errors = view_state.get("errors") or []
    if isinstance(raw_errors, str):
        raw_errors = [raw_errors]
    if not isinstance(raw_errors, list):
        return []
    return [str(error).strip() for error in raw_errors if str(error or "").strip()]


def _session_unusable_slots(
    job_id: str,
    image_keys: Dict[str, Any],
) -> tuple[list[str], list[Dict[str, Any]]]:
    comic_id = f"bulk:{job_id}"
    session = premium_pipeline.get_or_create_session(comic_id)
    views = dict(session.get("views") or {})
    unusable: list[str] = []
    validation_rejected: list[Dict[str, Any]] = []
    for slot in image_keys:
        view = _SLOT_TO_VIEW.get(slot)
        if view is None:
            continue
        view_state = views.get(view.value)
        if view_state is not None and not view_state.get("path"):
            errors = _view_state_validation_errors(view_state)
            if errors:
                validation_rejected.append({"slot": slot, "errors": errors})
            else:
                unusable.append(slot)
    return unusable, validation_rejected


def _validation_rejected_message(validation_rejected_slots: list[Dict[str, Any]]) -> str:
    messages: list[str] = []
    for entry in validation_rejected_slots:
        slot = str(entry.get("slot") or "").strip()
        raw_errors = entry.get("errors") or []
        if isinstance(raw_errors, str):
            raw_errors = [raw_errors]
        if not isinstance(raw_errors, list):
            continue
        for error in raw_errors:
            text = str(error or "").strip()
            if not text:
                continue
            messages.append(f"{slot}: {text}" if slot else text)
    return "; ".join(messages)


def _every_expected_slot_validation_rejected(diagnostics: Dict[str, Any]) -> bool:
    expected_slots = [
        str(slot)
        for slot in diagnostics.get("expected_slots", [])
        if str(slot or "").strip()
    ]
    rejected_slots = {
        str(entry.get("slot"))
        for entry in diagnostics.get("validation_rejected_slots", [])
        if isinstance(entry, dict) and str(entry.get("slot") or "").strip()
    }
    return bool(expected_slots) and all(slot in rejected_slots for slot in expected_slots)


def _validation_rejection_diagnostics(job_id: str) -> Dict[str, Any]:
    job = job_store.get_job(job_id) or {}
    image_keys = _safe_json_dict(job.get("image_s3_keys_json"))
    expected_slots = _expected_slots_for_retry(job, image_keys)
    session_unusable_slots, validation_rejected_slots = _session_unusable_slots(
        job_id,
        image_keys,
    )
    return {
        "expected_slots": expected_slots,
        "recorded_slots": sorted(str(slot) for slot in image_keys),
        "session_unusable_slots": session_unusable_slots,
        "validation_rejected_slots": validation_rejected_slots,
    }


def _finalization_error_text(
    job_id: str,
    exc: Exception,
    diagnostics: Dict[str, Any],
) -> str:
    validation_diagnostics = diagnostics or _validation_rejection_diagnostics(job_id)
    if _every_expected_slot_validation_rejected(validation_diagnostics):
        validation_message = _validation_rejected_message(
            validation_diagnostics.get("validation_rejected_slots", [])
        )
        if validation_message:
            return validation_message[:500]
    return str(exc)[:500]


async def _unreadable_slots(
    image_keys: Dict[str, Any],
    excluded_slots: set[str] | None = None,
) -> list[str]:
    excluded = excluded_slots or set()
    unreadable: list[str] = []
    for slot, key in image_keys.items():
        if slot in excluded or slot not in _SLOT_TO_VIEW or not key:
            continue
        try:
            await asyncio.to_thread(load_uploaded_image_bytes, str(key))
        except Exception:  # noqa: BLE001
            unreadable.append(slot)
    return unreadable


async def _empty_views_retry_diagnostics(
    job_id: str,
    exc: Exception,
) -> tuple[bool, Dict[str, Any]]:
    if _NO_USABLE_VIEWS_ERROR not in str(exc):
        return False, {}

    job = job_store.get_job(job_id) or {}
    image_keys = _safe_json_dict(job.get("image_s3_keys_json"))
    expected_slots = _expected_slots_for_retry(job, image_keys)
    missing_slots = [
        slot
        for slot in expected_slots
        if not str(image_keys.get(slot) or "").strip()
    ]
    session_unusable_slots, validation_rejected_slots = _session_unusable_slots(
        job_id,
        image_keys,
    )
    validation_rejected_slot_names = {
        str(entry.get("slot"))
        for entry in validation_rejected_slots
        if str(entry.get("slot") or "").strip()
    }
    diagnostics: Dict[str, Any] = {
        "reason": "no_usable_views_after_upload_materialization",
        "expected_slots": expected_slots,
        "recorded_slots": sorted(str(slot) for slot in image_keys),
        "missing_slots": missing_slots,
        "unreadable_slots": await _unreadable_slots(
            image_keys,
            excluded_slots=validation_rejected_slot_names,
        ),
        "session_unusable_slots": session_unusable_slots,
        "validation_rejected_slots": validation_rejected_slots,
    }
    retryable = (
        not _every_expected_slot_validation_rejected(diagnostics)
        and bool(
            diagnostics["missing_slots"]
            or diagnostics["unreadable_slots"]
            or diagnostics["session_unusable_slots"]
        )
    )
    return retryable, diagnostics


def _object_key_from_uri(value: str) -> str:
    """Accept either a bare key or s3://bucket/key and return the object key."""
    if value.startswith("s3://"):
        without_scheme = value[5:]
        parts = without_scheme.split("/", 1)
        return parts[1] if len(parts) == 2 else ""
    return value


def _default_pipeline_action(job_mode: str) -> str:
    return (
        _PIPELINE_ACTION_AUDITING
        if job_mode == _AUDIT_SINGLE_MODE
        else _PIPELINE_ACTION_GRADING
    )
