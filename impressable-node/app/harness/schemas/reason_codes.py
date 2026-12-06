"""
harness.schemas.reason_codes
=============================

Starter reason-code constants for the decision ledger.

Reason codes are typed string constants organized by family so that
analytics, training-data pipelines, and policy engines can work with
them reliably without requiring closed-enum changes every time a new
code is added.

Usage
-----
    from app.harness.schemas.reason_codes import MetadataIdentityCodes

    decision.rationale.reason_codes = [MetadataIdentityCodes.GCD_NOT_FOUND]

Design rule
-----------
These are string constants, not a closed enum.  New codes can be added
within a family by appending to the class.  Removing/renaming codes is
a breaking change and requires a version bump and migration note.

This module must NOT import from harness.runtime, harness.families,
harness.review, harness.persistence, or harness.reporting.
"""

from __future__ import annotations


class MetadataIdentityCodes:
    """Reason codes for metadata identity decisions."""

    GCD_NOT_FOUND = "gcd_not_found"
    GCD_CONFIRMED = "gcd_confirmed"
    GCD_CONFLICT = "gcd_conflict"
    USER_IDENTITY_CONFIRMED = "user_identity_confirmed"
    METADATA_PARSE_LOW_CONFIDENCE = "metadata_parse_low_confidence"
    METADATA_AMBIGUOUS = "metadata_ambiguous"


class VerificationCodes:
    """Reason codes for GCD and identity verification decisions."""

    GCD_MATCH_FOUND = "gcd_match_found"
    GCD_NOT_FOUND = "gcd_not_found"
    GCD_CONFLICT_MULTIPLE_MATCHES = "gcd_conflict_multiple_matches"
    USER_OVERRIDE_ACCEPTED = "user_override_accepted"
    PENDING_RECHECK = "pending_recheck_scheduled"


class RoutingCodes:
    """Reason codes for ROI routing decisions."""

    ROI_ROUTED_PRIMARY = "roi_routed_primary"
    ROI_ROUTED_SECONDARY_AMBIGUOUS = "roi_routed_secondary_ambiguous"
    ROI_SKIPPED_LOW_CONFIDENCE = "roi_skipped_low_confidence"
    ROI_FANOUT_BLOCKED = "roi_fanout_blocked_policy"


class DetectorOutcomeCodes:
    """Reason codes for detector existence outcomes."""

    FAMILY_DETECTOR_PASS = "family_detector_pass"
    FAMILY_DETECTOR_MAYBE = "family_detector_maybe"
    FAMILY_DETECTOR_FAIL = "family_detector_fail"
    DETECTOR_LOW_CONFIDENCE = "detector_low_confidence"


class ChallengerOutcomeCodes:
    """Reason codes for challenger outcomes."""

    CHALLENGER_PASS = "challenger_pass"
    CHALLENGER_PASS_WITH_CAUTION = "challenger_pass_with_caution"
    CHALLENGER_VETO = "challenger_veto"
    CHALLENGER_IMPOSTOR_HYPOTHESIS = "challenger_impostor_confirmed"
    CHALLENGER_ESCALATE = "challenger_escalated_to_review"


class LocalizationQualityCodes:
    """Reason codes for localization quality assessments."""

    LOCALIZATION_STABLE = "localization_stable"
    LOCALIZATION_UNSTABLE = "localization_unstable"
    LOCALIZATION_OVERLAP_CONFLICT = "localization_overlap_conflict"
    LOCALIZATION_COORDINATE_DRIFT = "localization_coordinate_drift"
    LOCALIZATION_NOT_APPLICABLE = "localization_not_applicable"


class SeverityAgreementCodes:
    """Reason codes for severity judgment decisions."""

    SEVERITY_WITHIN_ONE_LEVEL = "severity_within_one_level"
    SEVERITY_EXCEEDS_TOLERANCE = "severity_exceeds_tolerance"
    SEVERITY_CONFIRMATION = "severity_confirmed"
    SEVERITY_DETECTOR_CHALLENGER_AGREE = "severity_detector_challenger_agree"
    SEVERITY_DETECTOR_CHALLENGER_DISAGREE = "severity_detector_challenger_disagree"


class ReviewTriggerCodes:
    """Reason codes for review escalation decisions."""

    RARE_FAMILY_REVIEW_REQUIRED = "rare_family_review_required"
    HIGH_GRADE_IMPACT_REVIEW_REQUIRED = "high_grade_impact_review_required"
    LOCALIZATION_UNSTABLE = "localization_unstable"
    SEVERITY_DISAGREEMENT = "severity_disagreement_exceeds_tolerance"
    POOR_IMAGE_QUALITY = "poor_image_quality"
    OUT_OF_DISTRIBUTION = "out_of_distribution_case"
    CHALLENGER_ESCALATION = "challenger_escalated"
    AMBIGUOUS_EXISTENCE = "ambiguous_existence"
    POLICY_AMBIGUOUS = "schema_valid_policy_ambiguous"


class StateTransitionCodes:
    """Reason codes for runtime state transition decisions."""

    STAGE_COMPLETE = "stage_complete"
    ALL_LANES_COMPLETE = "all_lanes_complete"
    TRANSITION_TO_REVIEW = "transition_to_awaiting_human_review"
    TRANSITION_TO_GRADE = "transition_to_grade_calculation"
    TRANSITION_TO_PARTIAL = "transition_to_job_partial_completed"
    TRANSITION_TO_FAILED = "transition_to_job_failed"


class PartialCompletionFailureCodes:
    """Reason codes for partial completion and failure decisions."""

    NON_CRITICAL_LANE_FAILURE = "non_critical_lane_failure"
    ARTIFACT_GENERATION_FAILURE = "artifact_generation_failure"
    TOOL_TIMEOUT = "tool_timeout"
    RETRY_LIMIT_EXCEEDED = "retry_limit_exceeded"
    DOWNSTREAM_UNAVAILABLE = "downstream_service_unavailable"


# ---------------------------------------------------------------------------
# Convenience: all code families in one registry
# ---------------------------------------------------------------------------

ALL_CODE_FAMILIES = {
    "metadata_identity": MetadataIdentityCodes,
    "verification": VerificationCodes,
    "routing": RoutingCodes,
    "detector_outcome": DetectorOutcomeCodes,
    "challenger_outcome": ChallengerOutcomeCodes,
    "localization_quality": LocalizationQualityCodes,
    "severity_agreement": SeverityAgreementCodes,
    "review_trigger": ReviewTriggerCodes,
    "state_transition": StateTransitionCodes,
    "partial_completion_failure": PartialCompletionFailureCodes,
}
