"""
harness.review.canonicalization
================================

Review canonicalization helper — determines which result downstream systems
should trust: the original machine result or a human review resolution.

Design rules
------------
1. **Machine result is preserved** — the canonical helper NEVER overwrites the
   machine result.  It only updates a CanonicalSourceRecord indicating which
   result downstream should read.
2. **Human review resolution becomes canonical** only when a usable resolution
   exists (approved_as_is, corrected, or rejected).
3. **better_image_requested** must NOT silently canonicalize the machine result.
   The packet is pending until a better image arrives and review is re-run.
4. **unresolved** resolution status → no canonical source yet (still pending).
5. When **no review was performed** (resolution_status is None) → machine result
   remains canonical by default.

This module is stdlib-only (no pydantic).  The ``CanonicalSourceRecord``
TypedDict mirrors the ``Canonicalization`` Pydantic model in
``harness.schemas.review_packet`` so both layers can be used without coupling.
"""

from __future__ import annotations

from datetime import datetime
from typing import TypedDict


# Resolution status string constants (mirroring ResolutionStatus enum)
RESOLUTION_APPROVED_AS_IS = "approved_as_is"
RESOLUTION_CORRECTED = "corrected"
RESOLUTION_REJECTED = "rejected"
RESOLUTION_BETTER_IMAGE_REQUESTED = "better_image_requested"
RESOLUTION_UNRESOLVED = "unresolved"

# Canonical source string constants (mirroring CanonicalSource enum)
CANONICAL_MACHINE = "machine_result"
CANONICAL_HUMAN = "human_review_resolution"

# Resolutions that produce a usable human result → canonical = human
USABLE_REVIEW_RESOLUTIONS: frozenset[str] = frozenset({
    RESOLUTION_APPROVED_AS_IS,
    RESOLUTION_CORRECTED,
    RESOLUTION_REJECTED,
})

# Resolutions that block canonicalization without handing it to machine
BLOCKING_RESOLUTIONS: frozenset[str] = frozenset({
    RESOLUTION_BETTER_IMAGE_REQUESTED,
    RESOLUTION_UNRESOLVED,
})


class CanonicalSourceRecord(TypedDict, total=False):
    """Result of the canonicalization helper.

    Fields
    ------
    canonical_source : str | None
        ``"machine_result"``, ``"human_review_resolution"``, or ``None``
        when the canonical decision cannot yet be made (pending).
    is_pending : bool
        True when review is blocking (better_image_requested or unresolved);
        False when a definitive canonical source has been determined.
    canonical_family_result_id : str | None
        ID of the result that should be read as canonical downstream.
    canonicalized_at : str | None
        ISO-8601 timestamp of when canonicalization was determined.
    canonicalization_notes : str | None
        Audit note explaining the decision.
    resolution_status_used : str | None
        The resolution_status value that drove the decision (for audit trail).
    """

    canonical_source: str | None
    is_pending: bool
    canonical_family_result_id: str | None
    canonicalized_at: str | None
    canonicalization_notes: str | None
    resolution_status_used: str | None


def resolve_canonicalization(
    resolution_status: str | None,
    machine_family_result_id: str | None = None,
    reviewed_family_result_id: str | None = None,
    notes: str | None = None,
) -> CanonicalSourceRecord:
    """Determine the canonical source for a family result.

    Parameters
    ----------
    resolution_status:
        The ``ResolutionStatus`` value from the review packet's
        ``review_resolution.resolution_status`` field.  Pass ``None`` when
        no review was performed or review was not required.
    machine_family_result_id:
        The ``family_result_id`` of the original machine-emitted result.
        Never overwritten.
    reviewed_family_result_id:
        The ``family_result_id`` of the human-reviewed result (if any).
        Used as the canonical family result ID when the human resolution
        becomes canonical.
    notes:
        Optional caller-supplied audit note, appended to the
        auto-generated canonicalization note.

    Returns
    -------
    CanonicalSourceRecord
        Indicates whether the canonical source is determined (and which),
        or whether it remains pending.

    Rules
    -----
    - ``approved_as_is | corrected | rejected`` → human_review_resolution
    - ``better_image_requested`` → pending (is_pending=True, no canonical yet)
    - ``unresolved`` → pending (is_pending=True, no canonical yet)
    - ``None`` (no review) → machine_result
    """
    now_iso = datetime.utcnow().isoformat()

    if resolution_status in USABLE_REVIEW_RESOLUTIONS:
        auto_note = (
            f"Human review resolution ({resolution_status}) is usable — "
            "canonical_source set to human_review_resolution."
        )
        return {
            "canonical_source": CANONICAL_HUMAN,
            "is_pending": False,
            "canonical_family_result_id": reviewed_family_result_id,
            "canonicalized_at": now_iso,
            "canonicalization_notes": _join_notes(auto_note, notes),
            "resolution_status_used": resolution_status,
        }

    if resolution_status in BLOCKING_RESOLUTIONS:
        auto_note = (
            f"Resolution status is '{resolution_status}' — "
            "canonicalization is pending (machine result NOT declared canonical yet)."
        )
        return {
            "canonical_source": None,
            "is_pending": True,
            "canonical_family_result_id": None,
            "canonicalized_at": None,
            "canonicalization_notes": _join_notes(auto_note, notes),
            "resolution_status_used": resolution_status,
        }

    # resolution_status is None → no review performed; machine result is canonical
    auto_note = (
        "No review resolution present — machine result is canonical by default."
    )
    return {
        "canonical_source": CANONICAL_MACHINE,
        "is_pending": False,
        "canonical_family_result_id": machine_family_result_id,
        "canonicalized_at": now_iso,
        "canonicalization_notes": _join_notes(auto_note, notes),
        "resolution_status_used": resolution_status,
    }


def build_canonicalization_from_packet(packet_dict: dict) -> CanonicalSourceRecord:
    """Convenience wrapper that extracts canonicalization inputs from a packet dict.

    Accepts a dict that mirrors the ``ReviewPacket`` Pydantic schema shape,
    extracts the relevant fields, and delegates to ``resolve_canonicalization``.

    Parameters
    ----------
    packet_dict:
        Dict with at least:
        - ``review_resolution.resolution_status``
        - ``machine_result_refs.family_result_id``
        - Optionally: ``review_resolution.reviewed_family_result_id``
          (expected by some workflows but not part of v1 schema yet)
    """
    review_resolution = packet_dict.get("review_resolution") or {}
    machine_refs = packet_dict.get("machine_result_refs") or {}

    resolution_status = review_resolution.get("resolution_status")
    machine_id = machine_refs.get("family_result_id")
    # reviewed_family_result_id is not a v1 schema field but callers may supply it
    reviewed_id = review_resolution.get("reviewed_family_result_id")

    return resolve_canonicalization(
        resolution_status=resolution_status,
        machine_family_result_id=machine_id,
        reviewed_family_result_id=reviewed_id,
    )


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _join_notes(*parts: str | None) -> str | None:
    joined = "  ".join(p for p in parts if p)
    return joined or None
