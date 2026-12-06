#!/usr/bin/env python
"""Rebuild missing Redis dispatch entries from PostgreSQL queued jobs."""

import os

from app.core.database import get_db_session, init_db
from app.services.capture_result_ingester import requeue_queued_capture_jobs


database_url = os.getenv("DATABASE_URL")
if not database_url:
    raise SystemExit("DATABASE_URL is required")
init_db(database_url)
with get_db_session() as db:
    print(f"requeued={requeue_queued_capture_jobs(db)}")
