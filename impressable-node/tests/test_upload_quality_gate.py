from __future__ import annotations

import io

import pytest
from PIL import Image, ImageFilter

from app.models.premium import ViewSlot, ViewUploadStatus
from app.services.image_quality_service import (
    ImageQualityReport,
    QualityCheckResult,
    QualityIssue,
)
from app.services.premium_pipeline import PremiumPipelineService
from app.services.upload_quality_gate import (
    UploadQualityGate,
    quality_gate_error_detail,
)


def _report(severity: str) -> ImageQualityReport:
    return ImageQualityReport(
        overall_score=40,
        passed=severity not in {"moderate", "severe"},
        issues=[
            QualityCheckResult(
                issue=QualityIssue.BLUR,
                severity=severity,
                score=40,
                message="Retake with steady focus.",
                details={"laplacian_variance": 20},
            )
        ],
        recommendations=["Retake with steady focus."],
        metadata={"width": 1200, "height": 1800},
    )


def test_policy_maps_moderate_to_acknowledgment_and_severe_to_block():
    gate = UploadQualityGate(enabled=True, dry_run=False)

    warning = gate.evaluate_report(_report("moderate"))
    assert warning.verdict == "warn"
    assert warning.allowed is False
    assert warning.requires_acknowledgment is True

    acknowledged = gate.evaluate_report(
        _report("moderate"),
        acknowledged=True,
        acknowledgment_source="test",
    )
    assert acknowledged.allowed is True
    assert acknowledged.acknowledged is True
    assert acknowledged.acknowledgment_source == "test"

    blocked = gate.evaluate_report(_report("severe"), acknowledged=True)
    assert blocked.verdict == "block"
    assert blocked.allowed is False
    assert blocked.requires_acknowledgment is False


@pytest.mark.parametrize("severity", ["moderate", "severe"])
def test_shadow_measurement_is_retained_without_rejecting_upload(severity):
    report = _report(severity)
    report.issues[0].issue = QualityIssue.SHADOW
    report.issues[0].details = {"lr_difference": 0.46}
    evidence = UploadQualityGate(enabled=True, dry_run=False).evaluate_report(report)

    assert evidence.verdict == "pass"
    assert evidence.allowed and not evidence.requires_acknowledgment
    assert evidence.issues[0].advisory
    assert evidence.issues[0].severity == severity
    assert evidence.issues[0].details == {"lr_difference": 0.46}
    assert evidence.failing_checks == []
    assert evidence.acknowledged is False


@pytest.mark.parametrize("issue_type", [
    QualityIssue.BLUR, QualityIssue.GLARE, QualityIssue.DARK,
    QualityIssue.LOW_RESOLUTION,
])
def test_advisory_shadow_cannot_hide_an_enforced_failure(issue_type):
    report = _report("severe")
    report.issues[0].issue = issue_type
    report.issues.append(QualityCheckResult(
        issue=QualityIssue.SHADOW, severity="severe", score=20,
        message="Uneven brightness", details={},
    ))
    evidence = UploadQualityGate(enabled=True, dry_run=False).evaluate_report(
        report, acknowledged=True,
    )
    assert evidence.verdict == "block"
    assert not evidence.allowed
    assert [issue.issue for issue in evidence.failing_checks] == [issue_type.value]


def test_policy_without_advisories_preserves_shadow_warning():
    policy = dict(UploadQualityGate().policy)
    policy.pop("advisory_issues")
    report = _report("moderate")
    report.issues[0].issue = QualityIssue.SHADOW
    evidence = UploadQualityGate(policy=policy, enabled=True, dry_run=False).evaluate_report(report)
    assert evidence.verdict == "warn"
    assert evidence.requires_acknowledgment
    assert len(evidence.failing_checks) == 1


def test_verdict_mapping_is_config_driven():
    gate = UploadQualityGate(
        policy={
            "policy_version": "test",
            "severity_verdicts": {
                "none": "pass",
                "mild": "pass",
                "moderate": "block",
                "severe": "block",
            },
            "analysis_failure_verdict": "block",
            "thresholds": {},
        },
        enabled=True,
        dry_run=False,
    )
    assert gate.evaluate_report(_report("moderate")).verdict == "block"


def test_dry_run_env_flag_records_block_but_allows_upload(monkeypatch):
    monkeypatch.setenv("UPLOAD_QUALITY_GATE_DRY_RUN", "true")
    evidence = UploadQualityGate(enabled=True).evaluate_report(
        _report("severe")
    )
    assert evidence.verdict == "block"
    assert evidence.allowed is True
    assert evidence.enforcement_mode == "dry_run"


def test_disabled_gate_records_verdict_without_rejecting():
    evidence = UploadQualityGate(enabled=False, dry_run=False).evaluate_report(
        _report("severe")
    )
    assert evidence.verdict == "block"
    assert evidence.allowed is True
    assert evidence.enforcement_mode == "disabled"


def test_error_detail_is_stable_and_actionable():
    evidence = UploadQualityGate(enabled=True, dry_run=False).evaluate_report(
        _report("severe")
    )
    detail = quality_gate_error_detail(evidence, view="front_flat")
    assert detail["code"] == "upload_quality_blocked"
    assert detail["view"] == "front_flat"
    assert detail["failing_checks"][0]["issue"] == "blur"
    assert detail["retake_guidance"]


def test_pre_work_order_upload_payload_still_parses():
    parsed = ViewUploadStatus.model_validate(
        {"view": "front_flat", "uploaded": True, "filename": "front.jpg"}
    )
    assert parsed.quality_gate is None


@pytest.mark.asyncio
async def test_shared_premium_upload_service_blocks_severe_blur(
    tmp_path,
    monkeypatch,
):
    import app.services.premium_pipeline as premium_pipeline_module

    monkeypatch.setattr(premium_pipeline_module, "UPLOAD_DIR", tmp_path)
    enforced_gate = UploadQualityGate(enabled=True, dry_run=False)
    monkeypatch.setattr(
        premium_pipeline_module,
        "get_upload_quality_gate",
        lambda: enforced_gate,
    )
    image = Image.effect_noise((1200, 1800), 40).convert("RGB")
    image = image.filter(ImageFilter.GaussianBlur(radius=20))
    payload = io.BytesIO()
    image.save(payload, format="JPEG", quality=90)

    service = PremiumPipelineService()
    status = await service.upload_view(
        comic_id="quality-block",
        view=ViewSlot.FRONT_FLAT,
        file_bytes=payload.getvalue(),
        filename="blurred.jpg",
    )

    assert status.uploaded is False
    assert status.grading_ready is False
    assert status.quality_gate is not None
    assert status.quality_gate.verdict == "block"
    session_status = service.get_session_status("quality-block")
    front = next(view for view in session_status.views if view.view == ViewSlot.FRONT_FLAT)
    assert front.uploaded is False
    assert front.quality_gate is not None
