from __future__ import annotations

import io
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw

from app.harness.lanes import ViewLaneOutcome
from app.models.premium import ViewSlot
from app.services import premium_pipeline as premium_module
from app.services import slab_book_window as slab_book_window_module
from app.services.harness_pipeline import HarnessPipelineService
from app.services.slab_book_window import SlabBookWindowCropper
from app.services.slab_intake import SlabIntakeService, SlabLabelFieldDetection
from app.services.slab_ocr import LocalStubSlabOCRProvider
from tests.private_files import needs_private


def _slab_image(path: Path) -> None:
    image = _slab_pil_image()
    image.save(path, "JPEG", quality=95)


def _slab_pil_image() -> Image.Image:
    image = Image.new("RGB", (1000, 1400), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((70, 40, 930, 270), fill=(55, 120, 220))
    draw.polygon(
        [(60, 420), (940, 440), (910, 1370), (90, 1345)],
        fill=(30, 30, 30),
    )
    return image


def _slab_image_bytes() -> bytes:
    buffer = io.BytesIO()
    _slab_pil_image().save(buffer, "JPEG", quality=95)
    return buffer.getvalue()


_RETAINED_ACTION16_SLAB_IMAGES = (
    Path(__file__).resolve().parents[1]
    / "artifacts/phase3_slab_harness_smoke/source_images/Action_Comics_(1938_DC)_16_CGC_3.0.jpg",
    Path(__file__).resolve().parents[1]
    / "artifacts/phase3_slab_harness_smoke/source_images/Action_Comics_(1938_DC)_16_CGC_3.0_2.jpg",
)


@pytest.fixture(autouse=True)
def _use_legacy_slab_intake_route(monkeypatch):
    """Keep legacy slab-window tests independent of app .env load order."""

    monkeypatch.setenv("INTAKE_VISION_ENABLED", "0")


def _label_detection(confidence: float) -> SlabLabelFieldDetection:
    return SlabLabelFieldDetection(
        field_name="cgc_front",
        bbox_xyxy=[70, 40, 930, 270],
        confidence=confidence,
    )


class _SingleSlabDetector:
    def detect(self, _path: str | Path) -> list[SlabLabelFieldDetection]:
        return [_label_detection(0.01)]


def test_cropper_rectifies_cover_below_label_band_without_confidence_gate(tmp_path) -> None:
    source = tmp_path / "slab.jpg"
    _slab_image(source)
    cropper = SlabBookWindowCropper()

    low = cropper.crop(
        image_path=source,
        label_detections=[_label_detection(0.01)],
        output_path=tmp_path / "low.jpg",
    )
    high = cropper.crop(
        image_path=source,
        label_detections=[_label_detection(0.99)],
        output_path=tmp_path / "high.jpg",
    )

    assert low.evidence.state == "resolved"
    assert low.evidence.source == "dominant_cover_quadrilateral"
    assert low.evidence.polygon_xy == high.evidence.polygon_xy
    assert low.evidence.crop_width < low.evidence.source_image_width
    assert low.evidence.crop_height < low.evidence.source_image_height
    assert low.native_path is not None and low.native_path.exists()
    with Image.open(low.native_path) as image:
        assert image.size == (low.evidence.crop_width, low.evidence.crop_height)
        assert image.getpixel((image.width // 2, image.height // 2))[0] < 60


def test_cropper_fails_closed_when_no_book_geometry_exists(tmp_path) -> None:
    source = tmp_path / "blank-slab.jpg"
    Image.new("RGB", (1000, 1400), (220, 220, 220)).save(source, "JPEG")

    result = SlabBookWindowCropper().crop(
        image_path=source,
        label_detections=[_label_detection(0.99)],
        output_path=tmp_path / "missing.jpg",
    )

    assert result.evidence.state == "unavailable"
    assert result.native_path is None
    assert not (tmp_path / "missing.jpg").exists()


def test_cropper_records_unavailable_evidence_for_scalar_hough_output(
    monkeypatch,
    tmp_path,
) -> None:
    source = tmp_path / "scalar-hough-slab.jpg"
    _slab_image(source)
    monkeypatch.setattr(slab_book_window_module, "_dominant_quadrilateral", lambda _image: [])
    monkeypatch.setattr(cv2, "HoughLinesP", lambda *_args, **_kwargs: np.int32(16))

    result = SlabBookWindowCropper().crop(
        image_path=source,
        label_detections=[_label_detection(0.99)],
        output_path=tmp_path / "missing.jpg",
    )

    assert result.evidence.state == "unavailable"
    assert result.evidence.source == "none"
    assert result.evidence.reason == "slab_book_window_geometry_unresolved"
    assert result.native_path is None
    assert not (tmp_path / "missing.jpg").exists()


@pytest.mark.asyncio
@needs_private("impressable-node/artifacts/phase3_slab_harness_smoke/source_images/Action_Comics_(1938_DC)_16_CGC_3.0.jpg")
async def test_retained_action16_flat_numpy_hough_records_stay_slabbed(
    monkeypatch,
    tmp_path,
) -> None:
    """Regression for Action #16's label-band fallback scalar unpack error."""
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "0")
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(slab_book_window_module, "_dominant_quadrilateral", lambda _image: [])
    monkeypatch.setattr(
        cv2,
        "HoughLinesP",
        lambda *_args, **_kwargs: np.asarray(
            [
                [60, 500, 950, 500],
                [60, 1500, 950, 1500],
                [60, 500, 60, 1500],
                [950, 500, 950, 1500],
            ],
            dtype=np.int32,
        ),
    )
    comic_id = "retained-action16-flat-hough"
    premium_module._sessions.pop(comic_id, None)
    service = HarnessPipelineService()
    service.slab_intake = SlabIntakeService(
        detector=_SingleSlabDetector(),
        ocr_provider=LocalStubSlabOCRProvider(),
    )

    try:
        statuses = []
        for view, source in zip(
            (ViewSlot.FRONT_FLAT, ViewSlot.BACK_FLAT),
            _RETAINED_ACTION16_SLAB_IMAGES,
            strict=True,
        ):
            assert source.exists(), f"retained Action #16 slab source missing: {source}"
            statuses.append(
                await service.upload_view(
                    comic_id=comic_id,
                    view=view,
                    file_bytes=source.read_bytes(),
                    filename=source.name,
                )
            )

        session = premium_module._sessions[comic_id]
    finally:
        premium_module._sessions.pop(comic_id, None)

    assert all(status.slab_metadata and status.slab_metadata.is_slabbed for status in statuses)
    assert all(status.slab_book_window and status.slab_book_window.state == "resolved" for status in statuses)
    assert all(
        status.slab_book_window and status.slab_book_window.source == "label_band_body_frame"
        for status in statuses
    )
    assert all(status.grading_ready for status in statuses)
    assert all(
        session["views"][view.value]["path"].endswith("_book_window.jpg")
        for view in (ViewSlot.FRONT_FLAT, ViewSlot.BACK_FLAT)
    )


def test_harness_refuses_blocked_slab_even_with_full_image_paths(tmp_path) -> None:
    full_slab = tmp_path / "full-slab.jpg"
    Image.new("RGB", (1000, 1400), "white").save(full_slab, "JPEG")

    with pytest.raises(ValueError, match="full slab inference is disabled"):
        HarnessPipelineService()._view_path_for_run(
            {
                "path": str(full_slab),
                "native_path": str(full_slab),
                "original_path": str(full_slab),
                "book_window_grading_blocked": True,
            },
            is_audit_single=False,
        )


@pytest.mark.asyncio
async def test_harness_receives_book_crops_for_resolved_slab_views(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "0")
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    comic_id = "slab-book-window-harness"
    premium_module._sessions.pop(comic_id, None)
    service = HarnessPipelineService()
    service.slab_intake = SlabIntakeService(
        detector=_SingleSlabDetector(),
        ocr_provider=LocalStubSlabOCRProvider(),
    )
    seen_sizes: dict[str, tuple[int, int]] = {}

    async def fake_detect_view(image: Image.Image, slot: ViewSlot):
        seen_sizes[slot.value] = image.size
        return [], []

    async def fake_analyze_view(detections, **_kwargs):
        assert detections == []
        return ViewLaneOutcome()

    async def fake_reference_stage(*_args, **_kwargs):
        return []

    monkeypatch.setattr(service, "_detect_view", fake_detect_view)
    monkeypatch.setattr(service, "_run_dino_reference_proposals", fake_reference_stage)
    monkeypatch.setattr(service, "_run_clean_cover_diff", fake_reference_stage)
    monkeypatch.setattr(service._lane_runtime, "analyze_view", fake_analyze_view)

    try:
        for view in (ViewSlot.FRONT_FLAT, ViewSlot.BACK_FLAT):
            status = await service.upload_view(
                comic_id=comic_id,
                view=view,
                file_bytes=_slab_image_bytes(),
                filename=f"{view.value}.jpg",
            )
            assert status.grading_ready is True

        result = await service.run_pipeline(comic_id)
    finally:
        premium_module._sessions.pop(comic_id, None)

    assert result.views_processed == 2
    assert set(seen_sizes) == {"front_flat", "back_flat"}
    assert all(width < 1000 and height < 1400 for width, height in seen_sizes.values())
    assert all(view.slab_book_window and view.slab_book_window.state == "resolved" for view in result.views)
    assert all(view.cover_footprint and view.cover_footprint.source == "slab_book_window" for view in result.views)
