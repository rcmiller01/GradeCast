"""
Package builders — downstream serializable input packages.

Two factories that take a completed WorkspaceReadModel and build the
canonical, self-contained input objects that downstream services consume:

    GradingInputPackage
        Everything the grade calculator needs: accepted defect list, per-defect
        severity with rubric labels and scores, metadata confirmation, coverage
        indicators, and provenance/version info.

    ValuationInputPackage
        Everything a valuation service needs: computed grade + grade report,
        defect summary by category, metadata, image quality indicators, and
        review status (fully auto-accepted vs had human review).

Both packages are serializable via ``to_dict()`` / ``to_json()``.

Edge-case handling
------------------
review_blocked   — Some defects still in review (default: excluded).
                   Pass ``partial=True`` to build with provisional grade and
                   ``blocked_items`` list populated.
partial_complete — Not all pipeline families ran.  Coverage indicators
                   reflect which families are missing.
no_defects       — Valid high-grade comic.  Empty defect list; grade is
                   computed normally (should be near 9.8/10.0).
all_rejected     — Every detection was a false positive.  Empty defect list;
                   grade reflects no damage found.
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from app.core.workspace_read_model import (
    AcceptedDefectItem,
    GradeReport,
    ReviewItem,
    WorkspaceReadModel,
)

# ---------------------------------------------------------------------------
# Version / provenance
# ---------------------------------------------------------------------------

PACKAGE_SCHEMA_VERSION = "1.0"

# Defect families recognised by the grading rubric
ALL_FAMILIES = [
    "spine", "corner", "crease", "tear", "stain", "surface", "structural", "marking",
]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _defect_to_severity_entry(item: AcceptedDefectItem) -> Dict[str, Any]:
    """Convert an AcceptedDefectItem to a severity entry for the package."""
    return {
        "id": item.id,
        "defect_type": item.defect_type,
        "family": item.family,
        "trust_tier": item.trust_tier.value if hasattr(item.trust_tier, "value") else str(item.trust_tier),
        "view": item.view,
        "location": item.location,
        "bbox": item.bbox,
        "severity_label": item.severity_label,
        "severity_score": item.severity_score,
        "color_break": item.color_break,
        "confidence": round(item.confidence, 4),
        "notes": item.notes,
    }


def _blocked_item_summary(item: ReviewItem) -> Dict[str, Any]:
    """Minimal summary of a review-blocked detection."""
    return {
        "id": item.id,
        "defect_type": item.defect_type,
        "family": item.family,
        "view": item.view,
        "confidence": round(item.confidence, 4),
        "reason_codes": [r.value for r in item.reason_codes],
    }


def _defects_by_family(items: List[AcceptedDefectItem]) -> Dict[str, List[Dict[str, Any]]]:
    """Group accepted defect items by family."""
    out: Dict[str, List[Dict[str, Any]]] = {}
    for item in items:
        out.setdefault(item.family, []).append(_defect_to_severity_entry(item))
    return out


def _coverage_indicators(ws: WorkspaceReadModel) -> Dict[str, Any]:
    """Derive coverage indicators from the workspace metadata and grade report."""
    views_captured = list(ws.metadata.views_captured or [])
    expected_views = {"front_flat", "back_flat", "front_angled", "back_angled"}
    missing_views = sorted(expected_views - set(views_captured))

    # Infer which defect families have zero accepted defects (may indicate
    # a pipeline family that didn't run, not just a clean comic)
    accepted_families = {item.family for item in ws.accepted_defects.items}
    # We can't know for certain which families *ran* without pipeline telemetry,
    # but we can at least report accepted coverage.

    return {
        "views_captured": views_captured,
        "views_missing": missing_views,
        "views_analyzed": ws.grade_report.views_analyzed,
        "analysis_complete": ws.grade_report.analysis_complete,
        "families_with_accepted_defects": sorted(accepted_families),
        "pipeline_warnings": list(ws.grade_report.warnings),
    }


# ---------------------------------------------------------------------------
# GradingInputPackage
# ---------------------------------------------------------------------------

class GradingInputPackage:
    """
    Self-contained grading input — everything the grade calculator needs.

    Fields
    ------
    comic_id         : str
    schema_version   : str
    built_at         : float  (Unix timestamp)
    partial          : bool   (True when built with pending review items)
    provisional_grade: bool   (True when grade is based on incomplete data)

    metadata         : dict   (title, issue, publisher from MetadataConfirmation)
    accepted_defects : list   (severity entries for HIGH+CONFIRMED defects only)
    severity_by_family: dict  (accepted_defects grouped by family)
    blocked_items    : list   (review-pending items; empty unless partial=True)

    coverage         : dict   (views captured/missing, families, warnings)
    grade_report_snapshot : dict  (full GradeReport as dict for reference)
    """

    def __init__(
        self,
        ws: WorkspaceReadModel,
        partial: bool = False,
    ) -> None:
        self.schema_version = PACKAGE_SCHEMA_VERSION
        self.built_at = time.time()
        self.partial = partial

        # Metadata
        meta = ws.metadata
        self.comic_id: str = meta.comic_id
        self.metadata: Dict[str, Any] = {
            "title": meta.title,
            "issue_number": meta.issue_number,
            "publisher": meta.publisher,
            "year": meta.year,
            "variant": meta.variant,
            "confirmed": meta.confirmed,
            "page_quality": meta.page_quality,
        }

        # Accepted defects (HIGH + CONFIRMED only)
        self.accepted_defects: List[Dict[str, Any]] = [
            _defect_to_severity_entry(item) for item in ws.accepted_defects.items
        ]
        self.severity_by_family: Dict[str, List[Dict[str, Any]]] = _defects_by_family(
            ws.accepted_defects.items
        )

        # Blocked items — only populated when partial=True
        if partial:
            self.blocked_items: List[Dict[str, Any]] = [
                _blocked_item_summary(item) for item in ws.review_required.items
            ]
        else:
            self.blocked_items = []

        # Coverage indicators
        self.coverage: Dict[str, Any] = _coverage_indicators(ws)

        # Grade snapshot
        gr = ws.grade_report
        self.grade_report_snapshot: Dict[str, Any] = gr.model_dump() if hasattr(gr, "model_dump") else {}
        self.provisional_grade: bool = partial or not gr.analysis_complete

    # -----------------------------------------------------------------------
    # Serialisation
    # -----------------------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serializable dict."""
        return {
            "schema_version": self.schema_version,
            "built_at": self.built_at,
            "comic_id": self.comic_id,
            "partial": self.partial,
            "provisional_grade": self.provisional_grade,
            "metadata": self.metadata,
            "accepted_defects": self.accepted_defects,
            "severity_by_family": self.severity_by_family,
            "blocked_items": self.blocked_items,
            "coverage": self.coverage,
            "grade_report_snapshot": self.grade_report_snapshot,
        }

    def to_json(self, indent: int = 2) -> str:
        """Return a JSON string."""
        return json.dumps(self.to_dict(), indent=indent, default=str)


# ---------------------------------------------------------------------------
# ValuationInputPackage
# ---------------------------------------------------------------------------

class ValuationInputPackage:
    """
    Self-contained valuation input — everything a valuation service needs.

    Fields
    ------
    comic_id             : str
    schema_version       : str
    built_at             : float

    grade                : str   (e.g. "7.0" — current CGC-style grade)
    potential_grade      : str   (grade after pressing/cleaning, if applicable)
    grade_confidence     : float (0.0–1.0)
    grade_range          : tuple | None  (lo, hi bounds)
    pressing_recommendation : str | None
    caps_applied         : list[str]

    metadata             : dict  (title, issue, year, publisher, variant)
    defect_summary       : dict  (counts and worst-severity by category)
    image_quality        : dict  (page_quality + view coverage)
    review_status        : dict  (fully_auto, pending_count, had_review)
    """

    def __init__(self, ws: WorkspaceReadModel) -> None:
        self.schema_version = PACKAGE_SCHEMA_VERSION
        self.built_at = time.time()

        meta = ws.metadata
        self.comic_id: str = meta.comic_id

        # ── Metadata ─────────────────────────────────────────────────────
        self.metadata: Dict[str, Any] = {
            "title": meta.title,
            "issue_number": meta.issue_number,
            "year": meta.year,
            "publisher": meta.publisher,
            "variant": meta.variant,
        }

        # ── Grade info ───────────────────────────────────────────────────
        gr: GradeReport = ws.grade_report
        self.grade: str = gr.current_grade
        self.potential_grade: str = gr.potential_grade
        self.grade_confidence: float = gr.grade_confidence
        self.grade_range: Optional[Any] = (
            list(gr.grade_range) if gr.grade_range else None
        )
        self.pressing_recommendation: Optional[str] = gr.pressing_recommendation
        self.pressing_improvement: Optional[float] = gr.pressing_improvement
        self.caps_applied: List[str] = list(gr.caps_applied)

        # ── Defect summary by category ────────────────────────────────────
        # Derive from the accepted defects view
        accepted_items = ws.accepted_defects.items
        self.defect_summary: Dict[str, Any] = self._build_defect_summary(
            accepted_items, gr
        )

        # ── Image quality indicators ─────────────────────────────────────
        self.image_quality: Dict[str, Any] = {
            "page_quality": meta.page_quality,
            "views_captured": list(meta.views_captured or []),
            "views_analyzed": gr.views_analyzed,
        }

        # ── Review status ─────────────────────────────────────────────────
        pending = ws.review_required.total_count
        self.review_status: Dict[str, Any] = {
            "fully_auto_accepted": pending == 0,
            "pending_review_count": pending,
            "had_human_review": any(
                item.decision is not None for item in ws.review_required.items
            ),
        }

    @staticmethod
    def _build_defect_summary(
        items: List[AcceptedDefectItem],
        gr: GradeReport,
    ) -> Dict[str, Any]:
        """Summarise defects by structural category for valuation."""
        # Count by family
        family_counts: Dict[str, int] = {}
        family_worst: Dict[str, int] = {}
        for item in items:
            fam = item.family
            family_counts[fam] = family_counts.get(fam, 0) + 1
            family_worst[fam] = max(family_worst.get(fam, 0), item.severity_score)

        # Extract category breakdown from grade report
        categories = []
        for cat in gr.breakdown_by_category:
            categories.append({
                "category": cat.category,
                "dimension_score": cat.dimension_score,
                "deduction": cat.deduction,
                "worst_defect_types": list(cat.worst_defect_types),
            })

        return {
            "total_accepted": len(items),
            "by_family": {
                fam: {"count": family_counts[fam], "worst_severity_score": family_worst[fam]}
                for fam in sorted(family_counts)
            },
            "by_category": categories,
            "worst_defects": [
                {
                    "defect_type": wd.defect_type,
                    "family": wd.family,
                    "severity_label": wd.severity_label,
                    "grade_impact": wd.grade_impact,
                }
                for wd in gr.worst_defects
            ],
            "color_breaks": sum(1 for item in items if item.color_break),
        }

    # -----------------------------------------------------------------------
    # Serialisation
    # -----------------------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serializable dict."""
        return {
            "schema_version": self.schema_version,
            "built_at": self.built_at,
            "comic_id": self.comic_id,
            "grade": self.grade,
            "potential_grade": self.potential_grade,
            "grade_confidence": self.grade_confidence,
            "grade_range": self.grade_range,
            "pressing_recommendation": self.pressing_recommendation,
            "pressing_improvement": self.pressing_improvement,
            "caps_applied": self.caps_applied,
            "metadata": self.metadata,
            "defect_summary": self.defect_summary,
            "image_quality": self.image_quality,
            "review_status": self.review_status,
        }

    def to_json(self, indent: int = 2) -> str:
        """Return a JSON string."""
        return json.dumps(self.to_dict(), indent=indent, default=str)


# ---------------------------------------------------------------------------
# Convenience factory
# ---------------------------------------------------------------------------

def build_packages(
    ws: WorkspaceReadModel,
    partial: bool = False,
) -> tuple:
    """Build both packages from one WorkspaceReadModel in a single call.

    Returns:
        (GradingInputPackage, ValuationInputPackage)
    """
    return GradingInputPackage(ws, partial=partial), ValuationInputPackage(ws)
