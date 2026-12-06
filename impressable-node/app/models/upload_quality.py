"""Additive schemas for upload-time image-quality evidence."""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


QualitySeverity = Literal["none", "mild", "moderate", "severe"]
UploadQualityVerdict = Literal["pass", "warn", "block"]
UploadQualityEnforcementMode = Literal["enforced", "dry_run", "disabled"]


class UploadQualityCheckEvidence(BaseModel):
    """One deterministic image-quality check."""

    issue: str
    severity: QualitySeverity
    score: float = Field(ge=0.0, le=100.0)
    message: str = ""
    details: Dict[str, Any] = Field(default_factory=dict)
    advisory: bool = False


class UploadQualityGateEvidence(BaseModel):
    """Complete report plus the policy decision used at upload time."""

    overall_score: float = Field(ge=0.0, le=100.0)
    passed: bool
    issues: List[UploadQualityCheckEvidence] = Field(default_factory=list)
    recommendations: List[str] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    verdict: UploadQualityVerdict = "pass"
    allowed: bool = True
    requires_acknowledgment: bool = False
    acknowledged: bool = False
    acknowledged_at: Optional[str] = None
    acknowledgment_source: Optional[str] = None
    gate_enabled: bool = True
    dry_run: bool = False
    enforcement_mode: UploadQualityEnforcementMode = "enforced"
    policy_version: str = "upload_quality_gate_v1"
    resolved_archetype: Optional[str] = None
    checked_at: str
    analysis_ms: float = Field(0.0, ge=0.0)

    @property
    def failing_checks(self) -> List[UploadQualityCheckEvidence]:
        return [
            issue
            for issue in self.issues
            if issue.severity in {"moderate", "severe"} and not issue.advisory
        ]
