"""
harness.review.packet_creator
=================================

Review packet creation helper — turns review-required family results into
fully-formed review packet dicts ready for persistence or queue dispatch.

Design rules
------------
- Default unit: one review packet per family result.  Multi-result grouping
  is reserved for narrow location-definitive cases (spine/corner ambiguity).
- The machine result is preserved exactly as provided — never modified.
- ``review_resolution`` and ``canonicalization`` are left empty at creation
  time.  They are populated later by reviewer action and the canonicalization
  helper (see ``harness.review.canonicalization``).
- Priority is assigned from v1 drivers:
    ``high``   — unstable localization, image quality flag, or high-grade-impact
                 finding (spine/corner with major/severe severity).
    ``normal`` — rare family trigger or default.

This module is stdlib-only (no pydantic).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TypedDict


# ---------------------------------------------------------------------------
# Priority driver constants (v1)
# ---------------------------------------------------------------------------

_HIGH_GRADE_IMPACT_FAMILIES: frozenset[str] = frozenset({
    "spine_defects",
    "corner_edge_wear",
})

_RARE_FAMILIES: frozenset[str] = frozenset({
    "foxing_aging",
    "writing_markings",
    "surface_wear",
})

_HIGH_SEVERITY_LABELS: frozenset[str] = frozenset({"major", "severe"})

# Localization statuses that indicate poor image quality
_UNSTABLE_LOCALIZATION_STATUSES: frozenset[str] = frozenset({
    "unstable_localization",
    "no_localization",
})

# Review reason codes that trigger high priority
_IMAGE_QUALITY_REASON_CODES: frozenset[str] = frozenset({
    "poor_image_quality",
    "out_of_distribution",
    "image_quality_flag",
    "localization_unstable",
})


# ---------------------------------------------------------------------------
# PacketCreationRequest TypedDict
# ---------------------------------------------------------------------------

class PacketCreationRequest(TypedDict, total=False):
    """Input to the packet creation helper.

    Fields
    ------
    family_result_dict: dict
        The machine-emitted family result (plain dict conforming to
        FamilyResult schema shape).
    review_reason_codes: list[str]
        Why this result requires human review (e.g.,
        ``["detector_challenger_disagreement", "high_grade_impact"]``).
    extra_source_image_ids: list[str]
        Any additional source image references beyond those in the
        family result evidence_refs.
    extra_crop_ids: list[str]
        Additional crop artifact IDs (e.g., context crops alongside tight crops).
    overlay_artifact_ids: list[str]
        Pre-rendered overlay artifact IDs for reviewer display.
    force_priority: str | None
        Override auto-priority assignment (``"high"`` | ``"normal"`` | ``"low"``).
    """

    family_result_dict: dict
    review_reason_codes: list[str]
    extra_source_image_ids: list[str]
    extra_crop_ids: list[str]
    overlay_artifact_ids: list[str]
    force_priority: str | None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def create_review_packet(request: PacketCreationRequest) -> dict:
    """Create a review packet dict from a review-required family result.

    Parameters
    ----------
    request:
        A ``PacketCreationRequest`` typed dict with the family result and
        trigger metadata.

    Returns
    -------
    dict
        A plain dict conforming to the ``ReviewPacket`` schema shape.
        ``review_resolution`` and ``canonicalization`` are empty (to be
        populated later by reviewer action and the canonicalization helper).
    """
    fr = request.get("family_result_dict") or {}
    reason_codes = request.get("review_reason_codes") or []

    now_iso = datetime.utcnow().isoformat()
    packet_id = str(uuid.uuid4())

    # Extract family result structural sub-dicts
    result_identity = fr.get("result_identity") or {}
    job_context_fr = fr.get("job_context") or {}
    family_scope = fr.get("family_scope") or {}
    existence_outcome = fr.get("existence_outcome") or {}
    localization = fr.get("localization") or {}
    challenge_outcome = fr.get("challenge_outcome") or {}
    severity_outcome = fr.get("severity_outcome") or {}
    evidence_refs = fr.get("evidence_refs") or {}
    trust_review = fr.get("trust_review") or {}

    job_id = result_identity.get("job_id") or job_context_fr.get("job_id", "")
    family_result_id = result_identity.get("family_result_id", "")
    family_bucket = family_scope.get("family_bucket", "")

    # ------------------------------------------------------------------
    # Priority assignment (v1 drivers)
    # ------------------------------------------------------------------
    priority = _assign_priority(
        family_bucket=family_bucket,
        localization_status=localization.get("localization_status"),
        severity_label=severity_outcome.get("severity_label"),
        reason_codes=reason_codes,
        force_priority=request.get("force_priority"),
    )

    # ------------------------------------------------------------------
    # Evidence bundle construction
    # ------------------------------------------------------------------
    _source_img_set: set[str] = set(evidence_refs.get("source_image_ids", []))
    _ctx_img = job_context_fr.get("source_image_id")
    if _ctx_img:
        _source_img_set.add(_ctx_img)
    _source_img_set.update(request.get("extra_source_image_ids") or [])
    source_images = list(_source_img_set)

    _crop_set: set[str] = set(evidence_refs.get("crop_artifact_ids", []))
    _crop_set.update(request.get("extra_crop_ids") or [])
    crop_ids = list(_crop_set)

    overlay_ids = list(request.get("overlay_artifact_ids") or [])
    challenge_artifact_ids = evidence_refs.get("challenge_artifact_ids", [])
    severity_artifact_ids = evidence_refs.get("severity_artifact_ids", [])

    severity_proposals = _extract_severity_proposals(severity_outcome)
    challenger_notes = challenge_outcome.get("challenge_notes")
    impostor_hypothesis = challenge_outcome.get("impostor_hypothesis")

    evidence_bundle = {
        "source_image_ids": source_images,
        "tight_crop_artifact_ids": crop_ids,
        "context_crop_artifact_ids": [],
        "overlay_artifact_ids": overlay_ids,
        "challenge_artifact_ids": challenge_artifact_ids,
        "severity_artifact_ids": severity_artifact_ids,
        "family_bucket_labels": [family_bucket] if family_bucket else [],
        "review_trigger_reason_codes": reason_codes,
        "severity_proposals": severity_proposals,
        "challenger_notes": challenger_notes,
        "impostor_hypothesis": impostor_hypothesis,
    }

    # ------------------------------------------------------------------
    # Assemble packet
    # ------------------------------------------------------------------
    packet = {
        "review_packet_identity": {
            "review_packet_id": packet_id,
            "job_id": job_id,
            "created_at": now_iso,
            "updated_at": now_iso,
            "parent_review_packet_id": None,
            "packet_group_id": None,
        },
        "job_context": {
            "job_id": job_id,
            "job_state_at_trigger": job_context_fr.get("job_state_at_emit", ""),
            "roi_artifact_id": job_context_fr.get("roi_artifact_id"),
            "source_image_id": job_context_fr.get("source_image_id"),
            "checkpoint_id": job_context_fr.get("checkpoint_id"),
        },
        "subject": {
            "subject_type": "family_result",
            "subject_id": family_result_id,
            "family_bucket": family_bucket,
        },
        "machine_result_refs": {
            "family_result_id": family_result_id,
            "family_bucket": family_bucket,
            "existence_status": existence_outcome.get("existence_status"),
            "trust_tier": trust_review.get("trust_tier"),
        },
        "evidence_bundle": evidence_bundle,
        "review_trigger": {
            "trigger_reason_codes": reason_codes,
            "trigger_notes": None,
            "review_priority": priority,
        },
        "review_workflow": {
            "review_status": "required_unassigned",
            "assigned_reviewer_id": None,
            "assigned_at": None,
            "completed_at": None,
            "review_priority": priority,
        },
        # Empty at creation — populated by reviewer action
        "review_resolution": {
            "resolution_status": None,
            "reviewed_family_bucket": None,
            "reviewed_localization_box": None,
            "reviewed_severity_label": None,
            "reviewed_severity_score_1_to_10": None,
            "reviewed_notes": None,
            "review_resolution_reason_codes": [],
        },
        # Empty at creation — populated by canonicalization helper
        "canonicalization": {
            "canonical_source": "machine_result",
            "canonical_family_result_id": None,
            "canonicalized_at": None,
            "canonicalization_notes": None,
        },
    }
    return packet


# ---------------------------------------------------------------------------
# Priority assignment helper
# ---------------------------------------------------------------------------

def _assign_priority(
    family_bucket: str,
    localization_status: str | None,
    severity_label: str | None,
    reason_codes: list[str],
    force_priority: str | None,
) -> str:
    """Assign review priority from v1 drivers.

    Returns ``"high"`` or ``"normal"`` (``"low"`` reserved for future use).
    """
    if force_priority:
        return force_priority

    # Driver 1: poor image quality / unstable localization
    if localization_status in _UNSTABLE_LOCALIZATION_STATUSES:
        return "high"
    if _IMAGE_QUALITY_REASON_CODES.intersection(reason_codes):
        return "high"

    # Driver 2: high-grade-impact family with major/severe severity
    if family_bucket in _HIGH_GRADE_IMPACT_FAMILIES:
        if severity_label in _HIGH_SEVERITY_LABELS:
            return "high"

    return "normal"


# ---------------------------------------------------------------------------
# Severity proposal extraction
# ---------------------------------------------------------------------------

def _extract_severity_proposals(severity_outcome: dict) -> list[dict]:
    """Build a list of severity proposal summaries for the evidence bundle."""
    proposals = []
    label = severity_outcome.get("severity_label")
    score = severity_outcome.get("severity_score_1_to_10")
    detector_label = severity_outcome.get("severity_detector_label")

    if label or score:
        proposals.append({
            "source": "severity_challenger",
            "severity_label": label,
            "severity_score": score,
        })
    if detector_label and detector_label != label:
        proposals.append({
            "source": "severity_detector",
            "severity_label": detector_label,
            "severity_score": None,
        })
    return proposals
