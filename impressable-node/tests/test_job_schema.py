"""
Smoke tests for Issue #21 — Implement Canonical Job Schema Models.

Validates the JobRecord schema against the spec requirements:
1. All 13 top-level sections are modeled.
2. Required fields are enforced.
3. Optional fields work as expected.
4. Job state enum has all 16 values.
5. job_partial_completed requires needs_human_review + reentry_allowed.
6. NLP-first intake preserves raw_user_description.
7. GCD-unconfirmed jobs may proceed with user identity.
8. Schema round-trips cleanly from dict.
"""

from __future__ import annotations

import pytest

from tests.fixtures import (
    full_job_record_dict,
    gcd_unconfirmed_job_dict,
    minimal_job_record_dict,
    partial_complete_job_dict,
)


# ---------------------------------------------------------------------------
# Guard: skip gracefully without pydantic
# ---------------------------------------------------------------------------

pydantic = pytest.importorskip(
    "pydantic",
    reason="pydantic not installed — skipping JobRecord validation tests",
)


# ---------------------------------------------------------------------------
# 1. Core model importability and 13-section structure
# ---------------------------------------------------------------------------

def test_job_record_has_all_13_sections():
    from app.harness.schemas.job import JobRecord

    expected_sections = {
        "job_identity",
        "job_status",
        "intake",
        "comic_identity",
        "verification",
        "image_set",
        "runtime",
        "artifacts",
        "family_lanes",
        "review",
        "grading",
        "valuation",
        "audit",
    }
    fields = set(JobRecord.model_fields.keys())
    assert expected_sections == fields, (
        f"Missing sections: {expected_sections - fields}, "
        f"Extra sections: {fields - expected_sections}"
    )


# ---------------------------------------------------------------------------
# 2. Required vs optional field enforcement
# ---------------------------------------------------------------------------

def test_minimal_job_record_validates():
    from app.harness.schemas.job import Intake, JobIdentity, JobRecord

    data = minimal_job_record_dict()
    job = JobRecord(**data)
    assert job.job_identity.job_id == "job_test_001"
    assert job.intake.raw_user_description == "Amazing Fantasy #15 1962 first Spider-Man"
    assert job.comic_identity is None  # optional until confirmed


def test_job_record_requires_job_identity():
    """JobRecord without job_identity must raise a ValidationError."""
    from pydantic import ValidationError

    from app.harness.schemas.job import Intake, JobRecord

    with pytest.raises(ValidationError):
        JobRecord(
            intake=Intake(raw_user_description="test"),
        )


def test_job_record_requires_raw_user_description():
    """Intake without raw_user_description must raise a ValidationError."""
    from pydantic import ValidationError

    from app.harness.schemas.job import Intake

    with pytest.raises(ValidationError):
        Intake()  # missing raw_user_description


# ---------------------------------------------------------------------------
# 3. Full record round-trip
# ---------------------------------------------------------------------------

def test_full_job_record_round_trip():
    from app.harness.schemas.job import JobRecord

    data = full_job_record_dict()
    job = JobRecord(**data)
    assert job.job_status.state.value == "awaiting_human_review"
    assert job.job_status.needs_human_review is True
    assert len(job.family_lanes) == 2
    assert job.audit.schema_version == "1.0"

    serialized = job.model_dump(mode="json")
    job2 = JobRecord(**serialized)
    assert job2.job_identity.job_id == job.job_identity.job_id


# ---------------------------------------------------------------------------
# 4. job_partial_completed contract
# ---------------------------------------------------------------------------

def test_partial_completed_state_values():
    """job_partial_completed must allow needs_human_review=True and reentry_allowed=True."""
    from app.harness.schemas.job import JobRecord
    from app.harness.schemas.enums import JobState

    data = partial_complete_job_dict()
    job = JobRecord(**data)
    assert job.job_status.state == JobState.JOB_PARTIAL_COMPLETED
    assert job.job_status.needs_human_review is True
    assert job.job_status.reentry_allowed is True
    assert job.job_status.is_terminal is False


# ---------------------------------------------------------------------------
# 5. NLP-first intake
# ---------------------------------------------------------------------------

def test_nlp_intake_preserves_raw_description():
    """raw_user_description must be preserved even when parsed fields exist."""
    from app.harness.schemas.job import Intake, JobRecord, JobIdentity

    job = JobRecord(
        job_identity=JobIdentity(created_by_user_id="u1"),
        intake=Intake(
            input_mode="nlp_text",
            raw_user_description="Fantastic Four 1 1961 possible Stan Lee signature",
            metadata_confirmed=False,
            parsed_title="Fantastic Four",
            parsed_issue_number="1",
        ),
    )
    assert job.intake.raw_user_description == "Fantastic Four 1 1961 possible Stan Lee signature"
    assert job.intake.parsed_title == "Fantastic Four"


# ---------------------------------------------------------------------------
# 6. GCD-unconfirmed jobs may proceed
# ---------------------------------------------------------------------------

def test_gcd_unconfirmed_job_valid():
    """A job with gcd_confirmed=False and user identity accepted is still valid."""
    from app.harness.schemas.job import JobRecord
    from app.harness.schemas.enums import VerificationState

    data = gcd_unconfirmed_job_dict()
    job = JobRecord(**data)
    assert job.verification is not None
    assert job.verification.gcd_confirmed is False
    assert job.verification.verification_state == VerificationState.GCD_NOT_FOUND
    assert job.comic_identity.identity_confirmed_by_user is True


# ---------------------------------------------------------------------------
# 7. Enum coverage
# ---------------------------------------------------------------------------

def test_all_16_job_states_exist():
    from app.harness.schemas.enums import JobState

    expected = {
        "job_created", "awaiting_metadata_confirmation", "metadata_resolved",
        "scouting_in_progress", "roi_generation_in_progress",
        "family_routing_in_progress", "family_analysis_in_progress",
        "severity_analysis_in_progress", "adjudication_in_progress",
        "report_compilation_in_progress", "awaiting_human_review",
        "grade_calculation_in_progress", "value_calculation_in_progress",
        "job_completed", "job_failed", "job_partial_completed",
    }
    actual = {e.value for e in JobState}
    assert expected == actual


def test_family_lane_summary_uses_family_bucket_enum():
    from app.harness.schemas.job import FamilyLaneSummary
    from app.harness.schemas.enums import FamilyBucket

    lane = FamilyLaneSummary(
        family_bucket=FamilyBucket.CORNER_EDGE_WEAR,
        lane_id="lane_001",
    )
    assert lane.family_bucket == FamilyBucket.CORNER_EDGE_WEAR
