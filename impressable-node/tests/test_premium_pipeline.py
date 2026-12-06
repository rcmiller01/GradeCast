"""Tests for the premium grading pipeline.

Covers:
  - Pydantic model validation (PremiumGradeResult, VLMAssessment, etc.)
  - heuristic_page_quality() with synthetic paper images
  - classify_severity() for all 16 defect classes
  - Cross-view deduplication
  - Pressing likelihood scoring
  - _defect_evidence_to_defect() adapter (deprecated, tests kept for coverage)
  - _compute_grades() via CIL pipeline (returns GradeResult)
  - run_pipeline() centerfold skip + page quality wiring (mocked I/O)
"""

import asyncio
import sys
import warnings
from pathlib import Path
from typing import Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest
from PIL import Image

# ---------------------------------------------------------------------------
# Imports under test
# ---------------------------------------------------------------------------

from app.models.premium import (
    CleanReferenceVLMSignal,
    ComicIssueIdentity,
    CoverIdentityEvidence,
    DefectEvidence,
    GeometryMetrics,
    IdentitySource,
    MetadataFieldEdit,
    PremiumGradeResult,
    PremiumSessionStatus,
    PressingRecommendation,
    ProximityZone,
    SeverityLevel,
    ViewEvidence,
    ViewSlot,
    ViewUploadStatus,
    VLMAssessment,
)
from app.services.premium_pipeline import (
    PRESSABLE_DEFECT_TYPES,
    NON_PRESSABLE_DEFECT_TYPES,
    YOLO_CLASS_NAMES,
    PremiumPipelineService,
    adaptive_detector_dimensions,
    build_defect_evidence,
    classify_proximity_zones,
    classify_severity,
    compute_geometry,
    deduplicate_cross_view,
    deduplicate_same_view,
    heuristic_page_quality,
    estimate_sahi_slices,
    score_pressing_likelihood,
    _compute_adaptive_budget,
    _defect_evidence_to_defect,
    _prepare_clean_diff_detections_for_fusion,
    FOXING_AUDIT_MODE,
    M2F_BUDGET_EXPANDED,
    M2F_BUDGET_EXPANDED_MAX,
    M2F_BUDGET_BASE,
    M2F_BUDGET_CRITICAL_RATIO,
    TAIL_MASS_THRESHOLD,
    _apply_holistic_grade_experiment,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_evidence(
    defect_type: str = "spine_stress",
    class_id: int = 0,
    view: ViewSlot = ViewSlot.FRONT_FLAT,
    bbox: List[float] = None,
    confidence: float = 0.8,
    severity: SeverityLevel = SeverityLevel.MODERATE,
    color_break: bool = False,
    area_pct: float = 0.5,
    normalized_center: List[float] = None,
    clean_reference_vlm: CleanReferenceVLMSignal = None,
) -> DefectEvidence:
    """Convenience factory for DefectEvidence in tests."""
    return DefectEvidence(
        id=f"test_{defect_type}_{confidence}",
        defect_type=defect_type,
        class_id=class_id,
        view=view,
        bbox=bbox or [100, 100, 50, 50],
        confidence=confidence,
        severity=severity,
        color_break=color_break,
        geometry=GeometryMetrics(area_pct=area_pct),
        proximity_zones=[ProximityZone.CENTER],
        normalized_center=normalized_center or [0.5, 0.5],
        clean_reference_vlm=clean_reference_vlm,
    )


def _make_solid_image(r: int, g: int, b: int, w: int = 300, h: int = 400) -> Image.Image:
    """Create a solid-color PIL image."""
    arr = np.full((h, w, 3), [r, g, b], dtype=np.uint8)
    return Image.fromarray(arr, mode="RGB")


# ===================================================================
# 1. Pydantic Model Tests
# ===================================================================

class TestPremiumModels:

    def test_premium_grade_result_has_page_quality(self):
        result = PremiumGradeResult(
            comic_id="c1",
            current_grade="8.0",
            potential_grade="8.5",
            page_quality="cream",
        )
        assert result.page_quality == "cream"

    def test_premium_grade_result_page_quality_default_none(self):
        result = PremiumGradeResult(
            comic_id="c2",
            current_grade="7.0",
            potential_grade="7.5",
        )
        assert result.page_quality is None

    def test_defect_evidence_carries_clean_reference_signal(self):
        signal = CleanReferenceVLMSignal(
            reference_available=True,
            reference_source="coverbrowser",
            match_quality="good",
            decision="confirms_physical_defect",
            confidence=0.82,
            reason="Mark is absent from the clean reference and crosses printed ink.",
        )
        evidence = _make_evidence(clean_reference_vlm=signal)

        assert evidence.clean_reference_vlm is not None
        assert evidence.clean_reference_vlm.decision == "confirms_physical_defect"
        assert evidence.clean_reference_vlm.match_quality == "good"

    def test_build_defect_evidence_builds_clean_reference_signal_from_flat_fields(self):
        evidence = build_defect_evidence(
            {
                "bbox": [10.0, 20.0, 30.0, 40.0],
                "class_id": 6,
                "class_name": "surface_wear",
                "confidence": 0.74,
                "clean_reference_available": True,
                "clean_reference_source": "coverbrowser",
                "clean_reference_match_quality": "good",
                "clean_reference_decision": "contradicts_physical_defect",
                "clean_reference_confidence": 0.77,
                "clean_reference_reason": "Signal is also present on the clean cover.",
            },
            ViewSlot.FRONT_FLAT,
            1000,
            1500,
        )

        assert evidence.clean_reference_vlm is not None
        assert evidence.clean_reference_vlm.reference_available is True
        assert evidence.clean_reference_vlm.decision == "contradicts_physical_defect"
        assert evidence.clean_reference_vlm.reason == "Signal is also present on the clean cover."

    def test_build_defect_evidence_preserves_family_judge_notes(self):
        evidence = build_defect_evidence(
            {
                "bbox": [10.0, 20.0, 30.0, 40.0],
                "class_id": 3,
                "class_name": "tear_chip",
                "confidence": 0.74,
                "vlm_judge_attempted": True,
                "vlm_verdict": "confirm",
                "vlm_description": "Confirmed torn paper at the lower edge.",
                "vlm_visual_evidence": "jagged white paper fiber is visible",
                "vlm_review_reasons": ["edge-loss-boundary"],
            },
            ViewSlot.FRONT_FLAT,
            1000,
            1500,
        )

        assert evidence.vlm_judge_attempted is True
        assert evidence.vlm_verdict == "confirm"
        assert evidence.vlm_visual_evidence == "jagged white paper fiber is visible"
        assert evidence.vlm_review_reasons == ["edge-loss-boundary"]

    def test_build_defect_evidence_preserves_color_fading_review_disposition(self):
        evidence = build_defect_evidence(
            {
                "bbox": [10.0, 20.0, 30.0, 40.0],
                "class_id": 12,
                "class_name": "color_fading",
                "confidence": 0.91,
                "vlm_verdict": "confirm",
                "vlm_color_fading_human_audit_required": True,
                "vlm_color_fading_review_policy_version": (
                    "color_fading_unconditional_human_review.v1"
                ),
                "vlm_color_fading_judge_verdict_audit_only": "confirm",
                "vlm_color_fading_automated_grade_excluded": True,
            },
            ViewSlot.FRONT_FLAT,
            1000,
            1500,
        )

        assert evidence.vlm_verdict == "confirm"
        assert evidence.vlm_color_fading_human_audit_required is True
        assert evidence.vlm_color_fading_judge_verdict_audit_only == "confirm"
        assert evidence.vlm_color_fading_automated_grade_excluded is True
        assert evidence.needs_human_review is True
        assert (
            "color_fading_unconditional_human_review"
            in evidence.human_review_reason_codes
        )

    def test_build_defect_evidence_preserves_complete_fusion_metadata(self):
        evidence = build_defect_evidence(
            {
                "bbox": [10.0, 20.0, 30.0, 40.0],
                "class_id": 3,
                "class_name": "tear_chip",
                "confidence": 0.82,
                "pre_fusion_confidence": 0.72,
                "post_fusion_confidence": 0.82,
                "consensus_group_id": "front_flat:tear_chip:stable",
                "proposal_sources": ["rfdetr:tear_chip_v1", "yolo"],
                "proposal_source_count": 2,
                "fused_group_size": 2,
                "fused_member_sources": ["yolo", "rfdetr:tear_chip_v1"],
                "fused_member_confidences": [0.72, 0.68],
                "fused_member_classes": ["tear_chip", "tear_chip"],
                "fused_member_detection_ids": ["yolo-1", "rfdetr-1"],
                "independent_corroboration": True,
            },
            ViewSlot.FRONT_FLAT,
            1000,
            1500,
        )

        assert evidence.pre_fusion_confidence == 0.72
        assert evidence.post_fusion_confidence == 0.82
        assert evidence.fused_member_sources == ["yolo", "rfdetr:tear_chip_v1"]
        assert evidence.fused_member_confidences == [0.72, 0.68]
        assert evidence.fused_member_classes == ["tear_chip", "tear_chip"]
        assert evidence.fused_member_detection_ids == ["yolo-1", "rfdetr-1"]
        assert evidence.independent_corroboration is True

    def test_premium_grade_result_serializes_page_quality(self):
        result = PremiumGradeResult(
            comic_id="c3",
            current_grade="9.0",
            potential_grade="9.2",
            page_quality="white",
        )
        d = result.model_dump()
        assert d["page_quality"] == "white"

    def test_vlm_assessment_no_page_quality_field(self):
        """VLMAssessment should NOT have page_quality (moved to top-level)."""
        fields = VLMAssessment.model_fields
        assert "page_quality" not in fields

    def test_vlm_assessment_construction(self):
        vlm = VLMAssessment(
            overall_impression="Very Fine condition",
            grade_modifier=0.2,
            missed_defects=["foxing"],
            grade_confidence=0.85,
        )
        assert vlm.overall_impression == "Very Fine condition"
        assert vlm.grade_modifier == 0.2

    def test_holistic_grade_experiment_snaps_and_caps_confidence(self):
        current, potential, confidence = _apply_holistic_grade_experiment(
            current_grade="8.5",
            potential_grade="8.5",
            grade_confidence=0.82,
            vlm_assessment=VLMAssessment(
                grade_modifier=0.4,
                grade_confidence=0.95,
            ),
        )

        assert current == "9.0"
        assert potential == "9.0"
        assert confidence == 0.82

        current, potential, confidence = _apply_holistic_grade_experiment(
            current_grade="8.5",
            potential_grade="9.2",
            grade_confidence=0.82,
            vlm_assessment=VLMAssessment(
                grade_modifier=0.35,
                grade_confidence=0.61,
            ),
        )

        assert current == "9.0"
        assert potential == "9.2"
        assert confidence == 0.61

    def test_session_readiness(self):
        status = PremiumSessionStatus(
            comic_id="c1",
            views=[
                ViewUploadStatus(view=ViewSlot.FRONT_FLAT, uploaded=True),
                ViewUploadStatus(view=ViewSlot.BACK_FLAT, uploaded=True),
            ],
        )
        assert status.ready_to_grade is True

    def test_session_not_ready_missing_required(self):
        status = PremiumSessionStatus(
            comic_id="c1",
            views=[
                ViewUploadStatus(view=ViewSlot.FRONT_FLAT, uploaded=True),
                # back_flat missing
            ],
        )
        assert status.ready_to_grade is False

    def test_defect_count_auto_sync(self):
        ev1 = _make_evidence("spine_stress")
        ev2 = _make_evidence("corner_wear", class_id=1)
        result = PremiumGradeResult(
            comic_id="c4",
            current_grade="7.0",
            potential_grade="7.5",
            defects=[ev1, ev2],
        )
        assert result.defect_count == 2


class TestMetadataEditsLedger:
    """Tracked-edit metadata ledger for premium session identity/slab_metadata."""

    def test_identity_source_accepts_cover_ocr(self):
        assert IdentitySource("cover_ocr") == IdentitySource.COVER_OCR
        identity = ComicIssueIdentity(series_name="Action Comics", source="cover_ocr")
        assert identity.source == IdentitySource.COVER_OCR

    def test_edit_of_ocr_sourced_field_preserves_original_value_and_source(self):
        svc = PremiumPipelineService()
        comic_id = "metadata-edits-basic"
        session = svc.get_or_create_session(comic_id)
        session["identity"] = {
            "series_name": "Actoin Comics",
            "issue_number": "1",
            "source": "cover_ocr",
        }

        svc.set_submission_identity(
            comic_id, series_name="Action Comics", source="user_submitted"
        )

        edits = session["metadata_edits"]
        assert len(edits) == 1
        assert edits[0]["field"] == "identity.series_name"
        assert edits[0]["original_value"] == "Actoin Comics"
        assert edits[0]["original_source"] == "cover_ocr"
        assert edits[0]["new_value"] == "Action Comics"
        assert edits[0]["edited_by"] == "user"
        assert session["identity"]["series_name"] == "Action Comics"
        # source itself moves to user_submitted once the user edits the identity
        assert session["identity"]["source"] == "user_submitted"

    def test_second_edit_of_same_field_appends_both_entries_retained(self):
        svc = PremiumPipelineService()
        comic_id = "metadata-edits-second-edit"
        session = svc.get_or_create_session(comic_id)
        session["identity"] = {"series_name": "Old Name", "source": "cover_ocr"}

        svc.set_submission_identity(comic_id, series_name="New Name", source="user_submitted")
        svc.set_submission_identity(comic_id, series_name="Newer Name", source="user_submitted")

        edits = session["metadata_edits"]
        assert len(edits) == 2
        assert edits[0]["original_value"] == "Old Name"
        assert edits[0]["new_value"] == "New Name"
        assert edits[1]["original_value"] == "New Name"
        assert edits[1]["original_source"] == "user_submitted"
        assert edits[1]["new_value"] == "Newer Name"
        assert session["identity"]["series_name"] == "Newer Name"

    def test_unchanged_value_write_adds_no_entry(self):
        svc = PremiumPipelineService()
        comic_id = "metadata-edits-noop"
        session = svc.get_or_create_session(comic_id)
        session["identity"] = {"series_name": "Same Name", "source": "user_submitted"}

        svc.set_submission_identity(comic_id, series_name="Same Name", source="user_submitted")

        assert session.get("metadata_edits", []) == []

    def test_record_metadata_edit_supports_slab_metadata_fields(self):
        svc = PremiumPipelineService()
        comic_id = "metadata-edits-slab"
        session = svc.get_or_create_session(comic_id)
        session["slab_metadata"] = {"cert_no": "1234567890", "metadata_source": "label_ocr"}

        edit = svc.record_metadata_edit(session, "slab_metadata.cert_no", "0987654321")

        assert isinstance(edit, MetadataFieldEdit)
        assert edit.field == "slab_metadata.cert_no"
        assert edit.original_value == "1234567890"
        assert edit.original_source == "label_ocr"
        assert edit.new_value == "0987654321"
        assert session["slab_metadata"]["cert_no"] == "0987654321"
        assert session["metadata_edits"][0]["field"] == "slab_metadata.cert_no"

    def test_record_metadata_edit_rejects_unsupported_top_level_field(self):
        svc = PremiumPipelineService()
        session = svc.get_or_create_session("metadata-edits-bad-field")
        with pytest.raises(ValueError):
            svc.record_metadata_edit(session, "notes", "hello")

    def test_metadata_edits_ledger_serializes_through_session_status(self):
        svc = PremiumPipelineService()
        comic_id = "metadata-edits-session-status"
        session = svc.get_or_create_session(comic_id)
        session["identity"] = {"series_name": "Old Name", "source": "cover_ocr"}

        svc.set_submission_identity(comic_id, series_name="New Name", source="user_submitted")
        status = svc.get_session_status(comic_id)

        assert len(status.metadata_edits) == 1
        edit = status.metadata_edits[0]
        assert edit.field == "identity.series_name"
        assert edit.original_value == "Old Name"
        assert edit.original_source == "cover_ocr"
        assert edit.new_value == "New Name"

        dumped = status.model_dump()
        assert dumped["metadata_edits"][0]["field"] == "identity.series_name"
        assert dumped["metadata_edits"][0]["new_value"] == "New Name"

    def test_metadata_edits_ledger_serializes_through_grade_result_export(self):
        result = PremiumGradeResult(
            comic_id="metadata-edits-export",
            current_grade="8.0",
            potential_grade="8.5",
            identity=ComicIssueIdentity(series_name="New Name", source="user_submitted"),
            metadata_edits=[
                MetadataFieldEdit(
                    field="identity.series_name",
                    original_value="Old Name",
                    original_source="cover_ocr",
                    new_value="New Name",
                    edited_by="user",
                )
            ],
        )

        from app.core.premium_read_model import project_premium_payload

        projected = project_premium_payload(result)
        assert projected["metadata"]["metadata_edits"][0]["field"] == "identity.series_name"
        assert projected["metadata"]["metadata_edits"][0]["original_value"] == "Old Name"
        assert projected["metadata"]["metadata_edits"][0]["new_value"] == "New Name"

        # Round-trips through the persisted-dict coercion path too (audit import /
        # stored payload shape), same as identity/slab_metadata.
        projected_from_dict = project_premium_payload(result.model_dump())
        assert (
            projected_from_dict["metadata"]["metadata_edits"][0]["field"]
            == "identity.series_name"
        )


class TestPremiumUploadRetention:

    def test_adaptive_detector_dimensions_preserve_aspect_without_upscaling(self):
        assert adaptive_detector_dimensions(
            3000,
            4000,
            target_long_side=2400,
            max_pixels=6_000_000,
        ) == (1800, 2400, 0.6)
        assert adaptive_detector_dimensions(
            900,
            1200,
            target_long_side=2400,
            max_pixels=6_000_000,
        ) == (900, 1200, 1.0)
        assert estimate_sahi_slices(1800, 2400) == 30

    @pytest.mark.asyncio
    async def test_upload_view_retains_native_image_alongside_working_copy(
        self,
        tmp_path,
        monkeypatch,
    ):
        import io
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setattr(premium_pipeline_module, "UPLOAD_DIR", tmp_path)
        monkeypatch.setenv("PREMIUM_DETECTOR_TARGET_LONG_SIDE", "2400")
        monkeypatch.setenv("PREMIUM_DETECTOR_MAX_PIXELS", "6000000")

        buf = io.BytesIO()
        Image.new("RGB", (1600, 2400), (128, 128, 128)).save(buf, format="PNG")

        svc = PremiumPipelineService()
        status = await svc.upload_view(
            comic_id="native-retention",
            view=ViewSlot.FRONT_FLAT,
            file_bytes=buf.getvalue(),
            filename="front.png",
        )

        session_view = svc.get_or_create_session("native-retention")["views"]["front_flat"]
        native_path = Path(session_view["native_path"])
        working_path = Path(session_view["path"])
        detector_path = Path(session_view["detector_path"])

        assert status.width == 800
        assert status.height == 1200
        assert status.native_width == 1600
        assert status.native_height == 2400
        assert status.resized_from_native is True
        assert native_path.exists()
        assert working_path.exists()
        assert detector_path == native_path
        assert session_view["detector_resolution_mode"] == "native"
        assert session_view["detector_width"] == 1600
        assert session_view["detector_height"] == 2400
        assert session_view["estimated_sahi_slices"] == 24
        with Image.open(native_path) as native_img:
            assert native_img.size == (1600, 2400)
        with Image.open(working_path) as working_img:
            assert working_img.size == (800, 1200)

    @pytest.mark.asyncio
    async def test_upload_view_persists_exif_transposed_native_image(
        self,
        tmp_path,
        monkeypatch,
    ):
        import io
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setattr(premium_pipeline_module, "UPLOAD_DIR", tmp_path)

        source = Image.new("RGB", (2400, 1600), (128, 128, 128))
        exif = source.getexif()
        exif[274] = 6
        buf = io.BytesIO()
        source.save(buf, format="JPEG", exif=exif.tobytes())

        svc = PremiumPipelineService()
        status = await svc.upload_view(
            comic_id="exif-native-retention",
            view=ViewSlot.FRONT_FLAT,
            file_bytes=buf.getvalue(),
            filename="front.jpg",
        )

        session_view = svc.get_or_create_session("exif-native-retention")["views"]["front_flat"]
        native_path = Path(session_view["native_path"])
        working_path = Path(session_view["path"])

        assert status.native_width == 1600
        assert status.native_height == 2400
        assert status.width == 800
        assert status.height == 1200
        with Image.open(native_path) as native_img:
            assert native_img.size == (1600, 2400)
            assert native_img.getexif().get(274) in (None, 1)
        with Image.open(working_path) as working_img:
            assert working_img.size == (800, 1200)

    @pytest.mark.asyncio
    async def test_upload_view_removes_old_native_file_when_extension_changes(
        self,
        tmp_path,
        monkeypatch,
    ):
        import io
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setattr(premium_pipeline_module, "UPLOAD_DIR", tmp_path)
        svc = PremiumPipelineService()

        first = io.BytesIO()
        Image.new("RGB", (1600, 2400), (128, 128, 128)).save(first, format="JPEG")
        await svc.upload_view(
            comic_id="native-reupload-cleanup",
            view=ViewSlot.FRONT_FLAT,
            file_bytes=first.getvalue(),
            filename="front.jpg",
        )
        first_native = Path(
            svc.get_or_create_session("native-reupload-cleanup")["views"]["front_flat"][
                "native_path"
            ]
        )
        assert first_native.exists()

        second = io.BytesIO()
        Image.new("RGB", (1600, 2400), (140, 140, 140)).save(second, format="PNG")
        await svc.upload_view(
            comic_id="native-reupload-cleanup",
            view=ViewSlot.FRONT_FLAT,
            file_bytes=second.getvalue(),
            filename="front.png",
        )
        second_native = Path(
            svc.get_or_create_session("native-reupload-cleanup")["views"]["front_flat"][
                "native_path"
            ]
        )

        assert second_native.exists()
        assert second_native.suffix == ".png"
        assert not first_native.exists()


# ===================================================================
# 2. Heuristic Page Quality Tests
# ===================================================================

class TestHeuristicPageQuality:

    def test_white_paper(self):
        img = _make_solid_image(240, 238, 236)
        assert heuristic_page_quality(img) == "white"

    def test_off_white_paper(self):
        img = _make_solid_image(225, 218, 205)
        assert heuristic_page_quality(img) == "off-white"

    def test_cream_paper(self):
        img = _make_solid_image(215, 200, 170)
        assert heuristic_page_quality(img) == "cream"

    def test_tan_paper(self):
        img = _make_solid_image(175, 155, 120)
        assert heuristic_page_quality(img) == "tan"

    def test_brown_paper(self):
        img = _make_solid_image(110, 90, 55)
        assert heuristic_page_quality(img) == "brown"

    def test_center_crop_avoids_edges(self):
        """Heuristic should sample the center, ignoring edge colors."""
        # Image with brown edges but white center
        arr = np.full((400, 300, 3), [100, 80, 50], dtype=np.uint8)  # brown
        # Center region (where heuristic samples)
        margin_x = int(300 * 0.20)  # 60
        margin_y = int(400 * 0.15)  # 60
        arr[margin_y:400 - margin_y, margin_x:300 - margin_x] = [240, 238, 236]  # white center
        img = Image.fromarray(arr, mode="RGB")
        assert heuristic_page_quality(img) == "white"

    def test_small_image_still_works(self):
        """Even a tiny image should not crash."""
        img = _make_solid_image(200, 190, 175, w=50, h=50)
        result = heuristic_page_quality(img)
        assert result in {"white", "off-white", "cream", "tan", "brown"}


# ===================================================================
# 3. classify_severity Tests (16 classes)
# ===================================================================

class TestClassifySeverity:

    def test_color_break_bumps_severity(self):
        geo = GeometryMetrics(area_pct=0.5)
        sev = classify_severity("spine_stress", geo, color_break=True)
        assert sev == SeverityLevel.MAJOR

    def test_spine_issue_small_area_is_moderate(self):
        geo = GeometryMetrics(area_pct=0.1)
        sev = classify_severity("spine_issue", geo)
        assert sev == SeverityLevel.MODERATE

    def test_tape_always_at_least_moderate(self):
        geo = GeometryMetrics(area_pct=0.01)
        sev = classify_severity("tape", geo)
        assert sev == SeverityLevel.MODERATE

    def test_tape_large_is_severe(self):
        geo = GeometryMetrics(area_pct=3.0)
        sev = classify_severity("tape", geo)
        assert sev == SeverityLevel.SEVERE

    def test_staple_detached_moderate(self):
        geo = GeometryMetrics(area_pct=0.1)
        sev = classify_severity("staple_detached", geo)
        assert sev == SeverityLevel.MODERATE

    def test_water_damage_moderate(self):
        geo = GeometryMetrics(area_pct=0.5)
        sev = classify_severity("water_damage", geo)
        assert sev == SeverityLevel.MODERATE

    def test_detached_cover_severe(self):
        geo = GeometryMetrics(area_pct=2.0)
        sev = classify_severity("detached_cover", geo)
        assert sev == SeverityLevel.SEVERE

    def test_generic_negligible(self):
        geo = GeometryMetrics(area_pct=0.01)
        sev = classify_severity("surface_wear", geo)
        assert sev == SeverityLevel.NEGLIGIBLE

    def test_generic_severe(self):
        geo = GeometryMetrics(area_pct=6.0)
        sev = classify_severity("corner_wear", geo)
        assert sev == SeverityLevel.SEVERE

    def test_all_16_classes_have_valid_severity(self):
        """Every class in the taxonomy should return a valid severity."""
        geo = GeometryMetrics(area_pct=0.5)
        for cls in YOLO_CLASS_NAMES:
            sev = classify_severity(cls, geo)
            assert isinstance(sev, SeverityLevel), f"{cls} returned non-SeverityLevel"

    # ------------------------------------------------------------------
    # crease_bend-specific: aspect-ratio-aware severity
    # ------------------------------------------------------------------

    def test_crease_bend_linear_small_area_is_moderate(self):
        """A narrow linear crease (high aspect ratio, small area) should be at
        least MODERATE — not MINOR — because it runs visibly across the cover.
        This is the primary source of heuristic=MINOR vs VLM=MAJOR disagreement."""
        # aspect_ratio=8 (linear), area_pct=0.12 → MODERATE under new bands
        geo = GeometryMetrics(area_pct=0.12, aspect_ratio=8.0)
        sev = classify_severity("crease_bend", geo)
        assert sev == SeverityLevel.MODERATE

    def test_crease_bend_compact_small_area_is_minor(self):
        """A compact fold (low aspect ratio, small area) stays MINOR because it
        is spatially contained and less visually prominent."""
        # aspect_ratio=1.5 (compact), area_pct=0.12 → MINOR under compact bands
        geo = GeometryMetrics(area_pct=0.12, aspect_ratio=1.5)
        sev = classify_severity("crease_bend", geo)
        assert sev == SeverityLevel.MINOR

    def test_crease_bend_color_break_is_major(self):
        """Color break always takes the early return path → at least MODERATE."""
        geo = GeometryMetrics(area_pct=0.3, aspect_ratio=6.0)
        sev = classify_severity("crease_bend", geo, color_break=True)
        assert sev in (SeverityLevel.MODERATE, SeverityLevel.MAJOR, SeverityLevel.SEVERE)

    def test_crease_bend_linear_large_area_is_severe(self):
        """A large-area linear crease → SEVERE."""
        geo = GeometryMetrics(area_pct=3.0, aspect_ratio=5.0)
        sev = classify_severity("crease_bend", geo)
        assert sev == SeverityLevel.SEVERE

    def test_crease_bend_compact_large_area_is_severe(self):
        """A large compact fold also → SEVERE."""
        geo = GeometryMetrics(area_pct=4.0, aspect_ratio=1.2)
        sev = classify_severity("crease_bend", geo)
        assert sev == SeverityLevel.SEVERE

    def test_crease_bend_linear_negligible_area_is_negligible_or_minor(self):
        """A linear crease with extremely small area is NEGLIGIBLE or MINOR."""
        geo = GeometryMetrics(area_pct=0.005, aspect_ratio=6.0)
        sev = classify_severity("crease_bend", geo)
        assert sev in (SeverityLevel.NEGLIGIBLE, SeverityLevel.MINOR)


# ===================================================================
# 4. Same-View and Cross-View Deduplication Tests
# ===================================================================

class TestSameViewDedup:

    def test_same_view_structural_duplicate_keeps_judged_notes(self):
        detector_only = _make_evidence(
            "spine_stress",
            view=ViewSlot.FRONT_FLAT,
            bbox=[100, 100, 50, 50],
            confidence=0.90,
        )
        detector_only.consensus_count = 1
        detector_only.consensus_sources = ["detector"]
        judged = _make_evidence(
            "spine_stress",
            view=ViewSlot.FRONT_FLAT,
            bbox=[108, 104, 50, 50],
            confidence=0.62,
        )
        judged.consensus_count = 2
        judged.consensus_sources = ["detector", "vlm"]
        judged.vlm_judge_attempted = True
        judged.vlm_verdict = "confirm"
        judged.vlm_description = "VLM confirmed the spine tick."
        judged.vlm_visual_evidence = "short color-breaking line at the spine"
        judged.vlm_review_reasons = ["localized-spine-tick"]

        result = deduplicate_same_view([detector_only, judged])
        kept = [d for d in result if not d.is_duplicate]
        duplicates = [d for d in result if d.is_duplicate]

        assert kept == [judged]
        assert duplicates == [detector_only]
        assert kept[0].vlm_description == "VLM confirmed the spine tick."
        assert kept[0].vlm_visual_evidence == "short color-breaking line at the spine"
        assert kept[0].vlm_review_reasons == ["localized-spine-tick"]

    def test_same_view_cross_family_overlap_is_not_deduped(self):
        spine = _make_evidence(
            "spine_stress",
            view=ViewSlot.FRONT_FLAT,
            bbox=[100, 100, 50, 50],
            confidence=0.80,
        )
        tear = _make_evidence(
            "tear_chip",
            class_id=3,
            view=ViewSlot.FRONT_FLAT,
            bbox=[102, 102, 48, 48],
            confidence=0.78,
        )

        result = deduplicate_same_view([spine, tear])

        assert [d.is_duplicate for d in result] == [False, False]

    def test_same_view_adjacent_structural_defects_are_not_deduped(self):
        left = _make_evidence(
            "corner_wear",
            class_id=1,
            view=ViewSlot.FRONT_FLAT,
            bbox=[100, 100, 20, 20],
            confidence=0.80,
        )
        right = _make_evidence(
            "corner_wear",
            class_id=1,
            view=ViewSlot.FRONT_FLAT,
            bbox=[118, 100, 20, 20],
            confidence=0.78,
        )

        result = deduplicate_same_view([left, right])

        assert [d.is_duplicate for d in result] == [False, False]


class TestCrossViewDedup:

    def test_same_defect_two_views_deduped(self):
        d1 = _make_evidence(
            "spine_stress", view=ViewSlot.FRONT_FLAT,
            confidence=0.9, normalized_center=[0.05, 0.5],
        )
        d2 = _make_evidence(
            "spine_stress", view=ViewSlot.FRONT_ANGLED,
            confidence=0.7, normalized_center=[0.05, 0.52],
        )
        result = deduplicate_cross_view([d1, d2])
        dupes = [d for d in result if d.is_duplicate]
        assert len(dupes) == 1
        assert dupes[0].confidence == 0.7  # lower-conf flagged

    def test_different_types_not_deduped(self):
        d1 = _make_evidence(
            "spine_stress", view=ViewSlot.FRONT_FLAT,
            normalized_center=[0.5, 0.5],
        )
        d2 = _make_evidence(
            "corner_wear", class_id=1, view=ViewSlot.FRONT_ANGLED,
            normalized_center=[0.5, 0.5],
        )
        result = deduplicate_cross_view([d1, d2])
        dupes = [d for d in result if d.is_duplicate]
        assert len(dupes) == 0

    def test_same_view_not_deduped(self):
        d1 = _make_evidence("spine_stress", view=ViewSlot.FRONT_FLAT,
                            confidence=0.9, normalized_center=[0.5, 0.5])
        d2 = _make_evidence("spine_stress", view=ViewSlot.FRONT_FLAT,
                            confidence=0.7, normalized_center=[0.5, 0.5])
        result = deduplicate_cross_view([d1, d2])
        dupes = [d for d in result if d.is_duplicate]
        assert len(dupes) == 0  # same view → NMS territory, not dedup

    def test_non_complementary_views_not_deduped(self):
        d1 = _make_evidence("spine_stress", view=ViewSlot.FRONT_FLAT,
                            normalized_center=[0.5, 0.5])
        d2 = _make_evidence("spine_stress", view=ViewSlot.BACK_FLAT,
                            normalized_center=[0.5, 0.5])
        result = deduplicate_cross_view([d1, d2])
        dupes = [d for d in result if d.is_duplicate]
        assert len(dupes) == 0  # front and back are NOT complementary

    def test_review_candidate_cannot_suppress_accepted_twin(self):
        accepted = _make_evidence(
            "spine_stress",
            view=ViewSlot.FRONT_FLAT,
            confidence=0.52,
            severity=SeverityLevel.MINOR,
            normalized_center=[0.08, 0.48],
        )
        accepted.consensus_count = 2
        accepted.consensus_sources = ["detector", "vlm"]
        review_only = _make_evidence(
            "spine_stress",
            view=ViewSlot.FRONT_ANGLED,
            confidence=0.97,
            severity=SeverityLevel.MAJOR,
            normalized_center=[0.09, 0.50],
        )
        review_only.consensus_count = 1
        review_only.consensus_sources = ["detector"]

        result = deduplicate_cross_view([accepted, review_only])

        assert result[0].is_duplicate is False
        assert result[0].severity == SeverityLevel.MINOR
        assert result[1].is_duplicate is True
        assert result[1].primary_view == ViewSlot.FRONT_FLAT

    def test_confirmed_cross_view_twin_retains_worst_confirmed_severity(self):
        flat = _make_evidence(
            "spine_stress",
            view=ViewSlot.FRONT_FLAT,
            confidence=0.82,
            severity=SeverityLevel.MINOR,
            normalized_center=[0.08, 0.48],
        )
        flat.consensus_count = 2
        flat.consensus_sources = ["detector", "vlm"]
        angled = _make_evidence(
            "spine_stress",
            view=ViewSlot.FRONT_ANGLED,
            confidence=0.72,
            severity=SeverityLevel.MAJOR,
            normalized_center=[0.09, 0.50],
        )
        angled.consensus_count = 2
        angled.consensus_sources = ["detector", "vlm"]

        result = deduplicate_cross_view([flat, angled])

        assert result[0].is_duplicate is False
        assert result[0].severity == SeverityLevel.MAJOR
        assert result[1].is_duplicate is True
        assert result[1].primary_view == ViewSlot.FRONT_FLAT

    def test_off_center_flat_angled_pair_dedupes_with_axis_tolerance(self):
        flat = _make_evidence(
            "spine_stress",
            view=ViewSlot.FRONT_FLAT,
            confidence=0.85,
            normalized_center=[0.20, 0.50],
        )
        angled = _make_evidence(
            "spine_stress",
            view=ViewSlot.FRONT_ANGLED,
            confidence=0.75,
            normalized_center=[0.31, 0.51],
        )

        result = deduplicate_cross_view([flat, angled])

        assert len([d for d in result if d.is_duplicate]) == 1
        assert angled.is_duplicate is True

    def test_nearby_different_size_defects_do_not_cross_view_dedupe(self):
        small = _make_evidence(
            "corner_wear",
            class_id=1,
            view=ViewSlot.FRONT_FLAT,
            bbox=[100, 100, 20, 20],
            area_pct=0.05,
            normalized_center=[0.20, 0.50],
        )
        large = _make_evidence(
            "corner_wear",
            class_id=1,
            view=ViewSlot.FRONT_ANGLED,
            bbox=[95, 95, 200, 200],
            area_pct=1.00,
            normalized_center=[0.25, 0.52],
        )

        result = deduplicate_cross_view([small, large])

        assert [d.is_duplicate for d in result] == [False, False]

    def test_centerfold_staple_defect_can_dedupe_against_flat_cover(self):
        flat = _make_evidence(
            "staple_issue",
            class_id=15,
            view=ViewSlot.FRONT_FLAT,
            confidence=0.88,
            normalized_center=[0.08, 0.50],
        )
        centerfold = _make_evidence(
            "staple_issue",
            class_id=15,
            view=ViewSlot.CENTERFOLD,
            confidence=0.76,
            normalized_center=[0.08, 0.51],
        )

        result = deduplicate_cross_view([flat, centerfold])

        assert result[0].is_duplicate is False
        assert result[1].is_duplicate is True
        assert result[1].primary_view == ViewSlot.FRONT_FLAT

    def test_centerfold_diffuse_defect_does_not_dedupe_against_flat_cover(self):
        flat = _make_evidence(
            "stain",
            class_id=4,
            view=ViewSlot.FRONT_FLAT,
            confidence=0.88,
            normalized_center=[0.50, 0.50],
        )
        centerfold = _make_evidence(
            "stain",
            class_id=4,
            view=ViewSlot.CENTERFOLD,
            confidence=0.76,
            normalized_center=[0.50, 0.51],
        )

        result = deduplicate_cross_view([flat, centerfold])

        assert [d.is_duplicate for d in result] == [False, False]


class TestCleanDiffFusionPrep:

    def test_v3_clean_diff_bbox_scales_to_active_image_space(self):
        prepared = _prepare_clean_diff_detections_for_fusion(
            [
                {
                    "bbox": [120.0, 240.0, 300.0, 420.0],
                    "label": "stain",
                    "confidence": 0.91,
                    "source": "clean_diff",
                }
            ],
            view_slot=ViewSlot.FRONT_FLAT,
            img_w=800,
            img_h=1200,
        )

        assert prepared[0]["bbox"] == pytest.approx([80.0, 160.0, 200.0, 280.0])
        assert prepared[0]["view"] == "front_flat"
        assert prepared[0]["img_w"] == 800
        assert prepared[0]["img_h"] == 1200
        assert prepared[0]["bbox_space"] == "image_xyxy"
        assert "source_bbox_space" not in prepared[0]

    def test_image_space_clean_diff_bbox_is_not_rescaled(self):
        prepared = _prepare_clean_diff_detections_for_fusion(
            [
                {
                    "bbox": [80.0, 160.0, 200.0, 280.0],
                    "bbox_space": "image_xyxy",
                    "label": "stain",
                    "confidence": 0.91,
                    "source": "clean_diff",
                }
            ],
            view_slot=ViewSlot.FRONT_FLAT,
            img_w=800,
            img_h=1200,
        )

        assert prepared[0]["bbox"] == [80.0, 160.0, 200.0, 280.0]
        assert "source_bbox" not in prepared[0]


# ===================================================================
# 5. Pressing Likelihood Tests
# ===================================================================

class TestPressingLikelihood:

    def test_no_defects_not_recommended(self):
        result = score_pressing_likelihood([])
        assert result.recommendation == PressingRecommendation.NOT_RECOMMENDED

    def test_all_pressable_recommended(self):
        defects = [
            _make_evidence("spine_stress", severity=SeverityLevel.MAJOR),
            _make_evidence("crease_bend", class_id=2, severity=SeverityLevel.MODERATE),
        ]
        result = score_pressing_likelihood(defects)
        assert result.recommendation == PressingRecommendation.RECOMMENDED
        assert len(result.pressable_defects) == 2

    def test_tape_is_non_pressable(self):
        defects = [_make_evidence("tape", class_id=8, severity=SeverityLevel.MODERATE)]
        result = score_pressing_likelihood(defects)
        assert len(result.non_pressable_defects) == 1

    def test_color_break_makes_pressable_non_pressable(self):
        defects = [
            _make_evidence(
                "spine_stress", severity=SeverityLevel.MAJOR,
                color_break=True,
            ),
        ]
        result = score_pressing_likelihood(defects)
        assert len(result.non_pressable_defects) == 1

    def test_duplicates_excluded(self):
        d1 = _make_evidence("spine_stress", severity=SeverityLevel.MAJOR)
        d2 = _make_evidence("spine_stress", severity=SeverityLevel.MINOR)
        d2.is_duplicate = True
        result = score_pressing_likelihood([d1, d2])
        # Only d1 counted
        assert len(result.pressable_defects) == 1


# ===================================================================
# 6. DefectEvidence → Defect Adapter Tests
# ===================================================================

@pytest.mark.filterwarnings("ignore::DeprecationWarning")
class TestDefectAdapter:
    """Tests for the deprecated _defect_evidence_to_defect() adapter."""

    def test_pressable_defect_maps_correctly(self):
        ev = _make_evidence("spine_stress", severity=SeverityLevel.MODERATE)
        defect = _defect_evidence_to_defect(ev)
        assert defect.type == "spine_stress"
        assert defect.severity == "moderate"
        assert defect.pressability == "high"
        assert defect.fix_method_category == "standard_dry_press"

    def test_non_pressable_defect_maps_correctly(self):
        ev = _make_evidence("tape", class_id=8, severity=SeverityLevel.MODERATE)
        defect = _defect_evidence_to_defect(ev)
        assert defect.type == "tape"
        assert defect.pressability == "none"
        assert defect.fix_method_category == "none"

    def test_color_break_overrides_pressability(self):
        ev = _make_evidence(
            "crease_bend", class_id=2,
            severity=SeverityLevel.MAJOR, color_break=True,
        )
        defect = _defect_evidence_to_defect(ev)
        assert defect.pressability == "none"  # color break → not pressable

    def test_severity_mapping(self):
        from app.services.premium_pipeline import _SEVERITY_ENUM_TO_STR
        assert _SEVERITY_ENUM_TO_STR[SeverityLevel.NEGLIGIBLE] == "minor"
        assert _SEVERITY_ENUM_TO_STR[SeverityLevel.MINOR] == "minor"
        assert _SEVERITY_ENUM_TO_STR[SeverityLevel.MODERATE] == "moderate"
        assert _SEVERITY_ENUM_TO_STR[SeverityLevel.MAJOR] == "major"
        assert _SEVERITY_ENUM_TO_STR[SeverityLevel.SEVERE] == "severe"


# ===================================================================
# 7. Grade Computation Tests
# ===================================================================

class TestGradeComputation:
    """Grade computation now uses CIL pipeline (GradeResult object).

    Dimension keys changed from legacy names to CIL names:
      structural → structural_integrity
      surface → surface_integrity
      edges → edge_integrity
      staples → derived.staple_condition
    """

    def test_tape_triggers_cgc_cap(self):
        svc = PremiumPipelineService()
        defects = [
            _make_evidence("tape", class_id=8, severity=SeverityLevel.MODERATE),
        ]
        grade_result = svc._compute_grades(defects, page_quality=None, view_dims=None)
        current_num = float(grade_result.current_grade_str)
        assert current_num <= 6.0, f"Tape should cap at 6.0, got {current_num}"

    def test_no_defects_gives_high_grade(self):
        svc = PremiumPipelineService()
        grade_result = svc._compute_grades([], page_quality=None, view_dims=None)
        assert float(grade_result.current_grade_str) >= 9.0

    def test_dimension_scores_populated(self):
        svc = PremiumPipelineService()
        defects = [
            _make_evidence("spine_stress", severity=SeverityLevel.MAJOR),
            _make_evidence("stain", class_id=4, severity=SeverityLevel.MODERATE),
        ]
        grade_result = svc._compute_grades(defects, page_quality=None, view_dims=None)
        dim_scores = grade_result.dimension_scores
        # spine_stress → structural_integrity + derived.spine_integrity
        assert "structural_integrity" in dim_scores
        assert dim_scores["structural_integrity"] > 0
        # stain → surface_contamination (not surface_integrity in CIL)
        assert "surface_contamination" in dim_scores
        assert dim_scores["surface_contamination"] > 0

    def test_staple_dimension(self):
        svc = PremiumPipelineService()
        defects = [
            _make_evidence("staple_detached", class_id=10, severity=SeverityLevel.MAJOR),
        ]
        grade_result = svc._compute_grades(defects, page_quality=None, view_dims=None)
        dim_scores = grade_result.dimension_scores
        # Staple condition is a derived dimension in CIL
        assert "derived.staple_condition" in dim_scores
        assert dim_scores["derived.staple_condition"] > 0

    def test_grade_result_has_confidence(self):
        """CIL returns confidence_score and grade_range on GradeResult."""
        svc = PremiumPipelineService()
        grade_result = svc._compute_grades([], page_quality=None, view_dims=None)
        assert hasattr(grade_result, "confidence_score")
        assert 0.0 <= grade_result.confidence_score <= 1.0
        assert hasattr(grade_result, "grade_range")
        assert len(grade_result.grade_range) == 2


# ===================================================================
# 8. YOLO Class Names Tests
# ===================================================================

class TestYOLOClassNames:

    def test_16_classes(self):
        assert len(YOLO_CLASS_NAMES) == 16

    def test_original_8_present(self):
        for cls in [
            "spine_stress", "corner_wear", "crease_bend", "tear_chip",
            "stain", "foxing", "surface_wear", "writing_marking",
        ]:
            assert cls in YOLO_CLASS_NAMES

    def test_expanded_8_present(self):
        for cls in [
            "tape", "spine_issue", "staple_detached", "detached_cover",
            "missing_piece", "water_damage", "color_fading", "staple_issue",
        ]:
            assert cls in YOLO_CLASS_NAMES

    def test_pressable_and_non_pressable_cover_all(self):
        """Every class should be in one of the two sets."""
        all_classes = set(YOLO_CLASS_NAMES)
        covered = PRESSABLE_DEFECT_TYPES | NON_PRESSABLE_DEFECT_TYPES
        # Note: surface_wear was ambiguous in scoring — it's in NON_PRESSABLE
        for cls in all_classes:
            assert cls in covered, f"{cls} not in PRESSABLE or NON_PRESSABLE"


# ===================================================================
# 9. Clean Reference Resolution Tests
# ===================================================================

class TestCleanReferenceResolution:

    @pytest.mark.asyncio
    async def test_find_clean_reference_cover_requests_back_side(self, monkeypatch, tmp_path):
        svc = PremiumPipelineService()
        front_reference = tmp_path / "front-clean.jpg"
        front_reference.write_bytes(b"front")
        calls = []

        async def fake_find_clean_cover(self, **kwargs):
            calls.append(kwargs)
            return "/tmp/back-clean.jpg"

        monkeypatch.setattr(
            "app.services.clean_cover_diff_service.CleanCoverDiffService.find_clean_cover",
            fake_find_clean_cover,
        )

        result = await svc._find_clean_reference_cover(
            "back-side-regression",
            {
                "front_clean_reference_path": str(front_reference),
                "identity": {
                    "series_name": "Batman",
                    "issue_number": "142",
                    "publisher": "DC",
                    "year": 1961,
                },
            },
            view_slot=ViewSlot.BACK_FLAT,
        )

        assert result == "/tmp/back-clean.jpg"
        assert calls
        assert calls[0]["side"] == "back"
        assert calls[0]["series_name"] == "Batman"

    @pytest.mark.asyncio
    async def test_find_clean_reference_cover_uses_same_side_explicit_path(self, tmp_path):
        svc = PremiumPipelineService()
        front_reference = tmp_path / "front-clean.jpg"
        back_reference = tmp_path / "back-clean.jpg"
        front_reference.write_bytes(b"front")
        back_reference.write_bytes(b"back")

        front_result = await svc._find_clean_reference_cover(
            "front-explicit",
            {
                "front_clean_reference_path": str(front_reference),
                "back_clean_reference_path": str(back_reference),
            },
            view_slot=ViewSlot.FRONT_FLAT,
        )
        back_result = await svc._find_clean_reference_cover(
            "back-explicit",
            {
                "front_clean_reference_path": str(front_reference),
                "back_clean_reference_path": str(back_reference),
            },
            view_slot=ViewSlot.BACK_FLAT,
        )

        assert front_result == str(front_reference)
        assert back_result == str(back_reference)


class TestStoredReferenceFastPath:
    """WO-2026-07-09-E / WO-2026-07-10-F: defect-diff resolution consults
    ONLY the session-scoped D3 match (session["matched_reference"]) — never
    a store-wide lookup by gcd_issue_id alone, since a reference file that
    mismatched a *different* session's photos can be a legitimate variant
    cover, correct for this one (see _maybe_validate_clean_cover_identity).
    Strict fast-path/byte-identical fallback to the existing
    URL/cache/disk resolution when there's no session match.
    """

    @staticmethod
    def _matched_reference(path: str, side: str = "front", variant: str = "1") -> Dict:
        return {
            "identity": {"gcd_issue_id": 1234},
            "matched_reference": {
                "gcd_issue_id": 1234,
                "side": side,
                "variant": variant,
                "path": path,
                "verdict": "same_issue",
                "confidence": 0.9,
            },
        }

    @pytest.mark.asyncio
    async def test_matched_reference_present_is_used_and_marks_provenance(self, monkeypatch, tmp_path):
        stored_path = tmp_path / "1234" / "front.jpg"
        stored_path.parent.mkdir(parents=True)
        stored_path.write_bytes(b"stored")

        catalog = MagicMock()
        svc = PremiumPipelineService(reference_catalog=catalog)

        async def fail_if_called(**kwargs):
            raise AssertionError("existing resolution should not run when a session match exists")

        monkeypatch.setattr(
            "app.services.clean_cover_diff_service.CleanCoverDiffService.find_clean_cover",
            fail_if_called,
        )

        session = self._matched_reference(str(stored_path))
        result = await svc._find_clean_reference_cover(
            "matched-reference-hit",
            session,
            view_slot=ViewSlot.FRONT_FLAT,
        )

        assert result == str(stored_path)
        assert session["clean_reference_source_by_view"]["front_flat"] == "stored_local_copy"
        # Never a store-wide lookup by issue id alone.
        catalog.get_stored_reference.assert_not_called()
        catalog.list_stored_variants.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_matched_reference_falls_through_to_existing_resolution(self, monkeypatch):
        catalog = MagicMock()
        svc = PremiumPipelineService(reference_catalog=catalog)

        async def fake_find_clean_cover(self, **kwargs):
            return "/tmp/existing-resolution.jpg"

        monkeypatch.setattr(
            "app.services.clean_cover_diff_service.CleanCoverDiffService.find_clean_cover",
            fake_find_clean_cover,
        )

        session = {
            "identity": {
                "gcd_issue_id": 1234,
                "series_name": "Batman",
                "issue_number": "142",
            },
        }
        result = await svc._find_clean_reference_cover(
            "no-matched-reference",
            session,
            view_slot=ViewSlot.FRONT_FLAT,
        )

        assert result == "/tmp/existing-resolution.jpg"
        assert "clean_reference_source_by_view" not in session

    @pytest.mark.asyncio
    async def test_matched_reference_for_a_different_side_falls_through(self, monkeypatch, tmp_path):
        """A front-side session match must never be served for the back
        side (and vice versa)."""
        stored_path = tmp_path / "1234" / "front.jpg"
        stored_path.parent.mkdir(parents=True)
        stored_path.write_bytes(b"stored")

        catalog = MagicMock()
        svc = PremiumPipelineService(reference_catalog=catalog)

        async def fake_find_clean_cover(self, **kwargs):
            return "/tmp/existing-resolution.jpg"

        monkeypatch.setattr(
            "app.services.clean_cover_diff_service.CleanCoverDiffService.find_clean_cover",
            fake_find_clean_cover,
        )

        session = self._matched_reference(str(stored_path), side="front")
        session["identity"]["series_name"] = "Batman"
        session["identity"]["issue_number"] = "142"
        result = await svc._find_clean_reference_cover(
            "matched-reference-wrong-side",
            session,
            view_slot=ViewSlot.BACK_FLAT,
        )

        assert result == "/tmp/existing-resolution.jpg"
        assert "clean_reference_source_by_view" not in session

    @pytest.mark.asyncio
    async def test_matched_reference_path_missing_on_disk_falls_through(self, monkeypatch, tmp_path, caplog):
        missing_path = tmp_path / "does-not-exist.jpg"
        catalog = MagicMock()
        svc = PremiumPipelineService(reference_catalog=catalog)

        async def fake_find_clean_cover(self, **kwargs):
            return "/tmp/existing-resolution.jpg"

        monkeypatch.setattr(
            "app.services.clean_cover_diff_service.CleanCoverDiffService.find_clean_cover",
            fake_find_clean_cover,
        )

        session = self._matched_reference(str(missing_path))
        session["identity"]["series_name"] = "Batman"
        session["identity"]["issue_number"] = "142"
        with caplog.at_level("WARNING", logger="app.services.premium_pipeline"):
            result = await svc._find_clean_reference_cover(
                "matched-reference-path-missing",
                session,
                view_slot=ViewSlot.FRONT_FLAT,
            )

        assert result == "/tmp/existing-resolution.jpg"
        assert "clean_reference_source_by_view" not in session
        assert any("missing on disk" in record.message for record in caplog.records)

    @pytest.mark.asyncio
    async def test_malformed_matched_reference_degrades_to_existing_resolution_with_warning(
        self, monkeypatch, caplog
    ):
        """Defensive: a malformed session["matched_reference"] (e.g. a
        non-path-like "path" value) must never raise out of the fast path."""
        catalog = MagicMock()
        svc = PremiumPipelineService(reference_catalog=catalog)

        async def fake_find_clean_cover(self, **kwargs):
            return "/tmp/existing-resolution.jpg"

        monkeypatch.setattr(
            "app.services.clean_cover_diff_service.CleanCoverDiffService.find_clean_cover",
            fake_find_clean_cover,
        )

        session = {
            "identity": {
                "gcd_issue_id": 1234,
                "series_name": "Batman",
                "issue_number": "142",
            },
            "matched_reference": {"side": "front", "path": object()},
        }
        with caplog.at_level("WARNING", logger="app.services.premium_pipeline"):
            result = await svc._find_clean_reference_cover(
                "matched-reference-malformed",
                session,
                view_slot=ViewSlot.FRONT_FLAT,
            )

        assert result == "/tmp/existing-resolution.jpg"
        assert "clean_reference_source_by_view" not in session
        assert any("Matched reference lookup failed" in record.message for record in caplog.records)

    @pytest.mark.asyncio
    async def test_fast_path_never_queries_the_catalog(self, monkeypatch):
        """WO-2026-07-10-F: the fast path is a pure session-dict read — it
        must never call the catalog, matched or not."""
        catalog = MagicMock()
        svc = PremiumPipelineService(reference_catalog=catalog)

        async def fake_find_clean_cover(self, **kwargs):
            return "/tmp/existing-resolution.jpg"

        monkeypatch.setattr(
            "app.services.clean_cover_diff_service.CleanCoverDiffService.find_clean_cover",
            fake_find_clean_cover,
        )

        session = {"identity": {"series_name": "Batman", "issue_number": "142"}}
        result = await svc._find_clean_reference_cover(
            "no-catalog-touch",
            session,
            view_slot=ViewSlot.FRONT_FLAT,
        )

        assert result == "/tmp/existing-resolution.jpg"
        catalog.get_stored_reference.assert_not_called()
        catalog.list_stored_variants.assert_not_called()
        assert "clean_reference_source_by_view" not in session


# ===================================================================
# 10. Pipeline Integration Tests (mocked I/O)
# ===================================================================

class TestPipelineIntegration:

    @pytest.mark.asyncio
    async def test_centerfold_skips_yolo_gets_page_quality(self):
        """Centerfold view should skip YOLO/M2F but produce page_quality.

        Verifies:
        - YOLO is NOT called for the centerfold image
        - page_quality is populated on the result (via VLM or heuristic)
        - centerfold does not appear in view_evidences
        """
        svc = PremiumPipelineService()

        import tempfile
        import os

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            # Create mock images: white centerfold, gray covers
            for view_name in ["front_flat", "back_flat", "centerfold"]:
                if view_name == "centerfold":
                    img = _make_solid_image(240, 238, 236, w=1200, h=1800)
                else:
                    img = _make_solid_image(128, 128, 128, w=1200, h=1800)
                path = os.path.join(tmpdir, f"{view_name}.jpg")
                img.save(path, "JPEG", quality=95)

            comic_id = "test_centerfold_pipeline"
            session = svc.get_or_create_session(comic_id)
            for view_name in ["front_flat", "back_flat", "centerfold"]:
                session["views"][view_name] = {
                    "path": os.path.join(tmpdir, f"{view_name}.jpg"),
                    "width": 1200,
                    "height": 1800,
                    "filename": f"{view_name}.jpg",
                    "errors": [],
                }

            # Mock detection stages (not what we're testing)
            with patch.object(
                svc, "_run_yolo_proposals", new_callable=AsyncMock
            ) as mock_yolo, \
            patch.object(
                svc, "_run_premium_refinement", new_callable=AsyncMock
            ) as mock_m2f, \
            patch.object(
                svc, "_run_clean_cover_diff", new_callable=AsyncMock
            ) as mock_diff, \
            patch.object(
                svc, "_run_dino_reference_proposals", new_callable=AsyncMock
            ) as mock_dino:

                mock_yolo.return_value = []
                mock_m2f.return_value = []
                mock_diff.return_value = []
                mock_dino.return_value = []

                result = await svc.run_pipeline(comic_id)

            # Verify: YOLO was NOT called for centerfold
            yolo_calls = mock_yolo.call_args_list
            yolo_paths = [c[0][0] for c in yolo_calls]
            centerfold_path = os.path.join(tmpdir, "centerfold.jpg")
            assert centerfold_path not in yolo_paths, \
                "YOLO should NOT run on centerfold"

            # Verify: YOLO was called for front_flat and back_flat only
            assert len(yolo_calls) == 2, \
                f"YOLO should run on 2 views, got {len(yolo_calls)}"

            # Verify: page_quality is populated (from VLM or heuristic)
            assert result.page_quality is not None, \
                "page_quality should be set when centerfold is uploaded"
            valid_qualities = {"white", "off-white", "cream", "tan", "brown"}
            assert result.page_quality in valid_qualities, \
                f"page_quality '{result.page_quality}' not in valid set"

            # Verify: no centerfold in view_evidences
            view_slots = [ve.view for ve in result.views]
            assert ViewSlot.CENTERFOLD not in view_slots, \
                "Centerfold should not appear in view_evidences"

    @pytest.mark.asyncio
    async def test_pipeline_without_centerfold_gives_none_page_quality(self):
        """Without centerfold, page_quality should be None."""
        svc = PremiumPipelineService()

        import tempfile
        import os

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            for view_name in ["front_flat", "back_flat"]:
                img = _make_solid_image(128, 128, 128, w=1200, h=1800)
                path = os.path.join(tmpdir, f"{view_name}.jpg")
                img.save(path, "JPEG")

            comic_id = "test_no_centerfold"
            session = svc.get_or_create_session(comic_id)
            for view_name in ["front_flat", "back_flat"]:
                session["views"][view_name] = {
                    "path": os.path.join(tmpdir, f"{view_name}.jpg"),
                    "width": 1200,
                    "height": 1800,
                    "filename": f"{view_name}.jpg",
                    "errors": [],
                }

            with patch.object(
                svc, "_run_yolo_proposals", new_callable=AsyncMock
            ) as mock_yolo, \
            patch.object(
                svc, "_run_premium_refinement", new_callable=AsyncMock
            ) as mock_m2f, \
            patch.object(
                svc, "_run_clean_cover_diff", new_callable=AsyncMock
            ) as mock_diff, \
            patch.object(
                svc, "_run_dino_reference_proposals", new_callable=AsyncMock
            ) as mock_dino:

                mock_yolo.return_value = []
                mock_m2f.return_value = []
                mock_diff.return_value = []
                mock_dino.return_value = []

                result = await svc.run_pipeline(comic_id)

            assert result.page_quality is None, \
                "No centerfold → page_quality should be None"

    @pytest.mark.asyncio
    async def test_pipeline_handles_unavailable_vlm_import_without_cleanup_error(self):
        svc = PremiumPipelineService()

        import os
        import tempfile

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            img = _make_solid_image(128, 128, 128, w=1200, h=1800)
            path = os.path.join(tmpdir, "front_flat.jpg")
            img.save(path, "JPEG")

            comic_id = "test_vlm_import_unavailable"
            session = svc.get_or_create_session(comic_id)
            session["views"]["front_flat"] = {
                "path": path,
                "width": 1200,
                "height": 1800,
                "filename": "front.jpg",
                "errors": [],
            }

            with patch.dict(sys.modules, {"app.services.premium_vlm": None}), \
                patch.object(
                    svc, "_run_yolo_proposals", new_callable=AsyncMock
                ) as mock_yolo, \
                patch.object(
                    svc, "_run_premium_refinement", new_callable=AsyncMock
                ) as mock_m2f, \
                patch.object(
                    svc, "_run_clean_cover_diff", new_callable=AsyncMock
                ) as mock_diff, \
                patch.object(
                    svc, "_run_dino_reference_proposals", new_callable=AsyncMock
                ) as mock_dino:

                mock_yolo.return_value = []
                mock_m2f.return_value = []
                mock_diff.return_value = []
                mock_dino.return_value = []

                result = await svc.run_pipeline(comic_id)

        assert result.defects == []
        assert result.current_grade

    @pytest.mark.asyncio
    async def test_pipeline_closes_cost_db_session_when_later_stage_raises(self):
        svc = PremiumPipelineService()

        import os
        import tempfile

        class FakeCostContext:
            def __init__(self):
                self.enter_count = 0
                self.exit_count = 0

            def __enter__(self):
                self.enter_count += 1
                return object()

            def __exit__(self, exc_type, exc, tb):
                self.exit_count += 1

        class FakeVLMService:
            is_available = True

            def set_telemetry(self, telemetry):
                self.telemetry = telemetry

            def set_cost_tracking(self, **kwargs):
                self.cost_tracking = kwargs

            async def run_stage3(self, **kwargs):
                return [], None

            async def assess_page_quality(self, image):
                return "white"

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            img = _make_solid_image(128, 128, 128, w=1200, h=1800)
            path = os.path.join(tmpdir, "front_flat.jpg")
            img.save(path, "JPEG")

            comic_id = "test_cost_db_cleanup_on_exception"
            session = svc.get_or_create_session(comic_id)
            session["views"]["front_flat"] = {
                "path": path,
                "width": 1200,
                "height": 1800,
                "filename": "front.jpg",
                "errors": [],
            }

            cost_ctx = FakeCostContext()
            budget_ctx = FakeCostContext()

            with patch(
                "app.services.premium_vlm.PremiumVLMService",
                FakeVLMService,
            ), \
            patch.object(
                svc, "_run_yolo_proposals", new_callable=AsyncMock, return_value=[],
            ), \
            patch.object(
                svc, "_run_premium_refinement", new_callable=AsyncMock, return_value=[],
            ), \
            patch.object(
                svc, "_run_dino_reference_proposals", new_callable=AsyncMock, return_value=[],
            ), \
            patch.object(
                svc,
                "_run_clean_cover_diff",
                new_callable=AsyncMock,
                side_effect=RuntimeError("diff exploded"),
            ), \
            patch(
                "app.core.database.get_db_session",
                side_effect=[cost_ctx, budget_ctx],
            ), \
            patch(
                "app.services.vlm_cost_tracker.vlm_cost_tracker.check_budget",
                return_value=(True, 0.0, 100.0),
            ):
                with pytest.raises(RuntimeError, match="diff exploded"):
                    await svc.run_pipeline(comic_id)

        assert cost_ctx.enter_count == 1
        assert cost_ctx.exit_count == 1

    @pytest.mark.asyncio
    async def test_dino_reference_proposals_feed_refinement_but_not_final_defects(self):
        """DINO regions enter the proposal pool but stay proposal-only."""
        svc = PremiumPipelineService()

        import tempfile
        import os

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            img = _make_solid_image(128, 128, 128, w=1200, h=1800)
            front_path = os.path.join(tmpdir, "front_flat.jpg")
            img.save(front_path, "JPEG")

            comic_id = "test_dino_reference_proposals"
            session = svc.get_or_create_session(comic_id)
            session["views"]["front_flat"] = {
                "path": front_path,
                "width": 1200,
                "height": 1800,
                "filename": "front.jpg",
                "errors": [],
            }

            dino_det = {
                "bbox": [120.0, 180.0, 240.0, 360.0],
                "confidence": 0.95,
                "class_id": -1,
                "class_name": "dino_reference_anomaly",
                "source": "dino_reference_delta",
                "proposal_only": True,
            }

            async def echo_refinement(_img, detections, *_args, **_kwargs):
                return [dict(det) for det in detections]

            with patch.object(
                svc, "_run_yolo_proposals", new_callable=AsyncMock
            ) as mock_yolo, \
            patch.object(
                svc, "_run_dino_reference_proposals", new_callable=AsyncMock
            ) as mock_dino, \
            patch.object(
                svc, "_run_premium_refinement", new_callable=AsyncMock
            ) as mock_m2f, \
            patch.object(
                svc, "_run_clean_cover_diff", new_callable=AsyncMock
            ) as mock_diff:

                mock_yolo.return_value = []
                mock_dino.return_value = [dino_det]
                mock_m2f.side_effect = echo_refinement
                mock_diff.return_value = []

                result = await svc.run_pipeline(comic_id)

            assert mock_m2f.call_args[0][1][0]["source"] == "dino_reference_delta"
            assert result.defects == []
            assert result.telemetry_snapshot["dino_reference_proposals"] == 1

    @pytest.mark.asyncio
    async def test_pipeline_with_defects_grades_correctly(self):
        """Pipeline with real defect detections should produce valid grades."""
        svc = PremiumPipelineService()

        import tempfile
        import os

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            img = _make_solid_image(128, 128, 128, w=1200, h=1800)
            path = os.path.join(tmpdir, "front_flat.jpg")
            img.save(path, "JPEG")
            path2 = os.path.join(tmpdir, "back_flat.jpg")
            img.save(path2, "JPEG")

            comic_id = "test_defects"
            session = svc.get_or_create_session(comic_id)
            session["views"]["front_flat"] = {
                "path": path, "width": 1200, "height": 1800,
                "filename": "front.jpg", "errors": [],
            }
            session["views"]["back_flat"] = {
                "path": path2, "width": 1200, "height": 1800,
                "filename": "back.jpg", "errors": [],
            }

            # Mock YOLO to return some detections on front_flat
            async def mock_yolo(img_path):
                if "front_flat" in img_path:
                    return [
                        {"bbox": [100, 100, 60, 40], "confidence": 0.85,
                         "class_id": 8, "class_name": "tape"},
                        {"bbox": [200, 300, 30, 20], "confidence": 0.7,
                         "class_id": 0, "class_name": "spine_stress"},
                    ]
                return []

            with patch.object(svc, "_run_yolo_proposals", side_effect=mock_yolo), \
                 patch.object(svc, "_run_premium_refinement",
                              new_callable=AsyncMock, return_value=[]) as mock_m2f, \
                 patch.object(svc, "_run_dino_reference_proposals",
                              new_callable=AsyncMock, return_value=[]), \
                 patch.object(svc, "_run_clean_cover_diff",
                              new_callable=AsyncMock, return_value=[]):

                # Make M2F passthrough (return the input detections)
                async def m2f_passthrough(img, dets, view, w, h):
                    return dets
                mock_m2f.side_effect = m2f_passthrough

                result = await svc.run_pipeline(comic_id)

            # Should have defects and a grade
            assert result.defect_count >= 1
            grade = float(result.current_grade)
            assert 0.5 <= grade <= 10.0
            # Tape should trigger cap
            assert grade <= 6.0, f"Tape cap should limit grade, got {grade}"


# ===================================================================
# 10. VLM Prompt Tests
# ===================================================================

class TestVLMPrompts:

    def test_page_quality_prompt_exists(self):
        from app.services.premium_vlm import PAGE_QUALITY_PROMPT
        assert "centerfold" in PAGE_QUALITY_PROMPT.lower()
        assert "white" in PAGE_QUALITY_PROMPT
        assert "off-white" in PAGE_QUALITY_PROMPT

    def test_holistic_prompt_no_page_quality(self):
        from app.services.premium_vlm import HOLISTIC_PROMPT
        assert "page_quality" not in HOLISTIC_PROMPT

    def test_holistic_prompt_has_16_classes(self):
        from app.services.premium_vlm import HOLISTIC_PROMPT
        for cls in YOLO_CLASS_NAMES:
            assert cls in HOLISTIC_PROMPT, \
                f"HOLISTIC_PROMPT missing class: {cls}"

    def test_holistic_vlm_assessment_no_page_quality(self):
        from app.services.premium_vlm import HolisticVLMAssessment
        assert "page_quality" not in HolisticVLMAssessment.__slots__
        h = HolisticVLMAssessment(overall_impression="test")
        assert not hasattr(h, "page_quality")

    def test_assess_page_quality_method_exists(self):
        from app.services.premium_vlm import PremiumVLMService
        svc = PremiumVLMService()
        assert hasattr(svc, "assess_page_quality")


# ===================================================================
# 11. Photo Validation Tests
# ===================================================================

class TestPhotoValidation:

    def test_valid_image(self):
        from app.services.premium_pipeline import PhotoValidator
        img = _make_solid_image(128, 128, 128, w=1200, h=1800)
        import io
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        file_bytes = buf.getvalue()

        valid, errors, pil_img = PhotoValidator.validate_image(
            file_bytes, "test.jpg", ViewSlot.FRONT_FLAT,
        )
        assert valid is True
        assert len(errors) == 0
        assert pil_img is not None

    def test_validate_image_applies_exif_orientation(self):
        from app.services.premium_pipeline import PhotoValidator
        import io

        img = _make_solid_image(128, 128, 128, w=1800, h=1200)
        exif = img.getexif()
        exif[274] = 6
        buf = io.BytesIO()
        img.save(buf, format="JPEG", exif=exif.tobytes())

        valid, errors, pil_img = PhotoValidator.validate_image(
            buf.getvalue(), "rotated.jpg", ViewSlot.FRONT_FLAT,
        )

        assert valid is True
        assert errors == []
        assert pil_img is not None
        assert pil_img.size == (1200, 1800)

    def test_too_small_image(self):
        from app.services.premium_pipeline import PhotoValidator
        img = _make_solid_image(128, 128, 128, w=100, h=150)
        import io
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        file_bytes = buf.getvalue()

        valid, errors, pil_img = PhotoValidator.validate_image(
            file_bytes, "tiny.jpg", ViewSlot.FRONT_FLAT,
        )
        assert valid is False
        assert any("Resolution" in e for e in errors)

    def test_resize_to_target(self):
        from app.services.premium_pipeline import PhotoValidator, TARGET_LONG_SIDE
        img = _make_solid_image(128, 128, 128, w=2000, h=3000)
        resized = PhotoValidator.resize_to_target(img)
        assert max(resized.size) == TARGET_LONG_SIDE


# ===================================================================
# 12. Proximity Zone Tests
# ===================================================================

class TestProximityZones:

    def test_spine_detected(self):
        bbox = [10, 500, 20, 30]  # Near left edge (spine)
        zones = classify_proximity_zones(bbox, 1200, 1800)
        assert ProximityZone.SPINE in zones

    def test_back_view_spine_detected_on_right_edge(self):
        bbox = [1160, 500, 20, 30]  # Back cover spine is on image right
        zones = classify_proximity_zones(bbox, 1200, 1800, ViewSlot.BACK_FLAT)
        assert ProximityZone.SPINE in zones
        assert ProximityZone.RIGHT_EDGE in zones

    def test_back_view_left_edge_is_not_spine(self):
        bbox = [10, 500, 20, 30]
        zones = classify_proximity_zones(bbox, 1200, 1800, ViewSlot.BACK_FLAT)
        assert ProximityZone.SPINE not in zones
        assert ProximityZone.LEFT_EDGE in zones

    def test_adaptive_budget_uses_back_view_spine_zones(self):
        detections = [
            {
                "bbox": [1160, 700 + index * 20, 20, 12],
                "confidence": 0.82,
                "class_name": "spine_stress",
            }
            for index in range(12)
        ]

        _, _, back_reason = _compute_adaptive_budget(
            detections,
            1200,
            1800,
            view=ViewSlot.BACK_FLAT,
        )
        _, _, front_reason = _compute_adaptive_budget(
            detections,
            1200,
            1800,
            view=ViewSlot.FRONT_FLAT,
        )

        assert "risk_zone_heavy(12/12)" in back_reason
        assert "risk_zone_heavy" not in front_reason

    def test_center_detected(self):
        bbox = [500, 800, 50, 50]  # Center of image
        zones = classify_proximity_zones(bbox, 1200, 1800)
        assert ProximityZone.CENTER in zones

    def test_corner_tl_detected(self):
        bbox = [50, 50, 30, 30]  # Top-left
        zones = classify_proximity_zones(bbox, 1200, 1800)
        assert ProximityZone.CORNER_TL in zones


class TestVlmTelemetryAndCircuitBreaker:
    """Tests for VlmTelemetry dataclass and circuit breaker constants."""

    @pytest.mark.asyncio
    async def test_low_confidence_depth_keeps_heuristic_severity(self):
        """Depth fallback should not synthesize a moderate VLM severity."""
        from app.services.premium_vlm import PremiumVLMService

        class FakeVisionClient:
            enabled = True

            async def analyze_image(self, *_args, **_kwargs):
                return {
                    "severity": "severe",
                    "depth_assessment": "unknown",
                    "pressable": False,
                    "pressing_difficulty": "moderate",
                    "confidence": 0.2,
                }

        svc = PremiumVLMService(FakeVisionClient())
        flat = _make_solid_image(128, 128, 128)
        angled = _make_solid_image(128, 128, 128)

        result = await svc.assess_depth_severity(
            flat,
            angled,
            {
                "bbox": [20, 20, 30, 30],
                "class_name": "spine_stress",
                "view": ViewSlot.BACK_FLAT.value,
            },
            300,
            400,
        )

        assert result is not None
        assert "severity" not in result
        assert result["confidence"] == 0.2

    def test_vlm_telemetry_record_call(self):
        """VlmTelemetry should accumulate calls by stage."""
        from app.services.premium_vlm import VlmTelemetry
        t = VlmTelemetry()
        t.record_call("assess_defect", 150.0)
        t.record_call("assess_defect", 200.0)
        t.record_call("assess_holistic", 300.0)
        t.record_call("page_quality", 100.0)
        assert t.call_count == 4
        assert t.escalated_count == 2  # only assess_defect increments
        assert t.total_ms == 750.0
        assert t.assess_defect_ms == 350.0
        assert t.assess_holistic_ms == 300.0
        assert t.page_quality_ms == 100.0

    def test_vlm_telemetry_capped_fields(self):
        """VlmTelemetry should track circuit breaker state."""
        from app.services.premium_vlm import VlmTelemetry
        t = VlmTelemetry()
        assert not t.capped
        assert t.cap_reason == ""
        t.capped = True
        t.cap_reason = "call_count"
        assert t.capped
        assert t.cap_reason == "call_count"

    def test_circuit_breaker_constants_exist(self):
        """PremiumVLMService should have circuit breaker constants."""
        from app.services.premium_vlm import PremiumVLMService
        assert hasattr(PremiumVLMService, "VLM_CALL_CAP")
        assert hasattr(PremiumVLMService, "VLM_LATENCY_BUDGET_MS")
        assert PremiumVLMService.VLM_CALL_CAP > 0
        assert PremiumVLMService.VLM_LATENCY_BUDGET_MS > 0

    def test_set_telemetry_wires_through(self):
        """set_telemetry() should attach telemetry object to service."""
        from app.services.premium_vlm import PremiumVLMService, VlmTelemetry
        svc = PremiumVLMService()
        t = VlmTelemetry()
        svc.set_telemetry(t)
        assert svc._telemetry is t
        # _record should update both legacy counter and telemetry
        svc._record("assess_defect", 100.0)
        assert svc.call_count == 1
        assert t.call_count == 1
        assert t.escalated_count == 1
        assert t.assess_defect_ms == 100.0


class TestFoxingAuditMode:
    """Tests for foxing audit mode hooks."""

    def test_foxing_budget_expansion_triggered(self):
        """>=4 foxing YOLO detections (foxing audit mode) should expand budget.

        In foxing audit mode, ADAPTIVE_K_MIN_SIGNALS_FOXING=1 so the foxing
        density signal alone is sufficient.  Trigger is now >=4 foxing dets.
        Needs 15+ detections so tail-mass gate (ranks 11-15) has items.
        """
        assert FOXING_AUDIT_MODE, "FOXING_AUDIT_MODE must be True for this test"
        detections = [
            {"bbox": [100, 100, 50, 50], "confidence": 0.5, "class_name": "foxing"},
            {"bbox": [300, 200, 40, 40], "confidence": 0.4, "class_name": "foxing"},
            {"bbox": [400, 300, 45, 45], "confidence": 0.45, "class_name": "foxing"},
            {"bbox": [450, 350, 40, 40], "confidence": 0.42, "class_name": "foxing"},
            {"bbox": [500, 300, 60, 60], "confidence": 0.6, "class_name": "spine_stress"},
        ]
        # Pad to 15 detections so tail positions exist with enough confidence
        for i in range(10):
            detections.append(
                {"bbox": [600 + i * 20, 600, 30, 30], "confidence": 0.35,
                 "class_name": "surface_wear"}
            )
        crit, noncrit, reason = _compute_adaptive_budget(
            detections, img_w=1200, img_h=1800,
        )
        total = crit + noncrit
        assert total == M2F_BUDGET_EXPANDED, (
            f"Expected expanded budget {M2F_BUDGET_EXPANDED}, got {total}"
        )
        assert "foxing_audit" in reason, f"Expected foxing_audit in reason, got: {reason}"

    def test_foxing_budget_no_expansion_below_trigger(self):
        """<3 foxing detections should NOT trigger foxing audit expansion."""
        detections = [
            {"bbox": [100, 100, 50, 50], "confidence": 0.5, "class_name": "foxing"},
            {"bbox": [300, 200, 40, 40], "confidence": 0.5, "class_name": "foxing"},
            {"bbox": [500, 300, 60, 60], "confidence": 0.6, "class_name": "spine_stress"},
        ]
        crit, noncrit, reason = _compute_adaptive_budget(
            detections, img_w=1200, img_h=1800,
        )
        total = crit + noncrit
        # Should be base budget (unless another trigger fires)
        assert "foxing_audit" not in reason, (
            f"Foxing audit should not trigger with 1 detection, got: {reason}"
        )

    def test_foxing_budget_expansion_overrides_default(self):
        """4 foxing detections with high confidence should still expand budget.

        Padded to 15+ detections so tail-mass gate can pass.
        """
        detections = [
            {"bbox": [100, 100, 50, 50], "confidence": 0.7, "class_name": "foxing"},
            {"bbox": [200, 200, 50, 50], "confidence": 0.6, "class_name": "foxing"},
            {"bbox": [300, 300, 50, 50], "confidence": 0.5, "class_name": "foxing"},
            {"bbox": [400, 400, 50, 50], "confidence": 0.55, "class_name": "foxing"},
        ]
        # Pad to 15 detections for tail-mass gate
        for i in range(11):
            detections.append(
                {"bbox": [500 + i * 20, 500, 30, 30], "confidence": 0.35,
                 "class_name": "surface_wear"}
            )
        crit, noncrit, reason = _compute_adaptive_budget(
            detections, img_w=1200, img_h=1800,
        )
        assert "foxing_audit(4)" in reason


class TestAdaptiveBudgetHysteresis:
    """Tests for the 2-signal expansion gating."""

    def test_single_signal_no_expansion(self):
        """In normal mode, a single signal should NOT expand budget."""
        # Only low_conf signal (median 0.24 < 0.30) — not enough alone
        detections = [
            {"bbox": [600, 600, 50, 50], "confidence": 0.25, "class_name": "stain"},
            {"bbox": [700, 700, 50, 50], "confidence": 0.23, "class_name": "surface_wear"},
        ]
        crit, noncrit, reason = _compute_adaptive_budget(
            detections, img_w=1200, img_h=1800,
        )
        total = crit + noncrit
        assert total == M2F_BUDGET_BASE, (
            f"Single signal should not expand; got budget={total}, reason={reason}"
        )
        assert "suppressed" in reason, f"Expected suppressed, got: {reason}"

    def test_two_signals_expand(self):
        """Two signals (low_conf + risk_zone) should trigger expansion.

        Padded to 15+ detections so tail-mass gate (ranks 11-15) has items.
        """
        # Low confidence (median 0.25) + all in spine zone (100% risk zone)
        detections = [
            {"bbox": [0, 100, 50, 50], "confidence": 0.25, "class_name": "spine_stress"},
            {"bbox": [0, 300, 50, 50], "confidence": 0.22, "class_name": "spine_stress"},
            {"bbox": [0, 500, 50, 50], "confidence": 0.28, "class_name": "crease_bend"},
        ]
        # Pad to 15 detections with spine-zone + low conf for tail-mass gate
        for i in range(12):
            detections.append(
                {"bbox": [0, 600 + i * 30, 30, 30], "confidence": 0.25,
                 "class_name": "spine_stress"}
            )
        crit, noncrit, reason = _compute_adaptive_budget(
            detections, img_w=1200, img_h=1800,
        )
        total = crit + noncrit
        assert total == M2F_BUDGET_EXPANDED, (
            f"Two signals should expand to {M2F_BUDGET_EXPANDED}; got {total}"
        )
        assert "+" in reason, f"Expected combined reason with +, got: {reason}"

    def test_high_value_plus_uncertain_gets_max_budget(self):
        """high_value + low_conf should get M2F_BUDGET_EXPANDED_MAX.

        Padded to 15+ detections so tail-mass gate passes.
        """
        detections = [
            {"bbox": [600, 600, 50, 50], "confidence": 0.25, "class_name": "stain"},
            {"bbox": [700, 700, 50, 50], "confidence": 0.20, "class_name": "tear_chip"},
        ]
        # Pad to 15 detections for tail-mass gate
        for i in range(13):
            detections.append(
                {"bbox": [500 + i * 20, 500, 30, 30], "confidence": 0.25,
                 "class_name": "surface_wear"}
            )
        crit, noncrit, reason = _compute_adaptive_budget(
            detections, img_w=1200, img_h=1800,
            session_meta={"high_value": True},
        )
        total = crit + noncrit
        assert total == M2F_BUDGET_EXPANDED_MAX, (
            f"high_value+uncertain should get max budget; got {total}"
        )

    def test_tail_mass_gate_blocks_expansion(self):
        """Signals met but thin tail (few items beyond rank 10) blocks expansion.

        Only 5 detections → ranks 11-15 are empty → tail_mass=0 < threshold.
        Even with 2+ signals, budget stays at base.
        """
        # low_conf + risk_zone signals both fire, but only 5 detections
        detections = [
            {"bbox": [0, 100, 50, 50], "confidence": 0.25, "class_name": "spine_stress"},
            {"bbox": [0, 300, 50, 50], "confidence": 0.22, "class_name": "spine_stress"},
            {"bbox": [0, 500, 50, 50], "confidence": 0.28, "class_name": "crease_bend"},
            {"bbox": [0, 700, 50, 50], "confidence": 0.20, "class_name": "spine_stress"},
            {"bbox": [0, 900, 50, 50], "confidence": 0.24, "class_name": "spine_stress"},
        ]
        crit, noncrit, reason = _compute_adaptive_budget(
            detections, img_w=1200, img_h=1800,
        )
        total = crit + noncrit
        assert total == M2F_BUDGET_BASE, (
            f"Thin tail should block expansion; got budget={total}, reason={reason}"
        )
        assert "tail_gate_blocked" in reason, (
            f"Expected tail_gate_blocked in reason, got: {reason}"
        )

    def test_tail_mass_gate_passes_with_dense_tail(self):
        """When tail ranks 11-15 have sufficient confidence, expansion proceeds."""
        # low_conf + risk_zone signals fire, and 15 detections with conf=0.30
        detections = []
        for i in range(15):
            detections.append(
                {"bbox": [0, 50 + i * 40, 30, 30], "confidence": 0.28,
                 "class_name": "spine_stress"}
            )
        # Tail items: sorted_confs[10:15] = [0.28]*5 → tail_mass = 1.4 > 1.0
        crit, noncrit, reason = _compute_adaptive_budget(
            detections, img_w=1200, img_h=1800,
        )
        total = crit + noncrit
        assert total == M2F_BUDGET_EXPANDED, (
            f"Dense tail should allow expansion; got budget={total}, reason={reason}"
        )
        assert "tail_mass" in reason, f"Expected tail_mass in reason, got: {reason}"


# ===========================================================================
# AWS Pilot: Grade Versioning, Cost Tracker, Draft Workflow
# ===========================================================================


class TestModelVersioning:
    """Tests for model versioning fields on PremiumGradeResult."""

    def test_premium_grade_result_accepts_versioning_fields(self):
        """PremiumGradeResult accepts model_versions, policy_version, telemetry_snapshot."""
        result = PremiumGradeResult(
            comic_id="test-123",
            current_grade="8.5",
            potential_grade="9.0",
            grade_confidence=0.85,
            model_versions={
                "yolo_sha256": "ABC123",
                "m2f_sha256": "DEF456",
                "vlm_model": "claude-haiku-4-5-20251001",
            },
            policy_version="v4",
            telemetry_snapshot={
                "vlm_calls": 7,
                "vlm_ms": 18200.0,
                "budget_expanded": False,
                "capped": False,
                "cap_reason": None,
                "pipeline_ms": 22500.0,
            },
        )
        assert result.model_versions["yolo_sha256"] == "ABC123"
        assert result.policy_version == "v4"
        assert result.telemetry_snapshot["vlm_calls"] == 7
        assert result.defect_count == 0

    def test_premium_grade_result_versioning_optional(self):
        """Versioning fields default to None (backward-compatible)."""
        result = PremiumGradeResult(
            comic_id="test-456",
            current_grade="7.0",
            potential_grade="7.5",
        )
        assert result.model_versions is None
        assert result.policy_version is None
        assert result.telemetry_snapshot is None


class TestFileSha256:
    """Tests for the _file_sha256 helper."""

    def test_sha256_of_existing_file(self, tmp_path):
        """SHA256 is computed correctly for a known file."""
        from app.services.premium_pipeline import _file_sha256, _sha256_cache
        test_file = tmp_path / "test.bin"
        test_file.write_bytes(b"hello world")
        # Clear cache for this path
        path_str = str(test_file)
        _sha256_cache.pop(path_str, None)
        digest = _file_sha256(path_str)
        # Known SHA256 of "hello world"
        assert digest == "B94D27B9934D3E08A52E52D7DA7DABFAC484EFE37A5380EE9088F7ACE2EFCDE9"

    def test_sha256_of_missing_file(self):
        """Missing file returns UNAVAILABLE."""
        from app.services.premium_pipeline import _file_sha256
        assert _file_sha256("/nonexistent/path/model.pt") == "UNAVAILABLE"

    def test_sha256_cached(self, tmp_path):
        """Second call returns cached result."""
        from app.services.premium_pipeline import _file_sha256, _sha256_cache
        test_file = tmp_path / "test2.bin"
        test_file.write_bytes(b"cached content")
        path_str = str(test_file)
        _sha256_cache.pop(path_str, None)
        d1 = _file_sha256(path_str)
        d2 = _file_sha256(path_str)
        assert d1 == d2
        assert path_str in _sha256_cache

    def test_sha256_cache_invalidates_when_file_changes(self, tmp_path):
        from app.services.premium_pipeline import _file_sha256, _sha256_cache
        test_file = tmp_path / "test3.bin"
        path_str = str(test_file)
        _sha256_cache.pop(path_str, None)

        test_file.write_bytes(b"old")
        old_digest = _file_sha256(path_str)
        test_file.write_bytes(b"new content with a different size")
        new_digest = _file_sha256(path_str)

        assert new_digest != old_digest


class TestVlmCostTracker:
    """Tests for the VLM cost estimation logic."""

    def test_estimate_cost_haiku(self):
        """Haiku pricing: $0.80/MTok in, $4.00/MTok out."""
        from app.services.vlm_cost_tracker import VlmCostTracker
        tracker = VlmCostTracker()
        # 1000 input tokens, 500 output tokens
        cost = tracker._estimate_cost("claude-haiku-4-5-20251001", 1000, 500)
        expected_in = (1000 / 1_000_000) * 0.80   # 0.0008
        expected_out = (500 / 1_000_000) * 4.00    # 0.002
        assert abs(cost - (expected_in + expected_out)) < 1e-7

    def test_estimate_cost_zero_tokens(self):
        """Zero tokens → zero cost."""
        from app.services.vlm_cost_tracker import VlmCostTracker
        tracker = VlmCostTracker()
        cost = tracker._estimate_cost("any-model", 0, 0)
        assert cost == 0.0

    def test_estimate_cost_large_batch(self):
        """Typical Haiku VLM call: ~2000 in, ~300 out."""
        from app.services.vlm_cost_tracker import VlmCostTracker
        tracker = VlmCostTracker()
        cost = tracker._estimate_cost("claude-haiku-4-5-20251001", 2000, 300)
        # 2000 in * 0.80/M = 0.0016; 300 out * 4.00/M = 0.0012
        assert 0.002 < cost < 0.004


class TestPolicyVersionConstant:
    """Verify the policy version constant matches STABLE_BASELINE.md."""

    def test_current_policy_version(self):
        from app.services.premium_pipeline import CURRENT_POLICY_VERSION
        assert CURRENT_POLICY_VERSION == "v4"


class TestDraftWorkflowModels:
    """Tests for the draft workflow Pydantic models."""

    def test_feedback_request_valid(self):
        from app.models.premium import FeedbackRequest
        req = FeedbackRequest(
            feedback_type="incorrect_grade",
            notes="Grade seems too low",
        )
        assert req.feedback_type == "incorrect_grade"
        assert req.defect_id is None

    def test_feedback_request_with_defect(self):
        from app.models.premium import FeedbackRequest
        req = FeedbackRequest(
            feedback_type="false_positive",
            defect_id="def_abc123",
            notes="This is print noise, not foxing",
        )
        assert req.defect_id == "def_abc123"

    def test_grade_record_response(self):
        from app.models.premium import GradeRecordResponse
        resp = GradeRecordResponse(
            id="rec_123",
            comic_id="comic_456",
            status="draft",
            current_grade="8.5",
            model_versions={"yolo_sha256": "A", "m2f_sha256": "B", "vlm_model": "haiku"},
            policy_version="v4",
            created_at="2026-03-01T00:00:00",
        )
        assert resp.status == "draft"
        assert resp.confirmed_at is None
        assert resp.feedback_count == 0


# ===================================================================
# 14. CropService delegation (harness strangler-fig, Fix 1)
# ===================================================================

class TestROIExtractorDelegation:
    """ROIExtractor.extract_roi_crop() should delegate to CropService."""

    def test_roi_extractor_calls_crop_service(self):
        """extract_roi_crop calls CropService.extract_only under the hood."""
        from app.services.premium_pipeline import ROIExtractor
        from app.services.crop_service import CropService

        img = _make_solid_image(100, 100, 100, w=400, h=600)
        bbox = [50.0, 80.0, 100.0, 60.0]

        with patch.object(
            CropService,
            "extract_only",
            wraps=CropService().extract_only,
        ) as mock_extract:
            # Patch get_crop_service to return our watched instance
            from app.services import crop_service as _cs_mod
            watched_svc = CropService()
            watched_svc.extract_only = mock_extract  # type: ignore[method-assign]

            with patch.object(_cs_mod, "get_crop_service", return_value=watched_svc):
                crop, adj = ROIExtractor.extract_roi_crop(img, bbox)

            mock_extract.assert_called_once_with(
                img, bbox, context_ratio=0.3, min_crop_px=64
            )

        assert isinstance(crop, Image.Image)
        assert len(adj) == 4

    def test_roi_extractor_and_crop_service_identical_output(self):
        """ROIExtractor and CropService produce byte-identical crops."""
        from app.services.premium_pipeline import ROIExtractor
        from app.services.crop_service import CropService

        img = _make_solid_image(50, 120, 200, w=500, h=700)
        bbox = [100.0, 150.0, 80.0, 90.0]

        crop_roi, adj_roi = ROIExtractor.extract_roi_crop(img, bbox)
        crop_svc, adj_svc = CropService().extract_only(img, bbox)

        # Both should return the same crop dimensions
        assert crop_roi.size == crop_svc.size
        assert adj_roi == adj_svc

    def test_roi_extractor_fallback_geometry(self):
        """extract_roi_crop still clips to image bounds correctly."""
        from app.services.premium_pipeline import ROIExtractor

        img = _make_solid_image(200, 200, 200, w=100, h=100)
        # bbox that extends beyond image edges
        crop, adj = ROIExtractor.extract_roi_crop(img, [80.0, 80.0, 50.0, 50.0])
        w, h = crop.size
        assert w > 0 and h > 0
        assert w <= 100 and h <= 100  # never exceeds source image

    def test_crop_service_delegation_custom_context(self):
        """Custom context_ratio is forwarded to CropService."""
        from app.services.premium_pipeline import ROIExtractor
        from app.services.crop_service import CropService

        img = _make_solid_image(80, 80, 80, w=600, h=800)
        bbox = [200.0, 300.0, 100.0, 80.0]

        crop_default, _ = ROIExtractor.extract_roi_crop(img, bbox, context_ratio=0.3)
        crop_wide, _ = ROIExtractor.extract_roi_crop(img, bbox, context_ratio=0.5)

        # Wider context → larger or equal crop dimensions
        assert crop_wide.size[0] >= crop_default.size[0]
        assert crop_wide.size[1] >= crop_default.size[1]

    def test_harness_init_exports_crop_service(self):
        """app.harness.__init__ exports the harness CropService (standalone, not a re-export)."""
        from app.harness import CropService
        from app.harness.crop_service import CropArtifact, CropVariant
        # Harness CropService is its own class with extract/get/clear API
        svc = CropService()
        assert hasattr(svc, "extract")
        assert hasattr(svc, "get")
        assert CropArtifact is not None
        assert CropVariant.STANDARD == "standard"

    def test_harness_init_exports_all_public_types(self):
        """Verify all promised public types are importable from app.harness."""
        import app.harness as harness
        for name in [
            "TrustTier", "DetectorOutput", "ChallengerOutput",
            "SeverityOutput", "FamilyResult", "ExistenceGateResult",
            "DecisionRecord", "BaseFamilyLane", "CropBundle", "CropService",
        ]:
            assert hasattr(harness, name), f"app.harness missing export: {name}"


class TestCoverIdentityOCRIntake:
    """Raw-cover OCR identity stage at premium intake (WO-2026-07-09-D2).

    Feature-gated off behind INTAKE_IDENTITY_OCR_ENABLED. Uses a mocked
    extract_cover_identity / mocked GCD reference catalog throughout — no
    live LM Studio or DB calls here (see the live smoke script for that).
    """

    @pytest.fixture(autouse=True)
    def _cover_identity_env(self, monkeypatch):
        monkeypatch.delenv("INTAKE_IDENTITY_OCR_ENABLED", raising=False)
        monkeypatch.delenv("SLAB_INTAKE_ENABLED", raising=False)
        yield

    def _scripted_evidence(self, **overrides):
        from app.services.cover_identity_ocr import CoverIdentityEvidence

        defaults = dict(
            series_title="Amazing Spider-Man",
            issue_number="300",
            publisher="Marvel Comics",
            mode_used="title_band",
        )
        defaults.update(overrides)
        return CoverIdentityEvidence(**defaults)

    @pytest.mark.asyncio
    async def test_flag_off_stage_not_invoked(self, tmp_path, monkeypatch):
        import io
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setattr(premium_pipeline_module, "UPLOAD_DIR", tmp_path)

        async def _raise(*args, **kwargs):
            raise AssertionError("cover identity OCR should not run when flag is off")

        monkeypatch.setattr(premium_pipeline_module, "extract_cover_identity", _raise)

        buf = io.BytesIO()
        Image.new("RGB", (1600, 2400), (128, 128, 128)).save(buf, format="JPEG")
        svc = PremiumPipelineService()

        status = await svc.upload_view(
            comic_id="identity-ocr-flag-off",
            view=ViewSlot.FRONT_FLAT,
            file_bytes=buf.getvalue(),
            filename="front.jpg",
        )

        session = svc.get_or_create_session("identity-ocr-flag-off")
        assert status.uploaded is True
        assert "cover_identity_evidence" not in session
        assert "identity" not in session

    @pytest.mark.asyncio
    async def test_ocr_fills_all_extracted_fields_with_source_cover_ocr(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        evidence = self._scripted_evidence()
        monkeypatch.setattr(
            premium_pipeline_module,
            "extract_cover_identity",
            AsyncMock(return_value=evidence),
        )

        svc = PremiumPipelineService(reference_catalog=MagicMock(is_available=lambda: False))
        session = svc.get_or_create_session("identity-ocr-fill")

        await svc._maybe_process_identity_ocr(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert session["identity"]["series_name"] == "Amazing Spider-Man"
        assert session["identity"]["issue_number"] == "300"
        assert session["identity"]["publisher"] == "Marvel Comics"
        assert session["identity"]["source"] == "cover_ocr"
        # No prior value existed for any field, so nothing to preserve in the ledger.
        assert session.get("metadata_edits", []) == []
        assert session["cover_identity_evidence"]["series_title"] == "Amazing Spider-Man"

    @pytest.mark.asyncio
    async def test_ocr_overwrite_of_differing_value_goes_through_ledger(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        evidence = self._scripted_evidence(series_title="Amazing Spider-Man")
        monkeypatch.setattr(
            premium_pipeline_module,
            "extract_cover_identity",
            AsyncMock(return_value=evidence),
        )

        svc = PremiumPipelineService(reference_catalog=MagicMock(is_available=lambda: False))
        session = svc.get_or_create_session("identity-ocr-overwrite")
        session["identity"] = {
            "series_name": "Actoin Comics",
            "source": "user_submitted",
        }

        await svc._maybe_process_identity_ocr(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        edits = session["metadata_edits"]
        assert len(edits) == 1
        assert edits[0]["field"] == "identity.series_name"
        assert edits[0]["original_value"] == "Actoin Comics"
        assert edits[0]["original_source"] == "user_submitted"
        assert edits[0]["new_value"] == "Amazing Spider-Man"
        assert edits[0]["edited_by"] == "cover_ocr"
        assert session["identity"]["series_name"] == "Amazing Spider-Man"
        assert session["identity"]["source"] == "cover_ocr"

    @pytest.mark.asyncio
    async def test_unchanged_value_adds_no_ledger_entry(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        evidence = self._scripted_evidence(
            series_title="Amazing Spider-Man", issue_number="300", publisher="Marvel Comics",
        )
        monkeypatch.setattr(
            premium_pipeline_module,
            "extract_cover_identity",
            AsyncMock(return_value=evidence),
        )

        svc = PremiumPipelineService(reference_catalog=MagicMock(is_available=lambda: False))
        session = svc.get_or_create_session("identity-ocr-unchanged")
        session["identity"] = {
            "series_name": "Amazing Spider-Man",
            "issue_number": "300",
            "publisher": "Marvel Comics",
            "source": "user_submitted",
        }

        await svc._maybe_process_identity_ocr(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert session.get("metadata_edits", []) == []
        # Source still moves to cover_ocr: the OCR value is authoritative even
        # though it happened to match the prior value.
        assert session["identity"]["source"] == "cover_ocr"

    @pytest.mark.asyncio
    async def test_slab_detected_session_skips_identity_ocr(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")

        async def _raise(*args, **kwargs):
            raise AssertionError("cover identity OCR should not run for slab-detected sessions")

        monkeypatch.setattr(premium_pipeline_module, "extract_cover_identity", _raise)

        svc = PremiumPipelineService()
        session = svc.get_or_create_session("identity-ocr-slab-detected")
        session["slab_metadata"] = {"is_slabbed": True, "slab_service": "cgc"}

        result = await svc._maybe_process_identity_ocr(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert result is None
        assert "cover_identity_evidence" not in session

    @pytest.mark.asyncio
    async def test_non_front_flat_view_skips_identity_ocr(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")

        async def _raise(*args, **kwargs):
            raise AssertionError("cover identity OCR should only run on front_flat")

        monkeypatch.setattr(premium_pipeline_module, "extract_cover_identity", _raise)

        svc = PremiumPipelineService()
        session = svc.get_or_create_session("identity-ocr-back-flat")

        result = await svc._maybe_process_identity_ocr(
            session=session, view=ViewSlot.BACK_FLAT, image_path=Path("back.jpg"),
        )

        assert result is None
        assert "cover_identity_evidence" not in session

    @pytest.mark.asyncio
    async def test_ocr_error_upload_still_succeeds(self, tmp_path, monkeypatch):
        import io
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setattr(premium_pipeline_module, "UPLOAD_DIR", tmp_path)
        monkeypatch.setenv("INTAKE_VISION_ENABLED", "0")
        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")

        async def _raise(*args, **kwargs):
            raise RuntimeError("lmstudio_unreachable:boom")

        monkeypatch.setattr(premium_pipeline_module, "extract_cover_identity", _raise)

        buf = io.BytesIO()
        Image.new("RGB", (1600, 2400), (128, 128, 128)).save(buf, format="JPEG")
        svc = PremiumPipelineService(reference_catalog=MagicMock(is_available=lambda: False))

        status = await svc.upload_view(
            comic_id="identity-ocr-error",
            view=ViewSlot.FRONT_FLAT,
            file_bytes=buf.getvalue(),
            filename="front.jpg",
        )

        session = svc.get_or_create_session("identity-ocr-error")
        assert status.uploaded is True
        assert session["cover_identity_evidence"]["error"] == "cover_identity_ocr_unhandled_error"
        assert "identity" not in session

    @pytest.mark.asyncio
    async def test_gcd_hook_called_with_evidence_updates_verification_state(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        evidence = self._scripted_evidence()
        monkeypatch.setattr(
            premium_pipeline_module,
            "extract_cover_identity",
            AsyncMock(return_value=evidence),
        )

        mock_match = MagicMock(
            verification_state="gcd_confirmed",
            gcd_issue_id=1234,
            gcd_series_id=5678,
        )
        mock_catalog = MagicMock()
        mock_catalog.is_available.return_value = True
        mock_catalog.confirm_identity.return_value = mock_match

        svc = PremiumPipelineService(reference_catalog=mock_catalog)
        session = svc.get_or_create_session("identity-ocr-gcd-confirm")

        await svc._maybe_process_identity_ocr(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        mock_catalog.confirm_identity.assert_called_once_with(
            title="Amazing Spider-Man",
            issue_number="300",
            publisher="Marvel Comics",
            year=0,
        )
        assert session["identity"]["verification_state"] == "gcd_confirmed"
        assert session["identity"]["gcd_issue_id"] == 1234
        assert session["identity"]["gcd_series_id"] == 5678

    @pytest.mark.asyncio
    async def test_gcd_confirmation_hydrates_missing_publisher_and_year(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module
        from app.services.reference_catalog import GCDIdentityMatch

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        evidence = CoverIdentityEvidence(
            series_title="Authentic Police Cases",
            issue_number="15",
        )
        monkeypatch.setattr(
            premium_pipeline_module,
            "extract_cover_identity",
            AsyncMock(return_value=evidence),
        )

        catalog = MagicMock()
        catalog.is_available.return_value = True
        catalog.confirm_identity.return_value = GCDIdentityMatch(
            submitted_title="Authentic Police Cases",
            submitted_issue="15",
            verification_state="gcd_confirmed",
            gcd_issue_id=174292,
            gcd_series_id=11563,
            gcd_title="Authentic Police Cases",
            gcd_issue_number="15",
            gcd_publisher="St. John",
            gcd_year=1951,
            name_similarity=1.0,
        )

        svc = PremiumPipelineService(reference_catalog=catalog)
        session = svc.get_or_create_session("identity-ocr-gcd-hydration")
        await svc._maybe_process_identity_ocr(
            session=session,
            view=ViewSlot.FRONT_FLAT,
            image_path=Path("front.jpg"),
        )

        assert session["identity"]["publisher"] == "St. John"
        assert session["identity"]["year"] == 1951
        assert session["publisher"] == "St. John"
        assert session["year"] == 1951

    @pytest.mark.asyncio
    async def test_gcd_hook_skips_silently_when_catalog_unavailable(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        evidence = self._scripted_evidence()
        monkeypatch.setattr(
            premium_pipeline_module,
            "extract_cover_identity",
            AsyncMock(return_value=evidence),
        )

        mock_catalog = MagicMock()
        mock_catalog.is_available.return_value = False

        svc = PremiumPipelineService(reference_catalog=mock_catalog)
        session = svc.get_or_create_session("identity-ocr-gcd-unavailable")

        await svc._maybe_process_identity_ocr(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        mock_catalog.confirm_identity.assert_not_called()
        assert session["identity"].get("verification_state") is None

    @pytest.mark.asyncio
    async def test_gcd_hook_not_called_when_issue_number_missing(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        evidence = self._scripted_evidence(issue_number="")
        monkeypatch.setattr(
            premium_pipeline_module,
            "extract_cover_identity",
            AsyncMock(return_value=evidence),
        )

        mock_catalog = MagicMock()
        svc = PremiumPipelineService(reference_catalog=mock_catalog)
        session = svc.get_or_create_session("identity-ocr-gcd-no-issue")

        await svc._maybe_process_identity_ocr(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        mock_catalog.confirm_identity.assert_not_called()
        mock_catalog.is_available.assert_not_called()


class TestSlabLabelIdentityWiring:
    """Slab label OCR -> session identity wiring (WO-2026-07-10-G).

    Slab-detected sessions skip D2's raw-cover OCR hook entirely (slab
    label OCR is the authoritative identity path for slabbed books), but
    without this stage session identity stayed null for slabs, so neither
    the GCD hook nor D3's clean-cover validation ever ran for them.
    """

    @pytest.fixture(autouse=True)
    def _identity_env(self, monkeypatch):
        monkeypatch.delenv("INTAKE_IDENTITY_OCR_ENABLED", raising=False)
        monkeypatch.delenv("SLAB_INTAKE_ENABLED", raising=False)
        yield

    def _slab_session(self, svc, comic_id: str, raw_lines: List[str]) -> Dict:
        session = svc.get_or_create_session(comic_id)
        session["slab_metadata"] = {
            "is_slabbed": True,
            "slab_service": "cgc",
            "label_raw_lines": raw_lines,
        }
        return session

    @pytest.mark.asyncio
    async def test_flag_off_no_identity_population(self, monkeypatch):
        svc = PremiumPipelineService(reference_catalog=MagicMock(is_available=lambda: False))
        session = self._slab_session(
            svc, "slab-identity-flag-off",
            ["Action Comics #168", "DC Comics, 5/52"],
        )

        await svc._maybe_populate_slab_label_identity(session=session)

        assert "identity" not in session

    @pytest.mark.asyncio
    async def test_non_slab_session_is_a_noop(self, monkeypatch):
        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        svc = PremiumPipelineService(reference_catalog=MagicMock(is_available=lambda: False))
        session = svc.get_or_create_session("slab-identity-not-slabbed")

        await svc._maybe_populate_slab_label_identity(session=session)

        assert "identity" not in session

    @pytest.mark.asyncio
    async def test_no_title_publisher_signal_is_a_noop(self, monkeypatch):
        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        catalog = MagicMock(is_available=lambda: False)
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._slab_session(
            svc, "slab-identity-no-signal",
            ["CGC Universal Grade", "9.8 White Pages", "Certification No. 1234567890"],
        )

        await svc._maybe_populate_slab_label_identity(session=session)

        assert "identity" not in session
        catalog.confirm_identity.assert_not_called()

    @pytest.mark.asyncio
    async def test_label_fills_series_issue_publisher_year_with_source_label_ocr(self, monkeypatch):
        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        catalog = MagicMock(is_available=lambda: False)
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._slab_session(
            svc, "slab-identity-fill",
            ["CGC Universal Grade", "Action Comics #168", "DC Comics, 5/52"],
        )

        await svc._maybe_populate_slab_label_identity(session=session)

        assert session["identity"]["series_name"] == "Action Comics"
        assert session["identity"]["issue_number"] == "168"
        assert session["identity"]["publisher"] == "DC Comics"
        # "52" expands to 1952 under this WO's 30-99 -> 19xx convention.
        assert session["identity"]["year"] == 1952
        assert session["identity"]["source"] == "label_ocr"
        # No prior value existed for any field, so nothing to preserve.
        assert session.get("metadata_edits", []) == []

    @pytest.mark.asyncio
    async def test_differing_prior_identity_preserved_via_ledger(self, monkeypatch):
        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        catalog = MagicMock(is_available=lambda: False)
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._slab_session(
            svc, "slab-identity-overwrite",
            ["Action Comics #168", "DC Comics, 5/52"],
        )
        session["identity"] = {
            "series_name": "Actoin Comics",
            "source": "user_submitted",
        }

        await svc._maybe_populate_slab_label_identity(session=session)

        edits = session["metadata_edits"]
        assert len(edits) == 1
        assert edits[0]["field"] == "identity.series_name"
        assert edits[0]["original_value"] == "Actoin Comics"
        assert edits[0]["original_source"] == "user_submitted"
        assert edits[0]["new_value"] == "Action Comics"
        assert edits[0]["edited_by"] == "label_ocr"
        assert session["identity"]["series_name"] == "Action Comics"
        assert session["identity"]["source"] == "label_ocr"

    @pytest.mark.asyncio
    async def test_gcd_hook_invoked_for_slab_session(self, monkeypatch):
        from app.services.reference_catalog import GCDIdentityMatch

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        catalog = MagicMock()
        catalog.is_available.return_value = True
        catalog.confirm_identity.return_value = GCDIdentityMatch(
            submitted_title="Action Comics",
            submitted_issue="168",
            verification_state="gcd_confirmed",
            gcd_issue_id=42,
            gcd_series_id=7,
            gcd_title="Action Comics",
            gcd_issue_number="168",
            gcd_publisher="DC Comics",
            gcd_year=1952,
            name_similarity=0.98,
        )
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._slab_session(
            svc, "slab-identity-gcd-hook",
            ["Action Comics #168", "DC Comics, 5/52"],
        )

        await svc._maybe_populate_slab_label_identity(session=session)

        catalog.confirm_identity.assert_called_once()
        assert session["identity"]["verification_state"] == "gcd_confirmed"
        assert session["identity"]["gcd_issue_id"] == 42


class TestCleanCoverIdentityValidation:
    """Clean-cover VLM identity validation orchestration (WO-2026-07-09-D3).

    Uses a mocked validate_identity_against_reference + mocked reference
    catalog throughout — no live LM Studio or DB calls here (see the live
    smoke script for that). Gated by the same INTAKE_IDENTITY_OCR_ENABLED
    flag as D2 (one intake stage, not two).
    """

    @pytest.fixture(autouse=True)
    def _identity_validation_env(self, monkeypatch):
        monkeypatch.delenv("INTAKE_IDENTITY_OCR_ENABLED", raising=False)
        monkeypatch.delenv("IDENTITY_MATCH_MIN_CONFIDENCE", raising=False)
        yield

    def _gcd_match(self, **overrides) -> "GCDIdentityMatch":
        from app.services.reference_catalog import GCDIdentityMatch

        defaults = dict(
            submitted_title="Amazing Spider-Man",
            submitted_issue="300",
            verification_state="gcd_confirmed",
            gcd_issue_id=1234,
            gcd_series_id=5678,
            gcd_title="The Amazing Spider-Man",
            gcd_issue_number="300",
            gcd_publisher="Marvel Comics",
            gcd_year=1988,
            name_similarity=0.95,
        )
        defaults.update(overrides)
        return GCDIdentityMatch(**defaults)

    def _gcd_confirmed_session(self, svc, comic_id: str, **match_overrides) -> Dict:
        """Session already through D2's GCD confirm hook (raw-cover path)."""
        session = svc.get_or_create_session(comic_id)
        session["identity"] = {
            "series_name": "Amazing Spider-Man",
            "issue_number": "300",
            "publisher": "Marvel Comics",
            "source": "cover_ocr",
            "verification_state": "gcd_confirmed",
            "gcd_issue_id": 1234,
            "gcd_series_id": 5678,
        }
        import dataclasses
        session["gcd_identity_match"] = dataclasses.asdict(self._gcd_match(**match_overrides))
        return session

    def _verdict(self, **overrides) -> "IdentityMatchVerdict":
        from app.services.cover_identity_validation import IdentityMatchVerdict

        defaults = dict(
            verdict="same_issue",
            confidence=0.9,
            matched_elements=["cover_art", "logo_trade_dress"],
            mismatch_reasons=[],
            model="qwen/qwen3-vl-8b",
            latency_ms=1200.0,
        )
        defaults.update(overrides)
        return IdentityMatchVerdict(**defaults)

    def _stub_reference(self, monkeypatch, path: str = "/tmp/ref_front.jpg", variant: str = "1") -> MagicMock:
        """A catalog with exactly one already-stored, untried variant.

        WO-2026-07-10-F: identity validation walks list_stored_variants
        before fetching anything new, so a single stored variant is enough
        to exercise the single-comparison path most tests want.
        """
        catalog = MagicMock()
        catalog.list_stored_variants.return_value = [
            (variant, path, f"https://example.test/ref-{variant}.jpg")
        ]
        return catalog

    # -- same_issue at/above floor --------------------------------------

    @pytest.mark.asyncio
    async def test_same_issue_above_floor_confirms_and_applies_canonical_values(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        monkeypatch.setattr(
            premium_pipeline_module,
            "validate_identity_against_reference",
            AsyncMock(return_value=self._verdict(verdict="same_issue", confidence=0.9)),
        )

        catalog = self._stub_reference(monkeypatch)
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._gcd_confirmed_session(svc, "identity-validate-confirm")

        verdict = await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert verdict.verdict == "same_issue"
        assert session["identity"]["verification_state"] == "visual_confirmed"
        # Canonical GCD values applied (differ from the OCR-sourced originals)
        assert session["identity"]["series_name"] == "The Amazing Spider-Man"
        assert session["identity"]["year"] == 1988
        assert session["identity"]["issue_number"] == "300"  # unchanged (already matched canonical)

        # Originals preserved through the D1 ledger
        edits = {edit["field"]: edit for edit in session["metadata_edits"]}
        assert edits["identity.series_name"]["original_value"] == "Amazing Spider-Man"
        assert edits["identity.series_name"]["original_source"] == "cover_ocr"
        assert edits["identity.series_name"]["edited_by"] == "clean_cover_validation"
        assert edits["identity.year"]["new_value"] == "1988"
        assert "identity.issue_number" not in edits  # unchanged value, no-op per record_metadata_edit

        assert session["identity_match_verdict"]["verdict"] == "same_issue"
        # WO-2026-07-10-F: the matched variant is recorded session-scoped —
        # this is the only reference the defect-diff fast path may reuse.
        assert session["matched_reference"] == {
            "gcd_issue_id": 1234,
            "side": "front",
            "variant": "1",
            "path": "/tmp/ref_front.jpg",
            "verdict": "same_issue",
            "confidence": 0.9,
        }

    # -- same_issue below floor -------------------------------------------

    @pytest.mark.asyncio
    async def test_same_issue_below_floor_makes_no_changes(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        monkeypatch.setattr(
            premium_pipeline_module,
            "validate_identity_against_reference",
            AsyncMock(return_value=self._verdict(verdict="same_issue", confidence=0.5)),
        )

        catalog = self._stub_reference(monkeypatch)
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._gcd_confirmed_session(svc, "identity-validate-below-floor")

        await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert session["identity"]["verification_state"] == "gcd_confirmed"
        assert session["identity"]["series_name"] == "Amazing Spider-Man"
        assert session.get("metadata_edits", []) == []

    # -- different_issue ---------------------------------------------------

    @pytest.mark.asyncio
    async def test_different_issue_flags_visual_conflict_and_leaves_values_untouched(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        monkeypatch.setattr(
            premium_pipeline_module,
            "validate_identity_against_reference",
            AsyncMock(return_value=self._verdict(
                verdict="different_issue", confidence=0.9,
                matched_elements=[], mismatch_reasons=["cover art does not match"],
            )),
        )

        # WO-2026-07-10-F: exactly one stored variant, and no fetchable
        # candidates left — so this different_issue verdict is the only
        # comparison possible, and variants are exhausted after it.
        catalog = self._stub_reference(monkeypatch)
        catalog.build_coverbrowser_candidates.return_value = []
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._gcd_confirmed_session(svc, "identity-validate-conflict")

        await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert session["identity"]["verification_state"] == "visual_conflict"
        assert session["identity"]["series_name"] == "Amazing Spider-Man"
        assert session["identity"]["issue_number"] == "300"
        assert session.get("metadata_edits", []) == []
        # Never a store-wide rejection — only this session's attempt.
        assert "matched_reference" not in session
        assert session["identity_validation_tried_variants"] == ["1"]

    # -- different_issue retries the next variant, session-scoped ------------

    @pytest.mark.asyncio
    async def test_different_issue_retries_next_untried_variant_then_matches(self, monkeypatch):
        """A variant that mismatches THIS session's photo (e.g. it's a
        different printing/promo variant) is not a permanent rejection —
        validation tries the next not-yet-tried stored variant and can
        still confirm same_issue against it."""
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        verdicts = [
            self._verdict(verdict="different_issue", confidence=0.9, mismatch_reasons=["promo variant"]),
            self._verdict(verdict="same_issue", confidence=0.9),
        ]
        monkeypatch.setattr(
            premium_pipeline_module,
            "validate_identity_against_reference",
            AsyncMock(side_effect=verdicts),
        )

        catalog = MagicMock()
        catalog.list_stored_variants.return_value = [
            ("1", "/tmp/ref_variant_1.jpg", "https://example.test/v1.jpg"),
            ("2", "/tmp/ref_variant_2.jpg", "https://example.test/v2.jpg"),
        ]
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._gcd_confirmed_session(svc, "identity-validate-retry-variant")

        verdict = await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert verdict.verdict == "same_issue"
        assert session["identity"]["verification_state"] == "visual_confirmed"
        assert session["matched_reference"]["variant"] == "2"
        assert session["matched_reference"]["path"] == "/tmp/ref_variant_2.jpg"
        assert session["identity_validation_tried_variants"] == ["1", "2"]
        # No fetch needed — both variants were already stored.
        catalog.fetch_and_store_next_variant.assert_not_called()

    @pytest.mark.asyncio
    async def test_stored_variant_with_duplicate_source_url_is_not_rejudged(self, monkeypatch):
        """2026-07-10 live-run follow-up: position-based variant labels can
        resolve to the SAME CoverBrowser URL (e.g. "44451:front" and
        "44451:front:4" both pointing at .../300-1.jpg). After the first
        label is judged different_issue, the same-URL twin must be skipped
        — one VLM call total, not two."""
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        judge = AsyncMock(return_value=self._verdict(verdict="different_issue", confidence=0.9))
        monkeypatch.setattr(
            premium_pipeline_module, "validate_identity_against_reference", judge,
        )

        catalog = MagicMock()
        catalog.list_stored_variants.return_value = [
            ("1", "/tmp/ref_front.jpg", "https://example.test/300-1.jpg"),
            ("4", "/tmp/ref_front_4.jpg", "https://example.test/300-1.jpg"),
        ]
        catalog.build_coverbrowser_candidates.return_value = []

        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._gcd_confirmed_session(svc, "identity-validate-duplicate-url")

        verdict = await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert verdict.verdict == "different_issue"
        # The same image was judged exactly once, under the first label.
        assert judge.await_count == 1
        assert session["identity_validation_tried_variants"] == ["1"]
        assert "matched_reference" not in session

    @pytest.mark.asyncio
    async def test_different_issue_fetches_a_fresh_variant_when_store_is_exhausted(self, monkeypatch):
        """No more stored variants left untried -> fetch the next
        CoverBrowser candidate not yet tried this session."""
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        verdicts = [
            self._verdict(verdict="different_issue", confidence=0.9),
            self._verdict(verdict="same_issue", confidence=0.9),
        ]
        monkeypatch.setattr(
            premium_pipeline_module,
            "validate_identity_against_reference",
            AsyncMock(side_effect=verdicts),
        )

        catalog = MagicMock()
        catalog.list_stored_variants.return_value = [
            ("1", "/tmp/ref_variant_1.jpg", "https://example.test/v1.jpg")
        ]
        catalog.build_coverbrowser_candidates.return_value = ["candidate-1", "candidate-2"]
        catalog.fetch_and_store_next_variant = AsyncMock(return_value=("2", "/tmp/fetched_variant_2.jpg"))

        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._gcd_confirmed_session(svc, "identity-validate-fetch-next-variant")

        verdict = await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert verdict.verdict == "same_issue"
        assert session["matched_reference"]["variant"] == "2"
        catalog.fetch_and_store_next_variant.assert_awaited_once()
        awaited_call = catalog.fetch_and_store_next_variant.await_args
        assert awaited_call.args[0] == ["candidate-1", "candidate-2"]
        # tried_variants is the same mutable set the outer loop keeps
        # updating (it was {"1"} at call time; the loop adds "2" to the
        # same object right after this call returns).
        assert awaited_call.args[1] == {"1", "2"}

    @pytest.mark.asyncio
    async def test_different_issue_exhausted_variants_is_a_graceful_noop(self, monkeypatch):
        """Every stored variant mismatches and no fresh candidate is
        available -> behave exactly like "no reference available": no-op,
        visual_conflict still applied from the last comparison made."""
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        monkeypatch.setattr(
            premium_pipeline_module,
            "validate_identity_against_reference",
            AsyncMock(return_value=self._verdict(verdict="different_issue", confidence=0.9)),
        )

        catalog = MagicMock()
        catalog.list_stored_variants.return_value = [
            ("1", "/tmp/ref_variant_1.jpg", "https://example.test/v1.jpg")
        ]
        catalog.build_coverbrowser_candidates.return_value = []

        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._gcd_confirmed_session(svc, "identity-validate-variants-exhausted")

        verdict = await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert verdict.verdict == "different_issue"
        assert session["identity"]["verification_state"] == "visual_conflict"
        assert "matched_reference" not in session
        assert session["identity_validation_tried_variants"] == ["1"]

    # -- uncertain -----------------------------------------------------------

    @pytest.mark.asyncio
    async def test_uncertain_sets_needs_user_confirmation_and_leaves_values_untouched(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        monkeypatch.setattr(
            premium_pipeline_module,
            "validate_identity_against_reference",
            AsyncMock(return_value=self._verdict(verdict="uncertain", confidence=0.4)),
        )

        catalog = self._stub_reference(monkeypatch)
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._gcd_confirmed_session(svc, "identity-validate-uncertain")

        await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert session["identity"]["needs_user_confirmation"] is True
        assert session["identity"]["verification_state"] == "gcd_confirmed"
        assert session["identity"]["series_name"] == "Amazing Spider-Man"
        assert session.get("metadata_edits", []) == []

    # -- error / missing reference: graceful no-op ---------------------------

    @pytest.mark.asyncio
    async def test_no_reference_available_is_a_graceful_noop(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        raise_if_called = AsyncMock(side_effect=AssertionError("should not call VLM without a reference"))
        monkeypatch.setattr(premium_pipeline_module, "validate_identity_against_reference", raise_if_called)

        catalog = MagicMock()
        catalog.list_stored_variants.return_value = []
        catalog.build_coverbrowser_candidates.return_value = []
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._gcd_confirmed_session(svc, "identity-validate-no-reference")

        result = await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert result is None
        assert session["identity"]["verification_state"] == "gcd_confirmed"
        assert "identity_match_verdict" not in session

    @pytest.mark.asyncio
    async def test_vlm_error_is_a_graceful_noop(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        monkeypatch.setattr(
            premium_pipeline_module,
            "validate_identity_against_reference",
            AsyncMock(side_effect=RuntimeError("lmstudio_unreachable")),
        )

        catalog = self._stub_reference(monkeypatch)
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._gcd_confirmed_session(svc, "identity-validate-vlm-error")

        result = await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert result is None
        assert session["identity"]["verification_state"] == "gcd_confirmed"
        assert "identity_match_verdict" not in session

    @pytest.mark.asyncio
    async def test_verdict_error_field_leaves_identity_state_untouched(self, monkeypatch):
        """Transport-layer errors return a verdict with .error set rather than raising."""
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        monkeypatch.setattr(
            premium_pipeline_module,
            "validate_identity_against_reference",
            AsyncMock(return_value=self._verdict(
                verdict="uncertain", confidence=0.0, matched_elements=[],
                error="lmstudio_unreachable:boom",
            )),
        )

        catalog = self._stub_reference(monkeypatch)
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._gcd_confirmed_session(svc, "identity-validate-verdict-error")

        verdict = await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert verdict.error is not None
        # Verdict is still recorded (so it's visible for audit) ...
        assert session["identity_match_verdict"]["error"] == "lmstudio_unreachable:boom"
        # ... but no state/value changes were applied off an errored verdict.
        assert session["identity"]["verification_state"] == "gcd_confirmed"
        assert "needs_user_confirmation" not in session["identity"]

    # -- flag off --------------------------------------------------------

    @pytest.mark.asyncio
    async def test_flag_off_stage_not_invoked(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        raise_if_called = AsyncMock(side_effect=AssertionError("should not run when flag is off"))
        monkeypatch.setattr(premium_pipeline_module, "validate_identity_against_reference", raise_if_called)

        catalog = self._stub_reference(monkeypatch)
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._gcd_confirmed_session(svc, "identity-validate-flag-off")

        result = await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        assert result is None
        assert "identity_match_verdict" not in session

    # -- slab sessions: D2's OCR hook never runs, D3 still validates --------

    @pytest.mark.asyncio
    async def test_slab_session_with_label_derived_identity_is_also_validated(self, monkeypatch):
        """Slab-detected sessions skip D2's raw-cover OCR hook entirely, but a
        slab book still carries an identity (e.g. from a cert lookup or
        explicit user confirmation) that D3 must still visually validate —
        using the already-extracted book-window photo, never a label crop.
        """
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        seen_front_path = {}

        async def _record_and_confirm(front_path, reference_path, identity, *, provider=None):
            seen_front_path["front_path"] = front_path
            seen_front_path["reference_path"] = reference_path
            return self._verdict(verdict="same_issue", confidence=0.95)

        monkeypatch.setattr(
            premium_pipeline_module, "validate_identity_against_reference", _record_and_confirm,
        )

        catalog = MagicMock()
        catalog.list_stored_variants.return_value = []
        catalog.is_available.return_value = True
        catalog.confirm_identity.return_value = self._gcd_match()
        catalog.build_coverbrowser_candidates.return_value = ["candidate-1"]
        catalog.fetch_and_store_next_variant = AsyncMock(return_value=("1", "/tmp/slab_ref_front.jpg"))

        svc = PremiumPipelineService(reference_catalog=catalog)
        session = svc.get_or_create_session("identity-validate-slab")
        session["slab_metadata"] = {"is_slabbed": True, "slab_service": "cgc"}
        # Identity established via a label-derived / cert-lookup path — not
        # via D2's raw-cover OCR hook (which is skipped for slab sessions).
        session["identity"] = {
            "series_name": "Amazing Spider-Man",
            "issue_number": "300",
            "source": "user_submitted",
        }

        slab_front_photo = Path("slab_front_window.jpg")
        verdict = await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=slab_front_photo,
        )

        # D3 ran its own GCD confirm (D2's hook never touched this session).
        catalog.confirm_identity.assert_called_once()
        assert verdict.verdict == "same_issue"
        assert session["identity"]["verification_state"] == "visual_confirmed"
        # The caller supplied a book-window photo, never a label crop.
        assert seen_front_path["front_path"] == slab_front_photo
        assert seen_front_path["reference_path"] == "/tmp/slab_ref_front.jpg"

    @pytest.mark.asyncio
    async def test_slab_session_without_identity_is_a_noop(self, monkeypatch):
        """No series/issue identity at all (no cert lookup, no user input yet)
        means D3 has nothing to confirm against — must not error."""
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        raise_if_called = AsyncMock(side_effect=AssertionError("no identity to validate"))
        monkeypatch.setattr(premium_pipeline_module, "validate_identity_against_reference", raise_if_called)

        catalog = MagicMock()
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = svc.get_or_create_session("identity-validate-slab-no-identity")
        session["slab_metadata"] = {"is_slabbed": True, "slab_service": "cgc"}

        result = await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("slab_front.jpg"),
        )

        assert result is None
        catalog.confirm_identity.assert_not_called()

    # -- non-front-flat views are skipped -----------------------------------

    @pytest.mark.asyncio
    async def test_non_front_flat_view_is_skipped(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        raise_if_called = AsyncMock(side_effect=AssertionError("should only run on front_flat"))
        monkeypatch.setattr(premium_pipeline_module, "validate_identity_against_reference", raise_if_called)

        catalog = self._stub_reference(monkeypatch)
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._gcd_confirmed_session(svc, "identity-validate-back-flat")

        result = await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.BACK_FLAT, image_path=Path("back.jpg"),
        )

        assert result is None

    # -- stored local reference reuse: no refetch on second validation ------

    @pytest.mark.asyncio
    async def test_second_validation_for_same_issue_uses_stored_reference_without_refetch(self, monkeypatch):
        import app.services.premium_pipeline as premium_pipeline_module

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        monkeypatch.setattr(
            premium_pipeline_module,
            "validate_identity_against_reference",
            AsyncMock(return_value=self._verdict(verdict="same_issue", confidence=0.9)),
        )

        catalog = MagicMock()
        # First call: nothing stored yet -> fetch path is exercised.
        # Second call: stored copy is returned -> fetch must not be called.
        catalog.list_stored_variants.side_effect = [
            [], [("1", "/tmp/cached_ref_front.jpg", "https://example.test/v1.jpg")]
        ]
        catalog.build_coverbrowser_candidates.return_value = ["candidate-1"]
        catalog.fetch_and_store_next_variant = AsyncMock(return_value=("1", "/tmp/fetched_ref_front.jpg"))

        svc = PremiumPipelineService(reference_catalog=catalog)

        session_a = self._gcd_confirmed_session(svc, "identity-validate-store-a")
        await svc._maybe_validate_clean_cover_identity(
            session=session_a, view=ViewSlot.FRONT_FLAT, image_path=Path("front_a.jpg"),
        )
        assert catalog.fetch_and_store_next_variant.await_count == 1

        session_b = self._gcd_confirmed_session(svc, "identity-validate-store-b")
        await svc._maybe_validate_clean_cover_identity(
            session=session_b, view=ViewSlot.FRONT_FLAT, image_path=Path("front_b.jpg"),
        )
        # Second call found a stored copy — no second fetch.
        assert catalog.fetch_and_store_next_variant.await_count == 1

    # -- wear-vs-identity prompt instruction is present ----------------------

    def test_wear_vs_identity_prompt_instruction_present(self):
        from app.services.cover_identity_validation import IDENTITY_VALIDATION_PROMPT

        lowered = IDENTITY_VALIDATION_PROMPT.lower()
        assert "wear" in lowered
        assert "must never count against a match" in lowered

    # -- end-to-end through the public upload_view() API ---------------------

    @pytest.mark.asyncio
    async def test_upload_view_wires_ocr_and_identity_validation_together(self, tmp_path, monkeypatch):
        """D2 (raw-cover OCR + GCD confirm) and D3 (clean-cover validation)
        chain through the public upload_view() entrypoint, not just via
        directly-called internal methods."""
        import io
        import app.services.premium_pipeline as premium_pipeline_module
        from app.services.cover_identity_ocr import CoverIdentityEvidence

        monkeypatch.setattr(premium_pipeline_module, "UPLOAD_DIR", tmp_path)
        monkeypatch.setenv("INTAKE_VISION_ENABLED", "0")
        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")

        evidence = CoverIdentityEvidence(
            series_title="Amazing Spider-Man", issue_number="300", publisher="Marvel Comics",
            mode_used="title_band",
        )
        monkeypatch.setattr(
            premium_pipeline_module, "extract_cover_identity", AsyncMock(return_value=evidence),
        )
        monkeypatch.setattr(
            premium_pipeline_module,
            "validate_identity_against_reference",
            AsyncMock(return_value=self._verdict(verdict="same_issue", confidence=0.93)),
        )

        catalog = MagicMock()
        catalog.is_available.return_value = True
        catalog.confirm_identity.return_value = self._gcd_match()
        catalog.list_stored_variants.return_value = [
            ("1", "/tmp/e2e_ref_front.jpg", "https://example.test/e2e.jpg")
        ]

        svc = PremiumPipelineService(reference_catalog=catalog)

        buf = io.BytesIO()
        Image.new("RGB", (1600, 2400), (128, 128, 128)).save(buf, format="JPEG")

        status = await svc.upload_view(
            comic_id="identity-e2e", view=ViewSlot.FRONT_FLAT,
            file_bytes=buf.getvalue(), filename="front.jpg",
        )

        session = svc.get_or_create_session("identity-e2e")
        assert status.uploaded is True
        # D2 evidence present
        assert session["cover_identity_evidence"]["series_title"] == "Amazing Spider-Man"
        # D3 verdict present next to it, and applied
        assert session["identity_match_verdict"]["verdict"] == "same_issue"
        assert session["identity"]["verification_state"] == "visual_confirmed"
        assert session["identity"]["series_name"] == "The Amazing Spider-Man"

    # -- status/export exposure (read-only) ----------------------------------

    @pytest.mark.asyncio
    async def test_session_status_exposes_evidence_and_verdict_read_only(self, monkeypatch):
        """Both audit records round-trip through PremiumSessionStatus."""
        import app.services.premium_pipeline as premium_pipeline_module
        from app.services.cover_identity_ocr import CoverIdentityEvidence

        monkeypatch.setenv("INTAKE_IDENTITY_OCR_ENABLED", "1")
        monkeypatch.setattr(
            premium_pipeline_module,
            "validate_identity_against_reference",
            AsyncMock(return_value=self._verdict(
                verdict="uncertain", confidence=0.4, matched_elements=["cover_art"],
                mismatch_reasons=["glare on cover"],
            )),
        )

        catalog = self._stub_reference(monkeypatch)
        svc = PremiumPipelineService(reference_catalog=catalog)
        session = self._gcd_confirmed_session(svc, "identity-status-roundtrip")
        session["cover_identity_evidence"] = CoverIdentityEvidence(
            series_title="Amazing Spider-Man", issue_number="300", mode_used="title_band",
        ).model_dump()

        await svc._maybe_validate_clean_cover_identity(
            session=session, view=ViewSlot.FRONT_FLAT, image_path=Path("front.jpg"),
        )

        status = svc.get_session_status("identity-status-roundtrip")
        assert status.cover_identity_evidence is not None
        assert status.cover_identity_evidence.series_title == "Amazing Spider-Man"
        assert status.identity_match_verdict is not None
        assert status.identity_match_verdict.verdict == "uncertain"
        assert status.identity_match_verdict.matched_elements == ["cover_art"]
        assert status.identity_match_verdict.mismatch_reasons == ["glare on cover"]
        # Round-trips through serialization (API response shape)
        dumped = status.model_dump()
        assert dumped["identity_match_verdict"]["confidence"] == 0.4

    def test_session_status_identity_audit_fields_default_none(self):
        """Flag off / stages never ran: both fields absent (None) on status."""
        svc = PremiumPipelineService()
        status = svc.get_session_status("identity-status-none")
        assert status.cover_identity_evidence is None
        assert status.identity_match_verdict is None
        dumped = status.model_dump()
        assert dumped["cover_identity_evidence"] is None
        assert dumped["identity_match_verdict"] is None
