#!/usr/bin/env python
"""Redis Stream worker for premium/grading finalization jobs."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import sys
from pathlib import Path
from typing import Dict

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.harness.cancellation import as_call_failure  # noqa: E402
from app.services import job_store  # noqa: E402
from app.services.premium_vlm_worker import run_finalization_worker  # noqa: E402

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("premium_worker")

_shutdown = False


def _request_shutdown(signum: int, _frame: object) -> None:
    global _shutdown
    logger.info("received signal %s; shutting down after current job", signum)
    _shutdown = True


async def _handle_message(message_id: str, payload: Dict[str, str]) -> None:
    job_id = payload.get("job_id", "").strip()
    user_id = payload.get("user_id", "").strip() or "anonymous"
    if not job_id:
        logger.warning("discarding malformed finalization message %s: %s", message_id, payload)
        job_store.ack_finalization_job(message_id)
        return

    logger.info("starting finalization message=%s job_id=%s", message_id, job_id)
    try:
        await run_finalization_worker(
            job_id,
            user_id,
            propagate_failure=True,
        )
        job_store.ack_finalization_job(message_id)
        logger.info("acknowledged finalization message=%s job_id=%s", message_id, job_id)
    except (Exception, asyncio.CancelledError) as caught:
        # A CancelledError that is not this task's own is a call dropped under the job: fail the
        # message like any other error instead of letting it end the process. A real stop of
        # the worker is re-raised by as_call_failure.
        exc = as_call_failure(caught, "finalization")
        dead_lettered = job_store.fail_finalization_job(
            message_id,
            job_id,
            exc.__class__.__name__,
        )
        logger.exception(
            "finalization failed message=%s job_id=%s dead_lettered=%s",
            message_id,
            job_id,
            dead_lettered,
        )


async def main() -> None:
    if job_store.queue_mode() != "redis":
        logger.warning(
            "JOB_QUEUE_MODE=%s; worker will still listen to Redis stream",
            job_store.queue_mode(),
        )

    job_store.ensure_finalization_group()
    consumer_name = os.getenv("JOB_WORKER_NAME") or f"{socket.gethostname()}-{os.getpid()}"
    timeout_ms = int(os.getenv("JOB_WORKER_POLL_TIMEOUT_MS", "5000"))
    logger.info("premium worker ready consumer=%s stream=%s", consumer_name, job_store.FINALIZATION_STREAM_KEY)

    while not _shutdown:
        item = job_store.read_finalization_job(
            timeout_ms=timeout_ms,
            consumer_name=consumer_name,
        )
        if item is None:
            await asyncio.sleep(0)
            continue
        message_id, payload = item
        await _handle_message(message_id, payload)

    logger.info("premium worker stopped")


if __name__ == "__main__":
    signal.signal(signal.SIGINT, _request_shutdown)
    signal.signal(signal.SIGTERM, _request_shutdown)
    asyncio.run(main())
