"""
Tests for Issue #40 — Create Application Service Layer Skeleton.

Validates all 4 services:
1. create_job: creates job record, returns awaiting_metadata_confirmation state.
2. confirm_metadata: transitions state to metadata_resolved.
3. resolve_review_packet: applies reviewer action, returns canonical_source.
4. get_workspace_job: returns workspace view with lane summaries and queue items.

Each test uses explicit InMemoryPersistenceBundle injection.
"""

from __future__ import annotations

import uuid

import pytest

from app.harness.persistence.stub_adapters import InMemoryPersistenceBundle
from app.harness.services import (
    confirm_metadata,
    create_job,
    get_workspace_job,
    resolve_review_packet,
)
from app.harness.review.packet_creator import create_review_packet


# ---------------------------------------------------------------------------
# 1. create_job
# ---------------------------------------------------------------------------

def test_create_job_returns_job_id():
    p = InMemoryPersistenceBundle()
    result = create_job({"source_image_id": "img-001"}, persistence=p)
    assert result["job_id"]
    assert result["error"] is None


def test_create_job_state_is_awaiting_metadata():
    p = InMemoryPersistenceBundle()
    result = create_job({"source_image_id": "img-001"}, persistence=p)
    assert result["job_state"] == "awaiting_metadata_confirmation"


def test_create_job_stored_in_persistence():
    p = InMemoryPersistenceBundle()
    result = create_job({"source_image_id": "img-001"}, persistence=p)
    stored = p.jobs.get_job_by_id(result["job_id"])
    assert stored is not None


def test_create_job_source_image_in_result():
    p = InMemoryPersistenceBundle()
    result = create_job({"source_image_id": "img-abc"}, persistence=p)
    assert result["source_image_id"] == "img-abc"


def test_create_job_each_call_unique_id():
    p = InMemoryPersistenceBundle()
    r1 = create_job({"source_image_id": "img-001"}, persistence=p)
    r2 = create_job({"source_image_id": "img-001"}, persistence=p)
    assert r1["job_id"] != r2["job_id"]


# ---------------------------------------------------------------------------
# 2. confirm_metadata
# ---------------------------------------------------------------------------

def _setup_job_awaiting_metadata(persistence):
    """Helper: creates a job at awaiting_metadata_confirmation state."""
    result = create_job({"source_image_id": "img-001"}, persistence=persistence)
    return result["job_id"]


def test_confirm_metadata_transitions_to_metadata_resolved():
    p = InMemoryPersistenceBundle()
    job_id = _setup_job_awaiting_metadata(p)
    result = confirm_metadata(
        {
            "job_id": job_id,
            "confirmed_series_title": "Amazing Fantasy",
            "confirmed_issue_number": "15",
        },
        persistence=p,
    )
    assert result["job_state"] == "metadata_resolved"
    assert result["error"] is None


def test_confirm_metadata_returns_confirmed_at():
    p = InMemoryPersistenceBundle()
    job_id = _setup_job_awaiting_metadata(p)
    result = confirm_metadata({"job_id": job_id}, persistence=p)
    assert result["confirmed_at"] is not None


def test_confirm_metadata_not_found_returns_error():
    p = InMemoryPersistenceBundle()
    result = confirm_metadata({"job_id": "nonexistent"}, persistence=p)
    assert result["error"] is not None
    assert "not found" in result["error"].lower()


def test_confirm_metadata_illegal_transition_returns_error():
    """Cannot confirm metadata if already at metadata_resolved."""
    p = InMemoryPersistenceBundle()
    job_id = _setup_job_awaiting_metadata(p)
    # First confirmation succeeds
    confirm_metadata({"job_id": job_id}, persistence=p)
    # Second confirmation should fail (already resolved, can't go back)
    result = confirm_metadata({"job_id": job_id}, persistence=p)
    assert result["error"] is not None


# ---------------------------------------------------------------------------
# 3. resolve_review_packet
# ---------------------------------------------------------------------------

def _create_test_packet(persistence, job_id: str, family_result_id: str | None = None) -> str:
    """Helper: creates a review packet in persistence, returns packet_id."""
    if family_result_id is None:
        family_result_id = str(uuid.uuid4())

    packet = create_review_packet({
        "family_result_dict": {
            "result_identity": {"family_result_id": family_result_id, "job_id": job_id},
            "job_context": {"job_id": job_id},
            "family_scope": {"family_bucket": "spine_defects"},
            "existence_outcome": {"existence_status": "approved"},
            "localization": {"localization_status": "localized"},
            "challenge_outcome": {},
            "severity_outcome": {"severity_label": "minor", "severity_score_1_to_10": 3.0},
            "evidence_refs": {},
            "trust_review": {},
        },
        "review_reason_codes": ["high_grade_impact"],
    })
    packet_id = persistence.review_packets.create_packet(packet)
    return packet_id


def test_resolve_review_packet_approved_as_is():
    p = InMemoryPersistenceBundle()
    p2 = create_job({"source_image_id": "img-001"}, persistence=p)
    job_id = p2["job_id"]
    packet_id = _create_test_packet(p, job_id)

    result = resolve_review_packet(
        {
            "job_id": job_id,
            "packet_id": packet_id,
            "resolution_status": "approved_as_is",
        },
        persistence=p,
    )
    assert result["canonical_source"] == "human_review_resolution"
    assert result["is_pending"] is False
    assert result["error"] is None


def test_resolve_review_packet_better_image_requested_is_pending():
    p = InMemoryPersistenceBundle()
    p2 = create_job({"source_image_id": "img-001"}, persistence=p)
    job_id = p2["job_id"]
    packet_id = _create_test_packet(p, job_id)

    result = resolve_review_packet(
        {
            "job_id": job_id,
            "packet_id": packet_id,
            "resolution_status": "better_image_requested",
        },
        persistence=p,
    )
    assert result["is_pending"] is True
    assert result["canonical_source"] is None


def test_resolve_review_packet_not_found_returns_error():
    p = InMemoryPersistenceBundle()
    result = resolve_review_packet(
        {"job_id": "j1", "packet_id": "nonexistent", "resolution_status": "approved_as_is"},
        persistence=p,
    )
    assert result["error"] is not None


def test_resolve_review_packet_corrected():
    p = InMemoryPersistenceBundle()
    p2 = create_job({"source_image_id": "img-001"}, persistence=p)
    job_id = p2["job_id"]
    packet_id = _create_test_packet(p, job_id)

    result = resolve_review_packet(
        {
            "job_id": job_id,
            "packet_id": packet_id,
            "resolution_status": "corrected",
            "reviewed_severity_label": "moderate",
        },
        persistence=p,
    )
    assert result["canonical_source"] == "human_review_resolution"
    assert result["is_pending"] is False


# ---------------------------------------------------------------------------
# 4. get_workspace_job
# ---------------------------------------------------------------------------

def test_get_workspace_job_not_found_returns_error():
    p = InMemoryPersistenceBundle()
    result = get_workspace_job("nonexistent", persistence=p)
    assert result["error"] is not None
    assert result["family_lane_summaries"] == []


def test_get_workspace_job_returns_state():
    p = InMemoryPersistenceBundle()
    r = create_job({"source_image_id": "img-001"}, persistence=p)
    job_id = r["job_id"]
    result = get_workspace_job(job_id, persistence=p)
    assert result["job_state"] == "awaiting_metadata_confirmation"
    assert result["error"] is None


def test_get_workspace_job_includes_current_stage():
    p = InMemoryPersistenceBundle()
    r = create_job({"source_image_id": "img-001"}, persistence=p)
    job_id = r["job_id"]
    result = get_workspace_job(job_id, persistence=p)
    assert result["current_stage"] == "metadata_confirmation"


def test_get_workspace_job_empty_lane_summaries_when_no_results():
    p = InMemoryPersistenceBundle()
    r = create_job({"source_image_id": "img-001"}, persistence=p)
    result = get_workspace_job(r["job_id"], persistence=p)
    assert result["family_lane_summaries"] == []


def test_get_workspace_job_lane_summaries_after_family_result_written():
    p = InMemoryPersistenceBundle()
    r = create_job({"source_image_id": "img-001"}, persistence=p)
    job_id = r["job_id"]

    # Write a synthetic family result
    fr_id = str(uuid.uuid4())
    fr = {
        "result_identity": {"family_result_id": fr_id, "job_id": job_id},
        "job_context": {"job_id": job_id},
        "family_scope": {"family_bucket": "spine_defects"},
        "existence_outcome": {"existence_status": "approved"},
        "severity_outcome": {"severity_label": "minor", "severity_score_1_to_10": 3.0},
        "evidence_refs": {},
    }
    p.family_results.write_result(fr)

    result = get_workspace_job(job_id, persistence=p)
    assert len(result["family_lane_summaries"]) == 1
    assert result["family_lane_summaries"][0]["family_bucket"] == "spine_defects"
    assert result["findings_summary"]["approved_count"] == 1


def test_get_workspace_job_review_queue_items_after_packet_created():
    p = InMemoryPersistenceBundle()
    r = create_job({"source_image_id": "img-001"}, persistence=p)
    job_id = r["job_id"]

    packet_id = _create_test_packet(p, job_id)
    result = get_workspace_job(job_id, persistence=p)
    assert len(result["review_queue_items"]) == 1
    assert result["review_queue_items"][0]["family_bucket"] == "spine_defects"
