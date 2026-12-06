"""
harness.schemas
===============

Central home for canonical shared contracts.

Responsibilities
----------------
- Canonical job schema (JobRecord and all nested sections)
- Event schema (EventRecord)
- Decision ledger schema (DecisionRecord)
- Family result schema (FamilyResult)
- Review packet schema (ReviewPacket)
- Tool trace schema (ToolTrace)
- Shared DTOs for workspace and reporting layers
- Schema versioning conventions
- Validation models and helpers

Design rule
-----------
Schema contracts are importable by all other harness packages.
This package must NOT depend on higher-level runtime packages.
Dependency direction: harness.schemas is the foundation layer.
"""

# Enums — import first; they have no harness-level dependencies
from app.harness.schemas.enums import (
    ActorType,
    CanonicalSource,
    ChallengerStatus,
    DecisionOutcomeStatus,
    DetectorStatus,
    EventResultStatus,
    ExistenceStatus,
    FamilyBucket,
    InputMode,
    JobState,
    LocalizationStatus,
    ResolutionStatus,
    ReviewPriority,
    ReviewStatus,
    SeverityLabel,
    SeverityState,
    TrustTier,
    VerificationState,
)

# Versioning constants
from app.harness.schemas._version import (
    DECISION_SCHEMA_VERSION,
    EVENT_SCHEMA_VERSION,
    FAMILY_RESULT_SCHEMA_VERSION,
    JUDGE_PACKET_SCHEMA_VERSION,
    JOB_SCHEMA_VERSION,
    REVIEW_PACKET_SCHEMA_VERSION,
    TOOL_TRACE_SCHEMA_VERSION,
)

# Reason-code families (pure stdlib — always available)
from app.harness.schemas.reason_codes import (
    ALL_CODE_FAMILIES,
    ChallengerOutcomeCodes,
    DetectorOutcomeCodes,
    LocalizationQualityCodes,
    MetadataIdentityCodes,
    PartialCompletionFailureCodes,
    ReviewTriggerCodes,
    RoutingCodes,
    SeverityAgreementCodes,
    StateTransitionCodes,
    VerificationCodes,
)

# Pydantic model imports — guarded so the package degrades gracefully when
# pydantic is not installed (e.g. in bare CI environments that only run the
# stdlib-safe smoke tests).
try:
    # Job record
    from app.harness.schemas.job import (
        Artifacts,
        Audit,
        ComicIdentity,
        FamilyLaneSummary,
        Grading,
        ImageSet,
        Intake,
        JobIdentity,
        JobRecord,
        JobStatus,
        ReviewSection,
        RuntimeSection,
        Valuation,
        Verification,
    )

    # Event record
    from app.harness.schemas.event import (
        EventActor,
        EventIdentity,
        EventInputRefs,
        EventJobContext,
        EventMetadata,
        EventOutputRefs,
        EventRecord,
        EventStatus,
        EventTiming,
        EventTooling,
        EventType,
        ToolCallSummary,
    )

    # Decision record
    from app.harness.schemas.decision import (
        DecisionActor,
        DecisionEvidenceRefs,
        DecisionIdentity,
        DecisionJobContext,
        DecisionOutcome,
        DecisionPolicyRefs,
        DecisionRationale,
        DecisionRecord,
        DecisionReviewability,
        DecisionSubject,
        DecisionTimingCost,
        DecisionType,
    )

    # Family result
    from app.harness.schemas.family_result import (
        ChallengeOutcome,
        DefectDetail,
        ExistenceOutcome,
        FamilyResult,
        FamilyResultAuditRefs,
        FamilyResultEvidenceRefs,
        FamilyResultJobContext,
        FamilyScope,
        Localization,
        ResultIdentity,
        SeverityOutcome,
        TrustReview,
    )

    # Review packet
    from app.harness.schemas.review_packet import (
        Canonicalization,
        EvidenceBundle,
        MachineResultRefs,
        ReviewPacket,
        ReviewPacketAuditRefs,
        ReviewPacketIdentity,
        ReviewPacketJobContext,
        ReviewResolution,
        ReviewSubject,
        ReviewTrigger,
        ReviewWorkflow,
        TrainingExportRefs,
    )

    # Judge packet
    from app.harness.schemas.judge_packet import (
        JudgePacket,
        JudgePacketExample,
    )

    # Tool trace
    from app.harness.schemas.tool_trace import ToolTrace

    # DTOs
    from app.harness.schemas.dtos import (
        FamilyLaneProgressDTO,
        FindingSummaryDTO,
        JobProgressDTO,
        JobSummaryDTO,
        ReviewQueueItemDTO,
    )

    _PYDANTIC_AVAILABLE = True

except ImportError:
    _PYDANTIC_AVAILABLE = False

__all__ = [
    # enums
    "ActorType",
    "CanonicalSource",
    "ChallengerStatus",
    "DecisionOutcomeStatus",
    "DetectorStatus",
    "EventResultStatus",
    "ExistenceStatus",
    "FamilyBucket",
    "InputMode",
    "JobState",
    "LocalizationStatus",
    "ResolutionStatus",
    "ReviewPriority",
    "ReviewStatus",
    "SeverityLabel",
    "SeverityState",
    "TrustTier",
    "VerificationState",
    # reason codes
    "ALL_CODE_FAMILIES",
    "MetadataIdentityCodes",
    "VerificationCodes",
    "RoutingCodes",
    "DetectorOutcomeCodes",
    "ChallengerOutcomeCodes",
    "LocalizationQualityCodes",
    "SeverityAgreementCodes",
    "ReviewTriggerCodes",
    "StateTransitionCodes",
    "PartialCompletionFailureCodes",
    # version constants
    "JOB_SCHEMA_VERSION",
    "EVENT_SCHEMA_VERSION",
    "DECISION_SCHEMA_VERSION",
    "FAMILY_RESULT_SCHEMA_VERSION",
    "REVIEW_PACKET_SCHEMA_VERSION",
    "JUDGE_PACKET_SCHEMA_VERSION",
    "TOOL_TRACE_SCHEMA_VERSION",
    # job record
    "JobRecord",
    "JobIdentity",
    "JobStatus",
    "Intake",
    "ComicIdentity",
    "Verification",
    "ImageSet",
    "RuntimeSection",
    "Artifacts",
    "FamilyLaneSummary",
    "ReviewSection",
    "Grading",
    "Valuation",
    "Audit",
    # event record
    "EventRecord",
    "EventIdentity",
    "EventJobContext",
    "EventActor",
    "EventType",
    "EventInputRefs",
    "EventOutputRefs",
    "EventTooling",
    "ToolCallSummary",
    "EventTiming",
    "EventStatus",
    "EventMetadata",
    # decision record
    "DecisionRecord",
    "DecisionIdentity",
    "DecisionJobContext",
    "DecisionType",
    "DecisionSubject",
    "DecisionActor",
    "DecisionRationale",
    "DecisionEvidenceRefs",
    "DecisionPolicyRefs",
    "DecisionOutcome",
    "DecisionReviewability",
    "DecisionTimingCost",
    # family result
    "FamilyResult",
    "ResultIdentity",
    "FamilyResultJobContext",
    "FamilyScope",
    "ExistenceOutcome",
    "Localization",
    "ChallengeOutcome",
    "SeverityOutcome",
    "DefectDetail",
    "FamilyResultEvidenceRefs",
    "TrustReview",
    "FamilyResultAuditRefs",
    # review packet
    "ReviewPacket",
    "ReviewPacketIdentity",
    "ReviewPacketJobContext",
    "ReviewSubject",
    "MachineResultRefs",
    "EvidenceBundle",
    "ReviewTrigger",
    "ReviewWorkflow",
    "ReviewResolution",
    "Canonicalization",
    "TrainingExportRefs",
    "ReviewPacketAuditRefs",
    # judge packet
    "JudgePacket",
    "JudgePacketExample",
    # tool trace
    "ToolTrace",
    # DTOs
    "JobSummaryDTO",
    "JobProgressDTO",
    "FamilyLaneProgressDTO",
    "FindingSummaryDTO",
    "ReviewQueueItemDTO",
]
