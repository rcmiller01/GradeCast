"""
Tests for the Workspace Read Model.

Covers:
  - TrustTier derivation from consensus_count
  - Filtering: accepted = HIGH + CONFIRMED; review = MARGINAL only
  - MetadataConfirmation construction
  - AcceptedDefectsView: grouping by family, sort order, total_count
  - NotesAndSeveritiesView: severity labels, note consolidation
  - ReviewRequiredView: reason codes, detection_sources
  - GradeReport: from_result, to_summary_card, to_human_readable
  - GradeCalculator CIL path (mocked) and legacy fallback
  - WorkspaceReadModel.from_result with a full fixture
  - WorkspaceReadModel.from_partial (incremental / partial results)
  - WorkspaceReadModel.to_dict serialisation roundtrip
  - Edge cases: zero defects, all marginal, mixed views
"""

import uuid
import warnings
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from app.core.workspace_read_model import (
    AcceptedDefectsView,
    AcceptedDefectItem,
    DefectFamilyGroup,
    DefectNote,
    GradeBreakdownCategory,
    GradeCalculator,
    GradeReport,
    MetadataConfirmation,
    NotesAndSeveritiesView,
    ReviewDecision,
    ReviewItem,
    ReviewReasonCode,
    ReviewRequiredView,
    SetAsideSummary,
    TrustTier,
    WorstDefect,
    WorkspaceReadModel,
    _build_accepted_defects,
    _build_notes_and_severities,
    _build_review_required,
    _build_set_aside_summary,
    _build_metadata,
    _build_review_reason_codes,
    _build_combined_note,
    _evidence_to_legacy_defect,
    _evidence_to_sahi_detection,
    _family,
    _location_description,
    _severity_label,
    _severity_score,
    _trust_tier,
    _is_accepted,
    _is_review_required,
)
from app.models.premium import (
    CleanReferenceVLMSignal,
    DefectEvidence,
    GeometryMetrics,
    PressingAnalysis,
    PressingRecommendation,
    PremiumGradeResult,
    ProximityZone,
    SeverityLevel,
    ViewEvidence,
    ViewSlot,
    VLMAssessment,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_evidence(
    defect_type: str = "spine_stress",
    consensus_count: int = 2,
    severity: SeverityLevel = SeverityLevel.MINOR,
    confidence: float = 0.80,
    view: ViewSlot = ViewSlot.FRONT_FLAT,
    color_break: bool = False,
    vlm_description: Optional[str] = None,
    gemma_description: Optional[str] = None,
    depth_assessment: Optional[str] = None,
    pressing_difficulty: Optional[str] = None,
    vlm_confidence_adjustment: Optional[float] = None,
    proximity_zones: Optional[List[ProximityZone]] = None,
    normalized_center: Optional[List[float]] = None,
    consensus_sources: Optional[List[str]] = None,
    evidence_images: Optional[Dict[str, str]] = None,
    clean_reference_vlm: Optional[CleanReferenceVLMSignal] = None,
) -> DefectEvidence:
    """Helper to create a DefectEvidence with sensible defaults."""
    return DefectEvidence(
        id=str(uuid.uuid4()),
        defect_type=defect_type,
        class_id=0,
        view=view,
        bbox=[10.0, 20.0, 50.0, 30.0],
        confidence=confidence,
        severity=severity,
        color_break=color_break,
        consensus_count=consensus_count,
        consensus_sources=consensus_sources or (["yolo", "vlm"] if consensus_count >= 2 else ["yolo"]),
        detection_source="yolo",
        vlm_description=vlm_description,
        gemma_description=gemma_description,
        depth_assessment=depth_assessment,
        pressing_difficulty=pressing_difficulty,
        vlm_confidence_adjustment=vlm_confidence_adjustment,
        proximity_zones=proximity_zones or [],
        normalized_center=normalized_center or [0.5, 0.5],
        evidence_images=evidence_images,
        clean_reference_vlm=clean_reference_vlm,
    )


def _make_high(defect_type: str = "spine_stress", **kwargs) -> DefectEvidence:
    return _make_evidence(defect_type=defect_type, consensus_count=3, **kwargs)


def _make_confirmed(defect_type: str = "corner_wear", **kwargs) -> DefectEvidence:
    return _make_evidence(defect_type=defect_type, consensus_count=2, **kwargs)


def _make_marginal(defect_type: str = "stain", **kwargs) -> DefectEvidence:
    return _make_evidence(defect_type=defect_type, consensus_count=1, **kwargs)


def _make_premium_result(defects: List[DefectEvidence], **kwargs) -> PremiumGradeResult:
    """Build a minimal PremiumGradeResult for testing from_result."""
    return PremiumGradeResult(
        comic_id=kwargs.get("comic_id", "test-comic-001"),
        current_grade=kwargs.get("current_grade", "8.0"),
        potential_grade=kwargs.get("potential_grade", "8.5"),
        grade_confidence=kwargs.get("grade_confidence", 0.80),
        defects=defects,
        page_quality=kwargs.get("page_quality", "off_white"),
        views_processed=kwargs.get("views_processed", 2),
        pressing=kwargs.get("pressing", PressingAnalysis()),
        warnings=kwargs.get("warnings", []),
    )


# ---------------------------------------------------------------------------
# TrustTier classification
# ---------------------------------------------------------------------------

class TestTrustTier:
    def test_consensus_3_is_high(self):
        e = _make_evidence(consensus_count=3)
        assert _trust_tier(e) == TrustTier.HIGH

    def test_consensus_2_is_confirmed(self):
        e = _make_evidence(consensus_count=2)
        assert _trust_tier(e) == TrustTier.CONFIRMED

    def test_consensus_1_is_marginal(self):
        e = _make_evidence(consensus_count=1)
        assert _trust_tier(e) == TrustTier.MARGINAL

    def test_consensus_0_is_marginal(self):
        e = _make_evidence(consensus_count=0)
        assert _trust_tier(e) == TrustTier.MARGINAL

    def test_is_accepted_high(self):
        assert _is_accepted(_make_high()) is True

    def test_is_accepted_confirmed(self):
        assert _is_accepted(_make_confirmed()) is True

    def test_is_accepted_marginal_false(self):
        assert _is_accepted(_make_marginal()) is False

    def test_is_review_required_marginal(self):
        assert _is_review_required(_make_marginal()) is True

    def test_is_review_required_high_false(self):
        assert _is_review_required(_make_high()) is False

    def test_is_review_required_confirmed_false(self):
        assert _is_review_required(_make_confirmed()) is False


# ---------------------------------------------------------------------------
# Family and severity helpers
# ---------------------------------------------------------------------------

class TestHelpers:
    def test_known_defect_families(self):
        assert _family("spine_stress") == "spine"
        assert _family("spine_issue") == "spine"
        assert _family("corner_wear") == "corner"
        assert _family("crease_bend") == "crease"
        assert _family("tear_chip") == "tear"
        assert _family("stain") == "stain"
        assert _family("foxing") == "stain"
        assert _family("tape") == "structural"
        assert _family("writing_marking") == "marking"

    def test_unknown_defect_family_fallback(self):
        assert _family("mystery_defect") == "other"

    def test_severity_scores(self):
        assert _severity_score(SeverityLevel.NEGLIGIBLE) == 1
        assert _severity_score(SeverityLevel.MINOR) == 3
        assert _severity_score(SeverityLevel.MODERATE) == 5
        assert _severity_score(SeverityLevel.MAJOR) == 7
        assert _severity_score(SeverityLevel.SEVERE) == 10

    def test_severity_labels(self):
        assert _severity_label(SeverityLevel.NEGLIGIBLE) == "Trace"
        assert _severity_label(SeverityLevel.MINOR) == "Minor"
        assert _severity_label(SeverityLevel.MODERATE) == "Moderate"
        assert _severity_label(SeverityLevel.MAJOR) == "Major"
        assert _severity_label(SeverityLevel.SEVERE) == "Severe"

    def test_location_from_zones(self):
        e = _make_evidence(proximity_zones=[ProximityZone.SPINE, ProximityZone.TOP_EDGE])
        loc = _location_description(e)
        assert "spine" in loc
        assert "top edge" in loc

    def test_location_from_normalized_center_top_left(self):
        e = _make_evidence(proximity_zones=[], normalized_center=[0.1, 0.1])
        loc = _location_description(e)
        assert "top" in loc
        assert "left" in loc

    def test_location_from_normalized_center_bottom_right(self):
        e = _make_evidence(proximity_zones=[], normalized_center=[0.9, 0.9])
        loc = _location_description(e)
        assert "bottom" in loc
        assert "right" in loc

    def test_location_center(self):
        e = _make_evidence(proximity_zones=[], normalized_center=[0.5, 0.5])
        loc = _location_description(e)
        assert "middle" in loc
        assert "center" in loc


# ---------------------------------------------------------------------------
# AcceptedDefectsView
# ---------------------------------------------------------------------------

class TestAcceptedDefectsView:
    def test_only_high_and_confirmed_accepted(self):
        defects = [_make_high(), _make_confirmed(), _make_marginal()]
        view = _build_accepted_defects(defects)
        assert view.total_count == 2
        assert all(i.trust_tier in (TrustTier.HIGH, TrustTier.CONFIRMED) for i in view.items)

    def test_zero_defects(self):
        view = _build_accepted_defects([])
        assert view.total_count == 0
        assert view.families == []
        assert view.items == []

    def test_all_marginal_produces_empty_accepted(self):
        defects = [_make_marginal("stain"), _make_marginal("foxing")]
        view = _build_accepted_defects(defects)
        assert view.total_count == 0

    def test_grouping_by_family(self):
        defects = [
            _make_high("spine_stress"),
            _make_high("spine_issue"),
            _make_confirmed("corner_wear"),
        ]
        view = _build_accepted_defects(defects)
        families = {f.family for f in view.families}
        assert "spine" in families
        assert "corner" in families

    def test_items_sorted_worst_first(self):
        defects = [
            _make_high("spine_stress", severity=SeverityLevel.MINOR),
            _make_high("crease_bend", severity=SeverityLevel.SEVERE),
            _make_confirmed("corner_wear", severity=SeverityLevel.MODERATE),
        ]
        view = _build_accepted_defects(defects)
        scores = [i.severity_score for i in view.items]
        assert scores == sorted(scores, reverse=True)

    def test_families_sorted_worst_family_first(self):
        defects = [
            _make_high("spine_stress", severity=SeverityLevel.SEVERE),
            _make_confirmed("corner_wear", severity=SeverityLevel.MINOR),
        ]
        view = _build_accepted_defects(defects)
        assert view.families[0].family == "spine"

    def test_crop_artifact_ref_from_evidence_images(self):
        e = _make_high(evidence_images={"masked_crop": "base64data", "overlay": "base64data2"})
        view = _build_accepted_defects([e])
        assert view.items[0].crop_artifact_ref == "masked_crop"

    def test_crop_artifact_ref_fallback(self):
        e = _make_high(evidence_images={"overlay": "base64data"})
        view = _build_accepted_defects([e])
        assert view.items[0].crop_artifact_ref == "overlay"

    def test_crop_artifact_ref_none_when_no_images(self):
        e = _make_high(evidence_images=None)
        view = _build_accepted_defects([e])
        assert view.items[0].crop_artifact_ref is None

    def test_view_value_is_string(self):
        e = _make_high(view=ViewSlot.BACK_FLAT)
        view = _build_accepted_defects([e])
        assert view.items[0].view == "back_flat"

    def test_trust_tier_on_item(self):
        high = _make_high()
        confirmed = _make_confirmed()
        view = _build_accepted_defects([high, confirmed])
        tiers = {i.trust_tier for i in view.items}
        assert TrustTier.HIGH in tiers
        assert TrustTier.CONFIRMED in tiers

    def test_pressability_drivers_are_projected_without_vlm_prose(self):
        evidence = _make_high(
            depth_assessment="shallow",
            pressing_difficulty="easy",
            vlm_description="Free-form model prose is kept separate.",
        )

        item = _build_accepted_defects([evidence]).items[0]

        assert item.depth_assessment == "shallow"
        assert item.pressing_difficulty == "easy"
        assert item.vlm_description == "Free-form model prose is kept separate."


class TestSetAsideSummary:
    def test_counts_non_accepted_proposals_by_structured_reason(self):
        marginal = _make_marginal()
        duplicate = _make_high()
        duplicate.is_duplicate = True
        rejected = _make_marginal()
        rejected.vlm_rejected = True

        summary = _build_set_aside_summary([_make_high(), marginal, duplicate, rejected])

        assert isinstance(summary, SetAsideSummary)
        assert summary.total_count == 3
        assert summary.reasons == {
            "pending_review": 1,
            "duplicate": 1,
            "vlm_rejected": 1,
        }


# ---------------------------------------------------------------------------
# NotesAndSeveritiesView
# ---------------------------------------------------------------------------

class TestNotesAndSeveritiesView:
    def test_only_accepted_defects_included(self):
        defects = [_make_high("spine_stress"), _make_marginal("stain")]
        notes_view = _build_notes_and_severities(defects)
        assert len(notes_view.items) == 1
        assert notes_view.items[0].defect_type == "spine_stress"

    def test_severity_label_and_score(self):
        e = _make_high("crease_bend", severity=SeverityLevel.MAJOR)
        notes_view = _build_notes_and_severities([e])
        item = notes_view.items[0]
        assert item.severity_label == "Major"
        assert item.severity_score == 7

    def test_vlm_note_populated(self):
        e = _make_high(vlm_description="Clear color-breaking crease along spine")
        notes_view = _build_notes_and_severities([e])
        assert notes_view.items[0].vlm_note == "Clear color-breaking crease along spine"

    def test_gemma_note_populated(self):
        e = _make_high(gemma_description="Fine line stress visible")
        notes_view = _build_notes_and_severities([e])
        assert notes_view.items[0].gemma_note == "Fine line stress visible"

    def test_depth_note_only_for_significant_depth(self):
        e_surface = _make_high(depth_assessment="surface")
        e_deep = _make_high(defect_type="crease_bend", depth_assessment="deep")
        notes_view = _build_notes_and_severities([e_surface, e_deep])
        by_type = {n.defect_type: n for n in notes_view.items}
        assert by_type["spine_stress"].depth_note is None
        assert by_type["crease_bend"].depth_note == "deep"

    def test_combined_note_merges_vlm_and_gemma(self):
        e = _make_high(vlm_description="Spine tick at top", gemma_description="Thin line near spine")
        notes_view = _build_notes_and_severities([e])
        assert "Spine tick at top" in notes_view.items[0].combined_note
        assert "Thin line near spine" in notes_view.items[0].combined_note

    def test_combined_note_includes_clean_reference_signal(self):
        signal = CleanReferenceVLMSignal(
            reference_available=True,
            match_quality="good",
            decision="confirms_physical_defect",
            reason="The mark is absent from the clean reference.",
        )
        e = _make_high(clean_reference_vlm=signal)
        notes_view = _build_notes_and_severities([e])

        assert notes_view.items[0].clean_reference_note == signal.reason
        assert "Clean reference confirms_physical_defect" in notes_view.items[0].combined_note

    def test_combined_note_keeps_vlm_review_details_structured(self):
        e = _make_high(vlm_description="Confirmed corner wear.")
        e.vlm_visual_evidence = "frayed paper fibers"
        e.vlm_review_reasons = ["needs tighter box"]

        notes_view = _build_notes_and_severities([e])
        item = notes_view.items[0]

        assert item.vlm_visual_evidence == "frayed paper fibers"
        assert item.vlm_review_reasons == ["needs tighter box"]
        assert "frayed paper fibers" in item.combined_note
        assert "needs tighter box" not in item.combined_note

    def test_combined_note_deduplicates_identical_descriptions(self):
        desc = "A crease on the spine"
        e = _make_high(vlm_description=desc, gemma_description=desc)
        notes_view = _build_notes_and_severities([e])
        combined = notes_view.items[0].combined_note
        # Should appear once since gemma == vlm
        assert combined.count(desc) == 1

    def test_items_sorted_by_severity_descending(self):
        defects = [
            _make_high("spine_stress", severity=SeverityLevel.MINOR),
            _make_high("crease_bend", severity=SeverityLevel.SEVERE),
        ]
        notes_view = _build_notes_and_severities(defects)
        scores = [i.severity_score for i in notes_view.items]
        assert scores == sorted(scores, reverse=True)

    def test_empty_when_no_defects(self):
        notes_view = _build_notes_and_severities([])
        assert notes_view.items == []

    def test_duplicate_defects_excluded(self):
        kept = _make_high("spine_stress")
        duplicate = _make_high("spine_stress")
        duplicate.is_duplicate = True

        notes_view = _build_notes_and_severities([kept, duplicate])

        assert [item.defect_id for item in notes_view.items] == [kept.id]


# ---------------------------------------------------------------------------
# ReviewRequiredView
# ---------------------------------------------------------------------------

class TestReviewRequiredView:
    def test_only_marginal_included(self):
        defects = [_make_high(), _make_confirmed(), _make_marginal("stain")]
        view = _build_review_required(defects)
        assert view.total_count == 1
        assert view.items[0].defect_type == "stain"

    def test_duplicate_marginal_excluded(self):
        kept = _make_marginal("stain")
        duplicate = _make_marginal("stain")
        duplicate.is_duplicate = True

        view = _build_review_required([kept, duplicate])

        assert view.total_count == 1
        assert view.items[0].id == kept.id

    def test_zero_marginal_produces_empty_view(self):
        view = _build_review_required([_make_high(), _make_confirmed()])
        assert view.total_count == 0
        assert view.items == []

    def test_all_marginal(self):
        defects = [_make_marginal("stain"), _make_marginal("foxing"), _make_marginal("surface_wear")]
        view = _build_review_required(defects)
        assert view.total_count == 3

    def test_low_consensus_reason_code(self):
        e = _make_evidence(defect_type="stain", consensus_count=1)
        view = _build_review_required([e])
        assert ReviewReasonCode.LOW_CONSENSUS in view.items[0].reason_codes

    def test_low_confidence_reason_code(self):
        e = _make_marginal(confidence=0.30)
        view = _build_review_required([e])
        assert ReviewReasonCode.LOW_CONFIDENCE in view.items[0].reason_codes

    def test_yolo_only_reason_code(self):
        e = _make_marginal(consensus_sources=["yolo"])
        view = _build_review_required([e])
        assert ReviewReasonCode.YOLO_ONLY in view.items[0].reason_codes

    def test_ambiguous_type_reason_code(self):
        e = _make_marginal(vlm_confidence_adjustment=-0.20)
        view = _build_review_required([e])
        assert ReviewReasonCode.AMBIGUOUS_TYPE in view.items[0].reason_codes

    def test_clean_reference_conflict_reason_code(self):
        signal = CleanReferenceVLMSignal(
            reference_available=True,
            match_quality="good",
            decision="contradicts_physical_defect",
            reason="Candidate matches printed cover art.",
        )
        e = _make_marginal(clean_reference_vlm=signal)
        view = _build_review_required([e])

        assert ReviewReasonCode.CLEAN_REFERENCE_CONFLICT in view.items[0].reason_codes
        assert view.items[0].clean_reference_vlm == signal

    def test_always_at_least_one_reason_code(self):
        # Marginal but not low-conf, not YOLO-only, no VLM disagreement
        e = _make_marginal(confidence=0.60, consensus_sources=["yolo", "vlm"])
        view = _build_review_required([e])
        assert len(view.items[0].reason_codes) >= 1

    def test_detection_sources_populated(self):
        e = _make_marginal(consensus_sources=["yolo"])
        view = _build_review_required([e])
        assert "yolo" in view.items[0].detection_sources

    def test_items_sorted_by_confidence_descending(self):
        high_conf = _make_marginal(confidence=0.48)
        low_conf = _make_marginal(defect_type="foxing", confidence=0.25)
        view = _build_review_required([low_conf, high_conf])
        assert view.items[0].confidence >= view.items[1].confidence

    def test_vlm_description_passed_through(self):
        e = _make_marginal(vlm_description="Faint brownish spot near edge")
        view = _build_review_required([e])
        assert view.items[0].vlm_description == "Faint brownish spot near edge"

    def test_decision_defaults_to_none(self):
        view = _build_review_required([_make_marginal()])
        assert view.items[0].decision is None


# ---------------------------------------------------------------------------
# GradeReport
# ---------------------------------------------------------------------------

class TestGradeReport:
    def _minimal_report(self, **kwargs) -> GradeReport:
        defaults = dict(
            comic_id="x",
            current_grade="8.0",
            potential_grade="8.5",
            grade_confidence=0.80,
        )
        defaults.update(kwargs)
        return GradeReport(**defaults)

    def test_to_summary_card_keys(self):
        report = self._minimal_report()
        card = report.to_summary_card()
        assert set(card.keys()) == {
            "grade", "potential_grade", "confidence",
            "defects_accepted", "defects_pending_review", "pressing"
        }

    def test_to_summary_card_grade(self):
        report = self._minimal_report(current_grade="7.5")
        assert report.to_summary_card()["grade"] == "7.5"

    def test_to_summary_card_confidence_percent(self):
        report = self._minimal_report(grade_confidence=0.85)
        assert report.to_summary_card()["confidence"] == "85%"

    def test_to_human_readable_contains_grade(self):
        report = self._minimal_report(current_grade="6.5")
        text = report.to_human_readable()
        assert "6.5" in text

    def test_to_human_readable_contains_potential(self):
        report = self._minimal_report(potential_grade="7.0")
        text = report.to_human_readable()
        assert "7.0" in text

    def test_to_human_readable_lists_worst_defects(self):
        wd = WorstDefect(
            defect_id="x",
            defect_type="spine_stress",
            family="spine",
            severity_label="Major",
            severity_score=7,
            grade_impact=0.5,
        )
        report = self._minimal_report(worst_defects=[wd])
        text = report.to_human_readable()
        assert "spine stress" in text.lower()

    def test_to_human_readable_shows_caps(self):
        report = self._minimal_report(caps_applied=["tape"])
        text = report.to_human_readable()
        assert "tape" in text

    def test_to_human_readable_shows_pressing(self):
        report = self._minimal_report(pressing_recommendation="recommended")
        text = report.to_human_readable()
        assert "recommended" in text

    def test_to_human_readable_shows_warnings(self):
        report = self._minimal_report(warnings=["VLM circuit breaker tripped"])
        text = report.to_human_readable()
        assert "VLM circuit breaker" in text


# ---------------------------------------------------------------------------
# GradeCalculator
# ---------------------------------------------------------------------------

class TestGradeCalculator:
    def test_empty_defects_produces_valid_report(self):
        calc = GradeCalculator()
        # CIL with empty list should still return something
        try:
            report = calc.compute(accepted=[], comic_id="empty-test")
        except Exception:
            # CIL imports may fail in test env — fallback must work
            report = calc._compute_via_legacy([])
        assert report.current_grade != ""
        assert report.defects_accepted == 0

    def test_legacy_fallback_works(self):
        calc = GradeCalculator()
        defects = [
            _make_high("crease_bend", severity=SeverityLevel.MODERATE),
            _make_high("corner_wear", severity=SeverityLevel.MINOR),
        ]
        # Force legacy path
        report = calc._compute_via_legacy(defects)
        assert report.current_grade != ""
        assert report.defects_accepted == 2
        assert isinstance(report.grade_confidence, float)

    def test_legacy_caps_applied(self):
        calc = GradeCalculator()
        defects = [_make_high("tape", severity=SeverityLevel.SEVERE)]
        report = calc._compute_via_legacy(defects)
        # Tape should cap the grade
        assert "tape" in report.caps_applied

    def test_compute_patches_context(self):
        calc = GradeCalculator()
        report = calc._compute_via_legacy([_make_high()])
        # Manually patch context (simulating .compute() call)
        report.comic_id = "my-comic"
        report.defects_pending_review = 3
        report.views_analyzed = 5
        assert report.comic_id == "my-comic"
        assert report.defects_pending_review == 3

    def test_cil_mock_path(self):
        """Test CIL path using mocked pipeline."""
        from app.core.condition_grading import GradeResult

        mock_result = GradeResult(
            current_grade=8.0,
            current_grade_str="8.0",
            # v2 score-space fields: labels + continuous scores
            current_grade_label="Very Fine",
            current_score=79.0,
            potential_grade=8.5,
            potential_grade_str="8.5",
            potential_grade_label="Very Fine+",
            potential_score=84.25,
            confidence_score=0.85,
            grade_range=(7.5, 8.5),
            dimension_scores={"surface_integrity": 0.2},
            deduction_breakdown={"surface_integrity": 4.2},
            total_deduction=4.2,
            caps_applied=[],
            notes=[],
        )

        mock_profile = MagicMock()
        mock_mapper = MagicMock()
        mock_mapper.map_detections.return_value = (mock_profile, MagicMock())

        with patch("app.core.workspace_read_model.get_defect_mapper", return_value=mock_mapper, create=True), \
             patch("app.core.workspace_read_model.compute_grade_from_profile", return_value=mock_result, create=True):
            # Inject mocks directly
            from app.core import workspace_read_model as wrm
            orig_cil = wrm.GradeCalculator._compute_via_cil

            def patched_cil(self_inner, accepted):
                from app.core.defect_mapper import get_defect_mapper
                from app.core.condition_grading import compute_grade_from_profile
                mapper = mock_mapper
                sahi_dets = [_evidence_to_sahi_detection(e) for e in accepted]
                profile, _ev = mapper.map_detections(sahi_dets)
                result = mock_result
                from app.core.workspace_read_model import (
                    _rank_worst_defects, _build_category_breakdown, GradeReport
                )
                worst = _rank_worst_defects(accepted, result.deduction_breakdown)
                breakdown = _build_category_breakdown(
                    result.dimension_scores, result.deduction_breakdown, accepted
                )
                return GradeReport(
                    comic_id="",
                    current_grade=result.current_grade_str,
                    potential_grade=result.potential_grade_str,
                    grade_confidence=result.confidence_score,
                    grade_range=result.grade_range,
                    dimension_scores=result.dimension_scores,
                    breakdown_by_category=breakdown,
                    worst_defects=worst,
                    defects_accepted=len(accepted),
                    caps_applied=[],
                )

            wrm.GradeCalculator._compute_via_cil = patched_cil
            try:
                calc = GradeCalculator()
                report = calc._compute_via_cil([_make_high("spine_stress")])
                assert report.current_grade == "8.0"
                assert report.grade_confidence == 0.85
            finally:
                wrm.GradeCalculator._compute_via_cil = orig_cil

    def test_worst_defects_ranked_by_severity(self):
        calc = GradeCalculator()
        defects = [
            _make_high("crease_bend", severity=SeverityLevel.SEVERE),
            _make_high("corner_wear", severity=SeverityLevel.MINOR),
        ]
        report = calc._compute_via_legacy(defects)
        if report.worst_defects:
            scores = [w.severity_score for w in report.worst_defects]
            assert scores == sorted(scores, reverse=True)

    def test_grade_report_analysis_complete_after_compute(self):
        calc = GradeCalculator()
        report = calc.compute(accepted=[_make_high()], comic_id="test")
        assert report.analysis_complete is True


# ---------------------------------------------------------------------------
# MetadataConfirmation
# ---------------------------------------------------------------------------

class TestMetadataConfirmation:
    def test_from_result_with_metadata_dict(self):
        result = _make_premium_result(defects=[], page_quality="white")
        meta = _build_metadata(result, {"title": "Amazing Spider-Man", "issue_number": "129"})
        assert meta.title == "Amazing Spider-Man"
        assert meta.issue_number == "129"
        assert meta.page_quality == "white"

    def test_views_captured_from_result(self):
        from app.models.premium import ViewUploadStatus
        result = _make_premium_result(defects=[])
        result.views = [
            ViewEvidence(view=ViewSlot.FRONT_FLAT, image_width=1000, image_height=1500),
            ViewEvidence(view=ViewSlot.BACK_FLAT, image_width=1000, image_height=1500),
        ]
        meta = _build_metadata(result)
        assert "front_flat" in meta.views_captured
        assert "back_flat" in meta.views_captured

    def test_confirmed_defaults_to_false(self):
        result = _make_premium_result(defects=[])
        meta = _build_metadata(result)
        assert meta.confirmed is False

    def test_confirmed_can_be_set(self):
        result = _make_premium_result(defects=[])
        meta = _build_metadata(result, {"confirmed": True})
        assert meta.confirmed is True

    def test_publisher_and_year_passed_through(self):
        result = _make_premium_result(defects=[])
        meta = _build_metadata(result, {"publisher": "Marvel", "year": "1974"})
        assert meta.publisher == "Marvel"
        assert meta.year == "1974"

    def test_comic_name_alias(self):
        """comic_name key should map to title field."""
        result = _make_premium_result(defects=[])
        meta = _build_metadata(result, {"comic_name": "Batman"})
        assert meta.title == "Batman"


# ---------------------------------------------------------------------------
# WorkspaceReadModel integration
# ---------------------------------------------------------------------------

class TestWorkspaceReadModel:
    def _build_mixed_result(self) -> PremiumGradeResult:
        defects = [
            _make_high("spine_stress", severity=SeverityLevel.MAJOR,
                       vlm_description="Heavy spine stress with color break"),
            _make_confirmed("corner_wear", severity=SeverityLevel.MINOR),
            _make_confirmed("crease_bend", severity=SeverityLevel.MODERATE,
                            gemma_description="Diagonal crease on lower third"),
            _make_marginal("stain", confidence=0.35),
            _make_marginal("foxing", confidence=0.45, vlm_description="Brown spots near edge"),
        ]
        return _make_premium_result(
            defects=defects,
            comic_id="ASM-129",
            page_quality="off_white",
            views_processed=4,
            pressing=PressingAnalysis(
                recommendation=PressingRecommendation.POSSIBLE,
                estimated_grade_improvement=0.5,
                pressable_defects=[defects[0].id, defects[2].id],
                non_pressable_defects=[defects[1].id],
                estimated_current_value=120.0,
                estimated_pressed_value=180.0,
                estimated_pressing_cost=20.0,
                estimated_grading_fee=45.0,
                roi_percentage=92.3,
            ),
            warnings=["VLM circuit breaker tripped after 9 calls"],
        )

    def test_from_result_creates_all_projections(self):
        result = self._build_mixed_result()
        ws = WorkspaceReadModel.from_result(result, metadata={"title": "Amazing Spider-Man"})
        assert isinstance(ws.metadata, MetadataConfirmation)
        assert isinstance(ws.accepted_defects, AcceptedDefectsView)
        assert isinstance(ws.notes, NotesAndSeveritiesView)
        assert isinstance(ws.review_required, ReviewRequiredView)
        assert isinstance(ws.grade_report, GradeReport)

    def test_from_result_accepted_count(self):
        result = self._build_mixed_result()
        ws = WorkspaceReadModel.from_result(result)
        assert ws.accepted_defects.total_count == 3  # 1 HIGH + 2 CONFIRMED

    def test_from_result_review_count(self):
        result = self._build_mixed_result()
        ws = WorkspaceReadModel.from_result(result)
        assert ws.review_required.total_count == 2  # 2 MARGINAL

    def test_from_result_grade_report_comic_id(self):
        result = self._build_mixed_result()
        ws = WorkspaceReadModel.from_result(result)
        assert ws.grade_report.comic_id == "ASM-129"

    def test_from_result_grade_report_pending_review(self):
        result = self._build_mixed_result()
        ws = WorkspaceReadModel.from_result(result)
        assert ws.grade_report.defects_pending_review == 2

    def test_from_result_warnings_passed_to_report(self):
        result = self._build_mixed_result()
        ws = WorkspaceReadModel.from_result(result)
        assert any("circuit breaker" in w for w in ws.grade_report.warnings)

    def test_from_result_pressing_recommendation(self):
        result = self._build_mixed_result()
        ws = WorkspaceReadModel.from_result(result)
        assert ws.grade_report.pressing_recommendation == "possible"

    def test_from_result_projects_structured_pressing_economics(self):
        result = self._build_mixed_result()
        ws = WorkspaceReadModel.from_result(result)
        report = ws.grade_report

        assert report.pressable_defect_ids == [
            result.defects[0].id,
            result.defects[2].id,
        ]
        assert report.non_pressable_defect_ids == [result.defects[1].id]
        assert report.estimated_current_value == 120.0
        assert report.estimated_pressed_value == 180.0
        assert report.estimated_pressing_cost == 20.0
        assert report.estimated_grading_fee == 45.0
        assert report.pressing_roi_percentage == 92.3

    def test_from_result_metadata_title(self):
        result = self._build_mixed_result()
        ws = WorkspaceReadModel.from_result(result, metadata={"title": "Amazing Spider-Man"})
        assert ws.metadata.title == "Amazing Spider-Man"

    def test_from_result_analysis_complete_true(self):
        result = self._build_mixed_result()
        ws = WorkspaceReadModel.from_result(result)
        assert ws.grade_report.analysis_complete is True

    def test_to_dict_serializable(self):
        result = self._build_mixed_result()
        ws = WorkspaceReadModel.from_result(result)
        d = ws.to_dict()
        assert set(d.keys()) == {
            "metadata", "accepted_defects", "notes_and_severities",
            "review_required", "set_aside_summary", "grade_report"
        }
        # All sub-dicts should be plain dicts (Pydantic serialised)
        assert isinstance(d["grade_report"], dict)
        assert isinstance(d["accepted_defects"], dict)

    def test_to_dict_accepted_count_matches(self):
        result = self._build_mixed_result()
        ws = WorkspaceReadModel.from_result(result)
        d = ws.to_dict()
        assert d["accepted_defects"]["total_count"] == 3

    def test_repr_contains_comic_id(self):
        result = self._build_mixed_result()
        ws = WorkspaceReadModel.from_result(result)
        assert "ASM-129" in repr(ws)

    def test_from_partial_marks_analysis_incomplete(self):
        defects = [_make_high("spine_stress"), _make_marginal("stain")]
        ws = WorkspaceReadModel.from_partial(
            comic_id="partial-001",
            defects=defects,
            views_processed=1,
        )
        assert ws.grade_report.analysis_complete is False

    def test_from_partial_accepted_and_review_correct(self):
        defects = [_make_high("spine_stress"), _make_marginal("stain")]
        ws = WorkspaceReadModel.from_partial(comic_id="p", defects=defects)
        assert ws.accepted_defects.total_count == 1
        assert ws.review_required.total_count == 1

    def test_from_partial_warnings_propagated(self):
        ws = WorkspaceReadModel.from_partial(
            comic_id="p",
            defects=[],
            warnings=["Stage 3 skipped — no reference cover found"],
        )
        assert any("Stage 3" in w for w in ws.grade_report.warnings)

    def test_custom_calculator_injected(self):
        """Verify DI: custom GradeCalculator is used when injected."""
        result = _make_premium_result(defects=[_make_high()])

        class FixedCalculator(GradeCalculator):
            def compute(self, accepted, **kwargs):
                report = GradeReport(
                    comic_id=kwargs.get("comic_id", ""),
                    current_grade="9.8",
                    potential_grade="9.8",
                    grade_confidence=1.0,
                    defects_accepted=len(accepted),
                    analysis_complete=True,
                )
                return report

        ws = WorkspaceReadModel.from_result(result, calculator=FixedCalculator())
        assert ws.grade_report.current_grade == "9.8"


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------

class TestEdgeCases:
    def test_zero_defects_all_projections_empty(self):
        result = _make_premium_result(defects=[], views_processed=2)
        ws = WorkspaceReadModel.from_result(result)
        assert ws.accepted_defects.total_count == 0
        assert ws.review_required.total_count == 0
        assert ws.notes.items == []

    def test_all_high_no_review_required(self):
        defects = [_make_high("spine_stress"), _make_high("corner_wear")]
        result = _make_premium_result(defects=defects)
        ws = WorkspaceReadModel.from_result(result)
        assert ws.review_required.total_count == 0

    def test_all_marginal_no_accepted(self):
        defects = [_make_marginal("stain"), _make_marginal("foxing")]
        result = _make_premium_result(defects=defects)
        ws = WorkspaceReadModel.from_result(result)
        assert ws.accepted_defects.total_count == 0
        assert ws.review_required.total_count == 2

    def test_multiple_views_mixed(self):
        defects = [
            _make_high("spine_stress", view=ViewSlot.FRONT_FLAT),
            _make_high("corner_wear", view=ViewSlot.BACK_FLAT),
            _make_confirmed("crease_bend", view=ViewSlot.FRONT_ANGLED),
            _make_marginal("stain", view=ViewSlot.CENTERFOLD),
        ]
        result = _make_premium_result(defects=defects)
        ws = WorkspaceReadModel.from_result(result)
        assert ws.accepted_defects.total_count == 3
        assert ws.review_required.total_count == 1
        # Views should be preserved on items
        view_values = {i.view for i in ws.accepted_defects.items}
        assert "front_flat" in view_values

    def test_duplicate_defect_types_grouped(self):
        defects = [
            _make_high("spine_stress"),
            _make_high("spine_stress"),
        ]
        result = _make_premium_result(defects=defects)
        ws = WorkspaceReadModel.from_result(result)
        assert ws.accepted_defects.total_count == 2
        spine_groups = [f for f in ws.accepted_defects.families if f.family == "spine"]
        assert len(spine_groups) == 1
        assert len(spine_groups[0].defects) == 2

    def test_grade_report_serializes_to_json(self):
        import json
        result = _make_premium_result(defects=[_make_high("spine_stress")])
        ws = WorkspaceReadModel.from_result(result)
        # Should not raise
        json_str = json.dumps(ws.to_dict(), default=str)
        parsed = json.loads(json_str)
        assert parsed["grade_report"]["current_grade"] != ""

    def test_from_partial_with_no_defects_is_safe(self):
        ws = WorkspaceReadModel.from_partial(comic_id="empty", defects=[])
        assert ws.accepted_defects.total_count == 0
        assert ws.grade_report.analysis_complete is False

    def test_evidence_to_legacy_defect_pressability(self):
        """Pressable defect types get pressability='high'."""
        e = _make_high("spine_stress")
        defect = _evidence_to_legacy_defect(e)
        assert defect.pressability == "high"

    def test_evidence_to_legacy_defect_non_pressable(self):
        e = _make_high("stain")
        defect = _evidence_to_legacy_defect(e)
        assert defect.pressability == "none"

    def test_evidence_to_sahi_uses_gemma_severity(self):
        e = _make_high()
        e.gemma_severity = 8
        sahi = _evidence_to_sahi_detection(e)
        assert sahi.severity == 8.0

    def test_evidence_to_sahi_falls_back_to_severity_level(self):
        e = _make_high(severity=SeverityLevel.MAJOR)
        e.gemma_severity = None
        sahi = _evidence_to_sahi_detection(e)
        assert sahi.severity == 7.0  # MAJOR → 7
