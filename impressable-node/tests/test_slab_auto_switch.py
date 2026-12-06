"""wo20260822H tests: slab detection auto plan-switch + surfaced states.

Covers WO TESTS 1-9:
1. SLAB_INTAKE_ENABLED + confirmed slab metadata on front_flat of a
   raw_premium_v2 session -> plan becomes slab_v1, plan_switched_at set,
   reason=slab_detected; upload response carries effective_plan=slab_v1.
2. Same flow with SLAB_AUTO_SWITCH=off -> plan unchanged (rollback path).
3. Idempotence: second slab upload does not re-switch or re-stamp.
4. web_import_v1-style session (no slab_switches_to) -> no switch, logged.
5. Non-slab book (metadata None) -> plan unchanged.
6. Unified route book_format=SLAB triggers the same switch as YOLO detection.
7. Ownership preserved: switched session keeps its user_id (wo20260822F
   regression guard).
8. Status endpoint reflects post-switch plan fields.
9. COMPOSITION: switched session graded via grade-sync returns the official
   label grade (slab_label_grade_bypass path), provenance certified, and no
   defect-inference stages run (lane invocation counting).

Plus the scope-item-3 surfacing contract: uncertain classification exposes
intake_classification_blocked client-visibly on upload + status responses.

Slab intake internals are faked (no YOLO weights / OCR engines required).
"""

from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Mapping
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image, ImageDraw

from app.models.premium import (
    IntakeBookFormat,
    IntakeViewSide,
    IntakeVisionEvidence,
    SlabMetadata,
    SlabMetadataSource,
    SlabService,
    ViewSlot,
)
from app.services import premium_pipeline as premium_module
from app.services.premium_pipeline import PremiumPipelineService
from app.services.slab_intake import SlabIntakeResult


def _upload_bytes() -> bytes:
    image = Image.new("RGB", (1600, 2400), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((80, 60, 1520, 420), fill=(55, 120, 220))
    draw.rectangle((100, 560, 1500, 2320), fill=(30, 30, 30))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=95)
    return buffer.getvalue()


class _ScriptedSlabIntake:
    """Drop-in SlabIntakeService double keyed by view name in the image path.

    Returns the scripted metadata for the matching view, or the
    metadata_override the unified route hands in (mirroring the real
    service's run_ocr=False behavior) — no detector weights, OCR engine, or
    book-window cropper needed.
    """

    def __init__(self, metadata_by_view: dict | None = None, use_override: bool = False):
        self.metadata_by_view = metadata_by_view or {}
        self.use_override = use_override
        self.calls: list[str] = []

    async def process_view_with_book_window(
        self,
        *,
        image_path,
        output_dir,
        filename,
        user_metadata=None,
        book_window_output_path=None,
        confirmed_slab=False,
        metadata_override=None,
        run_ocr=True,
    ) -> SlabIntakeResult:
        path_text = str(image_path)
        self.calls.append(path_text)
        if self.use_override:
            metadata = metadata_override
            if isinstance(metadata, Mapping):
                # Mirror the real service's run_ocr=False override handling.
                metadata = SlabMetadata(**dict(metadata))
        else:
            metadata = next(
                (md for view_name, md in self.metadata_by_view.items() if view_name in path_text),
                None,
            )
        if isinstance(metadata, SlabMetadata):
            metadata = metadata.model_copy(deep=True)
        return SlabIntakeResult(
            metadata=metadata,
            detections=[],
            book_window=None,
            label_crop_paths={},
        )


class _ScriptedIntake:
    """Unified intake VLM double (same shape as test_unified_intake_pipeline)."""

    def __init__(self, by_view):
        self.by_view = by_view

    async def analyze(self, *, image_path, declared_view):
        return self.by_view[declared_view].model_copy(deep=True)


def _slab_metadata(grade: str = "9.8") -> SlabMetadata:
    return SlabMetadata(
        is_slabbed=True,
        slab_service=SlabService.CGC,
        cert_no="1234567890",
        label_grade=grade,
        label_confidence=0.99,
        metadata_source=SlabMetadataSource.LABEL_OCR,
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


def _service(monkeypatch, tmp_path, comic_id, *, plan="raw_premium_v2", user_id="slab-owner"):
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    premium_module._sessions.pop(comic_id, None)
    service = PremiumPipelineService(reference_catalog=MagicMock(is_available=lambda: False))
    session = service.get_or_create_session(comic_id, user_id=user_id)
    if plan is not None:
        service.declare_slot_plan(session, plan)
    return service


def _cleanup(comic_id):
    premium_module._sessions.pop(comic_id, None)


# ---------------------------------------------------------------------------
# TEST 1 — YOLO-style confirmed slab metadata auto-switches raw_premium_v2.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_confirmed_slab_metadata_auto_switches_plan(monkeypatch, tmp_path):
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("SLAB_AUTO_SWITCH", "1")
    comic_id = "woh-yolo-switch"
    service = _service(monkeypatch, tmp_path, comic_id)
    service.slab_intake = _ScriptedSlabIntake({ViewSlot.FRONT_FLAT.value: _slab_metadata()})

    try:
        status = await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="slab_front.jpg",
        )
        session = service.get_or_create_session(comic_id)
    finally:
        _cleanup(comic_id)

    assert session["slot_plan"] == "slab_v1"
    assert session["plan_switch_reason"] == "slab_detected"
    assert session["plan_switched_at"]
    # The very upload that triggered the switch learns about it in-band.
    assert status.effective_plan == "slab_v1"


# ---------------------------------------------------------------------------
# TEST 2 — SLAB_AUTO_SWITCH=off preserves detect-but-do-not-replan (rollback).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auto_switch_disabled_leaves_plan_unchanged(monkeypatch, tmp_path):
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("SLAB_AUTO_SWITCH", "0")
    comic_id = "woh-switch-off"
    service = _service(monkeypatch, tmp_path, comic_id)
    service.slab_intake = _ScriptedSlabIntake({ViewSlot.FRONT_FLAT.value: _slab_metadata()})

    try:
        status = await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="slab_front.jpg",
        )
        session = service.get_or_create_session(comic_id)
    finally:
        _cleanup(comic_id)

    assert session["slot_plan"] == "raw_premium_v2"
    assert "plan_switched_at" not in session
    assert "plan_switch_reason" not in session
    # Detection still recorded; only the re-plan is gated off.
    assert session["slab_metadata"]["is_slabbed"] is True
    assert status.effective_plan == "raw_premium_v2"


# ---------------------------------------------------------------------------
# TEST 3 — Idempotence: second slab upload does not re-switch or re-stamp.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_second_slab_upload_does_not_reswitch(monkeypatch, tmp_path):
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("SLAB_AUTO_SWITCH", "1")
    comic_id = "woh-idempotent"
    service = _service(monkeypatch, tmp_path, comic_id)
    service.slab_intake = _ScriptedSlabIntake(
        {
            ViewSlot.FRONT_FLAT.value: _slab_metadata(),
            ViewSlot.BACK_FLAT.value: _slab_metadata(),
        }
    )

    try:
        await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="slab_front.jpg",
        )
        session = service.get_or_create_session(comic_id)
        first_stamp = session["plan_switched_at"]

        back_status = await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.BACK_FLAT,
            file_bytes=_upload_bytes(),
            filename="slab_back.jpg",
        )
        session = service.get_or_create_session(comic_id)
    finally:
        _cleanup(comic_id)

    assert session["slot_plan"] == "slab_v1"
    assert session["plan_switch_reason"] == "slab_detected"
    assert session["plan_switched_at"] == first_stamp  # not re-stamped
    assert back_status.effective_plan == "slab_v1"


# ---------------------------------------------------------------------------
# TEST 4 — web_import_v1 (no slab_switches_to) -> no switch, logged.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plan_without_slab_target_logs_and_stays(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("SLAB_AUTO_SWITCH", "1")
    comic_id = "woh-no-target"
    service = _service(monkeypatch, tmp_path, comic_id, plan="web_import_v1")
    service.slab_intake = _ScriptedSlabIntake({ViewSlot.FRONT_FLAT.value: _slab_metadata()})

    try:
        with caplog.at_level(logging.INFO, logger=premium_module.logger.name):
            status = await service.upload_view(
                comic_id=comic_id,
                view=ViewSlot.FRONT_FLAT,
                file_bytes=_upload_bytes(),
                filename="slab_front.jpg",
            )
        session = service.get_or_create_session(comic_id)
    finally:
        _cleanup(comic_id)

    assert session["slot_plan"] == "web_import_v1"
    assert "plan_switched_at" not in session
    assert status.effective_plan == "web_import_v1"
    assert any(
        "no slab_switches_to" in record.getMessage() for record in caplog.records
    )


# ---------------------------------------------------------------------------
# TEST 5 — Non-slab book (metadata None) -> plan unchanged.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_non_slab_upload_leaves_plan_unchanged(monkeypatch, tmp_path):
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("SLAB_AUTO_SWITCH", "1")
    comic_id = "woh-raw-book"
    service = _service(monkeypatch, tmp_path, comic_id)
    service.slab_intake = _ScriptedSlabIntake({})  # detector finds nothing

    try:
        status = await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="raw_front.jpg",
        )
        session = service.get_or_create_session(comic_id)
    finally:
        _cleanup(comic_id)

    assert session["slot_plan"] == "raw_premium_v2"
    assert "plan_switched_at" not in session
    assert "slab_metadata" not in session
    assert status.effective_plan == "raw_premium_v2"


# ---------------------------------------------------------------------------
# TEST 6 — Unified route book_format=SLAB triggers the same switch.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unified_route_slab_classification_switches_plan(monkeypatch, tmp_path):
    monkeypatch.setenv("INTAKE_VISION_ENABLED", "1")
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("SLAB_AUTO_SWITCH", "1")
    comic_id = "woh-unified-switch"
    service = _service(monkeypatch, tmp_path, comic_id)
    service.intake_vision = _ScriptedIntake(
        {ViewSlot.FRONT_FLAT: _slab_evidence(ViewSlot.FRONT_FLAT, grade="9.8")}
    )
    service.slab_intake = _ScriptedSlabIntake(use_override=True)

    try:
        status = await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="slab_front.jpg",
        )
        session = service.get_or_create_session(comic_id)
    finally:
        _cleanup(comic_id)

    assert session["intake_route_source"] == "unified_vlm"
    assert session["slot_plan"] == "slab_v1"
    assert session["plan_switch_reason"] == "slab_detected"
    assert session["plan_switched_at"]
    assert status.effective_plan == "slab_v1"


# ---------------------------------------------------------------------------
# TEST 7 — Ownership preserved through the auto-switch (wo20260822F guard).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_switched_session_keeps_owner(monkeypatch, tmp_path):
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("SLAB_AUTO_SWITCH", "1")
    comic_id = "woh-ownership"
    service = _service(monkeypatch, tmp_path, comic_id, user_id="owner-77")
    service.slab_intake = _ScriptedSlabIntake({ViewSlot.FRONT_FLAT.value: _slab_metadata()})

    try:
        await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="slab_front.jpg",
        )
        session = service.get_or_create_session(comic_id)
    finally:
        _cleanup(comic_id)

    assert session["slot_plan"] == "slab_v1"
    assert session["user_id"] == "owner-77"


# ---------------------------------------------------------------------------
# TEST 8 — Session status reflects post-switch plan fields.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_status_reflects_switched_plan(monkeypatch, tmp_path):
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("SLAB_AUTO_SWITCH", "1")
    comic_id = "woh-status"
    service = _service(monkeypatch, tmp_path, comic_id)
    service.slab_intake = _ScriptedSlabIntake({ViewSlot.FRONT_FLAT.value: _slab_metadata()})

    try:
        await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="slab_front.jpg",
        )
        session_status = service.get_session_status(comic_id)
    finally:
        _cleanup(comic_id)

    assert session_status.slot_plan == "slab_v1"
    assert session_status.plan_switch_reason == "slab_detected"
    assert session_status.plan_switched_at is not None
    front = next(v for v in session_status.views if v.view == ViewSlot.FRONT_FLAT)
    assert front.effective_plan == "slab_v1"
    # Re-plan means the session no longer asks for angled/centerfold shots.
    assert {v.value for v in session_status.required_views} == {
        "front_flat",
        "back_flat",
    }


# ---------------------------------------------------------------------------
# TEST 9 — COMPOSITION: auto-switched slab session grades through the label
# bypass with the official grade, provenance certified, zero defect lanes.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_switched_session_grades_via_slab_label_bypass(monkeypatch, tmp_path):
    from app.services.harness_pipeline import HarnessPipelineService

    monkeypatch.setenv("INTAKE_VISION_ENABLED", "1")
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("SLAB_AUTO_SWITCH", "1")
    monkeypatch.setenv("SLAB_LABEL_GRADE_BYPASS_ENABLED", "1")
    monkeypatch.setattr(premium_module, "UPLOAD_DIR", tmp_path)
    comic_id = "woh-composition"
    premium_module._sessions.pop(comic_id, None)

    service = HarnessPipelineService()
    service.reference_catalog = MagicMock(is_available=lambda: False)
    service.intake_vision = _ScriptedIntake(
        {
            ViewSlot.FRONT_FLAT: _slab_evidence(ViewSlot.FRONT_FLAT, grade="9.8"),
            ViewSlot.BACK_FLAT: _slab_evidence(ViewSlot.BACK_FLAT, grade="9.8"),
        }
    )
    service.slab_intake = _ScriptedSlabIntake(use_override=True)

    session = service.get_or_create_session(comic_id, user_id="slab-owner")
    service.declare_slot_plan(session, "raw_premium_v2")

    try:
        await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="slab_front.jpg",
        )
        await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.BACK_FLAT,
            file_bytes=_upload_bytes(),
            filename="slab_back.jpg",
        )
        session = service.get_or_create_session(comic_id)
        assert session["slot_plan"] == "slab_v1"
        assert session["plan_switch_reason"] == "slab_detected"

        # Any defect-inference invocation on a confirmed slab fails the test:
        # detectors and the VLM judge lanes must never run against plastic.
        detect_mock = AsyncMock(
            side_effect=AssertionError("defect detection ran on confirmed slab")
        )
        judge_mock = AsyncMock(
            side_effect=AssertionError("defect judge lane ran on confirmed slab")
        )
        monkeypatch.setattr(service, "_detect_view", detect_mock)
        monkeypatch.setattr(service._lane_runtime, "analyze_view", judge_mock)

        # Same call path as POST /premium-grading/grade-sync.
        result = await service.run_pipeline(comic_id)
    finally:
        _cleanup(comic_id)

    # Official label grade retained, provenance certified.
    assert result.current_grade == "9.8"
    assert result.potential_grade == "9.8"
    assert result.grade_confidence == 1.0
    assert result.grade_confidence_status == "slab_label_authoritative"
    assert result.grade_scope == "slab_label"
    assert result.model_versions["slab_grade_source"] == "label_ocr"
    assert result.model_versions["defect_detection"] == "bypassed_for_confirmed_slab"
    assert result.slab_metadata is not None and result.slab_metadata.is_slabbed

    # Zero defect inference: result shape carries no defects, and the
    # detector/judge lanes recorded zero invocations.
    assert result.defects == []
    assert all(view.defects == [] for view in result.views)
    assert result.telemetry_snapshot["defect_detection_calls"] == 0
    assert result.telemetry_snapshot["defect_judge_vlm_calls"] == 0
    assert detect_mock.await_count == 0
    assert judge_mock.await_count == 0

    # The WorkspaceReadModel projection (what grade-sync actually returns)
    # carries the official grade through to clients.
    from app.core.premium_read_model import project_premium_payload

    payload = project_premium_payload(result)
    assert payload["grade_report"]["current_grade"] == "9.8"
    assert payload["accepted_defects"]["total_count"] == 0
    assert payload["accepted_defects"]["items"] == []


# ---------------------------------------------------------------------------
# Scope item 3 — uncertain classification surfaces client-visibly.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_uncertain_classification_surfaces_blocked_state(monkeypatch, tmp_path):
    monkeypatch.setenv("INTAKE_VISION_ENABLED", "1")
    monkeypatch.setenv("SLAB_INTAKE_ENABLED", "1")
    monkeypatch.setenv("SLAB_AUTO_SWITCH", "1")
    comic_id = "woh-uncertain"
    service = _service(monkeypatch, tmp_path, comic_id)

    uncertain = IntakeVisionEvidence(
        book_format=IntakeBookFormat.UNCERTAIN,
        provider_book_format=IntakeBookFormat.SLAB,
        format_confidence=0.55,
        declared_view=ViewSlot.FRONT_FLAT,
        declared_side=IntakeViewSide.FRONT,
        rejection_reasons=["slab_context_unconfirmed"],
    )
    service.intake_vision = _ScriptedIntake({ViewSlot.FRONT_FLAT: uncertain})
    service.slab_intake = _ScriptedSlabIntake({})

    try:
        status = await service.upload_view(
            comic_id=comic_id,
            view=ViewSlot.FRONT_FLAT,
            file_bytes=_upload_bytes(),
            filename="unknown_front.jpg",
        )
        session_status = service.get_session_status(comic_id)
        session = service.get_or_create_session(comic_id)
    finally:
        _cleanup(comic_id)

    # Upload response: client can distinguish "blocked pending format
    # confirmation" without parsing error strings.
    assert status.intake_classification_blocked is True
    assert status.grading_ready is False
    assert status.effective_plan == "raw_premium_v2"

    # Status endpoint carries the same surfaced state.
    front = next(v for v in session_status.views if v.view == ViewSlot.FRONT_FLAT)
    assert front.intake_classification_blocked is True
    assert front.grading_ready is False
    assert session_status.slot_plan == "raw_premium_v2"
    assert session_status.plan_switched_at is None

    # Uncertain classification never triggers a switch.
    assert session["slot_plan"] == "raw_premium_v2"
    assert "plan_switched_at" not in session
