import copy

import numpy as np
import pytest
from PIL import Image, ImageDraw

from app.services.capture_flat_quality import CaptureFlatQualityService, page_boundary_skew
from app.services.image_quality_service import ImageQualityReport, ImageQualityService, QualityCheckResult, QualityIssue
from app.services.upload_quality_gate import UploadQualityGate


def page_with_diagonal_art(angle=0):
    image = Image.new("RGB", (1000, 1400), (55, 60, 65))
    draw = ImageDraw.Draw(image)
    # Busy background lines should not outweigh the complete page perimeter.
    for offset in range(-800, 1600, 80):
        draw.line((offset, 0, offset + 700, 1400), fill=(130, 135, 140), width=5)
    draw.rectangle((200, 250, 800, 1150), fill=(205, 210, 215))
    for y in range(340, 920, 16):
        draw.line((225, y, 775, y + 158), fill=(20, 25, 30), width=3)
    return np.asarray(image.rotate(angle, resample=Image.Resampling.BICUBIC,
                                   fillcolor=(55, 60, 65)))


def thresholds():
    return copy.deepcopy(UploadQualityGate().policy["thresholds"])


def test_upright_page_does_not_inherit_illustration_rotation():
    image = page_with_diagonal_art()
    old = ImageQualityService(thresholds=thresholds())._check_skew(image)
    new = CaptureFlatQualityService(thresholds=thresholds())._check_skew(image)
    assert old.severity in {"moderate", "severe"}
    assert new.severity == "none"
    assert new.details["method"] == "complete_page_boundary"
    assert new.details["skew_angle"] < 1


@pytest.mark.parametrize("angle,severity", [(8, "moderate"), (18, "severe"), (-18, "severe")])
def test_real_page_rotation_retains_warning_and_hard_block(angle, severity):
    result = CaptureFlatQualityService(thresholds=thresholds())._check_skew(page_with_diagonal_art(angle))
    assert result.details["method"] == "complete_page_boundary"
    assert abs(result.details["skew_angle"] - abs(angle)) < 1
    assert result.severity == severity


def test_missing_boundary_uses_existing_skew_check(monkeypatch):
    from app.services import capture_flat_quality as flat_quality

    image = np.zeros((800, 600, 3), dtype=np.uint8)
    sentinel = QualityCheckResult(QualityIssue.SKEW, "severe", 0, "original check", {})
    monkeypatch.setattr(
        flat_quality.cv2,
        "grabCut",
        lambda *_args, **_kwargs: pytest.fail("uniform input must skip GrabCut"),
    )
    monkeypatch.setattr(ImageQualityService, "_check_skew", lambda self, image: sentinel)
    assert page_boundary_skew(image) is None
    assert CaptureFlatQualityService(thresholds=thresholds())._check_skew(image) is sentinel


def test_clipped_page_and_small_interior_rectangle_do_not_certify_boundary():
    clipped = Image.new("RGB", (1000, 1400), (55, 60, 65))
    ImageDraw.Draw(clipped).rectangle((0, 250, 600, 1150), fill=(205, 210, 215))
    assert page_boundary_skew(np.asarray(clipped)) is None
    small = Image.new("RGB", (1000, 1400), (55, 60, 65))
    ImageDraw.Draw(small).rectangle((350, 400, 650, 900), fill=(205, 210, 215))
    assert page_boundary_skew(np.asarray(small)) is None


def test_clipped_page_with_misleading_artwork_lines_remains_unknown():
    clipped = Image.new("RGB", (1000, 1400), (45, 50, 55))
    draw = ImageDraw.Draw(clipped)
    draw.rectangle((0, 180, 850, 1230), fill=(205, 210, 215))
    for x in range(50, 800, 35):
        draw.line((x, 220, x + 180, 1180), fill=(20, 25, 30), width=5)
    assert page_boundary_skew(np.asarray(clipped)) is None


def test_large_concave_foreground_does_not_certify_fitted_rectangle():
    irregular = Image.new("RGB", (1000, 1400), (45, 50, 55))
    draw = ImageDraw.Draw(irregular)
    # A three-sided display board can have the area and aspect ratio of a page,
    # but the missing top-center boundary makes its fitted rectangle unsafe.
    draw.polygon(
        [(120, 180), (390, 180), (390, 720), (610, 720),
         (610, 180), (880, 180), (880, 1220), (120, 1220)],
        fill=(205, 210, 215),
    )
    for y in range(760, 1160, 30):
        draw.line((160, y, 840, y + 100), fill=(20, 25, 30), width=4)
    assert page_boundary_skew(np.asarray(irregular)) is None


def test_large_oval_does_not_certify_its_bounding_rectangle():
    oval = Image.new("RGB", (1000, 1400), (45, 50, 55))
    draw = ImageDraw.Draw(oval)
    draw.ellipse((170, 180, 830, 1220), fill=(205, 210, 215))
    for y in range(360, 1040, 35):
        draw.line((250, y, 750, y + 120), fill=(20, 25, 30), width=4)
    assert page_boundary_skew(np.asarray(oval)) is None


def test_only_explicit_flat_capture_views_use_boundary_check():
    gate = UploadQualityGate()
    for view in ("front_flat", "back_flat"):
        assert isinstance(gate._service_for_view(view)[0], CaptureFlatQualityService)
    for view in (None, "unknown", "centerfold"):
        assert type(gate._service_for_view(view)[0]) is ImageQualityService
    for view in ("front_angled", "back_angled"):
        assert not isinstance(gate._service_for_view(view)[0], CaptureFlatQualityService)
    policy = copy.deepcopy(gate.policy)
    policy["capture_features"].pop("prefer_page_boundary")
    assert type(UploadQualityGate(policy=policy)._service_for_view("front_flat")[0]) is ImageQualityService


@pytest.mark.parametrize("issue", [QualityIssue.BLUR, QualityIssue.GLARE, QualityIssue.DARK, QualityIssue.LOW_RESOLUTION])
def test_upright_boundary_does_not_hide_other_hard_failures(issue):
    skew = CaptureFlatQualityService(thresholds=thresholds())._check_skew(page_with_diagonal_art())
    report = ImageQualityReport(40, False, [skew, QualityCheckResult(issue, "severe", 0, "retake", {})], [], {})
    evidence = UploadQualityGate(enabled=True, dry_run=False).evaluate_report(report, acknowledged=True)
    assert evidence.verdict == "block"
    assert not evidence.allowed
