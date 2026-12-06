"""
Tests for Issue #29 — Implement Family Result Schema Models.

Validates:
1. FamilyResult has all 11 top-level sections.
2. Required fields enforced.
3. severity_score_1_to_10 is present alongside severity_label.
4. Representative scenarios: accepted, rejected, unstable-localization-review-required.
5. Unstable localization must not be Tier A.
6. SeverityOutcome defaults to NOT_RUN when existence is not approved.
7. Schema round-trip.
"""

from __future__ import annotations

import pytest

from tests.fixtures import (
    accepted_spine_defect_result_dict,
    rejected_challenger_veto_result_dict,
    unstable_localization_review_required_result_dict,
)

pydantic = pytest.importorskip(
    "pydantic",
    reason="pydantic not installed — skipping FamilyResult schema tests",
)


# ---------------------------------------------------------------------------
# 1. Core model structure — 11 sections
# ---------------------------------------------------------------------------

def test_family_result_has_all_11_sections():
    from app.harness.schemas.family_result import FamilyResult

    expected = {
        "result_identity",
        "job_context",
        "family_scope",
        "existence_outcome",
        "localization",
        "challenge_outcome",
        "severity_outcome",
        "defect_detail",
        "evidence_refs",
        "trust_review",
        "audit_refs",
    }
    fields = set(FamilyResult.model_fields.keys())
    assert expected.issubset(fields), f"Missing sections: {expected - fields}"


# ---------------------------------------------------------------------------
# 2. Required fields enforced
# ---------------------------------------------------------------------------

def test_result_identity_requires_job_id():
    from pydantic import ValidationError
    from app.harness.schemas.family_result import ResultIdentity

    with pytest.raises(ValidationError):
        ResultIdentity(lane_id="lane_001")  # job_id missing


def test_family_scope_requires_family_bucket_and_ruleset_version():
    from pydantic import ValidationError
    from app.harness.schemas.family_result import FamilyScope

    with pytest.raises(ValidationError):
        FamilyScope(family_ruleset_version="1.0")  # family_bucket missing


def test_existence_outcome_requires_all_three_status_fields():
    from pydantic import ValidationError
    from app.harness.schemas.family_result import ExistenceOutcome

    with pytest.raises(ValidationError):
        # challenger_status missing
        ExistenceOutcome(existence_status="approved", detector_status="present")


# ---------------------------------------------------------------------------
# 3. severity_score_1_to_10 present in SeverityOutcome
# ---------------------------------------------------------------------------

def test_severity_outcome_has_score_field():
    from app.harness.schemas.family_result import SeverityOutcome

    field = SeverityOutcome.model_fields.get("severity_score_1_to_10")
    assert field is not None, "SeverityOutcome must have severity_score_1_to_10 field"
    assert field.is_required() is False, "severity_score_1_to_10 must be optional"


def test_severity_score_populated_with_label():
    from app.harness.schemas.family_result import SeverityOutcome
    from app.harness.schemas.enums import SeverityLabel, SeverityState

    outcome = SeverityOutcome(
        severity_state=SeverityState.CONFIRMED,
        severity_label=SeverityLabel.MODERATE,
        severity_score_1_to_10=5.5,
    )
    assert outcome.severity_score_1_to_10 == pytest.approx(5.5)
    assert outcome.severity_label == SeverityLabel.MODERATE


# ---------------------------------------------------------------------------
# 4. Representative scenario: accepted spine defect (Tier A)
# ---------------------------------------------------------------------------

def test_accepted_spine_defect_result():
    from app.harness.schemas.family_result import FamilyResult
    from app.harness.schemas.enums import ExistenceStatus, TrustTier

    data = accepted_spine_defect_result_dict()
    result = FamilyResult(**data)
    assert result.existence_outcome.existence_status == ExistenceStatus.APPROVED
    assert result.trust_review.trust_tier == TrustTier.TIER_A
    assert result.trust_review.review_required is False
    assert result.severity_outcome.severity_score_1_to_10 == pytest.approx(2.5)
    assert result.localization.localization_status.value == "stable"


# ---------------------------------------------------------------------------
# 5. Tier A must NOT be assigned to unstable localization
# ---------------------------------------------------------------------------

def test_unstable_localization_is_not_tier_a():
    from app.harness.schemas.family_result import FamilyResult
    from app.harness.schemas.enums import TrustTier

    data = unstable_localization_review_required_result_dict()
    result = FamilyResult(**data)
    assert result.localization.localization_status.value == "unstable_review_required"
    assert result.trust_review.trust_tier != TrustTier.TIER_A, (
        "Unstable localization must not be Tier A"
    )
    assert result.trust_review.review_required is True


def test_unstable_localization_result_is_tier_c():
    from app.harness.schemas.family_result import FamilyResult
    from app.harness.schemas.enums import TrustTier

    data = unstable_localization_review_required_result_dict()
    result = FamilyResult(**data)
    assert result.trust_review.trust_tier == TrustTier.TIER_C


# ---------------------------------------------------------------------------
# 6. Rejected challenger veto result (Tier D, severity NOT_RUN)
# ---------------------------------------------------------------------------

def test_rejected_result_severity_is_not_run():
    from app.harness.schemas.family_result import FamilyResult
    from app.harness.schemas.enums import ExistenceStatus, SeverityState, TrustTier

    data = rejected_challenger_veto_result_dict()
    result = FamilyResult(**data)
    assert result.existence_outcome.existence_status == ExistenceStatus.REJECTED
    assert result.trust_review.trust_tier == TrustTier.TIER_D
    assert result.severity_outcome.severity_state == SeverityState.NOT_RUN
    assert result.severity_outcome.severity_label is None
    assert result.severity_outcome.severity_score_1_to_10 is None


# ---------------------------------------------------------------------------
# 7. SeverityOutcome defaults to NOT_RUN
# ---------------------------------------------------------------------------

def test_severity_outcome_default_is_not_run():
    from app.harness.schemas.family_result import SeverityOutcome
    from app.harness.schemas.enums import SeverityState

    outcome = SeverityOutcome()
    assert outcome.severity_state == SeverityState.NOT_RUN
    assert outcome.severity_label is None
    assert outcome.severity_score_1_to_10 is None


# ---------------------------------------------------------------------------
# 8. All 8 family buckets are valid
# ---------------------------------------------------------------------------

def test_all_8_family_buckets_valid():
    from app.harness.schemas.enums import FamilyBucket
    from app.harness.schemas.family_result import FamilyScope

    expected_buckets = {
        "spine_defects", "corner_edge_wear", "crease_fold_defects",
        "tear_chip_loss", "stain_discoloration", "foxing_aging",
        "surface_wear", "writing_markings",
    }
    for bucket_value in expected_buckets:
        bucket = FamilyBucket(bucket_value)
        scope = FamilyScope(family_bucket=bucket, family_ruleset_version="1.0")
        assert scope.family_bucket == bucket


# ---------------------------------------------------------------------------
# 9. Schema round-trip
# ---------------------------------------------------------------------------

def test_family_result_round_trip():
    from app.harness.schemas.family_result import FamilyResult

    data = accepted_spine_defect_result_dict()
    result = FamilyResult(**data)
    serialized = result.model_dump(mode="json")
    result2 = FamilyResult(**serialized)
    assert result2.result_identity.family_result_id == result.result_identity.family_result_id
    assert result2.severity_outcome.severity_score_1_to_10 == result.severity_outcome.severity_score_1_to_10
    assert result2.trust_review.trust_tier == result.trust_review.trust_tier
