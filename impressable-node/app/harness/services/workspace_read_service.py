"""
harness.services.workspace_read_service
==========================================

Workspace Job Read Model Service — returns current job state for workspace display.

Assembles a live workspace view: job status, current stage, family lane summaries,
review queue items, and findings summary.

This is the "read model" endpoint that frontend renders.
"""

from __future__ import annotations

from typing import TypedDict


class WorkspaceJobReadModel(TypedDict, total=False):
    """Workspace view of a job's current state.

    Intended to be serialized and returned by a route handler without the
    frontend needing to know about harness internals.
    """

    job_id: str
    job_state: str
    is_terminal: bool
    needs_human_review: bool
    current_stage: str | None
    family_lane_summaries: list[dict]
    review_queue_items: list[dict]
    findings_summary: dict
    error: str | None


def get_workspace_job(
    job_id: str,
    persistence=None,
) -> WorkspaceJobReadModel:
    """Return the current workspace view for a job.

    Parameters
    ----------
    job_id:
        The job to retrieve.
    persistence:
        A persistence bundle with ``jobs``, ``family_results``, and
        ``review_packets`` repositories.
        Defaults to a new ``InMemoryPersistenceBundle`` stub.

    Returns
    -------
    WorkspaceJobReadModel
        Plain dict safe for route serialization.
    """
    if persistence is None:
        from app.harness.persistence.stub_adapters import InMemoryPersistenceBundle
        persistence = InMemoryPersistenceBundle()

    job = persistence.jobs.get_job_by_id(job_id)
    if job is None:
        return {
            "job_id": job_id,
            "job_state": "",
            "is_terminal": False,
            "needs_human_review": False,
            "current_stage": None,
            "family_lane_summaries": [],
            "review_queue_items": [],
            "findings_summary": {},
            "error": f"Job {job_id!r} not found",
        }

    # Extract job state
    job_status = job.get("job_status", {}) if isinstance(job, dict) else {}
    job_state = job_status.get("state", "")
    is_terminal = job_status.get("is_terminal", False)
    needs_human_review = job_status.get("needs_human_review", False)
    current_stage = _infer_current_stage(job_state)

    # Aggregate family results
    family_results = persistence.family_results.list_results_by_job(job_id)
    lane_summaries = _build_lane_summaries(family_results)
    findings_summary = _build_findings_summary(family_results)

    # Aggregate review queue
    review_packets = persistence.review_packets.list_packets_by_job(job_id)
    queue_items = _build_review_queue_items(review_packets)

    return {
        "job_id": job_id,
        "job_state": job_state,
        "is_terminal": is_terminal,
        "needs_human_review": needs_human_review,
        "current_stage": current_stage,
        "family_lane_summaries": lane_summaries,
        "review_queue_items": queue_items,
        "findings_summary": findings_summary,
        "error": None,
    }


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _infer_current_stage(job_state: str) -> str | None:
    """Map job_state to a coarse current-stage label for display."""
    stage_map = {
        "job_created": "intake",
        "awaiting_metadata_confirmation": "metadata_confirmation",
        "metadata_resolved": "scouting",
        "scouting_in_progress": "scouting",
        "scouting_complete": "roi_generation",
        "roi_generation_in_progress": "roi_generation",
        "roi_generation_complete": "family_analysis",
        "family_analysis_in_progress": "family_analysis",
        "family_analysis_complete": "adjudication",
        "adjudication_in_progress": "adjudication",
        "adjudication_complete": "grading",
        "awaiting_human_review": "human_review",
        "job_partial_completed": "human_review",
        "job_completed": "complete",
        "job_failed": "failed",
    }
    return stage_map.get(job_state)


def _build_lane_summaries(family_results: list) -> list[dict]:
    """Build per-family lane summaries from stored family results."""
    summaries = []
    for fr in family_results:
        if not isinstance(fr, dict):
            continue
        family_scope = fr.get("family_scope") or {}
        existence_outcome = fr.get("existence_outcome") or {}
        severity_outcome = fr.get("severity_outcome") or {}
        result_identity = fr.get("result_identity") or {}
        summaries.append({
            "family_result_id": result_identity.get("family_result_id"),
            "family_bucket": family_scope.get("family_bucket"),
            "existence_status": existence_outcome.get("existence_status"),
            "severity_label": severity_outcome.get("severity_label"),
            "severity_score": severity_outcome.get("severity_score_1_to_10"),
        })
    return summaries


def _build_findings_summary(family_results: list) -> dict:
    """Aggregate findings counts across all family lanes."""
    total = len(family_results)
    approved = sum(
        1 for fr in family_results
        if isinstance(fr, dict)
        and (fr.get("existence_outcome") or {}).get("existence_status") in
            ("approved", "approved_with_caution")
    )
    rejected = total - approved
    return {
        "total_lanes_run": total,
        "approved_count": approved,
        "rejected_count": rejected,
    }


def _build_review_queue_items(review_packets: list) -> list[dict]:
    """Build review queue summary items from stored review packets."""
    items = []
    for pkt in review_packets:
        if not isinstance(pkt, dict):
            continue
        identity = pkt.get("review_packet_identity") or {}
        workflow = pkt.get("review_workflow") or {}
        subject = pkt.get("subject") or {}
        items.append({
            "packet_id": identity.get("review_packet_id"),
            "review_status": workflow.get("review_status"),
            "family_bucket": subject.get("family_bucket"),
            "priority": workflow.get("review_priority"),
        })
    return items
