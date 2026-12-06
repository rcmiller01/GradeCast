from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.core.workspace_read_model import WorkspaceReadModel
from app.models.premium import IntakeBookFormat, IntakeVisionEvidence, SlabMetadata, ViewSlot
from app.services import premium_pipeline as premium_module
from app.services.harness_pipeline import HarnessPipelineService


def _view_record(name: str) -> dict:
    return {
        "filename": name,
        "original_filename": name,
        "canonical_filename": name,
        "width": 800,
        "height": 1200,
        "native_width": 1600,
        "native_height": 2400,
        "working_width": 800,
        "working_height": 1200,
        "full_working_width": 800,
        "full_working_height": 1200,
        "full_native_width": 1600,
        "full_native_height": 2400,
        "grading_ready": True,
        "errors": [],
    }


@pytest.mark.asyncio
async def test_confirmed_slab_returns_label_truth_without_defect_inference(monkeypatch):
    monkeypatch.setenv("SLAB_LABEL_GRADE_BYPASS_ENABLED", "1")
    service = HarnessPipelineService()
    comic_id = "slab-label-bypass"
    premium_module._sessions.pop(comic_id, None)
    session = service.get_or_create_session(comic_id)
    session["job_mode"] = "premium_grade"
    session["identity"] = {
        "series_name": "Absolute Batman",
        "issue_number": "7",
        "source": "label_ocr",
    }
    session["slab_metadata"] = SlabMetadata(
        is_slabbed=True,
        slab_service="cgc",
        cert_no="1234567890",
        label_grade="9.8",
        label_page_quality="WHITE Pages",
        label_confidence=0.99,
    ).model_dump()
    session["intake_evidence_by_view"] = {
        "front_flat": IntakeVisionEvidence(
            book_format=IntakeBookFormat.SLAB,
            provider_book_format=IntakeBookFormat.SLAB,
            model="google/gemma-3-27b-it",
        ).model_dump()
    }
    session["views"] = {
        "front_flat": _view_record("front.jpg"),
        "back_flat": _view_record("back.jpg"),
    }
    detector = AsyncMock(side_effect=AssertionError("detector must not run for slabs"))
    monkeypatch.setattr(service, "_detect_view", detector)

    try:
        result = await service.run_pipeline(comic_id)
    finally:
        premium_module._sessions.pop(comic_id, None)

    detector.assert_not_awaited()
    assert result.current_grade == "9.8"
    assert result.potential_grade == "9.8"
    assert result.page_quality == "WHITE Pages"
    assert result.defects == []
    assert result.grade_scope == "slab_label"
    assert result.grading_status == "slab_label_authoritative"
    assert result.telemetry_snapshot["defect_detection_calls"] == 0
    assert all(view.resolution_mode == "slab_label_only" for view in result.views)

    read_model = WorkspaceReadModel.from_result(result)
    assert read_model.grade_report.current_grade == "9.8"
    assert read_model.grade_report.potential_grade == "9.8"
    assert read_model.grade_report.grading_status == "slab_label_authoritative"
    assert read_model.grade_report.audit_lock_required is False


@pytest.mark.asyncio
async def test_confirmed_slab_without_label_grade_fails_closed_before_detection(monkeypatch):
    monkeypatch.setenv("SLAB_LABEL_GRADE_BYPASS_ENABLED", "1")
    service = HarnessPipelineService()
    comic_id = "slab-label-missing-grade"
    premium_module._sessions.pop(comic_id, None)
    session = service.get_or_create_session(comic_id)
    session["slab_metadata"] = SlabMetadata(is_slabbed=True, slab_service="cgc").model_dump()
    session["views"] = {"front_flat": _view_record("front.jpg")}
    detector = AsyncMock(side_effect=AssertionError("detector must not run for slabs"))
    monkeypatch.setattr(service, "_detect_view", detector)

    try:
        with pytest.raises(ValueError, match="missing a readable label grade"):
            await service.run_pipeline(comic_id)
    finally:
        premium_module._sessions.pop(comic_id, None)

    detector.assert_not_awaited()
