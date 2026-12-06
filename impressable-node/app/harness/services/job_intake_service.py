"""
harness.services.job_intake_service
=====================================

Job Intake / Creation Service — the entry point for new grading jobs.

Thin boundary above harness packages:
  - Generates a new job_id
  - Creates job record via persistence interface
  - Sets initial state = job_created
  - Transitions to awaiting_metadata_confirmation
  - Returns job_id + initial workspace state
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TypedDict

from app.harness.runtime.state_machine import (
    assert_legal_transition,
)
from app.harness.schemas.enums import JobState


class JobIntakeRequest(TypedDict, total=False):
    """Input to the job intake service."""

    source_image_id: str         # required
    metadata_description: str | None   # NLP-style description (v1 preferred)
    requested_by: str | None     # user/session identifier


class JobIntakeResult(TypedDict, total=False):
    """Result of the job intake service."""

    job_id: str
    job_state: str               # "awaiting_metadata_confirmation" on success
    source_image_id: str | None
    created_at: str
    error: str | None            # set if creation failed


def create_job(
    request: JobIntakeRequest,
    persistence=None,
) -> JobIntakeResult:
    """Create a new grading job and transition to awaiting_metadata_confirmation.

    Parameters
    ----------
    request:
        Job intake request with source_image_id and optional metadata.
    persistence:
        A persistence bundle with a ``jobs`` repository attribute.
        Defaults to a new ``InMemoryPersistenceBundle`` stub.

    Returns
    -------
    JobIntakeResult
    """
    if persistence is None:
        from app.harness.persistence.stub_adapters import InMemoryPersistenceBundle
        persistence = InMemoryPersistenceBundle()

    source_image_id = request.get("source_image_id", "")
    now_iso = datetime.utcnow().isoformat()
    job_id = str(uuid.uuid4())

    # Validate state transitions before storing
    initial_state = JobState.JOB_CREATED
    next_state = JobState.AWAITING_METADATA_CONFIRMATION
    assert_legal_transition(initial_state, next_state)

    job_record = {
        "job_identity": {
            "job_id": job_id,
            "created_at": now_iso,
            "updated_at": now_iso,
            "created_by_user_id": request.get("requested_by") or "unknown",
        },
        "job_status": {
            "state": next_state.value,
            "is_terminal": False,
            "needs_human_review": False,
        },
        "source_image_id": source_image_id,
        "metadata_description": request.get("metadata_description"),
    }
    persistence.jobs.create_job(job_record)

    return {
        "job_id": job_id,
        "job_state": next_state.value,
        "source_image_id": source_image_id,
        "created_at": now_iso,
        "error": None,
    }
