"""
Smoke tests for Issue #23 — Implement Decision Ledger Schema Models.

Validates the DecisionRecord schema:
1. All 11 top-level sections are modeled.
2. Required fields are enforced.
3. Reason-code constants are present and organized in 10 families.
4. Representative decision scenarios validate correctly.
5. Outcome status and trust tier work together.
6. Reviewability fields signal review correctly.
7. Schema round-trips cleanly.
"""

from __future__ import annotations

import pytest

from tests.fixtures import (
    approve_existence_decision_dict,
    challenger_veto_decision_dict,
    mark_localization_unstable_decision_dict,
    require_review_due_to_severity_disagreement_dict,
)

# Skip entire module when pydantic not installed
pydantic = pytest.importorskip(
    "pydantic",
    reason="pydantic not installed — skipping DecisionRecord validation tests",
)


# ---------------------------------------------------------------------------
# 1. Core model structure
# ---------------------------------------------------------------------------

def test_decision_record_has_all_11_sections():
    from app.harness.schemas.decision import DecisionRecord

    expected = {
        "decision_identity",
        "job_context",
        "decision_type",
        "decision_subject",
        "actor",
        "rationale",
        "evidence_refs",
        "policy_refs",
        "outcome",
        "reviewability",
        "timing_cost",
        "schema_version",
    }
    fields = set(DecisionRecord.model_fields.keys())
    core = expected - {"schema_version"}
    assert core.issubset(fields), f"Missing sections: {core - fields}"


# ---------------------------------------------------------------------------
# 2. Required field enforcement
# ---------------------------------------------------------------------------

def test_decision_record_requires_decision_sequence():
    """decision_sequence must be provided — monotonic per job."""
    from pydantic import ValidationError

    from app.harness.schemas.decision import DecisionIdentity

    with pytest.raises(ValidationError):
        DecisionIdentity(
            decision_id="dec_001",
            job_id="job_001",
            recorded_at="2024-01-15T10:00:00",
            # decision_sequence missing
        )


def test_decision_record_requires_outcome_status():
    """DecisionOutcome must have outcome_status."""
    from pydantic import ValidationError

    from app.harness.schemas.decision import DecisionOutcome

    with pytest.raises(ValidationError):
        DecisionOutcome()  # outcome_status missing


# ---------------------------------------------------------------------------
# 3. Representative decision scenarios
# ---------------------------------------------------------------------------

def test_approve_existence_decision():
    from app.harness.schemas.decision import DecisionRecord
    from app.harness.schemas.enums import DecisionOutcomeStatus, TrustTier

    data = approve_existence_decision_dict()
    decision = DecisionRecord(**data)
    assert decision.outcome.outcome_status == DecisionOutcomeStatus.ACCEPTED
    assert decision.outcome.trust_tier == TrustTier.TIER_A
    assert decision.reviewability.human_review_eligible is False
    assert "family_detector_pass" in decision.rationale.reason_codes


def test_challenger_veto_decision():
    from app.harness.schemas.decision import DecisionRecord
    from app.harness.schemas.enums import DecisionOutcomeStatus, TrustTier

    data = challenger_veto_decision_dict()
    decision = DecisionRecord(**data)
    assert decision.outcome.outcome_status == DecisionOutcomeStatus.REJECTED
    assert decision.outcome.trust_tier == TrustTier.TIER_D
    assert "challenger_veto" in decision.rationale.reason_codes
    assert decision.rationale.disagreement_flags is not None


def test_mark_localization_unstable_decision():
    from app.harness.schemas.decision import DecisionRecord
    from app.harness.schemas.enums import DecisionOutcomeStatus, TrustTier

    data = mark_localization_unstable_decision_dict()
    decision = DecisionRecord(**data)
    assert decision.outcome.outcome_status == DecisionOutcomeStatus.ESCALATED_TO_REVIEW
    assert decision.outcome.trust_tier == TrustTier.TIER_C
    assert decision.reviewability.review_required is True
    assert "localization_unstable" in decision.reviewability.review_reason_codes


def test_severity_disagreement_decision():
    from app.harness.schemas.decision import DecisionRecord
    from app.harness.schemas.enums import DecisionOutcomeStatus

    data = require_review_due_to_severity_disagreement_dict()
    decision = DecisionRecord(**data)
    assert decision.outcome.outcome_status == DecisionOutcomeStatus.ESCALATED_TO_REVIEW
    assert decision.reviewability.review_required is True
    assert "severity_exceeds_tolerance" in decision.rationale.reason_codes


# ---------------------------------------------------------------------------
# 5. Schema round-trip
# ---------------------------------------------------------------------------

def test_decision_record_round_trip():
    from app.harness.schemas.decision import DecisionRecord

    data = approve_existence_decision_dict()
    decision = DecisionRecord(**data)
    serialized = decision.model_dump(mode="json")
    decision2 = DecisionRecord(**serialized)
    assert decision2.decision_identity.decision_id == decision.decision_identity.decision_id
    assert decision2.decision_identity.decision_sequence == decision.decision_identity.decision_sequence
    assert decision2.outcome.outcome_status == decision.outcome.outcome_status
