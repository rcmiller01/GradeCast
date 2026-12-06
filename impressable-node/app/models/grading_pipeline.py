"""Canonical grading-pipeline schemas.

The implementation still reuses the existing premium pipeline models during the
rename window. New code should import from this module; legacy imports from
``app.models.premium`` remain supported.
"""

from app.models.premium import (  # noqa: F401
    CleanReferenceVLMSignal,
    ComicIssueIdentity,
    DefectEvidence,
    FeedbackRequest,
    FeedbackResponse,
    GeometryMetrics,
    GradeRecordDetailResponse,
    GradeRecordResponse,
    IdentitySource,
    PressingAnalysis,
    PressingRecommendation,
    PremiumGradeRequest,
    PremiumGradeResult,
    PremiumJobStatus,
    PremiumSessionStatus,
    PremiumUploadRequest,
    ProximityZone,
    SeverityLevel,
    ViewEvidence,
    ViewSlot,
    ViewUploadStatus,
)

GradingPipelineUploadRequest = PremiumUploadRequest
GradingPipelineGradeRequest = PremiumGradeRequest
GradingPipelineGradeResult = PremiumGradeResult
GradingPipelineJobStatus = PremiumJobStatus
GradingPipelineSessionStatus = PremiumSessionStatus

