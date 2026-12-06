#!/usr/bin/env python
"""GPU worker for immutable mobile capture manifests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import signal
import socket
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.harness.usage_context import (  # noqa: E402
    OpenRouterJobBudgetExceeded,
    OpenRouterKeyProblem,
    _max_attempts_per_job,
    end_openrouter_usage,
    ensure_openrouter_usage,
)
from app.core.database import get_db_session, init_db  # noqa: E402
from app.services import capture_attempt_record  # noqa: E402
from app.services import job_model_key  # noqa: E402
from app.services import job_store  # noqa: E402
from app.services.own_key import pause_failure  # noqa: E402
from app.services.capture_execution import (  # noqa: E402
    DURABLE_EXECUTION_PROTOCOL,
    LEGACY_EXECUTION_PROTOCOL,
    CaptureExecutionClaim,
    capture_execution_delivery_is_bound,
    capture_execution_protocol,
    claim_capture_execution,
    durable_execution_enabled,
    record_capture_result_ready,
    record_capture_terminal_failure,
)
from app.services.capture_object_store import get_capture_object_store  # noqa: E402
from app.services.capture_quality import (  # noqa: E402
    CaptureInputQualityError,
    inspect_capture_quality,
)
from app.harness.cancellation import as_call_failure  # noqa: E402
from app.services.premium_vlm_worker import _run_finalization  # noqa: E402


logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("capture_gpu_worker")
shutdown = False


def request_shutdown(signum: int, _frame: object) -> None:
    global shutdown
    logger.info("received signal %s; stopping after current capture job", signum)
    shutdown = True


def _pipeline_object_key(object_key: str) -> str:
    prefix = os.getenv("CAPTURE_S3_PREFIX", "capture-archive").strip("/")
    return f"{prefix}/{object_key}" if prefix else object_key


class CaptureAttemptsExhausted(RuntimeError):
    """A legacy redelivery arrived past CAPTURE_JOB_MAX_ATTEMPTS."""


def _worker_id() -> str:
    return (os.getenv("CAPTURE_WORKER_NAME") or f"{socket.gethostname()}-{os.getpid()}")[:160]


def _v1_generation(payload: dict[str, str]) -> int | None:
    if payload.get("execution_protocol") != DURABLE_EXECUTION_PROTOCOL:
        return None
    try:
        generation = int(payload.get("execution_generation") or "")
    except (TypeError, ValueError):
        return None
    return generation if generation > 0 else None


def _republish_legacy_completion(message_id: str, job_id: str) -> bool:
    """Finish a legacy redelivery whose hash is already FINAL_COMPLETE (#153).

    The hash is set only after the result object is written, so the paid
    work is done. Re-publish the completion with the same result key and
    digest (the ingester treats a same-key event on a complete job as a
    no-op) and ACK, instead of resetting the hash and paying again. Returns
    True when the delivery is handled here: republished, or held pending
    because Redis or the store could not be read.
    """
    try:
        job = job_store.get_job(job_id) or {}
        if job.get("status_final") != job_store.FinalStatus.FINAL_COMPLETE:
            return False
        result_key = job.get("result_s3_key") or ""
        stored = get_capture_object_store().head(result_key) if result_key else None
        expected = job.get("result_sha256") or ""
        if stored is None or (expected and stored.sha256 != expected):
            logger.error("capture hash complete without a verifiable result; holding job_id=%s", job_id)
            return True
        attempt = job.get("result_attempt")
        started = job.get("result_worker_started_at")
        job_store.complete_capture_job(
            message_id,
            job_id,
            result_key,
            stored.sha256,
            attempt_count=int(attempt) if attempt else None,
            worker_started_at=float(started) if started else None,
        )
    except Exception:
        logger.exception("capture completion republish unavailable; leaving pending job_id=%s", job_id)
        return True
    logger.info("capture job already complete; republished result job_id=%s", job_id)
    return True


def _republish_recorded_result(message_id: str, job_id: str, user_id: str, folder: str) -> bool:
    """Finish a legacy redelivery whose result is on record in the photo store (#172).

    The hash check above sees nothing when Redis dropped before FINAL_COMPLETE
    was set, or lost its state after. The worker also names a written result
    in the photo store (capture_attempt_record), which Redis cannot lose. Set
    the hash from that record, publish the completion and ACK: no attempt is
    counted and nothing is paid for twice. Returns True when the delivery is
    handled here: republished, or held pending because the record, the result
    object or Redis could not be read.
    """
    try:
        store = get_capture_object_store()
        recorded = capture_attempt_record.recorded_result(store, folder, job_id)
        if recorded is None:
            return False
        stored = store.head(recorded.result_key)
        if stored is None or stored.sha256 != recorded.result_sha256:
            logger.error("capture result on record does not verify; holding job_id=%s", job_id)
            return True
        if job_store.get_job(job_id) is None:
            # Redis lost the hash. create_job gives the new one its expiry.
            job_store.create_job(job_id, user_id)
        started = recorded.worker_started_at
        job_store.update_job(
            job_id,
            status_final=job_store.FinalStatus.FINAL_COMPLETE,
            stage_final="complete",
            progress_final="100",
            result_s3_key=recorded.result_key,
            result_sha256=stored.sha256,
            result_attempt=str(recorded.attempt),
            result_worker_started_at="" if started is None else str(started),
        )
        job_store.complete_capture_job(
            message_id,
            job_id,
            recorded.result_key,
            stored.sha256,
            attempt_count=recorded.attempt,
            worker_started_at=started,
        )
    except Exception:
        logger.exception("capture recorded result republish unavailable; leaving pending job_id=%s", job_id)
        return True
    logger.info(
        "capture result was on record; republished without a new run job_id=%s attempt=%s",
        job_id, recorded.attempt,
    )
    return True


async def _process_delivery(
    message_id: str,
    payload: dict[str, str],
    *,
    authorized_previous_budget_limit: int | None = None,
) -> None:
    worker_t0 = time.perf_counter()
    worker_started_at = time.time()
    job_id = payload.get("job_id", "").strip()
    user_id = payload.get("user_id", "").strip()
    manifest_key = payload.get("manifest_key", "").strip()
    if not job_id or not user_id or not manifest_key:
        raise ValueError("capture dispatch message is incomplete")

    requested_protocol = payload.get("execution_protocol")
    generation = _v1_generation(payload)
    v1_claim: CaptureExecutionClaim | None = None
    v1_result_ready = False
    legacy_result_written = False
    if requested_protocol is not None:
        # A versioned entry must never be interpreted as legacy.  Leaving it
        # pending is safer than consuming work that cannot prove its claim.
        if generation is None or not durable_execution_enabled():
            logger.error("capture v1 job held: protocol gate/payload invalid job_id=%s", job_id)
            return
        submission_id = payload.get("submission_id")
        if not isinstance(submission_id, str) or not submission_id:
            logger.error("capture v1 submission binding missing; leaving pending job_id=%s", job_id)
            return
        if not os.getenv("DATABASE_URL", "").strip():
            logger.error("capture v1 DB URL unavailable; leaving pending job_id=%s", job_id)
            return
        try:
            with get_db_session() as db:
                v1_claim = claim_capture_execution(
                    db,
                    job_id=job_id,
                    user_id=user_id,
                    manifest_object_key=manifest_key,
                    submission_id=submission_id,
                    generation=generation,
                    worker_id=_worker_id(),
                )
        except Exception:
            logger.exception("capture v1 DB claim unavailable; leaving pending job_id=%s", job_id)
            return
        if v1_claim is None:
            try:
                with get_db_session() as db:
                    bound = capture_execution_delivery_is_bound(
                        db,
                        job_id=job_id,
                        user_id=user_id,
                        manifest_object_key=manifest_key,
                        submission_id=submission_id,
                    )
            except Exception:
                logger.exception("capture v1 binding lookup unavailable; leaving pending job_id=%s", job_id)
                return
            if not bound:
                logger.error("capture v1 binding rejected; leaving pending job_id=%s", job_id)
                return
            # A bound second delivery, stale worker, or terminal/ready job
            # cannot turn into inference or mutate another claim.
            job_store.ack_capture_job(message_id)
            return
    elif durable_execution_enabled():
        # Fieldless deliveries are legacy only when their authoritative DB row
        # says so. A missing v1 field must never downgrade into paid work.
        if not os.getenv("DATABASE_URL", "").strip():
            logger.error("capture gate-on DB URL unavailable; leaving pending job_id=%s", job_id)
            return
        try:
            with get_db_session() as db:
                stored_protocol = capture_execution_protocol(db, job_id)
        except Exception:
            logger.exception("capture gate-on DB lookup unavailable; leaving pending job_id=%s", job_id)
            return
        if stored_protocol != LEGACY_EXECUTION_PROTOCOL:
            logger.error("capture fieldless delivery is not proven legacy; leaving pending job_id=%s", job_id)
            return

    if v1_claim is None and _republish_legacy_completion(message_id, job_id):
        return
    # Legacy only: this job's attempt records in the photo store (#172).
    record_folder: str | None = None
    if v1_claim is None:
        record_folder = capture_attempt_record.job_folder(manifest_key, job_id)
        if record_folder is None:
            logger.error(
                "capture manifest key is not in the job's own folder; the attempt cap rests on Redis alone job_id=%s",
                job_id,
            )
        elif _republish_recorded_result(message_id, job_id, user_id, record_folder):
            return

    # The v1 claim incremented PostgreSQL attempt_count atomically. Redis is
    # transport only, so a Redis outage cannot strand a freshly claimed v1 job.
    attempt = v1_claim.attempt_count if v1_claim is not None else job_store.next_capture_attempt(job_id)
    usage_run = None
    own_key_job = False      # set from the manifest: the job runs on its owner's model key (M2.10)
    try:
        if v1_claim is None:
            previous = job_store.get_job(job_id) or {}
            previous_budget_failure = previous.get("error") == OpenRouterJobBudgetExceeded.__name__
            bounded_operator_recovery = (
                authorized_previous_budget_limit is not None
                and 0 < authorized_previous_budget_limit < _max_attempts_per_job()
            )
            if previous_budget_failure and not bounded_operator_recovery:
                # Older workers left budget failures pending for automatic
                # replay. Do not reset that hard stop and repeat paid work.
                # A separately approved operator runner may supply the old
                # limit only with a strictly larger, still finite new limit.
                # The queue loop never supplies this argument.
                raise OpenRouterJobBudgetExceeded(
                    f"A previous attempt exhausted the processing budget for {job_id}"
                )
            if record_folder is not None:
                # Redis may have lost its count (#172); the photo store has
                # not. A store that does not answer raises, and the failure
                # path below handles it with no paid work.
                attempt = max(attempt, 1 + capture_attempt_record.last_started(
                    get_capture_object_store(), record_folder, job_store.capture_max_attempts(),
                ))
            if attempt > job_store.capture_max_attempts():
                # A run that died mid-inference (OOM, restart) never reached
                # the failure-path cap check. The Redis attempt counter spans
                # restarts, so enforce the cap before any paid work; the
                # failure path below dead-letters it (attempt >= max).
                raise CaptureAttemptsExhausted(
                    f"capture job {job_id} attempt {attempt} exceeds the attempt cap"
                )
        manifest_t0 = time.perf_counter()
        store = get_capture_object_store()
        manifest = json.loads(store.read(manifest_key))
        if manifest.get("job_id") != job_id or manifest.get("submission_id") is None:
            raise ValueError("capture manifest identity mismatch")
        if v1_claim is not None and manifest.get("submission_id") != payload.get("submission_id"):
            raise ValueError("capture v1 manifest submission mismatch")
        image_keys = {
            item["slot"]: _pipeline_object_key(item["object_key"])
            for item in manifest.get("assets", [])
        }
        if not image_keys:
            raise ValueError("capture manifest contains no assets")
        own_key_job = manifest.get("model_key") == "own"
        manifest_read_ms = round((time.perf_counter() - manifest_t0) * 1000, 1)

        queued_at = float(payload.get("queued_at") or 0)
        queue_wait_ms = (
            round(max(0.0, worker_started_at - queued_at) * 1000, 1)
            if queued_at > 0
            else None
        )

        job_store.create_job(job_id, user_id, slots=list(image_keys))
        job_store.update_job(
            job_id,
            status_final=job_store.FinalStatus.FINAL_RUNNING,
            stage_final="materializing_uploads",
            progress_final="5",
            image_s3_keys_json=json.dumps(image_keys, sort_keys=True),
            job_mode="premium_grade",
            pipeline_action="grading",
            pipeline_version="capture_manifest_v1",
            capture_submission_id=str(manifest["submission_id"]),
        )
        usage_token, usage_run = ensure_openrouter_usage(job_id, user_id)
        try:
            if own_key_job:
                # This job runs on its owner's model key (alpha M2.10). The control plane sealed it
                # for this job. Without it the job stops here, before any paid call: it must never
                # run on the key this worker started with.
                job_key = job_model_key.unseal(job_id)
                if not job_key:
                    raise OpenRouterKeyProblem("unavailable")
                usage_run.api_key = job_key
            # Check all immutable originals before any paid inference. Only
            # hash- and policy-bound acknowledgments may reach finalization.
            acknowledgments = await asyncio.to_thread(inspect_capture_quality, manifest, store)
            job_store.update_job(
                job_id,
                upload_quality_acknowledgments_json=json.dumps(acknowledgments, sort_keys=True),
            )
            if record_folder is not None:
                # On record before the first paid call. If it cannot be
                # written the run does not start (#172).
                capture_attempt_record.record_start(
                    store,
                    record_folder,
                    job_id=job_id,
                    attempt=attempt,
                    worker=_worker_id(),
                    message_id=message_id,
                    started_at=worker_started_at,
                )
            finalization_t0 = time.perf_counter()
            result = await _run_finalization(job_id, user_id)
            if usage_run.key_problem:
                # The provider refused the owner's key during the run. The callers above swallowed it
                # and the pipeline returned a result made without the models; it is not delivered.
                raise OpenRouterKeyProblem(usage_run.key_problem)
        finally:
            try:
                job_store.update_job(
                    job_id,
                    openrouter_usage_json=json.dumps(usage_run.snapshot(), sort_keys=True),
                )
            except Exception:
                # A telemetry publication failure must not replace the
                # original exception and turn a hard stop into a retry.
                logger.exception("capture usage snapshot publication failed job_id=%s", job_id)
            finally:
                if usage_token is not None:
                    end_openrouter_usage(usage_token)
        finalization_ms = round((time.perf_counter() - finalization_t0) * 1000, 1)
        result["telemetry_snapshot"] = {
            **dict(result.get("telemetry_snapshot") or {}),
            "openrouter_usage": usage_run.snapshot(),
            "capture_worker_timing": {
                "queue_wait_ms": queue_wait_ms,
                "manifest_read_ms": manifest_read_ms,
                "pre_finalization_ms": round(
                    (finalization_t0 - worker_t0) * 1000,
                    1,
                ),
                "finalization_ms": finalization_ms,
                "attempt": attempt,
            },
        }
        result["capture_submission_id"] = manifest["submission_id"]
        result["capture_manifest_schema"] = manifest.get("schema_version")
        encoded = json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(encoded).hexdigest()
        result_key = (
            f"users/{manifest['user_key']}/submissions/{manifest['submission_id']}/"
            f"pipeline/{job_id}/result-{digest}.json"
        )
        handle, staged_path = store.staging_file()
        result_write_t0 = time.perf_counter()
        try:
            with handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            store.put_immutable(
                staged_path,
                result_key,
                digest,
                len(encoded),
                "application/json",
            )
        finally:
            staged_path.unlink(missing_ok=True)
        result_write_ms = round((time.perf_counter() - result_write_t0) * 1000, 1)
        if record_folder is not None:
            try:
                # Name the result where Redis cannot lose it (#172): if the
                # hash or the completion below never lands, the redelivery
                # republishes this result instead of paying again.
                capture_attempt_record.record_completed(
                    store,
                    record_folder,
                    job_id=job_id,
                    attempt=attempt,
                    result_key=result_key,
                    result_sha256=digest,
                    result_byte_size=len(encoded),
                    worker_started_at=worker_started_at,
                )
            except Exception:
                # The result object is written and the hash below still names it.
                logger.exception("capture result written but not put on record job_id=%s", job_id)
        if v1_claim is not None:
            try:
                with get_db_session() as db:
                    v1_result_ready = record_capture_result_ready(
                        db,
                        job_id=job_id,
                        generation=v1_claim.generation,
                        claim_token=v1_claim.claim_token,
                        result_key=result_key,
                        result_sha256=digest,
                        result_byte_size=len(encoded),
                        result_schema_version="premium_result_v1",
                    )
            except Exception:
                logger.exception("capture v1 result-ready commit unavailable; holding job_id=%s", job_id)
                return
            if not v1_result_ready:
                logger.error("capture v1 result-ready fence rejected; holding job_id=%s", job_id)
                return
        publish_t0 = time.perf_counter()
        legacy_result_written = v1_claim is None
        job_store.update_job(
            job_id,
            status_final=job_store.FinalStatus.FINAL_COMPLETE,
            stage_final="complete",
            progress_final="100",
            result_s3_key=result_key,
            result_sha256=digest,
            result_attempt=str(attempt),
            result_worker_started_at=str(worker_started_at),
        )
        if v1_claim is not None:
            job_store.complete_capture_job(
                message_id,
                job_id,
                result_key,
                digest,
                attempt_count=attempt,
                worker_started_at=worker_started_at,
                execution_protocol=DURABLE_EXECUTION_PROTOCOL,
                execution_generation=v1_claim.generation,
            )
        else:
            # Retain the exact legacy call/payload contract while the feature
            # gate is off and for all historical rows.
            job_store.complete_capture_job(
                message_id,
                job_id,
                result_key,
                digest,
                attempt_count=attempt,
                worker_started_at=worker_started_at,
            )
        publish_ms = round((time.perf_counter() - publish_t0) * 1000, 1)
        worker_total_ms = round((time.perf_counter() - worker_t0) * 1000, 1)
        job_store.update_job(
            job_id,
            worker_timing_json=json.dumps(
                {
                    "queue_wait_ms": queue_wait_ms,
                    "manifest_read_ms": manifest_read_ms,
                    "pre_finalization_ms": round(
                        (finalization_t0 - worker_t0) * 1000,
                        1,
                    ),
                    "finalization_ms": finalization_ms,
                    "result_write_ms": result_write_ms,
                    "completion_publish_ms": publish_ms,
                    "worker_total_ms": worker_total_ms,
                    "attempt": attempt,
                },
                sort_keys=True,
            ),
        )
        if own_key_job:
            job_model_key.forget(job_id)        # the job is done: its owner's key is no longer needed
        logger.info(
            "capture job complete job_id=%s attempt=%s worker_total_ms=%.1f",
            job_id,
            attempt,
            worker_total_ms,
        )
    except (Exception, asyncio.CancelledError) as caught:
        # A cancelled call under the job (a model call its client dropped) is this job's
        # failure, retried like any transient error; only a cancellation of the worker task
        # itself passes through, re-raised by as_call_failure. On 2026-10-11 one such judge
        # call ended the process instead.
        exc = as_call_failure(caught, "capture finalization")
        input_quality = isinstance(exc, CaptureInputQualityError)
        quality_failure_json = exc.failure.model_dump_json() if input_quality else ""
        if v1_claim is not None:
            # Once ready, an immutable result is already durable.  A Redis
            # notification/ACK failure must not be relabeled as a failed run or
            # authorize another inference attempt; the ingester's bounded DB
            # scan will recover it.
            if v1_result_ready:
                logger.exception("capture v1 post-ready notification failed; result remains durable job_id=%s", job_id)
                return
            try:
                with get_db_session() as db:
                    terminalized = record_capture_terminal_failure(
                        db,
                        job_id=job_id,
                        generation=v1_claim.generation,
                        claim_token=v1_claim.claim_token,
                        error_class=exc.__class__.__name__,
                        failure_json=quality_failure_json,
                    )
            except Exception:
                logger.exception("capture v1 terminal fence unavailable; holding job_id=%s", job_id)
                return
            if not terminalized:
                # Do not let a stale worker fail a newer claim.  Its source
                # message can be discarded only after the DB CAS rejected it.
                job_store.ack_capture_job(message_id)
                return
            try:
                job_store.fail_capture_job(
                    message_id,
                    job_id,
                    attempt,
                    exc.__class__.__name__,
                    retryable=False,
                    failure_json=quality_failure_json or json.dumps(
                        {
                            "code": "processing_failed",
                            "message": "Grading could not finish. Your originals are saved.",
                            "retryable": False,
                        },
                        sort_keys=True,
                    ),
                    worker_started_at=worker_started_at,
                    execution_protocol=DURABLE_EXECUTION_PROTOCOL,
                    execution_generation=v1_claim.generation,
                )
            except Exception:
                logger.exception("capture v1 terminal notification failed after durable fence job_id=%s", job_id)
            logger.exception("capture v1 job terminally failed job_id=%s", job_id)
            return
        if legacy_result_written or isinstance(exc, job_store.JobAlreadyComplete):
            # The result object is written and the hash says FINAL_COMPLETE
            # (#153). Neither relabel it retry_pending nor dead-letter a
            # written success: leave the entry pending, and its redelivery
            # republishes the same result without paid inference.
            logger.exception("capture legacy result written; completion left pending job_id=%s", job_id)
            return
        # The owner's own key was refused, or could not be read (alpha M2.10): a pause. The job ends
        # here, is not tried again by the worker, and its owner can resume it.
        key_problem = (usage_run.key_problem if usage_run is not None else None) or (
            exc.kind if isinstance(exc, OpenRouterKeyProblem) else None)
        budget_exhausted = not key_problem and (isinstance(exc, OpenRouterJobBudgetExceeded) or bool(
            usage_run is not None and usage_run.snapshot()["budget_exhausted"]
        ))
        error_class = (OpenRouterKeyProblem.__name__ if key_problem
                       else OpenRouterJobBudgetExceeded.__name__ if budget_exhausted else exc.__class__.__name__)
        failure_json = quality_failure_json or (
            json.dumps(pause_failure(key_problem), sort_keys=True) if key_problem else
            json.dumps({
                "code": "processing_failed",
                "message": "Processing reached its allowed limit. Your originals are saved. This set needs review before another attempt.",
                "retryable": False,
            }, sort_keys=True)
            if budget_exhausted else ""
        )
        dead_lettered = job_store.fail_capture_job(
            message_id,
            job_id,
            attempt,
            error_class,
            retryable=not budget_exhausted and not input_quality and not key_problem,
            failure_json=failure_json,
            worker_started_at=worker_started_at,
        )
        if own_key_job and dead_lettered:
            job_model_key.forget(job_id)        # the job has ended: its owner's key is no longer needed
        job_store.update_job(
            job_id,
            status_final=(
                job_store.FinalStatus.FINAL_FAILED
                if dead_lettered
                else job_store.FinalStatus.FINAL_RUNNING
            ),
            stage_final="error" if dead_lettered else "retry_pending",
            error=error_class[:100],
            failure_json=failure_json if dead_lettered else "",
        )
        logger.exception(
            "capture job failed job_id=%s attempt=%s dead_lettered=%s",
            job_id,
            attempt,
            dead_lettered,
        )


async def main() -> None:
    if job_store.queue_mode() != "redis":
        raise SystemExit("capture GPU worker requires JOB_QUEUE_MODE=redis")
    if durable_execution_enabled():
        database_url = os.getenv("DATABASE_URL", "").strip()
        if not database_url:
            raise SystemExit(
                "DATABASE_URL is required when CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED=true"
            )
        # Do not let get_db_session silently initialize its local fallback.
        init_db(database_url)
    try:
        # The legacy attempt records (#172) need a store that can say "not there".
        capture_attempt_record.require_store_that_reports_absence(get_capture_object_store())
    except capture_attempt_record.AttemptRecordUnavailable as exc:
        raise SystemExit(f"capture GPU worker cannot start: {exc}") from exc
    job_store.ensure_capture_group()
    consumer = os.getenv("CAPTURE_WORKER_NAME") or f"{socket.gethostname()}-{os.getpid()}"
    logger.info("capture GPU worker ready consumer=%s", consumer)
    while not shutdown:
        item = job_store.read_capture_job(consumer_name=consumer)
        if item is None:
            await asyncio.sleep(0)
            continue
        await process(*item, consumer_name=consumer)


def _consumer_name() -> str:
    return os.getenv("CAPTURE_WORKER_NAME") or f"{socket.gethostname()}-{os.getpid()}"


def _claim_refresh_interval_s() -> float | None:
    """Seconds between refreshes of a running legacy job's stream entry.

    A third of CAPTURE_JOB_RECLAIM_IDLE_MS (10 s for compose's 30000), so two
    refreshes can fail before another consumer may reclaim the entry.
    CAPTURE_JOB_HEARTBEAT_MS may shorten it but never lengthen it. None when
    the idle time is too short to refresh inside it.
    """
    ceiling_ms = job_store.capture_reclaim_idle_ms() // 3
    if ceiling_ms <= 0:
        return None
    try:
        requested_ms = int(os.getenv("CAPTURE_JOB_HEARTBEAT_MS", "").strip() or ceiling_ms)
    except ValueError:
        requested_ms = ceiling_ms
    if requested_ms <= 0:
        requested_ms = ceiling_ms
    return min(requested_ms, ceiling_ms) / 1000


# A legacy run longer than this ends the process; see _LegacyClaimRefresh.
# Default 5 h: 3.3x the longest capture run on record, 91.3 min (finalization
# 5,471,076.5 ms on 2026-09-02; median of 42 recorded runs 8.5 min).
CAPTURE_JOB_MAX_RUN_SECONDS_DEFAULT = 18000.0
CAPTURE_RUN_TIMEOUT_EXIT_CODE = 75  # EX_TEMPFAIL; Docker's restart policy restarts the worker
_exit_process = os._exit  # the watchdog's exit; tests stub it


def _legacy_max_run_s(interval: float) -> float | None:
    """CAPTURE_JOB_MAX_RUN_SECONDS for a legacy run, never under 3 refreshes.

    Unset, empty or unparseable: the default. 0 or negative: no limit (None),
    with a warning, since a hung worker then holds its entry forever.
    """
    raw = os.getenv("CAPTURE_JOB_MAX_RUN_SECONDS", "").strip()
    seconds = CAPTURE_JOB_MAX_RUN_SECONDS_DEFAULT
    if raw:
        try:
            seconds = float(raw)
        except ValueError:
            seconds = float("nan")
        if not abs(seconds) < float("inf"):  # nan or inf
            logger.warning("CAPTURE_JOB_MAX_RUN_SECONDS=%r is invalid; using %.0f", raw, CAPTURE_JOB_MAX_RUN_SECONDS_DEFAULT)
            seconds = CAPTURE_JOB_MAX_RUN_SECONDS_DEFAULT
    if seconds <= 0:
        logger.warning("CAPTURE_JOB_MAX_RUN_SECONDS=%s: max run time disabled; a hung legacy run keeps its entry", raw)
        return None
    return max(seconds, 3 * interval)


class _LegacyClaimRefresh:
    """Keep a running legacy job's entry fresh so XAUTOCLAIM cannot hand it to
    a second consumer while this run is alive (#151).

    A daemon thread, not an asyncio task, so inference that blocks the event
    loop cannot starve it. It stops when the run returns or raises and dies
    with the process, so a dead worker's entry still ages past the idle time.

    It is also the run's watchdog. A hung run cannot be interrupted from here,
    and letting another consumer take the entry while it may still finish is
    the #151 duplicate run. So past the max run time the thread stops
    refreshing and ends the process. Docker restarts the worker, and the
    redelivery counts an attempt (#152) or republishes a written result (#153).
    """

    def __init__(self, message_id: str, consumer: str, job_id: str = "") -> None:
        import threading  # here, not at the top, so this file's cited lines stay put

        self.message_id = message_id
        self.consumer = consumer
        self.job_id = job_id
        self.interval = _claim_refresh_interval_s()
        self.max_run = _legacy_max_run_s(self.interval) if self.interval is not None else None
        self.started = time.monotonic()
        self.stop = threading.Event()
        self.thread = threading.Thread(
            target=self._run, name=f"capture-claim-heartbeat-{message_id}", daemon=True,
        )

    def _end_process(self) -> None:
        if self.stop.is_set():
            return  # the run ended meanwhile
        logger.error(
            "capture legacy run passed its max run time (CAPTURE_JOB_MAX_RUN_SECONDS=%.0f); "
            "ending the worker process job_id=%s message_id=%s consumer=%s elapsed_s=%.1f exit_code=%s",
            self.max_run, self.job_id, self.message_id, self.consumer,
            time.monotonic() - self.started, CAPTURE_RUN_TIMEOUT_EXIT_CODE,
        )
        for handler in logging.getLogger().handlers:
            try:
                handler.flush()
            except Exception:  # noqa: BLE001
                pass
        _exit_process(CAPTURE_RUN_TIMEOUT_EXIT_CODE)

    def _next_wait(self) -> float:
        if self.max_run is None:
            return self.interval
        return max(0.0, min(self.interval, self.started + self.max_run - time.monotonic()))

    def _run(self) -> None:
        while not self.stop.wait(self._next_wait()):
            if self.max_run is not None and time.monotonic() - self.started >= self.max_run:
                self._end_process()
                return
            try:
                owned = job_store.refresh_capture_job_claim(self.message_id, self.consumer)
            except Exception:  # noqa: BLE001  a Redis blip; the next tick retries
                logger.warning("capture claim refresh failed message_id=%s", self.message_id, exc_info=True)
                continue
            if not owned:
                if not self.stop.is_set():
                    logger.warning(
                        "capture claim refresh stopped: entry not pending for consumer=%s message_id=%s",
                        self.consumer,
                        self.message_id,
                    )
                return

    def __enter__(self) -> None:
        if self.interval is not None:
            self.thread.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop.set()
        if self.thread.is_alive():
            self.thread.join(timeout=self.interval)


async def process(
    message_id: str,
    payload: dict[str, str],
    *,
    authorized_previous_budget_limit: int | None = None,
    consumer_name: str | None = None,
) -> None:
    if payload.get("execution_protocol") is not None:
        # v1: the DB claim CAS already rejects a second delivery.
        await _process_delivery(
            message_id, payload, authorized_previous_budget_limit=authorized_previous_budget_limit,
        )
        return
    with _LegacyClaimRefresh(message_id, consumer_name or _consumer_name(), payload.get("job_id", "")):
        await _process_delivery(
            message_id, payload, authorized_previous_budget_limit=authorized_previous_budget_limit,
        )


if __name__ == "__main__":
    signal.signal(signal.SIGINT, request_shutdown)
    signal.signal(signal.SIGTERM, request_shutdown)
    asyncio.run(main())
