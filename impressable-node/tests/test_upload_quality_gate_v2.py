"""wo20260822B tests: archetype-resolved upload quality policy (v2).

Covers:
- absent/unknown view -> verdict-identical to a v1 golden policy
- angled view: skew check absent, glare bands use exact override values
  (boundaries 0.05 / 0.18 / 0.25)
- angled + genuinely blurry -> still blocked
- centerfold shadow imbalance overrides (warn not block)
- front_flat keeps flat behavior (skew still evaluates, no override leak)
- resolution/brightness checks honor enabled:false (wo20260822B hardening)
- evidence.resolved_archetype population
- _provisional keys ignored by the loader
- /thresholds extended response shape
"""

from __future__ import annotations

import io
from typing import Any, Dict, List, Optional

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

from app.models.premium import ViewSlot
from app.services.premium_pipeline import PremiumPipelineService
from app.services.upload_quality_gate import UploadQualityGate

W, H = 1200, 1800


# --------------------------------------------------------------------------
# Synthetic image builders (deterministic)
# --------------------------------------------------------------------------


def _png(image: Image.Image) -> bytes:
    payload = io.BytesIO()
    image.save(payload, format="PNG")
    return payload.getvalue()


def _exif_rotated_jpeg(image: Image.Image) -> bytes:
    payload = io.BytesIO()
    exif = image.getexif()
    exif[274] = 6
    image.save(payload, format="JPEG", quality=95, exif=exif.tobytes())
    return payload.getvalue()


def _glare_image(overexposed_ratio: float) -> Image.Image:
    """Gray field with uniformly scattered overexposed pixels.

    Scattering (rather than one big hotspot) keeps local bright-window
    counts at zero so severity is driven purely by the overexposed ratio,
    which lets us exercise the exact glare threshold boundaries.
    """

    rng = np.random.default_rng(20260822)
    array = np.full((H, W, 3), 100, dtype=np.uint8)
    count = int(round(overexposed_ratio * W * H))
    flat = array.reshape(-1, 3)
    indices = rng.choice(W * H, size=count, replace=False)
    flat[indices] = 255
    return Image.fromarray(array.reshape(H, W, 3), mode="RGB")


def _skewed_image(angle_degrees: float = 8.0) -> Image.Image:
    """Mid-gray field with crisp high-contrast lines at a known tilt."""

    image = Image.new("RGB", (W, H), (128, 128, 128))
    draw = ImageDraw.Draw(image)
    tan = np.tan(np.radians(angle_degrees))
    margin = int(abs(tan) * W) + 20
    for offset in range(-margin, H + margin, 140):
        # Line sloping by `angle_degrees` across the full width.
        draw.line(
            [(0, offset), (W, offset + int(tan * W))],
            fill=(10, 10, 10),
            width=5,
        )
        # Perpendicular family so both axes carry the same tilt.
        draw.line(
            [(offset, 0), (offset + int(tan * H), H)],
            fill=(60, 60, 60),
            width=3,
        )
    return image


def _shadow_image(left_level: int, right_level: int) -> Image.Image:
    """Split-tone image producing a left/right luminance split.

    Deterministic sensor-like noise keeps the Laplacian variance high so
    the blur check stays out of the way of the shadow-band assertions.
    """

    rng = np.random.default_rng(7)
    noise = rng.normal(0, 6, size=(H, W, 1))
    array = np.zeros((H, W, 3), dtype=np.float64)
    array[:, : W // 2] = left_level
    array[:, W // 2 :] = right_level
    array = np.clip(array + noise, 0, 255).astype(np.uint8)
    return Image.fromarray(array, mode="RGB")


def _blurry_image() -> Image.Image:
    image = Image.effect_noise((W, H), 40).convert("RGB")
    return image.filter(ImageFilter.GaussianBlur(radius=20))


def _issues_by_name(evidence) -> Dict[str, str]:
    return {issue.issue: issue.severity for issue in evidence.issues}


def _flat_policy() -> Dict[str, Any]:
    """Flat thresholds without archetype overrides, with current advisory policy."""

    shipped = UploadQualityGate().policy
    return {
        "policy_version": "flat-test",
        "advisory_issues": ["shadow"],
        "severity_verdicts": dict(shipped["severity_verdicts"]),
        "analysis_failure_verdict": "block",
        "thresholds": {
            section: dict(cfg)
            for section, cfg in shipped["thresholds"].items()
        },
    }


# --------------------------------------------------------------------------
# Absent/unknown views preserve flat thresholds and current enforcement policy
# --------------------------------------------------------------------------


@pytest.mark.parametrize("view", [None, "not_a_real_view"])
@pytest.mark.parametrize(
    "image_factory",
    [
        lambda: _glare_image(0.12),
        lambda: _skewed_image(8.0),
        lambda: _shadow_image(165, 100),
        lambda: _blurry_image(),
    ],
    ids=["glare", "skewed", "shadow", "blurry"],
)
def test_absent_or_unknown_view_matches_flat_policy(view, image_factory):
    v1_gate = UploadQualityGate(policy=_flat_policy(), enabled=True, dry_run=False)
    v2_gate = UploadQualityGate(enabled=True, dry_run=False)

    payload = _png(image_factory())
    golden = v1_gate.evaluate_bytes(payload, filename="case.png")
    actual = v2_gate.evaluate_bytes(payload, filename="case.png", view=view)

    assert actual.verdict == golden.verdict
    assert actual.passed == golden.passed
    assert _issues_by_name(actual) == _issues_by_name(golden)
    # Unknown/absent views resolve flat with NO overrides.
    assert actual.resolved_archetype == "flat"


def test_quality_gate_applies_exif_orientation_before_scoring():
    gate = UploadQualityGate(enabled=True, dry_run=False)
    sensor_native = _field_image(width=1800, height=1200, level=128)

    evidence = gate.evaluate_bytes(
        _exif_rotated_jpeg(sensor_native),
        filename="camera-x.jpg",
        view="front_flat",
    )

    assert evidence.metadata["width"] == 1200
    assert evidence.metadata["height"] == 1800


# --------------------------------------------------------------------------
# Angled view: skew disabled, glare uses override bands
# --------------------------------------------------------------------------


def test_angled_view_skew_check_absent_and_flat_still_evaluates():
    gate = UploadQualityGate(enabled=True, dry_run=False)
    payload = _png(_skewed_image(8.0))

    flat = gate.evaluate_bytes(payload, filename="skewed.png", view="front_flat")
    flat_issues = _issues_by_name(flat)
    assert "skew" in flat_issues
    assert flat_issues["skew"] == "moderate"
    assert flat.verdict == "warn"

    angled = gate.evaluate_bytes(payload, filename="skewed.png", view="front_angled")
    angled_issues = _issues_by_name(angled)
    assert "skew" not in angled_issues
    assert angled.verdict == "pass"
    assert angled.resolved_archetype == "angled"
    assert flat.resolved_archetype == "flat"


@pytest.mark.parametrize(
    "ratio,expected_angled_severity,expected_flat_severity",
    [
        # Between flat mild (0.02) and angled mild (0.05).
        (0.03, "none", "mild"),
        # Between flat moderate (0.10) and angled moderate (0.18).
        (0.12, "mild", "moderate"),
        # Between flat severe (0.15) and angled severe (0.25).
        (0.22, "moderate", "severe"),
    ],
)
def test_angled_glare_uses_exact_override_boundaries(
    ratio, expected_angled_severity, expected_flat_severity
):
    gate = UploadQualityGate(enabled=True, dry_run=False)
    payload = _png(_glare_image(ratio))

    angled = gate.evaluate_bytes(payload, filename="glare.png", view="front_angled")
    flat = gate.evaluate_bytes(payload, filename="glare.png", view="front_flat")

    assert _issues_by_name(angled)["glare"] == expected_angled_severity
    assert _issues_by_name(flat)["glare"] == expected_flat_severity


def test_angled_blurry_still_blocked():
    gate = UploadQualityGate(enabled=True, dry_run=False)
    payload = _png(_blurry_image())

    evidence = gate.evaluate_bytes(payload, filename="blur.png", view="back_angled")

    issues = _issues_by_name(evidence)
    assert issues.get("blur") == "severe"
    assert evidence.verdict == "block"
    assert evidence.allowed is False
    assert evidence.resolved_archetype == "angled"


# --------------------------------------------------------------------------
# Centerfold shadow overrides
# --------------------------------------------------------------------------


def test_centerfold_shadow_imbalance_030_not_blocked():
    gate = UploadQualityGate(enabled=True, dry_run=False)
    # lr imbalance ~ 39 / 130.5 ~= 0.299: old config -> moderate (warn),
    # centerfold override -> mild.
    payload = _png(_shadow_image(149, 110))

    centerfold = gate.evaluate_bytes(
        payload, filename="gutter.png", view="centerfold"
    )
    flat = gate.evaluate_bytes(payload, filename="gutter.png", view="front_flat")

    assert _issues_by_name(centerfold)["shadow"] == "mild"
    assert centerfold.verdict != "block"
    assert centerfold.allowed is True
    # Flat banding still records the same image as moderate, now advisory.
    assert _issues_by_name(flat)["shadow"] == "moderate"
    assert flat.verdict == "pass"
    assert next(i for i in flat.issues if i.issue == "shadow").advisory


def test_centerfold_shadow_imbalance_045_retains_severity_as_advisory():
    gate = UploadQualityGate(enabled=True, dry_run=False)
    # lr imbalance ~ 60 / 131 ~= 0.458: flat severity is severe (>= 0.40);
    # centerfold severity is moderate (severe at 0.50). Both are advisory.
    payload = _png(_shadow_image(160, 100))

    centerfold = gate.evaluate_bytes(
        payload, filename="gutter.png", view="centerfold"
    )
    flat = gate.evaluate_bytes(payload, filename="gutter.png", view="front_flat")

    assert centerfold.resolved_archetype == "centerfold"
    assert centerfold.verdict == "pass"
    assert _issues_by_name(centerfold)["shadow"] == "moderate"
    # Neither severity rejects the upload under the advisory policy.
    assert centerfold.allowed and flat.allowed
    assert flat.verdict == "pass"
    assert not flat.failing_checks
    assert _issues_by_name(flat)["shadow"] == "severe"


def test_front_flat_same_inputs_skew_still_evaluates_no_override_leak():
    gate = UploadQualityGate(enabled=True, dry_run=False)
    skewed = _png(_skewed_image(8.0))
    glarey = _png(_glare_image(0.12))

    flat_skew = gate.evaluate_bytes(skewed, filename="s.png", view="front_flat")
    assert "skew" in _issues_by_name(flat_skew)

    # Glare override values must NOT leak into flat: 0.12 sits between the
    # flat moderate (0.10) and angled moderate (0.18); flat must stay harsher.
    flat_glare = gate.evaluate_bytes(glarey, filename="g.png", view="front_flat")
    assert _issues_by_name(flat_glare)["glare"] == "moderate"

    thresholds, archetype = gate._effective_thresholds("front_flat")
    assert archetype == "flat"
    assert thresholds["glare"]["mild_overexposed_ratio"] == 0.02
    assert "enabled" not in thresholds["skew"]


# --------------------------------------------------------------------------
# wo20260822B hardening: resolution/brightness honor enabled:false
# --------------------------------------------------------------------------


def _field_image(width: int, height: int, level: int) -> Image.Image:
    """Deterministic noisy field at a fixed luminance level.

    Small widths trip the resolution check; low levels trip the brightness
    check. Sensor-like noise keeps blur/shadow side effects tame.
    """

    rng = np.random.default_rng(level + width)
    noise = rng.normal(0, 6, size=(height, width, 1))
    array = np.full((height, width, 3), level, dtype=np.float64)
    array = np.clip(array + noise, 0, 255).astype(np.uint8)
    return Image.fromarray(array, mode="RGB")


def _policy_disabling(*sections: str) -> Dict[str, Any]:
    """Flat policy with enabled:false forced on the given sections."""

    policy = _flat_policy()
    for section in sections:
        policy["thresholds"][section]["enabled"] = False
    return policy


def test_disabled_resolution_check_produces_no_low_resolution_issue():
    gate = UploadQualityGate(
        policy=_policy_disabling("resolution"), enabled=True, dry_run=False
    )
    payload = _png(_field_image(400, 600, 128))

    evidence = gate.evaluate_bytes(payload, filename="tiny.png", view="front_flat")

    assert "low_resolution" not in _issues_by_name(evidence)

    # Same image under the shipped flat default (check active): flagged.
    default_gate = UploadQualityGate(enabled=True, dry_run=False)
    flagged = default_gate.evaluate_bytes(
        payload, filename="tiny.png", view="front_flat"
    )
    assert "low_resolution" in _issues_by_name(flagged)


def test_disabled_brightness_check_produces_no_dark_or_bright_issue():
    gate = UploadQualityGate(
        policy=_policy_disabling("brightness"), enabled=True, dry_run=False
    )
    payload = _png(_field_image(W, H, 10))

    evidence = gate.evaluate_bytes(payload, filename="dark.png", view="front_flat")

    issues = _issues_by_name(evidence)
    assert "too_dark" not in issues
    assert "too_bright" not in issues

    # Default policy keeps brightness active: same image is severely dark.
    default_gate = UploadQualityGate(enabled=True, dry_run=False)
    flagged = default_gate.evaluate_bytes(
        payload, filename="dark.png", view="front_flat"
    )
    assert _issues_by_name(flagged)["too_dark"] == "severe"


def test_disabling_resolution_and_brightness_leaves_other_checks_running():
    gate = UploadQualityGate(
        policy=_policy_disabling("resolution", "brightness"),
        enabled=True,
        dry_run=False,
    )
    payload = _png(_field_image(W, H, 10))

    evidence = gate.evaluate_bytes(payload, filename="dark.png", view="front_flat")

    issues = set(_issues_by_name(evidence))
    assert "low_resolution" not in issues
    assert "too_dark" not in issues
    assert "too_bright" not in issues
    # Every other check still contributed a verdict.
    assert {"glare", "shadow", "blur", "skew"} <= issues


def test_flat_default_without_enabled_key_keeps_both_checks_active():
    gate = UploadQualityGate(enabled=True, dry_run=False)

    # Shipped flat thresholds carry no enabled key for these sections.
    thresholds, archetype = gate._effective_thresholds("front_flat")
    assert archetype == "flat"
    assert "enabled" not in thresholds["resolution"]
    assert "enabled" not in thresholds["brightness"]

    # One small dark image trips BOTH previously-unconditional checks.
    payload = _png(_field_image(400, 600, 10))
    issues = _issues_by_name(
        gate.evaluate_bytes(payload, filename="tiny-dark.png", view="front_flat")
    )
    assert "low_resolution" in issues
    assert issues["too_dark"] == "severe"


def test_explicit_enabled_true_keeps_both_checks_active():
    policy = _flat_policy()
    policy["thresholds"]["resolution"]["enabled"] = True
    policy["thresholds"]["brightness"]["enabled"] = True
    gate = UploadQualityGate(policy=policy, enabled=True, dry_run=False)

    payload = _png(_field_image(400, 600, 10))
    issues = _issues_by_name(
        gate.evaluate_bytes(payload, filename="tiny-dark.png", view="front_flat")
    )
    assert "low_resolution" in issues
    assert "too_dark" in issues


# --------------------------------------------------------------------------
# Evidence + loader details
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "view,expected",
    [
        ("front_angled", "angled"),
        ("back_angled", "angled"),
        ("front_flat", "flat"),
        ("centerfold", "centerfold"),
        (None, "flat"),
    ],
)
def test_evidence_resolves_archetype(view, expected):
    gate = UploadQualityGate(enabled=True, dry_run=False)
    payload = _png(_glare_image(0.01))
    evidence = gate.evaluate_bytes(payload, filename="x.png", view=view)
    assert evidence.resolved_archetype == expected


def test_evaluate_report_without_resolved_archetype_leaves_it_none():
    from app.services.image_quality_service import (
        ImageQualityReport,
        QualityCheckResult,
        QualityIssue,
    )

    report = ImageQualityReport(
        overall_score=90,
        passed=True,
        issues=[
            QualityCheckResult(
                issue=QualityIssue.BLUR,
                severity="none",
                score=100,
                message="",
                details={},
            )
        ],
        recommendations=[],
        metadata={},
    )
    gate = UploadQualityGate(enabled=True, dry_run=False)
    evidence = gate.evaluate_report(report)
    assert evidence.resolved_archetype is None

    tagged = gate.evaluate_report(report, resolved_archetype="angled")
    assert tagged.resolved_archetype == "angled"


def test_loader_ignores_provisional_markers():
    # Shipped policy carries "_provisional": true markers; the gate must
    # construct cleanly and treat them as metadata only.
    gate = UploadQualityGate(enabled=True, dry_run=False)

    thresholds, archetype = gate._effective_thresholds("front_angled")
    assert archetype == "angled"
    assert "_provisional" not in thresholds
    for section_cfg in thresholds.values():
        if isinstance(section_cfg, dict):
            assert "_provisional" not in section_cfg
    # Overrides really applied despite the markers.
    assert thresholds["glare"]["mild_overexposed_ratio"] == 0.05
    assert thresholds["glare"]["none_bright_spots_max"] == 4
    assert thresholds["skew"].get("enabled") is False

    cf_thresholds, cf_archetype = gate._effective_thresholds("centerfold")
    assert cf_archetype == "centerfold"
    assert cf_thresholds["shadow"]["moderate_imbalance"] == 0.35


# --------------------------------------------------------------------------
# API surface
# --------------------------------------------------------------------------

_app_main = None


def _get_app():
    """Import app.main without breaking pytest's log capture.

    app/main.py calls logging.basicConfig(force=True) at import time, which
    evicts every existing root handler -- including pytest's caplog handler --
    silently breaking caplog assertions in any test that runs afterwards.
    Snapshot and restore the root handlers/level around the import.
    """

    global _app_main
    if _app_main is None:
        import logging

        root = logging.getLogger()
        saved_handlers = list(root.handlers)
        saved_level = root.level
        try:
            from app.main import app as fastapi_app

            _app_main = fastapi_app
        finally:
            root.handlers[:] = saved_handlers
            root.setLevel(saved_level)
    return _app_main


def test_thresholds_endpoint_serves_extended_shape():
    from fastapi.testclient import TestClient

    client = TestClient(_get_app())
    response = client.get("/quality/thresholds")
    assert response.status_code == 200
    body = response.json()

    # Existing v1 keys remain at top level, unchanged in meaning.
    for legacy_key in (
        "policy_version",
        "enabled",
        "dry_run",
        "severity_verdicts",
        "analysis_failure_verdict",
        "thresholds",
    ):
        assert legacy_key in body

    assert body["policy_version"] == "upload_quality_gate_v6_targeted_cover_quality"
    assert body["advisory_issues"] == ["shadow"]
    assert body["view_archetypes"] == {
        "front_flat": "flat",
        "back_flat": "flat",
        "front_angled": "angled",
        "back_angled": "angled",
        "centerfold": "centerfold",
    }
    overrides = body["archetype_overrides"]
    assert overrides["angled"]["skew"] == {"enabled": False}
    assert overrides["angled"]["glare"]["mild_overexposed_ratio"] == 0.05
    assert overrides["angled"]["glare"]["moderate_overexposed_ratio"] == 0.18
    assert overrides["angled"]["glare"]["severe_overexposed_ratio"] == 0.25
    assert overrides["angled"]["glare"]["none_bright_spots_max"] == 4
    assert overrides["angled"]["glare"]["mild_bright_spots_max"] == 14
    assert overrides["centerfold"]["shadow"]["none_max_imbalance"] == 0.25
    assert overrides["centerfold"]["shadow"]["moderate_imbalance"] == 0.35
    assert overrides["centerfold"]["shadow"]["severe_imbalance"] == 0.50
    assert overrides["angled"]["_provisional"] is True


def test_thresholds_endpoint_preserves_android_numeric_map_contract():
    from fastapi.testclient import TestClient

    body = TestClient(_get_app()).get("/quality/thresholds").json()
    # Android decodes this field as Map<String, Map<String, Double>>.
    # bool is an int subclass in Python, but cannot decode as a Kotlin Double.
    for section, values in body["thresholds"].items():
        for key, value in values.items():
            assert type(value) in (int, float), (section, key, value)
    assert "capture_features" not in body


def test_quality_check_endpoint_accepts_optional_view_form_field():
    from fastapi.testclient import TestClient

    app = _get_app()
    payload = _png(_skewed_image(8.0))
    # No lifespan context: app startup runs Alembic migrations whose
    # fileConfig() reconfigures logging and evicts pytest's caplog handler,
    # breaking log assertions in later tests. These routes need no DB.
    client = TestClient(app)
    with_view = client.post(
        "/quality/check",
        files={"file": ("skewed.png", payload, "image/png")},
        data={"view": "front_angled"},
    )
    without_view = client.post(
        "/quality/check",
        files={"file": ("skewed.png", payload, "image/png")},
    )

    assert with_view.status_code == 200
    assert without_view.status_code == 200
    assert with_view.json()["resolved_archetype"] == "angled"
    assert without_view.json()["resolved_archetype"] == "flat"
    # Skew disabled for angled, evaluated for default flat.
    issue_names_with = {i["issue"] for i in with_view.json()["issues"]}
    issue_names_without = {i["issue"] for i in without_view.json()["issues"]}
    assert "skew" not in issue_names_with
    assert "skew" in issue_names_without


# --------------------------------------------------------------------------
# Caller wiring: premium_pipeline.upload_view passes view.value
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_upload_view_passes_view_to_quality_gate(tmp_path, monkeypatch):
    import app.services.premium_pipeline as premium_pipeline_module

    monkeypatch.setattr(premium_pipeline_module, "UPLOAD_DIR", tmp_path)
    enforced_gate = UploadQualityGate(enabled=True, dry_run=False)
    monkeypatch.setattr(
        premium_pipeline_module,
        "get_upload_quality_gate",
        lambda: enforced_gate,
    )

    service = PremiumPipelineService()
    # A tilted capture would be flagged (warn) as front_flat but skew is
    # disabled for the angled archetype, so it uploads cleanly.
    payload = _png(_skewed_image(8.0))

    angled_status = await service.upload_view(
        comic_id="wo-b-angled",
        view=ViewSlot.FRONT_ANGLED,
        file_bytes=payload,
        filename="raking.jpg",
    )
    assert angled_status.uploaded is True
    assert angled_status.quality_gate is not None
    assert angled_status.quality_gate.resolved_archetype == "angled"

    flat_status = await service.upload_view(
        comic_id="wo-b-flat",
        view=ViewSlot.FRONT_FLAT,
        file_bytes=payload,
        filename="square.jpg",
    )
    assert flat_status.uploaded is False
    assert flat_status.quality_gate is not None
    assert flat_status.quality_gate.resolved_archetype == "flat"
    assert flat_status.quality_gate.verdict == "warn"
