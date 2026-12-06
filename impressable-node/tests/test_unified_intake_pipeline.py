from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image, ImageDraw

from app.models.premium import (
    CoverIdentityEvidence,
    IntakeBookFormat,
    IntakeViewSide,
    IntakeVisionEvidence,
    PremiumSessionStatus,
    SlabBookWindowEvidence,
    ViewSlot,
    ViewUploadStatus,
)
from app.services import premium_pipeline as premium_module
from app.services import premium_vlm_worker
from app.services.premium_pipeline import PremiumPipelineService
from app.services.slab_book_window import SlabBookWindowCrop
from app.services.slab_intake import SlabIntakeService, SlabLabelFieldDetection


def _upload_bytes() -> bytes:
    image = Image.new("RGB", (1600, 2400), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((80, 60, 1520, 420), fill=(55, 120, 220))
    draw.rectangle((100, 560, 1500, 2320), fill=(30, 30, 30))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=95)
    return buffer.getvalue()


class _ScriptedIntake:
    def __init__(self, by_view):
        self.by_view = by_view
        self.calls = []

    async def analyze(self, *, image_path, declared_view):
        self.calls.append((Path(image_path), declared_view))
        return self.by_view[declared_view].model_copy(deep=True)


class _HeaderOnlyDetector:
    def __init__(self):
        self.calls = []

    def detect(self, image_path):
        self.calls.append(Path(image_path))
        return [
            SlabLabelFieldDetection(
                field_name="header",
                bbox_xyxy=[80, 60, 1520, 420],
                confidence=0.42,
            )
        ]


class _RaisingDetector:
    def detect(self, _image_path):
        raise AssertionError("raw-confirmed unified intake must bypass slab localization")


class _RaisingOCR:
    async def read_label_fields(self, _crop_paths):
        raise AssertionError("unified intake metadata must prevent a second OCR call")


class _ResolvedCropper:
    def __init__(self):
        self.calls = []

    def crop(self, *, image_path, label_detections, output_path):
        self.calls.append(list(label_detections))
        destination = Path(output_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(image_path) as source:
            crop = source.convert("RGB").crop((100, 500, 1500, 2300))
            crop.save(destination, "JPEG", quality=95)
        return SlabBookWindowCrop(
            evidence=SlabBookWindowEvidence(
                state="resolved",
                source="label_band_body_frame",
                polygon_xy=[
                    [100.0, 500.0],
                    [1500.0, 500.0],
                    [1500.0, 2300.0],
                    [100.0, 2300.0],
                ],
                source_image_width=1600,
                source_image_height=2400,
                crop_width=1400,
                crop_height=1800,
                perspective_rectified=True,
                reason="test_partial_header_anchor",
            ),
            native_path=destination,
        )


def _slab_evidence(view: ViewSlot, *, grade: str) -> IntakeVisionEvidence:
    side = IntakeViewSide.FRONT if view == ViewSlot.FRONT_FLAT else IntakeViewSide.BACK
    return IntakeVisionEvidence(
        book_format=IntakeBookFormat.SLAB,
        provider_book_format=IntakeBookFormat.SLAB,
        format_confidence=0.99,
        view_side=side,
        view_confidence=0.99,
        declared_view=view,
        declared_side=side,
        holder_present=True,
        slab_label_present=True,
        slab_service="cgc",
        series_title="Action Comics",
        issue_number="16",
        publisher="DC Comics",
        grade=grade,
        cert_no="1234567890",
        raw_lines=["CGC Universal Grade", "Action Comics #16", grade],
        decision_reasons=["visible_holder_and_grading_label"],
        model="test-intake",
    )


@pytest.mark.asyncio
async def test_raw_front_bypasses_false_positive_slab_detector(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv("INTAKE_VISION_ENABLED", "1")
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    comic_id = "raw-action-114"
    premium_module._sessions.pop(comic_id, None)

    raw = IntakeVisionEvidence(
        book_format=IntakeBookFormat.RAW,
        provider_book_format=IntakeBookFormat.RAW,
        format_confidence=0.98,
        view_side=IntakeViewSide.FRONT,
        view_confidence=0.99,
        declared_view=ViewSlot.FRONT_FLAT,
        declared_side=IntakeViewSide.FRONT,
        holder_present=False,
        slab_label_present=False,
        currency_or_price_context=True,
        # Deliberate feature-character misread; the known import identity must
        # remain authoritative while this value stays in intake evidence.
        series_title="SUPERMAN",
        issue_number="114",
        publisher="DC Comics",
        cover_price="$0.10",
        model="test-intake",
    )
    service = PremiumPipelineService(reference_catalog=MagicMock(is_available=lambda: False))
    service.intake_vision = _ScriptedIntake({ViewSlot.FRONT_FLAT: raw})
    service.slab_intake = SlabIntakeService(
        detector=_RaisingDetector(),
        ocr_provider=_RaisingOCR(),
    )
    seeded = service.get_or_create_session(comic_id)
    seeded["identity"] = {
        "series_name": "Action Comics",
        "issue_number": "114",
        "publisher": "DC Comics",
        "source": "user_submitted",
    }
    dedicated_raw_ocr = AsyncMock(
        return_value=CoverIdentityEvidence(
            series_title="SUPERMAN",
            issue_number="114",
            publisher="DC Comics",
            mode_used="full_plus_title_band",
        )
    )
    monkeypatch.setattr(premium_module, "extract_cover_identity", dedicated_raw_ocr)

    try:
        status = await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="Action_Comics_114_front.jpg",
        )
        session = service.get_or_create_session(comic_id)
    finally:
        premium_module._sessions.pop(comic_id, None)

    assert status.uploaded is True
    assert status.grading_ready is True
    assert status.slab_metadata is None
    assert status.intake_evidence and status.intake_evidence.book_format == "raw"
    assert session["identity"]["series_name"] == "Action Comics"
    assert session["identity"]["issue_number"] == "114"
    assert session["identity"]["source"] == "user_submitted"
    assert session["intake_evidence_by_view"]["front_flat"]["series_title"] == "SUPERMAN"
    dedicated_raw_ocr.assert_awaited_once()
    assert status.canonical_filename == "Action_Comics_114_raw_front.jpg"


@pytest.mark.asyncio
async def test_raw_cover_ocr_replaces_lower_priority_filename_identity(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv("INTAKE_VISION_ENABLED", "1")
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    comic_id = "raw-noisy-filename-identity"
    premium_module._sessions.pop(comic_id, None)

    raw = IntakeVisionEvidence(
        book_format=IntakeBookFormat.RAW,
        provider_book_format=IntakeBookFormat.RAW,
        format_confidence=0.98,
        view_side=IntakeViewSide.FRONT,
        view_confidence=0.99,
        declared_view=ViewSlot.FRONT_FLAT,
        declared_side=IntakeViewSide.FRONT,
        holder_present=False,
        slab_label_present=False,
        currency_or_price_context=True,
        series_title="Action Comics",
        issue_number="114",
        publisher="DC Comics",
        cover_price="$0.10",
        model="test-intake",
    )
    service = PremiumPipelineService(reference_catalog=MagicMock(is_available=lambda: False))
    service.intake_vision = _ScriptedIntake({ViewSlot.FRONT_FLAT: raw})
    service.slab_intake = SlabIntakeService(
        detector=_RaisingDetector(),
        ocr_provider=_RaisingOCR(),
    )
    seeded = service.get_or_create_session(comic_id)
    seeded["identity"] = {
        "series_name": "comic scraper 2026 7 17 action comics 1938 dc 114 gd 1 8",
        "issue_number": "",
        "source": "filename",
    }
    dedicated_raw_ocr = AsyncMock(
        return_value=CoverIdentityEvidence(
            series_title="Action Comics",
            issue_number="114",
            publisher="DC Comics",
            mode_used="full_plus_title_band",
        )
    )
    monkeypatch.setattr(premium_module, "extract_cover_identity", dedicated_raw_ocr)

    try:
        status = await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="Action_Comics_114_front.jpg",
        )
        session = service.get_or_create_session(comic_id)
    finally:
        premium_module._sessions.pop(comic_id, None)

    assert session["identity"]["series_name"] == "Action Comics"
    assert session["identity"]["issue_number"] == "114"
    assert session["identity"]["source"] == "cover_ocr"
    assert status.canonical_filename == "Action_Comics_114_raw_front.jpg"
    dedicated_raw_ocr.assert_awaited_once()
    assert any(
        edit["field"] == "identity.series_name"
        and edit["original_source"] == "filename"
        for edit in session["metadata_edits"]
    )


@pytest.mark.asyncio
async def test_confirmed_slab_upload_bypasses_book_window_and_remains_ready(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv("INTAKE_VISION_ENABLED", "1")
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("SLAB_LABEL_GRADE_BYPASS_ENABLED", "1")
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    comic_id = "slab-label-authoritative-upload"
    premium_module._sessions.pop(comic_id, None)

    service = PremiumPipelineService(reference_catalog=MagicMock(is_available=lambda: False))
    service.intake_vision = _ScriptedIntake(
        {
            ViewSlot.FRONT_FLAT: _slab_evidence(ViewSlot.FRONT_FLAT, grade="9.8"),
            # Back metadata must never replace the authoritative front label.
            ViewSlot.BACK_FLAT: _slab_evidence(ViewSlot.BACK_FLAT, grade="2.5"),
        }
    )
    service.slab_intake = SlabIntakeService(
        detector=_RaisingDetector(),
        ocr_provider=_RaisingOCR(),
    )

    try:
        front_status = await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="Action_Comics_16_front.jpg",
        )
        back_status = await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.BACK_FLAT,
            file_bytes=_upload_bytes(),
            filename="Action_Comics_16_back.jpg",
        )
        session_status = service.get_session_status(comic_id)
        session = service.get_or_create_session(comic_id)
    finally:
        premium_module._sessions.pop(comic_id, None)

    assert front_status.grading_ready is True
    assert back_status.grading_ready is True
    assert front_status.slab_book_window is None
    assert back_status.slab_book_window is None
    assert session_status.ready_to_grade is True
    assert session["slab_label_grade_bypass"] is True
    assert session["slab_metadata"]["label_grade"] == "9.8"
    assert session["slab_metadata_authority_view"] == "front_flat"
    assert (
        session["views"]["front_flat"]["path"]
        == session["views"]["front_flat"]["full_path"]
    )
    assert (
        session["views"]["back_flat"]["path"]
        == session["views"]["back_flat"]["full_path"]
    )


@pytest.mark.asyncio
async def test_confirmed_slab_uses_original_filename_when_label_grade_is_missing(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv("INTAKE_VISION_ENABLED", "1")
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("SLAB_LABEL_GRADE_BYPASS_ENABLED", "1")
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    comic_id = "slab-filename-grade-fallback"
    premium_module._sessions.pop(comic_id, None)

    front = _slab_evidence(ViewSlot.FRONT_FLAT, grade="9.8")
    front.grade = None
    front.raw_lines = ["Amazing Fantasy #15", "CGC Universal Grade"]
    service = PremiumPipelineService(
        reference_catalog=MagicMock(is_available=lambda: False)
    )
    service.intake_vision = _ScriptedIntake({ViewSlot.FRONT_FLAT: front})
    service.slab_intake = SlabIntakeService(
        detector=_RaisingDetector(),
        ocr_provider=_RaisingOCR(),
    )

    try:
        status = await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="Amazing_Fantasy_(1962_Marvel)_15_CGC_0.5_front.jpg",
        )
        session = service.get_or_create_session(comic_id)
    finally:
        premium_module._sessions.pop(comic_id, None)

    assert status.grading_ready is True
    assert status.slab_metadata is not None
    assert status.slab_metadata.label_grade == "0.5"
    assert session["slab_metadata"]["label_grade"] == "0.5"


@pytest.mark.asyncio
async def test_back_before_front_inherits_slab_and_cannot_overwrite_front_metadata(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv("INTAKE_VISION_ENABLED", "1")
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    comic_id = "slab-back-first"
    premium_module._sessions.pop(comic_id, None)

    detector = _HeaderOnlyDetector()
    cropper = _ResolvedCropper()
    service = PremiumPipelineService(reference_catalog=MagicMock(is_available=lambda: False))
    service.intake_vision = _ScriptedIntake(
        {
            ViewSlot.FRONT_FLAT: _slab_evidence(ViewSlot.FRONT_FLAT, grade="9.8"),
            # This deliberately disagrees. Back OCR is audit-only metadata.
            ViewSlot.BACK_FLAT: _slab_evidence(ViewSlot.BACK_FLAT, grade="2.5"),
        }
    )
    service.slab_intake = SlabIntakeService(
        detector=detector,
        ocr_provider=_RaisingOCR(),
        book_window_cropper=cropper,
    )

    try:
        back_status = await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.BACK_FLAT,
            file_bytes=_upload_bytes(),
            filename="Action_Comics_16_back.jpg",
        )
        assert back_status.slab_book_window is None

        front_status = await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="Action_Comics_16_front.jpg",
        )
        session_status = service.get_session_status(comic_id)
        session = service.get_or_create_session(comic_id)
    finally:
        premium_module._sessions.pop(comic_id, None)

    assert front_status.slab_metadata and front_status.slab_metadata.label_grade == "9.8"
    assert session["slab_metadata"]["label_grade"] == "9.8"
    assert session["slab_metadata_authority_view"] == "front_flat"
    assert session_status.ready_to_grade is True
    assert all(
        status.slab_book_window and status.slab_book_window.state == "resolved"
        for status in session_status.views
        if status.view in {ViewSlot.FRONT_FLAT, ViewSlot.BACK_FLAT}
    )
    assert len(detector.calls) == 2
    assert all(call[0].field_name == "header" for call in cropper.calls)
    assert session["views"]["back_flat"]["canonical_filename"].endswith(
        "cgc_9.8_back.jpg"
    )


@pytest.mark.asyncio
async def test_uncertain_front_classification_fails_closed(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv("INTAKE_VISION_ENABLED", "1")
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    comic_id = "uncertain-intake"
    premium_module._sessions.pop(comic_id, None)

    uncertain = IntakeVisionEvidence(
        book_format=IntakeBookFormat.UNCERTAIN,
        provider_book_format=IntakeBookFormat.SLAB,
        format_confidence=0.55,
        declared_view=ViewSlot.FRONT_FLAT,
        declared_side=IntakeViewSide.FRONT,
        rejection_reasons=["slab_context_unconfirmed"],
    )
    service = PremiumPipelineService()
    service.intake_vision = _ScriptedIntake({ViewSlot.FRONT_FLAT: uncertain})
    service.slab_intake = SlabIntakeService(
        detector=_RaisingDetector(),
        ocr_provider=_RaisingOCR(),
    )

    try:
        status = await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="unknown_front.jpg",
        )
        session = service.get_or_create_session(comic_id)
    finally:
        premium_module._sessions.pop(comic_id, None)

    assert status.grading_ready is False
    assert session["views"]["front_flat"]["intake_classification_blocked"] is True
    assert any("classification unresolved" in error for error in status.validation_errors)


def test_worker_readiness_error_includes_blocked_view_route_anchors_and_reason() -> None:
    front_intake = _slab_evidence(ViewSlot.FRONT_FLAT, grade="9.8")
    status = PremiumSessionStatus(
        comic_id="diagnostic-slab",
        views=[
            ViewUploadStatus(
                view=ViewSlot.FRONT_FLAT,
                uploaded=True,
                grading_ready=True,
                intake_evidence=front_intake,
            ),
            ViewUploadStatus(
                view=ViewSlot.BACK_FLAT,
                uploaded=True,
                grading_ready=False,
                intake_evidence=_slab_evidence(ViewSlot.BACK_FLAT, grade="2.5"),
                slab_book_window=SlabBookWindowEvidence(
                    state="unavailable",
                    reason="slab_book_window_geometry_unresolved",
                ),
                validation_errors=[
                    "Slab book-window crop unavailable: slab_book_window_geometry_unresolved"
                ],
            ),
        ],
    )

    message = premium_vlm_worker._premium_readiness_failure_message(
        status,
        {
            "slab_label_crop_paths": {
                "back_flat": {"header": "/tmp/header.jpg", "title_1": "/tmp/title.jpg"}
            }
        },
    )

    assert '"view": "back_flat"' in message
    assert '"available_anchors": ["header", "title_1"]' in message
    assert '"book_window_reason": "slab_book_window_geometry_unresolved"' in message
    assert '"front_routing_evidence": {"confidence": 0.99' in message
