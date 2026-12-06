#!/usr/bin/env python
"""Consume worker completion events and commit verified results on Plex."""

from __future__ import annotations

import logging
import os
import socket
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.database import get_db_session, init_db  # noqa: E402
from app.services import job_store  # noqa: E402
from app.services.capture_object_store import get_capture_object_store  # noqa: E402
from app.services.capture_execution import durable_execution_enabled  # noqa: E402
from app.services.capture_result_ingester import (  # noqa: E402
    DurableResultReconcileCursor,
    ingest_capture_failure,
    ingest_capture_result,
    reconcile_durable_result_ready_jobs,
    requeue_queued_capture_jobs,
)


logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("capture_result_ingester")
durable_result_reconcile_cursor = DurableResultReconcileCursor()


def reconcile_queued_jobs() -> None:
    """Best-effort durable-outbox reconciliation; Redis remains transport only."""
    try:
        with get_db_session() as db:
            count = requeue_queued_capture_jobs(db)
        if count:
            logger.info("reconciled queued capture jobs requeued=%s", count)
    except Exception:
        # Strict Redis mode intentionally leaves the committed jobs pending for
        # the next bounded retry; never terminate result ingestion over this.
        logger.exception("capture dispatch reconciliation failed")


def reconcile_durable_result_ready() -> None:
    """Boundedly repair only v1 result-ready notification loss, never work."""
    if not durable_execution_enabled():
        return
    try:
        with get_db_session() as db:
            count = reconcile_durable_result_ready_jobs(
                db,
                get_capture_object_store(),
                cursor=durable_result_reconcile_cursor,
            )
        if count:
            logger.info("reconciled durable capture results ingested=%s", count)
    except Exception:
        logger.exception("capture durable result reconciliation failed")


def _optional_generation(payload: dict[str, str]) -> int | None:
    try:
        generation = int(payload["execution_generation"])
    except (KeyError, TypeError, ValueError):
        return None
    return generation if generation > 0 else None


def main() -> None:
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise SystemExit("DATABASE_URL is required")
    init_db(database_url)
    store = get_capture_object_store()
    consumer = os.getenv("CAPTURE_INGESTER_NAME") or f"{socket.gethostname()}-{os.getpid()}"
    reconcile_interval = max(1, int(os.getenv("CAPTURE_RECONCILE_INTERVAL_SEC", "60")))
    last_reconcile_at = 0.0
    while True:
        now = time.monotonic()
        if now - last_reconcile_at >= reconcile_interval:
            reconcile_queued_jobs()
            reconcile_durable_result_ready()
            last_reconcile_at = now
        item = job_store.read_capture_completion(consumer_name=consumer)
        if item is None:
            continue
        message_id, payload = item
        try:
            if payload.get("execution_protocol") and not durable_execution_enabled():
                # A versioned event cannot be downgraded to the legacy path.
                # Leave it pending for a v1-capable ingester; ACKing would
                # discard the only completion notification.
                continue
            with get_db_session() as db:
                if payload.get("event_type") == "failure":
                    ingest_capture_failure(db, payload)
                else:
                    ingest_capture_result(
                        db,
                        store,
                        payload["job_id"],
                        payload["result_key"],
                        payload["result_sha256"],
                        attempt_count=(
                            int(payload["attempt_count"])
                            if payload.get("attempt_count") is not None
                            else None
                        ),
                        worker_started_at=(
                            float(payload["worker_started_at"])
                            if payload.get("worker_started_at") is not None
                            else None
                        ),
                        execution_protocol=payload.get("execution_protocol"),
                        execution_generation=_optional_generation(payload),
                    )
            job_store.ack_capture_completion(message_id)
        except Exception:
            logger.exception("capture completion remains pending message=%s", message_id)


if __name__ == "__main__":
    main()
