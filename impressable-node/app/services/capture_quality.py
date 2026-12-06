"""Capture-only quality recovery, bound to immutable photo hashes and policy."""

from __future__ import annotations

import hashlib
from typing import Any

from pydantic import BaseModel, Field

from app.models.upload_quality import UploadQualityGateEvidence
from app.services.upload_quality_gate import get_upload_quality_gate


class WarningAcknowledgment(BaseModel):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    policy_version: str = Field(min_length=1, max_length=100)


class CaptureQualityIssue(BaseModel):
    slot: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    quality_gate: UploadQualityGateEvidence


class CaptureFailure(BaseModel):
    code: str
    message: str
    retryable: bool = False
    can_acknowledge: bool = False
    issues: list[CaptureQualityIssue] = Field(default_factory=list)


class CaptureInputQualityError(ValueError):
    def __init__(self, issues: list[CaptureQualityIssue]):
        can_acknowledge = bool(issues) and all(
            issue.quality_gate.verdict == "warn" for issue in issues
        )
        descriptions = []
        for issue in issues:
            checks = ", ".join(check.issue for check in issue.quality_gate.failing_checks)
            descriptions.append(f"{issue.slot.replace('_', ' ')}: {checks or issue.quality_gate.verdict}")
        message = "Photo quality check — " + "; ".join(descriptions) + ". "
        if can_acknowledge:
            message += "Lighting may hide some detail. You can use these photos or retake the affected views. Your originals are saved."
        else:
            message += "Please retake the affected views so their detail can be assessed. Your originals are saved. These checks cannot be overridden."
        self.failure = CaptureFailure(
            code="input_quality", message=message,
            can_acknowledge=can_acknowledge, issues=issues,
        )
        super().__init__(message)


def inspect_capture_quality(manifest: dict[str, Any], store: Any) -> dict[str, bool]:
    """Check every original before inference; never infer user consent.

    The normal upload gate runs again inside finalization. Only acknowledgments
    bound to the current bytes AND current policy can pass through to that gate.
    """
    gate = get_upload_quality_gate()
    acknowledgments = manifest.get("quality_acknowledgments") or {}
    accepted: dict[str, bool] = {}
    rejected: list[CaptureQualityIssue] = []
    for asset in manifest["assets"]:
        slot = asset["slot"]
        content = store.read(asset["object_key"])
        digest = hashlib.sha256(content).hexdigest()
        if digest != asset["sha256"]:
            raise ValueError("capture original hash mismatch")
        ack = acknowledgments.get(slot) or {}
        acknowledged = ack.get("sha256") == digest and ack.get("policy_version") == gate.policy_version
        evidence = gate.evaluate_bytes(
            content, filename=f"{slot}.jpg", view=slot,
            acknowledged=acknowledged,
            acknowledgment_source="capture_explicit_retry" if acknowledged else None,
        )
        if not evidence.allowed:
            rejected.append(CaptureQualityIssue(slot=slot, sha256=digest, quality_gate=evidence))
        elif acknowledged:
            accepted[slot] = True
    if rejected:
        raise CaptureInputQualityError(rejected)
    return accepted


def read_failure(raw: str | None) -> CaptureFailure | None:
    """Legacy unstructured exception text is never exposed to clients."""
    try:
        return CaptureFailure.model_validate_json(raw) if raw else None
    except ValueError:
        return None
