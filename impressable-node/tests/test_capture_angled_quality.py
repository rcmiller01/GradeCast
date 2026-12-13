"""Focused tests for the conservative angled blur refinement."""

import os
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
import pytest

from app.services import capture_angled_quality as angled
from app.services.capture_angled_quality import CaptureAngledQualityService


THRESHOLDS = {"blur": {
    "sharp_laplacian_variance": 100,
    "moderate_laplacian_variance": 50,
    "severe_below_laplacian_variance": 30,
    "angled_region_enabled": True,
    "angled_tile_support_variance": 50,
    "angled_cover_center_fraction": 0.50,
}}


def test_default_policy_routes_only_explicit_angled_capture_slots():
    from app.services.upload_quality_gate import UploadQualityGate
    from app.services.image_quality_service import ImageQualityService
    gate = UploadQualityGate()
    assert isinstance(gate._service_for_view("front_angled")[0], CaptureAngledQualityService)
    assert isinstance(gate._service_for_view("back_angled")[0], CaptureAngledQualityService)
    for view in (None, "unknown", "centerfold"):
        assert type(gate._service_for_view(view)[0]) is ImageQualityService
    assert not isinstance(gate._service_for_view("front_flat")[0], CaptureAngledQualityService)
    assert all(type(value) in (int, float) for section in gate.policy["thresholds"].values() for value in section.values())


def _cover(*, blur: int = 0, background: str = "plain") -> np.ndarray:
    rng = np.random.default_rng(7)
    image = np.full((900, 700, 3), 128, np.uint8)
    if background == "keyboard":
        image[:] = rng.integers(0, 256, image.shape, dtype=np.uint8)
    image[130:770, 120:580] = rng.integers(20, 235, (640, 460, 3), dtype=np.uint8)
    image[130:770, 120:580, 0] = np.linspace(20, 235, 640, dtype=np.uint8)[:, None]
    if blur:
        image = cv2.GaussianBlur(image, (blur, blur), 0)
    return image


def _analyze(image: np.ndarray, tmp_path):
    path = tmp_path / "capture-angled-quality-test.jpg"
    Image.fromarray(image).save(path, quality=95)
    return CaptureAngledQualityService(THRESHOLDS).analyze(str(path))


def _native_boundary_cover(*, blur: int = 0) -> np.ndarray:
    """Synthetic cover with a visible complete perimeter for native testing."""
    rng = np.random.default_rng(3)
    image = np.full((900, 700, 3), 30, np.uint8)
    image[110:790, 100:600] = rng.integers(30, 220, (680, 500, 3), dtype=np.uint8)
    image[110:790, 100:600, 0] = np.linspace(20, 220, 680, dtype=np.uint8)[:, None]
    cv2.rectangle(image, (100, 110), (599, 789), (250, 250, 250), 10)
    return cv2.GaussianBlur(image, (blur, blur), 0) if blur else image


def _partially_soft_keyboard_cover() -> np.ndarray:
    """Sharp keyboard-like background with a separately softened cover."""
    image = _cover(background="keyboard")
    image[130:770, 120:580] = cv2.GaussianBlur(image[130:770, 120:580], (31, 31), 0)
    return image


def _blur(report):
    return next(issue for issue in report.issues if issue.issue.value == "blur")


def _forced_boundary(image):
    h, w = image.shape[:2]
    return {"points": np.array([[120, 130], [580, 130], [580, 770], [120, 770]], dtype=float),
            "area_fraction": .47, "boundary_confidence": 1.0, "method": "test"}


def test_severe_full_frame_can_only_be_rescued_to_warning(monkeypatch, tmp_path):
    monkeypatch.setattr(angled, "complete_cover_boundary", _forced_boundary)
    # Deliberately exercise the refinement decision seam with a strong native
    # cover interior and a severe full-frame result.
    monkeypatch.setattr(angled, "_native_cover_blur", lambda image, boundary: (80.0, 0.8, 9))
    report = _analyze(_cover(blur=31), tmp_path)
    result = _blur(report)
    assert result.severity == "moderate"
    assert result.details["refinement_decision"] == "severe_to_moderate_warning"


def test_true_soft_cover_stays_blocked(monkeypatch, tmp_path):
    monkeypatch.setattr(angled, "complete_cover_boundary", _forced_boundary)
    monkeypatch.setattr(angled, "_native_cover_blur", lambda image, boundary: (20.0, 0.8, 9))
    result = _blur(_analyze(_cover(blur=31), tmp_path))
    assert result.severity == "severe"
    assert result.details["refinement_decision"] == "unchanged"


def test_sharp_background_outside_soft_cover_does_not_promote(monkeypatch, tmp_path):
    monkeypatch.setattr(angled, "complete_cover_boundary", _forced_boundary)
    monkeypatch.setattr(angled, "_native_cover_blur", lambda image, boundary: (20.0, 0.2, 9))
    result = _blur(_analyze(_cover(blur=31, background="keyboard"), tmp_path))
    assert result.severity == "severe"


def test_no_boundary_keeps_original_verdict(tmp_path):
    rng = np.random.default_rng(9)
    image = cv2.GaussianBlur(rng.integers(0, 256, (900, 700, 3), dtype=np.uint8), (31, 31), 0)
    result = _blur(_analyze(image, tmp_path))
    assert result.details["refinement_decision"] == "no_reliable_cover_boundary"


def test_native_blurred_keyboard_and_plain_synthetic_frames_do_not_promote(tmp_path):
    """A sharp background cannot rescue a soft cover without a boundary."""
    for background in ("plain", "keyboard"):
        result = _blur(_analyze(_cover(blur=31, background=background), tmp_path))
        assert result.severity == "severe"
        assert result.details["refinement_decision"] in {
            "no_reliable_cover_boundary",
            "unchanged",
        }


def test_native_complete_boundary_path_is_used_without_mock(tmp_path):
    result = _blur(_analyze(_native_boundary_cover(), tmp_path))
    assert result.details["blur_method"] == "full_frame_plus_native_cover_interior"
    assert result.details["cover_boundary_source"] == "edge_contour"
    assert result.details["cover_roi_tiles_used"] >= 4


def test_native_sharp_keyboard_does_not_rescue_partially_soft_cover(tmp_path):
    result = _blur(_analyze(_partially_soft_keyboard_cover(), tmp_path))
    assert result.severity == "none"
    assert result.details["refinement_decision"] in {"unchanged", "no_reliable_cover_boundary"}


def test_native_clipped_cover_keeps_full_frame_safety_floor(tmp_path):
    """A cover touching the frame is not a complete boundary."""
    image = _cover(blur=31)
    image[:, :120] = image[:, 120:240]
    result = _blur(_analyze(image, tmp_path))
    assert result.severity == "severe"
    assert result.details["refinement_decision"] == "no_reliable_cover_boundary"


def test_real_angled_originals_refine_only_reliably_softened_frames():
    """The native replay split must retain both known-soft blocks."""
    replay_root = os.environ.get("CAPTURE_QUALITY_REPLAY_ROOT")
    if not replay_root:
        pytest.skip("set CAPTURE_QUALITY_REPLAY_ROOT for the private native-photo replay")
    root = Path(replay_root)
    service = CaptureAngledQualityService(THRESHOLDS)
    reports = {
        path.name: service.analyze(str(path))
        for path in sorted(root.glob("*_angled.jpg"))
    }
    blur = {
        name: next(issue for issue in report.issues if issue.issue.value == "blur")
        for name, report in reports.items()
    }

    assert len(blur) == 18
    assert blur["a8344690-back_angled.jpg"].severity == "severe"
    assert blur["7fd4a7c0-front_angled.jpg"].severity == "severe"
    assert blur["ab69beba-front_angled.jpg"].severity == "moderate"
    assert blur["2139a11a-front_angled.jpg"].severity == "moderate"
    for name in ("ab69beba-front_angled.jpg", "2139a11a-front_angled.jpg"):
        assert blur[name].details["refinement_decision"] == "severe_to_moderate_warning"


@pytest.mark.parametrize("slot", ["front_angled", "back_angled"])
@pytest.mark.parametrize("level,span", [(0, 0), (127, 0), (252, 3)])
def test_blank_angle_is_blocked_before_graph_cut(monkeypatch, slot, level, span):
    import io
    from app.services.upload_quality_gate import UploadQualityGate

    def unexpected(*args):
        pytest.fail("no foreground to segment")

    monkeypatch.setattr(cv2, "grabCut", unexpected)
    image = np.full((1200, 900, 3), level, np.uint8)
    image[600:] += span
    payload = io.BytesIO()
    Image.fromarray(image).save(payload, format="PNG")
    check = UploadQualityGate().evaluate_bytes(payload.getvalue(), view=slot, filename="blank.png")
    assert check.verdict == "block"


def test_low_contrast_angular_frame_at_boundary_still_runs_segmentation(monkeypatch):
    calls = []
    frame = np.full((500, 400, 3), 60, np.uint8)
    frame[100:400, 100:300] += 4
    monkeypatch.setattr(cv2, "grabCut", lambda *args: calls.append(1))
    angled.complete_cover_boundary(frame)
    assert calls
