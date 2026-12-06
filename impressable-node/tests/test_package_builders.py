"""
Tests for GradingInputPackage and ValuationInputPackage.

Covers:
  - Normal build from completed WorkspaceReadModel
  - to_dict() structure and required keys
  - to_json() round-trip validity
  - Fallback / edge cases:
      review_blocked  — partial=True populates blocked_items, marks provisional
      partial_complete — coverage indicators reflect missing views
      no_defects      — valid high-grade comic; empty defect list; grade present
      all_rejected    — every detection a false positive; empty defects; grade ok
  - GradingInputPackage: severity_by_family grouping correctness
  - ValuationInputPackage: defect_summary.by_family, review_status, image_quality
  - build_packages() convenience function returns both package types
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from app.core.package_builders import (
    PACKAGE_SCHEMA_VERSION,
    GradingInputPackage,
    ValuationInputPackage,
    build_packages,
)
from app.core.workspace_read_model import (
    AcceptedDefectItem,
    AcceptedDefectsView,
    DefectFamilyGroup,
    DefectNote,
    GradeBreakdownCategory,
    GradeReport,
    MetadataConfirmation,
    NotesAndSeveritiesView,
    ReviewDecision,
    ReviewItem,
    ReviewReasonCode,
    ReviewRequiredView,
    TrustTier,
    WorstDefect,
    WorkspaceReadModel,
)


# ---------------------------------------------------------------------------
# Fixtures — build WorkspaceReadModel without the full pipeline
# ---------------------------------------------------------------------------

def _metadata(
    comic_id: str = "test-001",
    title: str = "Amazing Spider-Man",
    issue_number: str = "129",
    publisher: str = "Marvel",
    year: str = "1974",
    variant: Optional[str] = None,
    confirmed: bool = True,
    page_quality: str = "off_white",
    views_captured: Optional[List[str]] = None,
) -> MetadataConfirmation:
    return MetadataConfirmation(
        comic_id=comic_id,
        title=title,
        issue_number=issue_number,
        publisher=publisher,
        year=year,
        variant=variant,
        confirmed=confirmed,
        page_quality=page_quality,
        views_captured=views_captured or ["front_flat", "back_flat", "front_angled", "back_angled"],
    )


def _accepted_item(
    defect_type: str = "spine_stress",
    family: str = "spine",
    severity_label: str = "Minor",
    severity_score: int = 3,
    color_break: bool = False,
    trust_tier: TrustTier = TrustTier.CONFIRMED,
    view: str = "front_flat",
) -> AcceptedDefectItem:
    return AcceptedDefectItem(
        id=str(uuid.uuid4()),
        defect_type=defect_type,
        family=family,
        trust_tier=trust_tier,
        view=view,
        location="top-center",
        bbox=[10.0, 20.0, 50.0, 30.0],
        severity_label=severity_label,
        severity_score=severity_score,
        confidence=0.82,
        color_break=color_break,
    )


def _review_item(
    defect_type: str = "stain",
    family: str = "stain",
    decision: Optional[ReviewDecision] = None,
) -> ReviewItem:
    return ReviewItem(
        id=str(uuid.uuid4()),
        defect_type=defect_type,
        family=family,
        view="back_flat",
        bbox=[5.0, 10.0, 20.0, 15.0],
        confidence=0.45,
        reason_codes=[ReviewReasonCode.LOW_CONSENSUS],
        detection_sources=["yolo"],
        decision=decision,
    )


def _grade_report(
    comic_id: str = "test-001",
    current_grade: str = "7.0",
    potential_grade: str = "7.5",
    grade_confidence: float = 0.78,
    defects_accepted: int = 2,
    defects_pending_review: int = 0,
    views_analyzed: int = 4,
    analysis_complete: bool = True,
    warnings: Optional[List[str]] = None,
    pressing_recommendation: Optional[str] = None,
    pressing_improvement: Optional[float] = None,
    caps_applied: Optional[List[str]] = None,
    breakdown_by_category: Optional[List[GradeBreakdownCategory]] = None,
    worst_defects: Optional[List[WorstDefect]] = None,
) -> GradeReport:
    return GradeReport(
        comic_id=comic_id,
        current_grade=current_grade,
        potential_grade=potential_grade,
        grade_confidence=grade_confidence,
        defects_accepted=defects_accepted,
        defects_pending_review=defects_pending_review,
        views_analyzed=views_analyzed,
        analysis_complete=analysis_complete,
        warnings=list(warnings or []),
        pressing_recommendation=pressing_recommendation,
        pressing_improvement=pressing_improvement,
        caps_applied=list(caps_applied or []),
        breakdown_by_category=breakdown_by_category or [],
        worst_defects=worst_defects or [],
    )


def _workspace(
    accepted_items: Optional[List[AcceptedDefectItem]] = None,
    review_items: Optional[List[ReviewItem]] = None,
    grade_report: Optional[GradeReport] = None,
    metadata: Optional[MetadataConfirmation] = None,
) -> WorkspaceReadModel:
    """Build a WorkspaceReadModel directly without running the pipeline."""
    acc_items = accepted_items or []
    rev_items = review_items or []

    # Build family groups from accepted items
    family_map: Dict[str, List[AcceptedDefectItem]] = {}
    for item in acc_items:
        family_map.setdefault(item.family, []).append(item)
    families = [
        DefectFamilyGroup(family=fam, defects=items)
        for fam, items in sorted(family_map.items())
    ]

    accepted_view = AcceptedDefectsView(
        total_count=len(acc_items),
        families=families,
        items=acc_items,
    )
    notes_view = NotesAndSeveritiesView(
        items=[
            DefectNote(
                defect_id=item.id,
                defect_type=item.defect_type,
                severity_label=item.severity_label,
                severity_score=item.severity_score,
                view=item.view,
            )
            for item in acc_items
        ]
    )
    review_view = ReviewRequiredView(
        total_count=len(rev_items),
        items=rev_items,
    )

    gr = grade_report or _grade_report(
        defects_accepted=len(acc_items),
        defects_pending_review=len(rev_items),
    )
    meta = metadata or _metadata()

    return WorkspaceReadModel(
        metadata=meta,
        accepted_defects=accepted_view,
        notes=notes_view,
        review_required=review_view,
        grade_report=gr,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _typical_workspace() -> WorkspaceReadModel:
    """A realistic workspace with 2 accepted defects and no review items."""
    items = [
        _accepted_item("spine_stress", "spine", "Minor", 3, color_break=False),
        _accepted_item("corner_wear", "corner", "Moderate", 5, color_break=True, trust_tier=TrustTier.HIGH),
    ]
    gr = _grade_report(
        defects_accepted=2,
        breakdown_by_category=[
            GradeBreakdownCategory(
                category="structural",
                dimension_score=0.3,
                deduction=0.5,
                worst_defect_types=["spine_stress"],
            ),
            GradeBreakdownCategory(
                category="cosmetic",
                dimension_score=0.2,
                deduction=0.3,
                worst_defect_types=["corner_wear"],
            ),
        ],
        worst_defects=[
            WorstDefect(
                defect_id=items[1].id,
                defect_type="corner_wear",
                family="corner",
                severity_label="Moderate",
                severity_score=5,
                grade_impact=0.3,
            )
        ],
    )
    return _workspace(accepted_items=items, grade_report=gr)


# ===========================================================================
# GradingInputPackage
# ===========================================================================

class TestGradingInputPackage:

    def test_schema_version_set(self):
        pkg = GradingInputPackage(_typical_workspace())
        assert pkg.schema_version == PACKAGE_SCHEMA_VERSION

    def test_comic_id_propagated(self):
        ws = _typical_workspace()
        pkg = GradingInputPackage(ws)
        assert pkg.comic_id == ws.metadata.comic_id

    def test_metadata_fields_present(self):
        ws = _typical_workspace()
        pkg = GradingInputPackage(ws)
        meta = pkg.metadata
        assert meta["title"] == "Amazing Spider-Man"
        assert meta["issue_number"] == "129"
        assert meta["publisher"] == "Marvel"
        assert meta["year"] == "1974"
        assert meta["confirmed"] is True

    def test_accepted_defects_list_length(self):
        ws = _typical_workspace()
        pkg = GradingInputPackage(ws)
        assert len(pkg.accepted_defects) == 2

    def test_accepted_defect_entry_keys(self):
        ws = _typical_workspace()
        pkg = GradingInputPackage(ws)
        entry = pkg.accepted_defects[0]
        for key in ("id", "defect_type", "family", "trust_tier", "view",
                    "location", "bbox", "severity_label", "severity_score",
                    "color_break", "confidence"):
            assert key in entry, f"Missing key: {key}"

    def test_severity_by_family_grouping(self):
        items = [
            _accepted_item("spine_stress", "spine"),
            _accepted_item("spine_issue", "spine"),
            _accepted_item("corner_wear", "corner"),
        ]
        ws = _workspace(accepted_items=items)
        pkg = GradingInputPackage(ws)
        assert "spine" in pkg.severity_by_family
        assert "corner" in pkg.severity_by_family
        assert len(pkg.severity_by_family["spine"]) == 2
        assert len(pkg.severity_by_family["corner"]) == 1

    def test_coverage_indicators_present(self):
        ws = _typical_workspace()
        pkg = GradingInputPackage(ws)
        cov = pkg.coverage
        assert "views_captured" in cov
        assert "views_missing" in cov
        assert "analysis_complete" in cov
        assert "pipeline_warnings" in cov

    def test_coverage_missing_views(self):
        # Only 2 views captured — front/back angled are missing
        meta = _metadata(views_captured=["front_flat", "back_flat"])
        ws = _workspace(metadata=meta)
        pkg = GradingInputPackage(ws)
        assert "front_angled" in pkg.coverage["views_missing"]
        assert "back_angled" in pkg.coverage["views_missing"]

    def test_blocked_items_empty_when_not_partial(self):
        rev = [_review_item()]
        ws = _workspace(review_items=rev)
        pkg = GradingInputPackage(ws, partial=False)
        assert pkg.blocked_items == []
        assert pkg.partial is False

    def test_partial_flag_populates_blocked_items(self):
        rev = [_review_item("stain", "stain"), _review_item("foxing", "stain")]
        ws = _workspace(review_items=rev)
        pkg = GradingInputPackage(ws, partial=True)
        assert pkg.partial is True
        assert len(pkg.blocked_items) == 2
        item = pkg.blocked_items[0]
        assert "id" in item
        assert "defect_type" in item
        assert "reason_codes" in item

    def test_provisional_grade_when_partial(self):
        ws = _workspace(review_items=[_review_item()])
        pkg = GradingInputPackage(ws, partial=True)
        assert pkg.provisional_grade is True

    def test_provisional_grade_false_when_complete(self):
        ws = _typical_workspace()
        pkg = GradingInputPackage(ws, partial=False)
        assert pkg.provisional_grade is False

    def test_provisional_grade_when_analysis_incomplete(self):
        gr = _grade_report(analysis_complete=False)
        ws = _workspace(grade_report=gr)
        pkg = GradingInputPackage(ws)
        assert pkg.provisional_grade is True

    def test_to_dict_is_json_serializable(self):
        ws = _typical_workspace()
        pkg = GradingInputPackage(ws)
        d = pkg.to_dict()
        assert isinstance(d, dict)
        # Must not raise
        json_str = json.dumps(d)
        assert isinstance(json_str, str)

    def test_to_dict_required_keys(self):
        ws = _typical_workspace()
        d = GradingInputPackage(ws).to_dict()
        for key in (
            "schema_version", "built_at", "comic_id", "partial",
            "provisional_grade", "metadata", "accepted_defects",
            "severity_by_family", "blocked_items", "coverage",
            "grade_report_snapshot",
        ):
            assert key in d, f"Missing top-level key: {key}"

    def test_to_json_round_trip(self):
        ws = _typical_workspace()
        pkg = GradingInputPackage(ws)
        raw = pkg.to_json()
        parsed = json.loads(raw)
        assert parsed["comic_id"] == ws.metadata.comic_id
        assert parsed["schema_version"] == PACKAGE_SCHEMA_VERSION

    def test_no_defects_valid_package(self):
        """High-grade comic with zero defects — package must still be buildable."""
        gr = _grade_report(
            current_grade="9.8",
            potential_grade="9.8",
            defects_accepted=0,
        )
        ws = _workspace(accepted_items=[], grade_report=gr)
        pkg = GradingInputPackage(ws)
        assert pkg.accepted_defects == []
        assert pkg.severity_by_family == {}
        assert pkg.blocked_items == []
        d = pkg.to_dict()
        assert d["accepted_defects"] == []

    def test_all_rejected_valid_package(self):
        """All detections rejected (false positives) — empty defect list, no crash."""
        gr = _grade_report(current_grade="9.6", defects_accepted=0)
        ws = _workspace(accepted_items=[], grade_report=gr)
        pkg = GradingInputPackage(ws)
        assert len(pkg.accepted_defects) == 0
        assert pkg.to_dict()["accepted_defects"] == []


# ===========================================================================
# ValuationInputPackage
# ===========================================================================

class TestValuationInputPackage:

    def test_schema_version_set(self):
        pkg = ValuationInputPackage(_typical_workspace())
        assert pkg.schema_version == PACKAGE_SCHEMA_VERSION

    def test_comic_id_propagated(self):
        ws = _typical_workspace()
        pkg = ValuationInputPackage(ws)
        assert pkg.comic_id == ws.metadata.comic_id

    def test_grade_fields_present(self):
        ws = _typical_workspace()
        pkg = ValuationInputPackage(ws)
        assert pkg.grade == "7.0"
        assert pkg.potential_grade == "7.5"
        assert 0.0 <= pkg.grade_confidence <= 1.0

    def test_metadata_fields_present(self):
        ws = _typical_workspace()
        pkg = ValuationInputPackage(ws)
        m = pkg.metadata
        assert m["title"] == "Amazing Spider-Man"
        assert m["issue_number"] == "129"
        assert m["year"] == "1974"
        assert m["publisher"] == "Marvel"

    def test_defect_summary_total_accepted(self):
        ws = _typical_workspace()
        pkg = ValuationInputPackage(ws)
        assert pkg.defect_summary["total_accepted"] == 2

    def test_defect_summary_by_family(self):
        items = [
            _accepted_item("spine_stress", "spine"),
            _accepted_item("corner_wear", "corner"),
            _accepted_item("crease_bend", "crease"),
        ]
        ws = _workspace(accepted_items=items)
        pkg = ValuationInputPackage(ws)
        bf = pkg.defect_summary["by_family"]
        assert "spine" in bf
        assert "corner" in bf
        assert "crease" in bf
        assert bf["spine"]["count"] == 1
        assert "worst_severity_score" in bf["spine"]

    def test_defect_summary_by_category(self):
        ws = _typical_workspace()
        pkg = ValuationInputPackage(ws)
        cats = pkg.defect_summary["by_category"]
        assert isinstance(cats, list)
        # _typical_workspace includes structural + cosmetic categories
        cat_names = {c["category"] for c in cats}
        assert "structural" in cat_names
        assert "cosmetic" in cat_names

    def test_defect_summary_worst_defects(self):
        ws = _typical_workspace()
        pkg = ValuationInputPackage(ws)
        worst = pkg.defect_summary["worst_defects"]
        assert isinstance(worst, list)
        if worst:
            assert "defect_type" in worst[0]
            assert "grade_impact" in worst[0]

    def test_defect_summary_color_breaks_counted(self):
        items = [
            _accepted_item("corner_wear", "corner", color_break=True),
            _accepted_item("spine_stress", "spine", color_break=False),
        ]
        ws = _workspace(accepted_items=items)
        pkg = ValuationInputPackage(ws)
        assert pkg.defect_summary["color_breaks"] == 1

    def test_image_quality_fields(self):
        ws = _typical_workspace()
        pkg = ValuationInputPackage(ws)
        iq = pkg.image_quality
        assert iq["page_quality"] == "off_white"
        assert isinstance(iq["views_captured"], list)
        assert isinstance(iq["views_analyzed"], int)

    def test_review_status_fully_auto(self):
        ws = _workspace(review_items=[])
        pkg = ValuationInputPackage(ws)
        rs = pkg.review_status
        assert rs["fully_auto_accepted"] is True
        assert rs["pending_review_count"] == 0
        assert rs["had_human_review"] is False

    def test_review_status_with_pending(self):
        rev = [_review_item(), _review_item()]
        ws = _workspace(review_items=rev)
        pkg = ValuationInputPackage(ws)
        rs = pkg.review_status
        assert rs["fully_auto_accepted"] is False
        assert rs["pending_review_count"] == 2

    def test_review_status_had_human_review(self):
        rev = [_review_item(decision=ReviewDecision.ACCEPT)]
        ws = _workspace(review_items=rev)
        pkg = ValuationInputPackage(ws)
        assert pkg.review_status["had_human_review"] is True

    def test_pressing_recommendation_propagated(self):
        gr = _grade_report(pressing_recommendation="RECOMMENDED", pressing_improvement=0.5)
        ws = _workspace(grade_report=gr)
        pkg = ValuationInputPackage(ws)
        assert pkg.pressing_recommendation == "RECOMMENDED"
        assert pkg.pressing_improvement == 0.5

    def test_caps_applied_propagated(self):
        gr = _grade_report(caps_applied=["tape"])
        ws = _workspace(grade_report=gr)
        pkg = ValuationInputPackage(ws)
        assert "tape" in pkg.caps_applied

    def test_to_dict_required_keys(self):
        ws = _typical_workspace()
        d = ValuationInputPackage(ws).to_dict()
        for key in (
            "schema_version", "built_at", "comic_id",
            "grade", "potential_grade", "grade_confidence",
            "grade_range", "pressing_recommendation", "pressing_improvement",
            "caps_applied", "metadata", "defect_summary",
            "image_quality", "review_status",
        ):
            assert key in d, f"Missing top-level key: {key}"

    def test_to_dict_is_json_serializable(self):
        ws = _typical_workspace()
        d = ValuationInputPackage(ws).to_dict()
        json.dumps(d)  # must not raise

    def test_to_json_round_trip(self):
        ws = _typical_workspace()
        raw = ValuationInputPackage(ws).to_json()
        parsed = json.loads(raw)
        assert parsed["grade"] == "7.0"

    def test_no_defects_valid_package(self):
        gr = _grade_report(current_grade="9.8", potential_grade="9.8", defects_accepted=0)
        ws = _workspace(accepted_items=[], grade_report=gr)
        pkg = ValuationInputPackage(ws)
        assert pkg.defect_summary["total_accepted"] == 0
        assert pkg.defect_summary["by_family"] == {}
        assert pkg.defect_summary["color_breaks"] == 0
        assert pkg.grade == "9.8"

    def test_all_rejected_valid_package(self):
        gr = _grade_report(current_grade="9.6", defects_accepted=0)
        ws = _workspace(accepted_items=[], grade_report=gr)
        pkg = ValuationInputPackage(ws)
        assert pkg.defect_summary["total_accepted"] == 0
        assert pkg.grade == "9.6"


# ===========================================================================
# build_packages convenience function
# ===========================================================================

class TestBuildPackages:

    def test_returns_tuple_of_both_types(self):
        ws = _typical_workspace()
        gip, vip = build_packages(ws)
        assert isinstance(gip, GradingInputPackage)
        assert isinstance(vip, ValuationInputPackage)

    def test_partial_flag_passed_through(self):
        rev = [_review_item()]
        ws = _workspace(review_items=rev)
        gip, vip = build_packages(ws, partial=True)
        assert gip.partial is True
        assert len(gip.blocked_items) == 1

    def test_both_packages_same_comic_id(self):
        ws = _typical_workspace()
        gip, vip = build_packages(ws)
        assert gip.comic_id == vip.comic_id


# ===========================================================================
# Edge-case integration: partial-complete pipeline (missing views)
# ===========================================================================

class TestPartialCompletePipeline:
    """When not all 5 views ran — coverage indicators capture the gap."""

    def test_coverage_shows_missing_views(self):
        meta = _metadata(views_captured=["front_flat"])
        gr = _grade_report(views_analyzed=1, analysis_complete=False)
        ws = _workspace(metadata=meta, grade_report=gr)
        pkg = GradingInputPackage(ws)
        cov = pkg.coverage
        missing = set(cov["views_missing"])
        assert "back_flat" in missing
        assert "front_angled" in missing
        assert "back_angled" in missing
        assert cov["analysis_complete"] is False

    def test_provisional_grade_when_incomplete(self):
        meta = _metadata(views_captured=["front_flat"])
        gr = _grade_report(views_analyzed=1, analysis_complete=False)
        ws = _workspace(metadata=meta, grade_report=gr)
        pkg = GradingInputPackage(ws)
        assert pkg.provisional_grade is True

    def test_pipeline_warnings_surface_in_coverage(self):
        gr = _grade_report(warnings=["circuit_breaker_tripped: vlm_timeout"])
        ws = _workspace(grade_report=gr)
        pkg = GradingInputPackage(ws)
        assert any("circuit_breaker_tripped" in w for w in pkg.coverage["pipeline_warnings"])
