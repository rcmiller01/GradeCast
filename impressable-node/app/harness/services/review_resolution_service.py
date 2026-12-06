"""
harness.services.review_resolution_service
============================================

Review Packet Resolution Service — applies reviewer actions to a review packet
and triggers canonicalization.

Reviewer actions: approved_as_is | corrected | rejected | better_image_requested
"""

from __future__ import annotations

from datetime import datetime
from typing import TypedDict

from app.harness.review.canonicalization import resolve_canonicalization


class ReviewResolutionRequest(TypedDict, total=False):
    """Input to the review resolution service."""

    job_id: str                           # required
    packet_id: str                        # required
    resolution_status: str                # required — one of the ResolutionStatus values
    reviewed_severity_label: str | None
    reviewed_severity_score_1_to_10: float | None
    reviewed_notes: str | None
    reviewed_family_result_id: str | None  # ID of reviewed/corrected result (if corrected)
    resolved_by: str | None               # reviewer identity


class ReviewResolutionResult(TypedDict, total=False):
    """Result of the review resolution service."""

    job_id: str
    packet_id: str
    resolution_status: str
    canonical_source: str | None
    is_pending: bool
    resolved_at: str | None
    error: str | None


def resolve_review_packet(
    request: ReviewResolutionRequest,
    persistence=None,
) -> ReviewResolutionResult:
    """Apply reviewer action to a review packet and determine canonical source.

    Parameters
    ----------
    request:
        Review resolution request with packet_id and reviewer action.
    persistence:
        A persistence bundle with ``review_packets`` and ``jobs`` repositories.
        Defaults to a new ``InMemoryPersistenceBundle`` stub.

    Returns
    -------
    ReviewResolutionResult
        Includes ``canonical_source`` (or ``None`` if pending) and ``is_pending``
        flag (True for better_image_requested or unresolved).
    """
    if persistence is None:
        from app.harness.persistence.stub_adapters import InMemoryPersistenceBundle
        persistence = InMemoryPersistenceBundle()

    job_id = request.get("job_id", "")
    packet_id = request.get("packet_id", "")
    resolution_status = request.get("resolution_status")
    now_iso = datetime.utcnow().isoformat()

    if not packet_id:
        return {
            "job_id": job_id,
            "packet_id": packet_id,
            "resolution_status": resolution_status or "",
            "canonical_source": None,
            "is_pending": True,
            "error": "packet_id is required",
        }

    packet = persistence.review_packets.get_packet_by_id(packet_id)
    if packet is None:
        return {
            "job_id": job_id,
            "packet_id": packet_id,
            "resolution_status": resolution_status or "",
            "canonical_source": None,
            "is_pending": True,
            "error": f"Packet {packet_id!r} not found",
        }

    # Update packet with reviewer resolution
    resolution_fields = {
        "resolution_status": resolution_status,
        "reviewed_severity_label": request.get("reviewed_severity_label"),
        "reviewed_severity_score_1_to_10": request.get("reviewed_severity_score_1_to_10"),
        "reviewed_notes": request.get("reviewed_notes"),
        "resolved_by": request.get("resolved_by"),
        "resolved_at": now_iso,
    }
    persistence.review_packets.update_packet_status(
        packet_id, "completed", **resolution_fields
    )

    # Determine canonical source
    machine_id = None
    if isinstance(packet, dict):
        machine_id = (packet.get("machine_result_refs") or {}).get("family_result_id")

    canon = resolve_canonicalization(
        resolution_status=resolution_status,
        machine_family_result_id=machine_id,
        reviewed_family_result_id=request.get("reviewed_family_result_id"),
    )

    return {
        "job_id": job_id,
        "packet_id": packet_id,
        "resolution_status": resolution_status or "",
        "canonical_source": canon.get("canonical_source"),
        "is_pending": canon.get("is_pending", False),
        "resolved_at": now_iso if not canon.get("is_pending") else None,
        "error": None,
    }
