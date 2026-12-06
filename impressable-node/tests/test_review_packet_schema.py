"""
Tests for Issue #30 — Implement Review Packet Schema Models.

Validates:
1. ReviewPacket has all 11 top-level sections.
2. Required fields enforced.
3. Review workflow defaults to REQUIRED_UNASSIGNED.
4. Canonicalization defaults to MACHINE_RESULT.
5. Representative scenarios: approved_as_is, rejected, corrected, better_image_requested.
6. Corrected severity requires both reviewed_severity_label and reviewed_severity_score_1_to_10.
7. Machine result refs are preserved without overwrite.
8. Schema round-trip.
"""

from __future__ import annotations

import pytest

from tests.fixtures import (
    approved_as_is_review_packet_dict,
    better_image_requested_review_packet_dict,
    corrected_severity_review_packet_dict,
    rejected_review_packet_dict,
)

pydantic = pytest.importorskip(
    "pydantic",
    reason="pydantic not installed — skipping ReviewPacket schema tests",
)


# ---------------------------------------------------------------------------
# 1. Core structure — 11 sections
# ---------------------------------------------------------------------------

def test_review_packet_has_all_11_sections():
    from app.harness.schemas.review_packet import ReviewPacket

    expected = {
        "review_packet_identity",
        "job_context",
        "subject",
        "machine_result_refs",
        "evidence_bundle",
        "review_trigger",
        "review_workflow",
        "review_resolution",
        "canonicalization",
        "training_export_refs",
        "audit_refs",
    }
    fields = set(ReviewPacket.model_fields.keys())
    assert expected.issubset(fields), f"Missing sections: {expected - fields}"


# ---------------------------------------------------------------------------
# 2. Required fields enforced
# ---------------------------------------------------------------------------

def test_review_packet_identity_requires_job_id():
    from pydantic import ValidationError
    from app.harness.schemas.review_packet import ReviewPacketIdentity

    with pytest.raises(ValidationError):
        ReviewPacketIdentity()  # job_id missing


def test_machine_result_refs_requires_primary_family_result_id():
    from pydantic import ValidationError
    from app.harness.schemas.review_packet import MachineResultRefs

    with pytest.raises(ValidationError):
        MachineResultRefs()  # primary_family_result_id missing


def test_review_subject_requires_subject_type_and_id():
    from pydantic import ValidationError
    from app.harness.schemas.review_packet import ReviewSubject

    with pytest.raises(ValidationError):
        ReviewSubject(subject_type="family_result")  # subject_id missing


# ---------------------------------------------------------------------------
# 3. Workflow and canonicalization defaults
# ---------------------------------------------------------------------------

def test_review_workflow_defaults_to_required_unassigned():
    from app.harness.schemas.review_packet import ReviewWorkflow
    from app.harness.schemas.enums import ReviewStatus

    wf = ReviewWorkflow()
    assert wf.review_status == ReviewStatus.REQUIRED_UNASSIGNED


def test_canonicalization_defaults_to_machine_result():
    from app.harness.schemas.review_packet import Canonicalization
    from app.harness.schemas.enums import CanonicalSource

    c = Canonicalization()
    assert c.canonical_source == CanonicalSource.MACHINE_RESULT


# ---------------------------------------------------------------------------
# 4. reviewed_severity_score_1_to_10 is float, not int
# ---------------------------------------------------------------------------

def test_reviewed_severity_score_is_float_type():
    from app.harness.schemas.review_packet import ReviewResolution

    field = ReviewResolution.model_fields.get("reviewed_severity_score_1_to_10")
    assert field is not None
    # Should accept float
    r = ReviewResolution(reviewed_severity_score_1_to_10=7.5)
    assert r.reviewed_severity_score_1_to_10 == pytest.approx(7.5)


# ---------------------------------------------------------------------------
# 5. Scenario: approved_as_is
# ---------------------------------------------------------------------------

def test_approved_as_is_review_packet():
    from app.harness.schemas.review_packet import ReviewPacket
    from app.harness.schemas.enums import CanonicalSource, ResolutionStatus, ReviewStatus

    data = approved_as_is_review_packet_dict()
    packet = ReviewPacket(**data)
    assert packet.review_workflow.review_status == ReviewStatus.COMPLETED
    assert packet.review_resolution.resolution_status == ResolutionStatus.APPROVED_AS_IS
    assert packet.canonicalization.canonical_source == CanonicalSource.HUMAN_REVIEW_RESOLUTION
    assert packet.canonicalization.canonical_family_result_id == "fr_spine_001"
    # Machine result refs preserved
    assert packet.machine_result_refs.primary_family_result_id == "fr_spine_001"


# ---------------------------------------------------------------------------
# 6. Scenario: rejected
# ---------------------------------------------------------------------------

def test_rejected_review_packet():
    from app.harness.schemas.review_packet import ReviewPacket
    from app.harness.schemas.enums import ResolutionStatus

    data = rejected_review_packet_dict()
    packet = ReviewPacket(**data)
    assert packet.review_resolution.resolution_status == ResolutionStatus.REJECTED
    assert packet.review_resolution.reviewed_severity_label is None


# ---------------------------------------------------------------------------
# 7. Scenario: corrected severity (both label and score populated)
# ---------------------------------------------------------------------------

def test_corrected_severity_packet_has_label_and_score():
    from app.harness.schemas.review_packet import ReviewPacket
    from app.harness.schemas.enums import ResolutionStatus, SeverityLabel

    data = corrected_severity_review_packet_dict()
    packet = ReviewPacket(**data)
    assert packet.review_resolution.resolution_status == ResolutionStatus.CORRECTED
    assert packet.review_resolution.reviewed_severity_label == SeverityLabel.MAJOR
    assert packet.review_resolution.reviewed_severity_score_1_to_10 == pytest.approx(7.5)


# ---------------------------------------------------------------------------
# 8. Scenario: better_image_requested
# ---------------------------------------------------------------------------

def test_better_image_requested_packet():
    from app.harness.schemas.review_packet import ReviewPacket
    from app.harness.schemas.enums import ResolutionStatus, ReviewStatus

    data = better_image_requested_review_packet_dict()
    packet = ReviewPacket(**data)
    assert packet.review_workflow.review_status == ReviewStatus.BETTER_IMAGE_REQUESTED
    assert packet.review_resolution.resolution_status == ResolutionStatus.BETTER_IMAGE_REQUESTED
    # Not yet canonical
    assert packet.canonicalization.canonical_source.value == "machine_result"


# ---------------------------------------------------------------------------
# 9. Machine result never overwritten
# ---------------------------------------------------------------------------

def test_machine_result_refs_preserved_in_corrected_packet():
    """After correction, the original machine primary_family_result_id is still present."""
    from app.harness.schemas.review_packet import ReviewPacket

    data = corrected_severity_review_packet_dict()
    packet = ReviewPacket(**data)
    # Machine result preserved
    assert packet.machine_result_refs.primary_family_result_id == "fr_spine_001"
    # Reviewed correction in resolution section
    assert packet.review_resolution.reviewed_severity_label is not None


# ---------------------------------------------------------------------------
# 10. Training export defaults to False
# ---------------------------------------------------------------------------

def test_training_export_refs_defaults():
    from app.harness.schemas.review_packet import TrainingExportRefs

    refs = TrainingExportRefs()
    assert refs.training_export_candidate is False
    assert refs.negative_example_candidate is False
    assert refs.reviewed_correction_candidate is False


# ---------------------------------------------------------------------------
# 11. Schema round-trip
# ---------------------------------------------------------------------------

def test_review_packet_round_trip():
    from app.harness.schemas.review_packet import ReviewPacket

    data = corrected_severity_review_packet_dict()
    packet = ReviewPacket(**data)
    serialized = packet.model_dump(mode="json")
    packet2 = ReviewPacket(**serialized)
    assert (
        packet2.review_packet_identity.review_packet_id
        == packet.review_packet_identity.review_packet_id
    )
    assert (
        packet2.review_resolution.reviewed_severity_score_1_to_10
        == packet.review_resolution.reviewed_severity_score_1_to_10
    )
