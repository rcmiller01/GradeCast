"""
Tests for Issue #23 — reason_codes module (no pydantic required).

Verifies that:
1. All 10 reason-code families are present.
2. Key constants exist and match expected string values.
3. ALL_CODE_FAMILIES registry is complete.
"""

from __future__ import annotations


def test_all_10_reason_code_families_present():
    from app.harness.schemas.reason_codes import ALL_CODE_FAMILIES

    expected_families = {
        "metadata_identity",
        "verification",
        "routing",
        "detector_outcome",
        "challenger_outcome",
        "localization_quality",
        "severity_agreement",
        "review_trigger",
        "state_transition",
        "partial_completion_failure",
    }
    actual = set(ALL_CODE_FAMILIES.keys())
    assert expected_families == actual, (
        f"Missing families: {expected_families - actual}"
    )


def test_key_reason_code_constants():
    from app.harness.schemas.reason_codes import (
        ChallengerOutcomeCodes,
        DetectorOutcomeCodes,
        LocalizationQualityCodes,
        MetadataIdentityCodes,
        ReviewTriggerCodes,
        SeverityAgreementCodes,
    )

    assert ChallengerOutcomeCodes.CHALLENGER_VETO == "challenger_veto"
    assert DetectorOutcomeCodes.FAMILY_DETECTOR_PASS == "family_detector_pass"
    assert LocalizationQualityCodes.LOCALIZATION_UNSTABLE == "localization_unstable"
    assert MetadataIdentityCodes.GCD_NOT_FOUND == "gcd_not_found"
    assert ReviewTriggerCodes.HIGH_GRADE_IMPACT_REVIEW_REQUIRED == "high_grade_impact_review_required"
    assert SeverityAgreementCodes.SEVERITY_EXCEEDS_TOLERANCE == "severity_exceeds_tolerance"


def test_all_code_families_have_class_attributes():
    from app.harness.schemas.reason_codes import ALL_CODE_FAMILIES

    for family_name, family_class in ALL_CODE_FAMILIES.items():
        attrs = [a for a in dir(family_class) if not a.startswith("_")]
        assert len(attrs) > 0, f"{family_name} has no reason code constants"
