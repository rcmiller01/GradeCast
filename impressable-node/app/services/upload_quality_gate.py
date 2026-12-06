"""Config-driven upload-time image-quality policy and evidence recording."""

from __future__ import annotations

import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

from app.models.upload_quality import UploadQualityGateEvidence
from app.services.image_quality_service import ImageQualityReport, ImageQualityService
from app.services.capture_flat_quality import CaptureFlatQualityService
from app.services.capture_angled_quality import CaptureAngledQualityService


_DEFAULT_POLICY_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "upload_quality_gate.json"
)
_VERDICT_RANK = {"pass": 0, "warn": 1, "block": 2}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class UploadQualityGate:
    """Evaluate quality reports under the configured upload policy."""

    def __init__(
        self,
        *,
        policy: Optional[Mapping[str, Any]] = None,
        enabled: Optional[bool] = None,
        dry_run: Optional[bool] = None,
    ) -> None:
        if policy is None:
            override = os.getenv("UPLOAD_QUALITY_GATE_POLICY_PATH", "").strip()
            policy_path = Path(override) if override else _DEFAULT_POLICY_PATH
            policy = json.loads(policy_path.read_text(encoding="utf-8"))
        self.policy = dict(policy)
        self.enabled = (
            _env_bool("UPLOAD_QUALITY_GATE_ENABLED", True)
            if enabled is None
            else enabled
        )
        self.dry_run = (
            _env_bool("UPLOAD_QUALITY_GATE_DRY_RUN", False)
            if dry_run is None
            else dry_run
        )
        self.image_quality_service = ImageQualityService(
            thresholds=dict(self.policy.get("thresholds") or {})
        )

    @property
    def policy_version(self) -> str:
        return str(self.policy.get("policy_version") or "upload_quality_gate_v1")

    def resolve_archetype(self, view: Optional[str]) -> str:
        """Map a view id to its capture archetype (wo20260822B).

        Unknown/absent views resolve "flat" with no overrides applied,
        preserving v1 behavior for legacy callers.
        """
        archetypes = self.policy.get("view_archetypes") or {}
        return str(archetypes.get(view, "flat"))

    def _effective_thresholds(
        self, view: Optional[str]
    ) -> tuple[Dict[str, Any], str]:
        """(effective thresholds, resolved archetype) for a view.

        Flat defaults shallow-merged with archetype_overrides[archetype] per
        section. _provisional markers are ignored (metadata only).
        """
        archetype = self.resolve_archetype(view)
        base = {
            k: dict(v) if isinstance(v, dict) else v
            for k, v in (self.policy.get("thresholds") or {}).items()
        }
        overrides = (self.policy.get("archetype_overrides") or {}).get(
            archetype
        )
        if isinstance(overrides, dict):
            for section, cfg in overrides.items():
                if section.startswith("_"):
                    continue
                if isinstance(cfg, dict):
                    merged = dict(base.get(section) or {})
                    enabled = cfg.get("enabled")
                    if enabled is not None:
                        merged["enabled"] = enabled
                    for key, value in cfg.items():
                        if key == "enabled":
                            continue
                        merged[key] = value
                    base[section] = merged
                else:
                    base[section] = cfg
        return base, archetype

    def _service_for_view(
        self, view: Optional[str]
    ) -> tuple["ImageQualityService", str]:
        thresholds, archetype = self._effective_thresholds(view)
        if not thresholds:
            return self.image_quality_service, archetype
        if (view in {"front_flat", "back_flat"}
                and (self.policy.get("capture_features") or {}).get("prefer_page_boundary") is True):
            return CaptureFlatQualityService(thresholds=thresholds), archetype
        if (view in {"front_angled", "back_angled"}
                and (thresholds.get("blur") or {}).get("angled_region_enabled") is True):
            return CaptureAngledQualityService(thresholds=thresholds), archetype
        return ImageQualityService(thresholds=thresholds), archetype

    def evaluate_path(
        self,
        image_path: str | Path,
        *,
        acknowledged: bool = False,
        acknowledgment_source: Optional[str] = None,
        view: Optional[str] = None,
    ) -> UploadQualityGateEvidence:
        started = time.perf_counter()
        service, archetype = self._service_for_view(view)
        report = service.analyze(str(image_path))
        analysis_ms = (time.perf_counter() - started) * 1000
        return self.evaluate_report(
            report,
            acknowledged=acknowledged,
            acknowledgment_source=acknowledgment_source,
            analysis_ms=analysis_ms,
            resolved_archetype=archetype,
        )

    def evaluate_bytes(
        self,
        image_bytes: bytes,
        *,
        filename: str = "upload.jpg",
        acknowledged: bool = False,
        acknowledgment_source: Optional[str] = None,
        view: Optional[str] = None,
    ) -> UploadQualityGateEvidence:
        suffix = Path(filename).suffix.lower()
        if suffix not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
            suffix = ".jpg"
        temp_path: Optional[str] = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as handle:
                handle.write(image_bytes)
                temp_path = handle.name
            return self.evaluate_path(
                temp_path,
                acknowledged=acknowledged,
                acknowledgment_source=acknowledgment_source,
                view=view,
            )
        finally:
            if temp_path:
                Path(temp_path).unlink(missing_ok=True)

    def evaluate_report(
        self,
        report: ImageQualityReport,
        *,
        acknowledged: bool = False,
        acknowledgment_source: Optional[str] = None,
        analysis_ms: float = 0.0,
        resolved_archetype: Optional[str] = None,
    ) -> UploadQualityGateEvidence:
        severity_verdicts = dict(self.policy.get("severity_verdicts") or {})
        advisory_issues = set(self.policy.get("advisory_issues") or [])
        verdict = "pass"
        for issue in report.issues:
            # Whole-frame brightness differences cannot distinguish printed
            # artwork/background from shadows obscuring the book. Preserve
            # the measurement without making it an upload rejection.
            if issue.issue.value in advisory_issues:
                continue
            candidate = str(severity_verdicts.get(issue.severity, "pass"))
            if _VERDICT_RANK.get(candidate, 0) > _VERDICT_RANK[verdict]:
                verdict = candidate

        if report.metadata.get("error"):
            verdict = str(self.policy.get("analysis_failure_verdict") or "block")

        enforcement_mode = (
            "disabled" if not self.enabled else "dry_run" if self.dry_run else "enforced"
        )
        requires_acknowledgment = (
            self.enabled
            and not self.dry_run
            and verdict == "warn"
            and not acknowledged
        )
        allowed = (
            not self.enabled
            or self.dry_run
            or verdict == "pass"
            or (verdict == "warn" and acknowledged)
        )
        checked_at = _utc_now()
        return UploadQualityGateEvidence(
            overall_score=float(report.overall_score),
            passed=bool(report.passed),
            issues=[
                {
                    "issue": issue.issue.value,
                    "severity": issue.severity,
                    "score": float(issue.score),
                    "message": issue.message,
                    "details": issue.details,
                    "advisory": issue.issue.value in advisory_issues,
                }
                for issue in report.issues
            ],
            recommendations=list(report.recommendations),
            metadata=dict(report.metadata),
            verdict=verdict,
            allowed=allowed,
            requires_acknowledgment=requires_acknowledgment,
            acknowledged=bool(acknowledged),
            acknowledged_at=checked_at if acknowledged else None,
            acknowledgment_source=(
                acknowledgment_source if acknowledged else None
            ),
            gate_enabled=self.enabled,
            dry_run=self.dry_run,
            enforcement_mode=enforcement_mode,
            policy_version=self.policy_version,
            resolved_archetype=resolved_archetype,
            checked_at=checked_at,
            analysis_ms=round(float(analysis_ms), 3),
        )


def quality_gate_error_detail(
    evidence: UploadQualityGateEvidence,
    *,
    view: Optional[str] = None,
) -> dict[str, Any]:
    """Return the stable structured API error for a rejected upload."""

    blocked = evidence.verdict == "block"
    return {
        "code": (
            "upload_quality_blocked"
            if blocked
            else "upload_quality_acknowledgment_required"
        ),
        "message": (
            "Photo quality is too poor for reliable premium grading. Retake this image."
            if blocked
            else "Photo quality needs review. Acknowledge the warning to continue."
        ),
        "view": view,
        "verdict": evidence.verdict,
        "failing_checks": [
            issue.model_dump(mode="json") for issue in evidence.failing_checks
        ],
        "retake_guidance": list(evidence.recommendations),
        "quality_gate": evidence.model_dump(mode="json"),
    }


_upload_quality_gate: Optional[UploadQualityGate] = None


def get_upload_quality_gate() -> UploadQualityGate:
    global _upload_quality_gate
    if _upload_quality_gate is None:
        _upload_quality_gate = UploadQualityGate()
    return _upload_quality_gate


def reset_upload_quality_gate() -> None:
    """Clear the singleton so tests/config reloads can observe new env values."""

    global _upload_quality_gate
    _upload_quality_gate = None
