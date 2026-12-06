"""
harness.services.metadata_confirmation_service
================================================

Metadata Confirmation Service — processes confirmed comic identity from user
and transitions job state from awaiting_metadata_confirmation to metadata_resolved.
"""

from __future__ import annotations

from datetime import datetime
from typing import TypedDict

from app.harness.runtime.state_machine import (
    IllegalStateTransition,
    assert_legal_transition,
)
from app.harness.schemas.enums import JobState


class MetadataConfirmationRequest(TypedDict, total=False):
    """Input to the metadata confirmation service."""

    job_id: str                          # required
    confirmed_series_title: str | None
    confirmed_issue_number: str | None
    confirmed_publisher: str | None
    confirmed_year: str | None
    confirmed_by: str | None             # reviewer/user identity


class MetadataConfirmationResult(TypedDict, total=False):
    """Result of the metadata confirmation service."""

    job_id: str
    job_state: str               # "metadata_resolved" on success
    confirmed_at: str
    error: str | None


def confirm_metadata(
    request: MetadataConfirmationRequest,
    persistence=None,
) -> MetadataConfirmationResult:
    """Accept confirmed comic identity and transition to metadata_resolved.

    Parameters
    ----------
    request:
        Metadata confirmation request with job_id and confirmed fields.
    persistence:
        A persistence bundle with a ``jobs`` repository attribute.
        Defaults to a new ``InMemoryPersistenceBundle`` stub.

    Returns
    -------
    MetadataConfirmationResult
        ``error`` is set if the job was not found or state transition was illegal.
    """
    if persistence is None:
        from app.harness.persistence.stub_adapters import InMemoryPersistenceBundle
        persistence = InMemoryPersistenceBundle()

    job_id = request.get("job_id", "")
    now_iso = datetime.utcnow().isoformat()

    job = persistence.jobs.get_job_by_id(job_id)
    if job is None:
        return {"job_id": job_id, "job_state": "", "error": f"Job {job_id!r} not found"}

    current_state_str = (
        job.get("job_status", {}).get("state")
        if isinstance(job, dict)
        else None
    )
    if current_state_str is None:
        return {"job_id": job_id, "job_state": "", "error": "Could not read job state"}

    try:
        current = JobState(current_state_str)
        next_state = JobState.METADATA_RESOLVED
        assert_legal_transition(current, next_state)
    except IllegalStateTransition as exc:
        return {"job_id": job_id, "job_state": current_state_str, "error": str(exc)}

    # Apply confirmed metadata to the job record
    confirmed_fields = {
        k: v for k, v in {
            "confirmed_series_title": request.get("confirmed_series_title"),
            "confirmed_issue_number": request.get("confirmed_issue_number"),
            "confirmed_publisher": request.get("confirmed_publisher"),
            "confirmed_year": request.get("confirmed_year"),
            "confirmed_by": request.get("confirmed_by"),
            "metadata_confirmed_at": now_iso,
        }.items() if v is not None
    }
    persistence.jobs.update_job_state(
        job_id, next_state.value, **confirmed_fields
    )

    return {
        "job_id": job_id,
        "job_state": next_state.value,
        "confirmed_at": now_iso,
        "error": None,
    }
