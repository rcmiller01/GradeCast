"""
harness.schemas.enums
=====================

All shared enumeration types for the GradeCast agent harness.

These enums are defined here, in the foundation layer, so that every
higher-level package (runtime, families, review, persistence,
reporting) can import them without creating upward dependencies.

Design rule
-----------
This module must remain import-clean: it may only import from the
Python standard library.  No harness sub-package imports are allowed
here.
"""

from enum import Enum


# ---------------------------------------------------------------------------
# Job lifecycle
# ---------------------------------------------------------------------------

class JobState(str, Enum):
    """16-state top-level job lifecycle machine."""

    JOB_CREATED = "job_created"
    AWAITING_METADATA_CONFIRMATION = "awaiting_metadata_confirmation"
    METADATA_RESOLVED = "metadata_resolved"
    SCOUTING_IN_PROGRESS = "scouting_in_progress"
    ROI_GENERATION_IN_PROGRESS = "roi_generation_in_progress"
    FAMILY_ROUTING_IN_PROGRESS = "family_routing_in_progress"
    FAMILY_ANALYSIS_IN_PROGRESS = "family_analysis_in_progress"
    SEVERITY_ANALYSIS_IN_PROGRESS = "severity_analysis_in_progress"
    ADJUDICATION_IN_PROGRESS = "adjudication_in_progress"
    REPORT_COMPILATION_IN_PROGRESS = "report_compilation_in_progress"
    AWAITING_HUMAN_REVIEW = "awaiting_human_review"
    GRADE_CALCULATION_IN_PROGRESS = "grade_calculation_in_progress"
    VALUE_CALCULATION_IN_PROGRESS = "value_calculation_in_progress"
    JOB_COMPLETED = "job_completed"
    JOB_FAILED = "job_failed"
    JOB_PARTIAL_COMPLETED = "job_partial_completed"


# ---------------------------------------------------------------------------
# Identity / metadata intake
# ---------------------------------------------------------------------------

class InputMode(str, Enum):
    """How the user provided comic metadata."""

    NLP_TEXT = "nlp_text"
    HYBRID_TEXT_PLUS_FIELDS = "hybrid_text_plus_fields"
    STRUCTURED_FORM = "structured_form"


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

class VerificationState(str, Enum):
    """GCD / external-identity verification state."""

    USER_DECLARED_UNVERIFIED = "user_declared_unverified"
    CROSS_REFERENCE_IN_PROGRESS = "cross_reference_in_progress"
    GCD_CONFIRMED = "gcd_confirmed"
    GCD_NOT_FOUND = "gcd_not_found"
    GCD_CONFLICT = "gcd_conflict"
    PENDING_RECHECK = "pending_recheck"


# ---------------------------------------------------------------------------
# Family buckets
# ---------------------------------------------------------------------------

class FamilyBucket(str, Enum):
    """V1 defect-family lane identifiers."""

    SPINE_DEFECTS = "spine_defects"
    CORNER_EDGE_WEAR = "corner_edge_wear"
    CREASE_FOLD_DEFECTS = "crease_fold_defects"
    TEAR_CHIP_LOSS = "tear_chip_loss"
    STAIN_DISCOLORATION = "stain_discoloration"
    FOXING_AGING = "foxing_aging"
    SURFACE_WEAR = "surface_wear"
    WRITING_MARKINGS = "writing_markings"
    TAPE_RESTORATION = "tape_restoration"
    COLOR_PRINTING_DEFECTS = "color_printing_defects"
    GENERIC = "generic"


# ---------------------------------------------------------------------------
# Trust tiers
# ---------------------------------------------------------------------------

class TrustTier(str, Enum):
    """Finding trust-tier classification.

    Tier A — high-trust, auto-accepted
    Tier B — accepted with caution / lower-trust acceptance
    Tier C — ambiguous / review required
    Tier D — rejected / hard-negative candidate
    """

    TIER_A = "tier_a"
    TIER_B = "tier_b"
    TIER_C = "tier_c"
    TIER_D = "tier_d"


# ---------------------------------------------------------------------------
# Actor types
# ---------------------------------------------------------------------------

class ActorType(str, Enum):
    """Who or what produced an event or decision."""

    RUNTIME = "runtime"
    RUNTIME_POLICY = "runtime_policy"
    AGENT = "agent"
    TOOL = "tool"
    HUMAN_USER = "human_user"
    HUMAN_REVIEWER = "human_reviewer"
    SCHEDULED_JOB = "scheduled_job"


# ---------------------------------------------------------------------------
# Existence / detection outcomes
# ---------------------------------------------------------------------------

class ExistenceStatus(str, Enum):
    """Lane-level existence conclusion."""

    APPROVED = "approved"
    APPROVED_WITH_CAUTION = "approved_with_caution"
    REJECTED = "rejected"
    AMBIGUOUS_REVIEW_REQUIRED = "ambiguous_review_required"
    DEFERRED = "deferred"


class DetectorStatus(str, Enum):
    """Raw detector signal for a finding."""

    PRESENT = "present"
    MAYBE_PRESENT = "maybe_present"
    NOT_PRESENT = "not_present"


class ChallengerStatus(str, Enum):
    """Challenger verdict on detector output."""

    PASS = "pass"
    PASS_WITH_CAUTION = "pass_with_caution"
    FAIL = "fail"
    ESCALATE_TO_REVIEW = "escalate_to_review"


# ---------------------------------------------------------------------------
# Localization
# ---------------------------------------------------------------------------

class LocalizationStatus(str, Enum):
    """Geometry / localization quality for a finding."""

    STABLE = "stable"
    STABLE_WITH_CAUTION = "stable_with_caution"
    UNSTABLE_REVIEW_REQUIRED = "unstable_review_required"
    NOT_APPLICABLE = "not_applicable"


# ---------------------------------------------------------------------------
# Severity
# ---------------------------------------------------------------------------

class SeverityLabel(str, Enum):
    """Canonical defect severity label shared across all family buckets."""

    TRACE = "trace"
    MINOR = "minor"
    MODERATE = "moderate"
    MAJOR = "major"
    SEVERE = "severe"


class SeverityState(str, Enum):
    """Outcome of the severity analysis stage for a finding."""

    NOT_RUN = "not_run"
    CONFIRMED = "confirmed"
    CONFIRMED_WITH_CAUTION = "confirmed_with_caution"
    REJECTED = "rejected"
    REVIEW_REQUIRED = "review_required"


# ---------------------------------------------------------------------------
# Review workflow
# ---------------------------------------------------------------------------

class ReviewStatus(str, Enum):
    """Top-level review workflow status for a job or packet."""

    NOT_REQUIRED = "not_required"
    REQUIRED_UNASSIGNED = "required_unassigned"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    WAIVED = "waived"
    UNRESOLVED = "unresolved"
    BETTER_IMAGE_REQUESTED = "better_image_requested"


class ReviewPriority(str, Enum):
    """Review queue priority."""

    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class ResolutionStatus(str, Enum):
    """Human reviewer action outcome."""

    APPROVED_AS_IS = "approved_as_is"
    REJECTED = "rejected"
    CORRECTED = "corrected"
    UNRESOLVED = "unresolved"
    BETTER_IMAGE_REQUESTED = "better_image_requested"


class CanonicalSource(str, Enum):
    """Which result (machine or human) is treated as canonical downstream."""

    MACHINE_RESULT = "machine_result"
    HUMAN_REVIEW_RESOLUTION = "human_review_resolution"


# ---------------------------------------------------------------------------
# Event / decision outcomes
# ---------------------------------------------------------------------------

class EventResultStatus(str, Enum):
    """Completion status of an event."""

    STARTED = "started"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    RETRIED = "retried"
    ESCALATED = "escalated"


class DecisionOutcomeStatus(str, Enum):
    """Outcome category of a decision ledger entry."""

    ACCEPTED = "accepted"
    ACCEPTED_WITH_CAUTION = "accepted_with_caution"
    REJECTED = "rejected"
    ESCALATED_TO_REVIEW = "escalated_to_review"
    DOWNGRADED = "downgraded"
    DEFERRED = "deferred"
    TRANSITION_APPLIED = "transition_applied"
