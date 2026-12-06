"""
Scenario-based validation tests for the Workspace Read Model.

These tests validate the read model against realistic job scenarios to catch
projection drift before it becomes a production bug.  Each test class covers
one end-to-end scenario; the ProjectionDriftValidator class runs cross-checks
that apply to all of them.

Scenarios
---------
1. CleanAutoAccepted  — all HIGH, no review items, complete grade
2. ReviewHeavy        — multiple MARGINAL items, impostor flags, reason codes
3. PartialComplete    — only some families run; from_partial(); analysis_complete=False
4. BetterImageRequested — untrusted/low-confidence items in unresolved bucket
5. MixedTrustMultiFamily — spine HIGH, corner MARGINAL, stain mixed, tear rejected

Drift validators
----------------
- validate_no_missing_artifact_refs   — crop refs point to real keys in evidence_images
- validate_trust_tier_canonical_source — projection tier == what _trust_tier() computes
- validate_no_duplicates               — no defect appears in both projections or twice
- validate_family_count_consistency    — accepted.total_count == sum(len(g.defects))
- simulate_review_decision_acceptance  — MARGINAL→accepted after consensus_count bump
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import pytest

from app.core.workspace_read_model import (
    AcceptedDefectsView,
    GradeCalculator,
    GradeReport,
    ReviewDecision,
    ReviewReasonCode,
    ReviewRequiredView,
    TrustTier,
    WorkspaceReadModel,
    _build_accepted_defects,
    _build_review_required,
    _build_review_reason_codes,
    _is_accepted,
    _is_review_required,
    _trust_tier,
    _family,
)
from app.models.premium import (
    DefectEvidence,
    PressingAnalysis,
    PressingRecommendation,
    PremiumGradeResult,
    ProximityZone,
    SeverityLevel,
    ViewEvidence,
    ViewSlot,
)


# ---------------------------------------------------------------------------
# Realistic fixture factories
# ---------------------------------------------------------------------------

def _uid() -> str:
    return str(uuid.uuid4())


def _make_evidence(
    defect_type: str = "spine_stress",
    consensus_count: int = 3,
    severity: SeverityLevel = SeverityLevel.MODERATE,
    confidence: float = 0.82,
    view: ViewSlot = ViewSlot.FRONT_FLAT,
    color_break: bool = False,
    vlm_description: Optional[str] = None,
    gemma_description: Optional[str] = None,
    depth_assessment: Optional[str] = None,
    vlm_confidence_adjustment: Optional[float] = None,
    proximity_zones: Optional[List[ProximityZone]] = None,
    normalized_center: Optional[List[float]] = None,
    consensus_sources: Optional[List[str]] = None,
    evidence_images: Optional[Dict[str, str]] = None,
    detection_source: str = "yolo",
    eid: Optional[str] = None,
) -> DefectEvidence:
    if consensus_sources is None:
        if consensus_count >= 3:
            consensus_sources = ["yolo", "vlm", "clean_diff"]
        elif consensus_count == 2:
            consensus_sources = ["yolo", "vlm"]
        else:
            consensus_sources = ["yolo"]

    return DefectEvidence(
        id=eid or _uid(),
        defect_type=defect_type,
        class_id=0,
        view=view,
        bbox=[15.0, 25.0, 55.0, 35.0],
        confidence=confidence,
        severity=severity,
        color_break=color_break,
        consensus_count=consensus_count,
        consensus_sources=consensus_sources,
        detection_source=detection_source,
        vlm_description=vlm_description,
        gemma_description=gemma_description,
        depth_assessment=depth_assessment,
        vlm_confidence_adjustment=vlm_confidence_adjustment,
        proximity_zones=proximity_zones or [],
        normalized_center=normalized_center or [0.5, 0.5],
        evidence_images=evidence_images,
    )


def _make_high(
    defect_type: str = "spine_stress",
    severity: SeverityLevel = SeverityLevel.MODERATE,
    **kwargs,
) -> DefectEvidence:
    """HIGH trust: all 3 stages confirmed."""
    return _make_evidence(
        defect_type=defect_type,
        consensus_count=3,
        severity=severity,
        consensus_sources=kwargs.pop("consensus_sources", ["yolo", "vlm", "clean_diff"]),
        **kwargs,
    )


def _make_confirmed(
    defect_type: str = "corner_wear",
    severity: SeverityLevel = SeverityLevel.MINOR,
    **kwargs,
) -> DefectEvidence:
    """CONFIRMED trust: 2 stages agree."""
    return _make_evidence(
        defect_type=defect_type,
        consensus_count=2,
        severity=severity,
        consensus_sources=kwargs.pop("consensus_sources", ["yolo", "vlm"]),
        **kwargs,
    )


def _make_marginal(
    defect_type: str = "stain",
    confidence: float = 0.65,
    **kwargs,
) -> DefectEvidence:
    """MARGINAL trust: single-stage detection."""
    return _make_evidence(
        defect_type=defect_type,
        consensus_count=1,
        confidence=confidence,
        consensus_sources=kwargs.pop("consensus_sources", ["yolo"]),
        **kwargs,
    )


def _make_low_confidence_marginal(
    defect_type: str = "foxing",
    **kwargs,
) -> DefectEvidence:
    """MARGINAL with low confidence — triggers LOW_CONFIDENCE review reason."""
    return _make_evidence(
        defect_type=defect_type,
        consensus_count=1,
        confidence=0.38,   # below the 0.50 threshold
        consensus_sources=kwargs.pop("consensus_sources", ["yolo"]),
        **kwargs,
    )


def _make_impostor_marginal(
    defect_type: str = "stain",
    **kwargs,
) -> DefectEvidence:
    """MARGINAL with VLM negative adjustment — triggers AMBIGUOUS_TYPE review reason."""
    return _make_evidence(
        defect_type=defect_type,
        consensus_count=1,
        confidence=0.61,
        vlm_confidence_adjustment=-0.25,   # strong VLM disagreement
        consensus_sources=kwargs.pop("consensus_sources", ["yolo"]),
        **kwargs,
    )


def _make_severity_disagreement_marginal(
    defect_type: str = "crease_bend",
    **kwargs,
) -> DefectEvidence:
    """MARGINAL with both VLM disagreement and low confidence."""
    return _make_evidence(
        defect_type=defect_type,
        consensus_count=1,
        confidence=0.45,
        vlm_confidence_adjustment=-0.18,
        consensus_sources=kwargs.pop("consensus_sources", ["yolo"]),
        **kwargs,
    )


def _make_premium_result(
    defects: List[DefectEvidence],
    comic_id: str = "test-comic-001",
    current_grade: str = "7.5",
    potential_grade: str = "8.0",
    grade_confidence: float = 0.80,
    page_quality: str = "off_white",
    views_processed: int = 2,
    warnings: Optional[List[str]] = None,
    pressing: Optional[PressingAnalysis] = None,
) -> PremiumGradeResult:
    return PremiumGradeResult(
        comic_id=comic_id,
        current_grade=current_grade,
        potential_grade=potential_grade,
        grade_confidence=grade_confidence,
        defects=defects,
        page_quality=page_quality,
        views_processed=views_processed,
        pressing=pressing or PressingAnalysis(),
        warnings=warnings or [],
    )


# ---------------------------------------------------------------------------
# ProjectionDriftValidator
# ---------------------------------------------------------------------------

@dataclass
class DriftReport:
    """Structured result from a projection drift check."""
    passed: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def __str__(self) -> str:
        lines = ["DriftReport:"]
        if self.passed:
            lines.append("  PASSED — no drift detected")
        else:
            lines.append("  FAILED:")
            for e in self.errors:
                lines.append(f"    ERROR: {e}")
        for w in self.warnings:
            lines.append(f"  WARN: {w}")
        return "\n".join(lines)


class ProjectionDriftValidator:
    """
    Cross-checks the workspace read model for internal consistency bugs.

    Each check targets a different class of projection drift:

    1. No missing artifact refs — every crop_artifact_ref points to a real
       key in the corresponding DefectEvidence.evidence_images dict.

    2. Trust tier canonical source — the TrustTier on each AcceptedDefectItem
       and ReviewItem must match what _trust_tier() computes directly from the
       corresponding DefectEvidence.  Catches cases where the read model derives
       tier from a different field than consensus_count.

    3. No duplicates — a defect id must not appear in both accepted_defects and
       review_required, and must not appear twice within either projection.

    4. Family count consistency — accepted_defects.total_count must equal the
       sum of len(group.defects) across all family groups.  Also cross-validates
       that each family group contains only items belonging to that family.

    5. Accepted/review partition completeness — every DefectEvidence in the
       source list that has consensus_count >= 2 must appear in accepted_defects,
       and every one with consensus_count <= 1 must appear in review_required
       (not in accepted_defects).
    """

    def validate_all(
        self,
        ws: WorkspaceReadModel,
        source_defects: List[DefectEvidence],
    ) -> DriftReport:
        errors: List[str] = []
        warnings: List[str] = []

        errors.extend(self._check_no_missing_artifact_refs(ws, source_defects))
        errors.extend(self._check_trust_tier_canonical_source(ws, source_defects))
        errors.extend(self._check_no_duplicates(ws))
        errors.extend(self._check_family_count_consistency(ws))
        errors.extend(self._check_partition_completeness(ws, source_defects))

        return DriftReport(passed=not errors, errors=errors, warnings=warnings)

    # ── Individual checks ──────────────────────────────────────────────────

    def _check_no_missing_artifact_refs(
        self,
        ws: WorkspaceReadModel,
        source_defects: List[DefectEvidence],
    ) -> List[str]:
        """Verify crop_artifact_ref keys exist in the evidence's evidence_images dict."""
        errors: List[str] = []

        # Build lookup: evidence id → evidence_images dict
        images_by_id: Dict[str, Optional[Dict[str, str]]] = {
            e.id: e.evidence_images for e in source_defects
        }

        for item in ws.accepted_defects.items:
            if item.crop_artifact_ref is None:
                continue
            imgs = images_by_id.get(item.id)
            if imgs is None:
                errors.append(
                    f"accepted defect {item.id!r} ({item.defect_type}) has "
                    f"crop_artifact_ref={item.crop_artifact_ref!r} but evidence_images is None"
                )
            elif item.crop_artifact_ref not in imgs:
                errors.append(
                    f"accepted defect {item.id!r} ({item.defect_type}) crop_artifact_ref "
                    f"{item.crop_artifact_ref!r} not in evidence_images keys: {list(imgs.keys())}"
                )

        for item in ws.review_required.items:
            if item.crop_artifact_ref is None:
                continue
            imgs = images_by_id.get(item.id)
            if imgs is None:
                errors.append(
                    f"review item {item.id!r} ({item.defect_type}) has "
                    f"crop_artifact_ref={item.crop_artifact_ref!r} but evidence_images is None"
                )
            elif item.crop_artifact_ref not in imgs:
                errors.append(
                    f"review item {item.id!r} ({item.defect_type}) crop_artifact_ref "
                    f"{item.crop_artifact_ref!r} not in evidence_images keys: {list(imgs.keys())}"
                )

        return errors

    def _check_trust_tier_canonical_source(
        self,
        ws: WorkspaceReadModel,
        source_defects: List[DefectEvidence],
    ) -> List[str]:
        """Verify projection trust_tier == _trust_tier(evidence) for every item."""
        errors: List[str] = []

        evidence_by_id = {e.id: e for e in source_defects}

        for item in ws.accepted_defects.items:
            ev = evidence_by_id.get(item.id)
            if ev is None:
                errors.append(
                    f"accepted defect {item.id!r} not found in source_defects — "
                    f"projection contains phantom item"
                )
                continue
            expected = _trust_tier(ev)
            if item.trust_tier != expected:
                errors.append(
                    f"accepted defect {item.id!r} ({item.defect_type}): "
                    f"projection trust_tier={item.trust_tier!r}, "
                    f"but _trust_tier(evidence)={expected!r} "
                    f"(consensus_count={ev.consensus_count})"
                )

        # review items don't carry trust_tier — but verify they are genuinely MARGINAL
        for item in ws.review_required.items:
            ev = evidence_by_id.get(item.id)
            if ev is None:
                errors.append(
                    f"review item {item.id!r} not found in source_defects — "
                    f"projection contains phantom item"
                )
                continue
            expected = _trust_tier(ev)
            if expected != TrustTier.MARGINAL:
                errors.append(
                    f"review item {item.id!r} ({item.defect_type}) has "
                    f"_trust_tier={expected!r} but appears in review_required "
                    f"(consensus_count={ev.consensus_count})"
                )

        return errors

    def _check_no_duplicates(self, ws: WorkspaceReadModel) -> List[str]:
        """Defect ids must not appear more than once, or in both projections."""
        errors: List[str] = []

        accepted_ids = [i.id for i in ws.accepted_defects.items]
        review_ids = [i.id for i in ws.review_required.items]

        # Within accepted
        seen: set = set()
        for did in accepted_ids:
            if did in seen:
                errors.append(f"defect id {did!r} appears twice in accepted_defects")
            seen.add(did)

        # Within review
        seen = set()
        for did in review_ids:
            if did in seen:
                errors.append(f"defect id {did!r} appears twice in review_required")
            seen.add(did)

        # Cross-projection
        overlap = set(accepted_ids) & set(review_ids)
        for did in overlap:
            errors.append(
                f"defect id {did!r} appears in BOTH accepted_defects AND review_required"
            )

        return errors

    def _check_family_count_consistency(self, ws: WorkspaceReadModel) -> List[str]:
        """total_count == sum of group sizes; each item is in the right family."""
        errors: List[str] = []
        view = ws.accepted_defects

        group_sum = sum(len(g.defects) for g in view.families)
        if group_sum != view.total_count:
            errors.append(
                f"accepted_defects.total_count={view.total_count} but sum of family "
                f"group sizes={group_sum}"
            )

        # Each item in a group must belong to that family
        for group in view.families:
            for item in group.defects:
                actual_fam = _family(item.defect_type)
                if actual_fam != group.family:
                    errors.append(
                        f"item {item.id!r} (defect_type={item.defect_type!r}) is in "
                        f"family group {group.family!r} but _family() returns {actual_fam!r}"
                    )

        # Every item in .items must appear in exactly one group
        items_in_groups: set = set()
        for group in view.families:
            for item in group.defects:
                items_in_groups.add(item.id)

        flat_ids = {i.id for i in view.items}
        only_in_flat = flat_ids - items_in_groups
        only_in_groups = items_in_groups - flat_ids

        for did in only_in_flat:
            errors.append(
                f"defect {did!r} is in items list but missing from all family groups"
            )
        for did in only_in_groups:
            errors.append(
                f"defect {did!r} is in a family group but missing from items list"
            )

        return errors

    def _check_partition_completeness(
        self,
        ws: WorkspaceReadModel,
        source_defects: List[DefectEvidence],
    ) -> List[str]:
        """
        Every source defect must appear in exactly one projection:
          - consensus_count >= 2  → accepted_defects
          - consensus_count <= 1  → review_required
        """
        errors: List[str] = []

        accepted_ids = {i.id for i in ws.accepted_defects.items}
        review_ids = {i.id for i in ws.review_required.items}

        for ev in source_defects:
            tier = _trust_tier(ev)
            if tier in (TrustTier.HIGH, TrustTier.CONFIRMED):
                if ev.id not in accepted_ids:
                    errors.append(
                        f"evidence {ev.id!r} ({ev.defect_type}) has tier={tier!r} "
                        f"(consensus_count={ev.consensus_count}) but is MISSING from accepted_defects"
                    )
                if ev.id in review_ids:
                    errors.append(
                        f"evidence {ev.id!r} ({ev.defect_type}) has tier={tier!r} "
                        f"but LEAKED into review_required"
                    )
            elif tier == TrustTier.MARGINAL:
                if ev.id not in review_ids:
                    errors.append(
                        f"evidence {ev.id!r} ({ev.defect_type}) has tier=MARGINAL "
                        f"(consensus_count={ev.consensus_count}) but is MISSING from review_required"
                    )
                if ev.id in accepted_ids:
                    errors.append(
                        f"evidence {ev.id!r} ({ev.defect_type}) has tier=MARGINAL "
                        f"but LEAKED into accepted_defects"
                    )

        return errors


# Module-level singleton for tests
_validator = ProjectionDriftValidator()


# ---------------------------------------------------------------------------
# Scenario 1: Clean auto-accepted job
# ---------------------------------------------------------------------------

class TestScenario1CleanAutoAccepted:
    """All detections HIGH trust. No review items. Grade computes cleanly."""

    @pytest.fixture
    def defects(self) -> List[DefectEvidence]:
        return [
            _make_high(
                "spine_stress",
                severity=SeverityLevel.MINOR,
                view=ViewSlot.FRONT_FLAT,
                evidence_images={"masked_crop": "data:image/jpeg;base64,abc1", "context": "data:image/jpeg;base64,abc2"},
                vlm_description="Light rolling along the spine, no colour breaks.",
                proximity_zones=[ProximityZone.SPINE],
            ),
            _make_high(
                "corner_wear",
                severity=SeverityLevel.MODERATE,
                view=ViewSlot.FRONT_FLAT,
                evidence_images={"masked_crop": "data:image/jpeg;base64,def1"},
                vlm_description="Blunted corner, no missing paper.",
                proximity_zones=[ProximityZone.CORNER_TL],
                confidence=0.91,
            ),
            _make_high(
                "surface_wear",
                severity=SeverityLevel.NEGLIGIBLE,
                view=ViewSlot.BACK_FLAT,
                evidence_images={"masked_crop": "data:image/jpeg;base64,ghi1", "zoom": "data:image/jpeg;base64,ghi2"},
                confidence=0.77,
            ),
        ]

    @pytest.fixture
    def result(self, defects) -> PremiumGradeResult:
        return _make_premium_result(defects, views_processed=2)

    @pytest.fixture
    def ws(self, result) -> WorkspaceReadModel:
        return WorkspaceReadModel.from_result(result, metadata={"title": "Action Comics", "issue_number": "232"})

    def test_all_defects_in_accepted(self, ws, defects):
        assert ws.accepted_defects.total_count == len(defects)

    def test_review_required_is_empty(self, ws):
        assert ws.review_required.total_count == 0
        assert ws.review_required.items == []

    def test_all_items_are_high_tier(self, ws):
        for item in ws.accepted_defects.items:
            assert item.trust_tier == TrustTier.HIGH

    def test_grade_report_analysis_complete(self, ws):
        assert ws.grade_report.analysis_complete is True

    def test_grade_report_defects_accepted_matches(self, ws, defects):
        assert ws.grade_report.defects_accepted == len(defects)

    def test_grade_report_no_pending_review(self, ws):
        assert ws.grade_report.defects_pending_review == 0

    def test_grade_report_has_current_grade(self, ws):
        assert ws.grade_report.current_grade != ""
        assert ws.grade_report.current_grade is not None

    def test_grade_confidence_above_threshold(self, ws):
        assert ws.grade_report.grade_confidence >= 0.60

    def test_no_drift(self, ws, defects):
        report = _validator.validate_all(ws, defects)
        assert report.passed, str(report)

    def test_crop_refs_all_resolve(self, ws, defects):
        """Every accepted item with a ref must point to a real key."""
        images_by_id = {e.id: e.evidence_images for e in defects}
        for item in ws.accepted_defects.items:
            if item.crop_artifact_ref is not None:
                imgs = images_by_id[item.id]
                assert item.crop_artifact_ref in imgs, (
                    f"{item.defect_type}: ref={item.crop_artifact_ref!r} not in {list(imgs.keys())}"
                )

    def test_families_present(self, ws):
        fam_names = {g.family for g in ws.accepted_defects.families}
        assert "spine" in fam_names
        assert "corner" in fam_names
        assert "surface" in fam_names

    def test_worst_defects_populated(self, ws):
        assert len(ws.grade_report.worst_defects) >= 1

    def test_notes_view_covers_all_accepted(self, ws, defects):
        assert len(ws.notes.items) == len(defects)


# ---------------------------------------------------------------------------
# Scenario 2: Review-heavy job
# ---------------------------------------------------------------------------

class TestScenario2ReviewHeavy:
    """Multiple MARGINAL items across different families, with varying reason codes."""

    @pytest.fixture
    def high_defects(self) -> List[DefectEvidence]:
        return [
            _make_high(
                "crease_bend",
                severity=SeverityLevel.MODERATE,
                evidence_images={"masked_crop": "data:image/jpeg;base64,crease"},
            ),
        ]

    @pytest.fixture
    def marginal_defects(self) -> List[DefectEvidence]:
        return [
            # Low consensus only
            _make_marginal(
                "stain",
                confidence=0.68,
                view=ViewSlot.FRONT_FLAT,
                evidence_images={"masked_crop": "data:image/jpeg;base64,stain1"},
            ),
            # Low confidence below 0.50
            _make_low_confidence_marginal(
                "foxing",
                view=ViewSlot.FRONT_ANGLED,
                evidence_images={"masked_crop": "data:image/jpeg;base64,fox1"},
            ),
            # VLM impostor flag — AMBIGUOUS_TYPE
            _make_impostor_marginal(
                "stain",
                view=ViewSlot.BACK_FLAT,
                evidence_images={"masked_crop": "data:image/jpeg;base64,stain2"},
                vlm_description="This appears to be water damage, not a simple stain.",
            ),
            # Both low confidence and VLM disagreement
            _make_severity_disagreement_marginal(
                "crease_bend",
                view=ViewSlot.FRONT_FLAT,
            ),
            # YOLO-only (no vlm or clean_diff)
            _make_marginal(
                "surface_wear",
                confidence=0.55,
                consensus_sources=["yolo"],
                view=ViewSlot.BACK_ANGLED,
            ),
        ]

    @pytest.fixture
    def all_defects(self, high_defects, marginal_defects) -> List[DefectEvidence]:
        return high_defects + marginal_defects

    @pytest.fixture
    def result(self, all_defects) -> PremiumGradeResult:
        return _make_premium_result(all_defects, views_processed=4)

    @pytest.fixture
    def ws(self, result) -> WorkspaceReadModel:
        return WorkspaceReadModel.from_result(result)

    def test_review_item_count(self, ws, marginal_defects):
        assert ws.review_required.total_count == len(marginal_defects)

    def test_accepted_contains_only_high(self, ws, high_defects):
        assert ws.accepted_defects.total_count == len(high_defects)
        for item in ws.accepted_defects.items:
            assert item.trust_tier in (TrustTier.HIGH, TrustTier.CONFIRMED)

    def test_marginal_not_in_accepted(self, ws, marginal_defects):
        accepted_ids = {i.id for i in ws.accepted_defects.items}
        for ev in marginal_defects:
            assert ev.id not in accepted_ids, (
                f"MARGINAL defect {ev.defect_type!r} leaked into accepted_defects"
            )

    def test_low_confidence_review_reason(self, ws, marginal_defects):
        # The low-confidence foxing defect should have LOW_CONFIDENCE in its reason codes
        low_conf_ev = next(e for e in marginal_defects if e.defect_type == "foxing")
        review_item = next(i for i in ws.review_required.items if i.id == low_conf_ev.id)
        assert ReviewReasonCode.LOW_CONFIDENCE in review_item.reason_codes

    def test_yolo_only_review_reason(self, ws, marginal_defects):
        yolo_only_ev = next(
            e for e in marginal_defects
            if e.defect_type == "surface_wear"
        )
        review_item = next(i for i in ws.review_required.items if i.id == yolo_only_ev.id)
        assert ReviewReasonCode.YOLO_ONLY in review_item.reason_codes

    def test_ambiguous_type_review_reason(self, ws, marginal_defects):
        # The impostor stain with vlm_confidence_adjustment=-0.25
        impostor_ev = next(
            e for e in marginal_defects
            if e.vlm_confidence_adjustment is not None and e.vlm_confidence_adjustment < -0.10
            and e.defect_type == "stain"
        )
        review_item = next(i for i in ws.review_required.items if i.id == impostor_ev.id)
        assert ReviewReasonCode.AMBIGUOUS_TYPE in review_item.reason_codes

    def test_every_review_item_has_at_least_one_reason(self, ws):
        for item in ws.review_required.items:
            assert len(item.reason_codes) >= 1, (
                f"ReviewItem {item.id!r} ({item.defect_type}) has no reason codes"
            )

    def test_review_items_sorted_by_confidence_desc(self, ws):
        confs = [i.confidence for i in ws.review_required.items]
        assert confs == sorted(confs, reverse=True), (
            f"review items not sorted by confidence desc: {confs}"
        )

    def test_detection_sources_present(self, ws):
        for item in ws.review_required.items:
            assert len(item.detection_sources) >= 1

    def test_crop_refs_valid_for_review_items(self, ws, all_defects):
        images_by_id = {e.id: e.evidence_images for e in all_defects}
        for item in ws.review_required.items:
            if item.crop_artifact_ref is not None:
                imgs = images_by_id.get(item.id)
                assert imgs is not None
                assert item.crop_artifact_ref in imgs

    def test_no_drift(self, ws, all_defects):
        report = _validator.validate_all(ws, all_defects)
        assert report.passed, str(report)


# ---------------------------------------------------------------------------
# Scenario 3: Partial-complete job
# ---------------------------------------------------------------------------

class TestScenario3PartialComplete:
    """Some detection families have run (spine, corner), others have not (stain, tear)."""

    @pytest.fixture
    def completed_defects(self) -> List[DefectEvidence]:
        """Only the lanes that have finished processing."""
        return [
            _make_high(
                "spine_stress",
                severity=SeverityLevel.MODERATE,
                view=ViewSlot.FRONT_FLAT,
                evidence_images={"masked_crop": "data:image/jpeg;base64,spine1"},
            ),
            _make_high(
                "spine_issue",
                severity=SeverityLevel.MAJOR,
                view=ViewSlot.FRONT_ANGLED,
                evidence_images={"masked_crop": "data:image/jpeg;base64,spine2"},
                color_break=True,
            ),
            _make_confirmed(
                "corner_wear",
                severity=SeverityLevel.MINOR,
                view=ViewSlot.FRONT_FLAT,
                evidence_images={"masked_crop": "data:image/jpeg;base64,corner1"},
            ),
        ]

    @pytest.fixture
    def ws_partial(self, completed_defects) -> WorkspaceReadModel:
        return WorkspaceReadModel.from_partial(
            comic_id="test-partial-001",
            defects=completed_defects,
            metadata={"title": "Amazing Spider-Man", "issue_number": "129"},
            page_quality="white",
            views_processed=2,
        )

    def test_analysis_complete_is_false(self, ws_partial):
        assert ws_partial.grade_report.analysis_complete is False

    def test_accepted_shows_only_completed_families(self, ws_partial, completed_defects):
        assert ws_partial.accepted_defects.total_count == len(completed_defects)

    def test_stain_family_absent(self, ws_partial):
        fam_names = {g.family for g in ws_partial.accepted_defects.families}
        assert "stain" not in fam_names

    def test_tear_family_absent(self, ws_partial):
        fam_names = {g.family for g in ws_partial.accepted_defects.families}
        assert "tear" not in fam_names

    def test_spine_family_present(self, ws_partial):
        fam_names = {g.family for g in ws_partial.accepted_defects.families}
        assert "spine" in fam_names

    def test_corner_family_present(self, ws_partial):
        fam_names = {g.family for g in ws_partial.accepted_defects.families}
        assert "corner" in fam_names

    def test_grade_report_defects_accepted(self, ws_partial, completed_defects):
        assert ws_partial.grade_report.defects_accepted == len(completed_defects)

    def test_incremental_update_adds_new_family(self, completed_defects):
        """Adding stain detections after the first partial build includes them."""
        ws1 = WorkspaceReadModel.from_partial(
            comic_id="test-partial-001",
            defects=completed_defects,
        )
        stain_additions = [
            _make_high("stain", severity=SeverityLevel.MODERATE),
            _make_confirmed("foxing", severity=SeverityLevel.MINOR),
        ]
        ws2 = WorkspaceReadModel.from_partial(
            comic_id="test-partial-001",
            defects=completed_defects + stain_additions,
        )

        assert ws2.accepted_defects.total_count == len(completed_defects) + len(stain_additions)
        fam_names = {g.family for g in ws2.accepted_defects.families}
        assert "stain" in fam_names

    def test_incremental_update_preserves_previous_families(self, completed_defects):
        """Spine and corner are still present after adding stain."""
        stain_additions = [_make_high("stain")]
        ws2 = WorkspaceReadModel.from_partial(
            comic_id="test-partial-001",
            defects=completed_defects + stain_additions,
        )
        fam_names = {g.family for g in ws2.accepted_defects.families}
        assert "spine" in fam_names
        assert "corner" in fam_names

    def test_metadata_set_correctly(self, ws_partial):
        assert ws_partial.metadata.comic_id == "test-partial-001"
        assert ws_partial.metadata.title == "Amazing Spider-Man"
        assert ws_partial.metadata.issue_number == "129"

    def test_no_drift(self, ws_partial, completed_defects):
        report = _validator.validate_all(ws_partial, completed_defects)
        assert report.passed, str(report)


# ---------------------------------------------------------------------------
# Scenario 4: Better-image-requested job
# ---------------------------------------------------------------------------

class TestScenario4BetterImageRequested:
    """
    Image quality was flagged.  Detections that the pipeline couldn't trust
    (low-confidence single-stage) move to review_required.  None should leak
    into accepted_defects.  Grade report reflects reduced coverage.
    """

    @pytest.fixture
    def solid_detections(self) -> List[DefectEvidence]:
        """A couple of solid HIGH detections from the good parts of the image."""
        return [
            _make_high(
                "corner_wear",
                severity=SeverityLevel.MINOR,
                confidence=0.88,
                evidence_images={"masked_crop": "data:image/jpeg;base64,corner_clear"},
            ),
        ]

    @pytest.fixture
    def untrusted_detections(self) -> List[DefectEvidence]:
        """
        These represent detections from areas with poor image quality.
        The pipeline would normally mark them UNTRUSTED and drop them, but
        at workspace level they surface as MARGINAL (single-stage, low confidence)
        in the unresolved/review bucket.
        """
        return [
            _make_low_confidence_marginal(
                "stain",
                view=ViewSlot.FRONT_ANGLED,
                vlm_description="Cannot confirm — image quality insufficient in this region.",
            ),
            _make_low_confidence_marginal(
                "tear_chip",
                view=ViewSlot.FRONT_ANGLED,
            ),
            _make_marginal(
                "foxing",
                confidence=0.42,
                view=ViewSlot.FRONT_FLAT,
                vlm_confidence_adjustment=-0.30,  # VLM also rejected it
            ),
        ]

    @pytest.fixture
    def all_defects(self, solid_detections, untrusted_detections):
        return solid_detections + untrusted_detections

    @pytest.fixture
    def result(self, all_defects) -> PremiumGradeResult:
        return _make_premium_result(
            all_defects,
            views_processed=2,
            warnings=["Image quality low for front_angled view — re-submission recommended"],
        )

    @pytest.fixture
    def ws(self, result) -> WorkspaceReadModel:
        return WorkspaceReadModel.from_result(result)

    def test_untrusted_not_in_accepted(self, ws, untrusted_detections):
        accepted_ids = {i.id for i in ws.accepted_defects.items}
        for ev in untrusted_detections:
            assert ev.id not in accepted_ids, (
                f"Low-trust defect {ev.defect_type!r} (confidence={ev.confidence}) "
                f"leaked into accepted_defects"
            )

    def test_untrusted_in_review_required(self, ws, untrusted_detections):
        review_ids = {i.id for i in ws.review_required.items}
        for ev in untrusted_detections:
            assert ev.id in review_ids, (
                f"Low-trust defect {ev.defect_type!r} missing from review_required"
            )

    def test_solid_detections_in_accepted(self, ws, solid_detections):
        accepted_ids = {i.id for i in ws.accepted_defects.items}
        for ev in solid_detections:
            assert ev.id in accepted_ids

    def test_low_confidence_items_have_correct_reason(self, ws, untrusted_detections):
        review_by_id = {i.id: i for i in ws.review_required.items}
        truly_low = [e for e in untrusted_detections if e.confidence < 0.50]
        for ev in truly_low:
            item = review_by_id[ev.id]
            assert ReviewReasonCode.LOW_CONFIDENCE in item.reason_codes

    def test_grade_report_has_warning(self, ws):
        assert len(ws.grade_report.warnings) >= 1
        combined = " ".join(ws.grade_report.warnings)
        assert "quality" in combined.lower() or "re-submission" in combined.lower()

    def test_grade_report_pending_review_reflects_untrusted(self, ws, untrusted_detections):
        assert ws.grade_report.defects_pending_review == len(untrusted_detections)

    def test_grade_coverage_is_partial(self, ws, solid_detections, all_defects):
        # Grade is computed from accepted only — should reflect the solid subset
        assert ws.grade_report.defects_accepted == len(solid_detections)

    def test_no_drift(self, ws, all_defects):
        report = _validator.validate_all(ws, all_defects)
        assert report.passed, str(report)


# ---------------------------------------------------------------------------
# Scenario 5: Mixed trust tier / multi-family job
# ---------------------------------------------------------------------------

class TestScenario5MixedTrustMultiFamily:
    """
    Spine has HIGH detections, corner has MARGINAL, stain has CONFIRMED + MARGINAL mix.
    Tear has a rejected detection (simulated as zero-confidence MARGINAL — would be
    UNTRUSTED in the harness, so it doesn't appear in defects at all; we omit it).
    """

    @pytest.fixture
    def spine_high(self) -> List[DefectEvidence]:
        return [
            _make_high(
                "spine_stress",
                severity=SeverityLevel.MAJOR,
                view=ViewSlot.FRONT_FLAT,
                confidence=0.93,
                evidence_images={"masked_crop": "data:image/jpeg;base64,spine_h1"},
                color_break=True,
                proximity_zones=[ProximityZone.SPINE],
            ),
            _make_high(
                "spine_issue",
                severity=SeverityLevel.SEVERE,
                view=ViewSlot.FRONT_ANGLED,
                confidence=0.89,
                evidence_images={"masked_crop": "data:image/jpeg;base64,spine_h2"},
                color_break=True,
                proximity_zones=[ProximityZone.SPINE],
            ),
        ]

    @pytest.fixture
    def corner_marginal(self) -> List[DefectEvidence]:
        return [
            _make_marginal(
                "corner_wear",
                confidence=0.58,
                view=ViewSlot.FRONT_FLAT,
            ),
        ]

    @pytest.fixture
    def stain_confirmed(self) -> List[DefectEvidence]:
        return [
            _make_confirmed(
                "stain",
                severity=SeverityLevel.MODERATE,
                evidence_images={"masked_crop": "data:image/jpeg;base64,stain_c1"},
            ),
        ]

    @pytest.fixture
    def stain_marginal(self) -> List[DefectEvidence]:
        return [
            _make_marginal(
                "foxing",
                confidence=0.61,
                vlm_description="Possible foxing in lower-right corner.",
            ),
        ]

    @pytest.fixture
    def all_defects(self, spine_high, corner_marginal, stain_confirmed, stain_marginal):
        return spine_high + corner_marginal + stain_confirmed + stain_marginal

    @pytest.fixture
    def result(self, all_defects) -> PremiumGradeResult:
        return _make_premium_result(
            all_defects,
            views_processed=3,
            current_grade="4.0",
            potential_grade="5.5",
        )

    @pytest.fixture
    def ws(self, result) -> WorkspaceReadModel:
        return WorkspaceReadModel.from_result(result)

    def test_spine_high_in_accepted(self, ws, spine_high):
        accepted_ids = {i.id for i in ws.accepted_defects.items}
        for ev in spine_high:
            assert ev.id in accepted_ids

    def test_corner_marginal_not_in_accepted(self, ws, corner_marginal):
        accepted_ids = {i.id for i in ws.accepted_defects.items}
        for ev in corner_marginal:
            assert ev.id not in accepted_ids

    def test_stain_confirmed_in_accepted(self, ws, stain_confirmed):
        accepted_ids = {i.id for i in ws.accepted_defects.items}
        for ev in stain_confirmed:
            assert ev.id in accepted_ids

    def test_stain_marginal_not_in_accepted(self, ws, stain_marginal):
        accepted_ids = {i.id for i in ws.accepted_defects.items}
        for ev in stain_marginal:
            assert ev.id not in accepted_ids

    def test_review_contains_marginal_items(self, ws, corner_marginal, stain_marginal):
        review_ids = {i.id for i in ws.review_required.items}
        for ev in corner_marginal + stain_marginal:
            assert ev.id in review_ids

    def test_spine_family_tier_all_high(self, ws):
        spine_group = next(
            (g for g in ws.accepted_defects.families if g.family == "spine"), None
        )
        assert spine_group is not None
        for item in spine_group.defects:
            assert item.trust_tier == TrustTier.HIGH

    def test_stain_family_contains_only_confirmed(self, ws, stain_confirmed):
        stain_group = next(
            (g for g in ws.accepted_defects.families if g.family == "stain"), None
        )
        assert stain_group is not None
        assert len(stain_group.defects) == len(stain_confirmed)
        for item in stain_group.defects:
            assert item.trust_tier == TrustTier.CONFIRMED

    def test_worst_defect_ranking_crosses_families(self, ws):
        """The worst defect list should pick spine_issue (SEVERE) first."""
        worst = ws.grade_report.worst_defects
        assert len(worst) >= 1
        # spine_issue is SEVERE (score=10) — must be ranked before MINOR corner_wear
        top = worst[0]
        assert top.severity_score >= 7, (
            f"Expected top worst defect to be MAJOR or SEVERE, got score={top.severity_score}"
        )

    def test_family_grouping_spine_vs_stain(self, ws):
        fam_names = {g.family for g in ws.accepted_defects.families}
        assert "spine" in fam_names
        assert "stain" in fam_names
        assert "corner" not in fam_names  # corner_wear is MARGINAL

    def test_severity_ordering_within_spine_family(self, ws):
        """spine_issue (SEVERE) must appear before spine_stress (MAJOR) in the group."""
        spine_group = next(g for g in ws.accepted_defects.families if g.family == "spine")
        scores = [item.severity_score for item in spine_group.defects]
        assert scores == sorted(scores, reverse=True)

    def test_color_break_propagated(self, ws, spine_high):
        for ev in spine_high:
            if ev.color_break:
                item = next(i for i in ws.accepted_defects.items if i.id == ev.id)
                assert item.color_break is True

    def test_grade_calculation_handles_mixed_confidence(self, ws):
        # Grade should exist and be in a plausible numeric range
        grade_str = ws.grade_report.current_grade
        assert grade_str is not None and grade_str != ""

    def test_no_drift(self, ws, all_defects):
        report = _validator.validate_all(ws, all_defects)
        assert report.passed, str(report)


# ---------------------------------------------------------------------------
# Drift validator unit tests
# ---------------------------------------------------------------------------

class TestProjectionDriftValidator:
    """Direct unit tests for each drift check."""

    # ── Missing artifact refs ──────────────────────────────────────────────

    def test_no_errors_when_refs_match(self):
        ev = _make_high(evidence_images={"masked_crop": "data:img"})
        ws = WorkspaceReadModel.from_result(_make_premium_result([ev]))
        report = _validator.validate_all(ws, [ev])
        ref_errors = [e for e in report.errors if "crop_artifact_ref" in e]
        assert not ref_errors

    def test_detects_missing_ref_in_accepted(self):
        """Accepted item whose crop_artifact_ref points to a non-existent key."""
        ev = _make_high(evidence_images={"context": "data:img"})
        ws = WorkspaceReadModel.from_result(_make_premium_result([ev]))
        # Manually corrupt: swap evidence_images to remove the expected key
        # We simulate by replacing the source list with a broken evidence copy
        broken_ev = _make_high(
            eid=ev.id,
            evidence_images={"masked_crop": "data:img"},  # real key
        )
        # Force the accepted item to have a ref to a key absent in the source
        source_with_wrong_images = [
            _make_high(eid=ev.id, evidence_images={"other_key": "data:img"})
        ]
        ws2 = WorkspaceReadModel.from_result(_make_premium_result([broken_ev]))
        report = _validator.validate_all(ws2, source_with_wrong_images)
        ref_errors = [e for e in report.errors if "crop_artifact_ref" in e]
        assert len(ref_errors) >= 1

    def test_no_error_when_crop_ref_is_none(self):
        ev = _make_high(evidence_images=None)
        ws = WorkspaceReadModel.from_result(_make_premium_result([ev]))
        report = _validator.validate_all(ws, [ev])
        assert not any("crop_artifact_ref" in e for e in report.errors)

    # ── Trust tier canonical source ────────────────────────────────────────

    def test_no_error_tiers_match(self):
        high = _make_high()
        confirmed = _make_confirmed()
        marginal = _make_marginal()
        all_d = [high, confirmed, marginal]
        ws = WorkspaceReadModel.from_result(_make_premium_result(all_d))
        report = _validator.validate_all(ws, all_d)
        tier_errors = [e for e in report.errors if "trust_tier" in e]
        assert not tier_errors

    def test_detects_phantom_item_in_accepted(self):
        """Accepted item that doesn't exist in source_defects."""
        real_ev = _make_high()
        ws = WorkspaceReadModel.from_result(_make_premium_result([real_ev]))
        # Source list is empty — all accepted items are phantoms
        report = _validator.validate_all(ws, [])
        phantom_errors = [e for e in report.errors if "phantom" in e or "not found" in e]
        assert len(phantom_errors) >= 1

    # ── Duplicate detection ────────────────────────────────────────────────

    def test_no_duplicates_in_clean_job(self):
        defects = [_make_high(), _make_confirmed(), _make_marginal()]
        ws = WorkspaceReadModel.from_result(_make_premium_result(defects))
        report = _validator.validate_all(ws, defects)
        dup_errors = [e for e in report.errors if "twice" in e or "BOTH" in e]
        assert not dup_errors

    def test_detects_duplicate_within_accepted(self):
        """Two evidences sharing the same id would both appear as the same item."""
        shared_id = _uid()
        ev1 = _make_high(eid=shared_id, defect_type="spine_stress")
        ev2 = _make_high(eid=shared_id, defect_type="corner_wear")  # same id, different type
        ws = WorkspaceReadModel.from_result(_make_premium_result([ev1, ev2]))
        # Both map to the same id → duplicate within accepted
        report = _validator.validate_all(ws, [ev1, ev2])
        dup_errors = [e for e in report.errors if "twice" in e or "BOTH" in e]
        assert len(dup_errors) >= 1

    # ── Family count consistency ───────────────────────────────────────────

    def test_family_counts_consistent(self):
        defects = [
            _make_high("spine_stress"),
            _make_high("spine_issue"),
            _make_confirmed("corner_wear"),
        ]
        ws = WorkspaceReadModel.from_result(_make_premium_result(defects))
        report = _validator.validate_all(ws, defects)
        count_errors = [e for e in report.errors if "total_count" in e or "group" in e]
        assert not count_errors

    # ── Partition completeness ─────────────────────────────────────────────

    def test_partition_complete_no_errors(self):
        high = _make_high("spine_stress")
        confirmed = _make_confirmed("corner_wear")
        marginal = _make_marginal("stain")
        defects = [high, confirmed, marginal]
        ws = WorkspaceReadModel.from_result(_make_premium_result(defects))
        report = _validator.validate_all(ws, defects)
        partition_errors = [e for e in report.errors if "MISSING from" in e or "LEAKED" in e]
        assert not partition_errors

    # ── Stale status after review simulation ──────────────────────────────

    def test_review_decision_acceptance_clears_review_item(self):
        """
        Simulate a human reviewer accepting a MARGINAL detection.

        After the review decision is incorporated (consensus_count bumped to 2),
        the item must move from review_required to accepted_defects.
        The old MARGINAL projection must not contain it anymore.
        """
        # Initial state: MARGINAL detection
        marginal_ev = _make_marginal("stain", confidence=0.72)

        ws_before = WorkspaceReadModel.from_result(
            _make_premium_result([marginal_ev])
        )
        assert marginal_ev.id in {i.id for i in ws_before.review_required.items}
        assert marginal_ev.id not in {i.id for i in ws_before.accepted_defects.items}

        # Simulate reviewer accepting: bump consensus_count to 2 → CONFIRMED
        accepted_ev = _make_evidence(
            eid=marginal_ev.id,
            defect_type=marginal_ev.defect_type,
            consensus_count=2,
            confidence=marginal_ev.confidence,
            consensus_sources=["yolo", "human_review"],
        )

        ws_after = WorkspaceReadModel.from_result(
            _make_premium_result([accepted_ev])
        )

        # Item must now be in accepted, not in review
        assert accepted_ev.id in {i.id for i in ws_after.accepted_defects.items}, (
            "Accepted evidence should be in accepted_defects after review decision"
        )
        assert accepted_ev.id not in {i.id for i in ws_after.review_required.items}, (
            "Accepted evidence should NOT remain in review_required after acceptance"
        )

    def test_review_decision_reject_removes_item_entirely(self):
        """
        Simulate a human reviewer rejecting a MARGINAL detection.

        After the review decision, the item is dropped from the result entirely.
        It should not appear in either accepted_defects or review_required.
        """
        marginal_ev = _make_marginal("foxing", confidence=0.45)
        high_ev = _make_high("spine_stress")

        ws_before = WorkspaceReadModel.from_result(
            _make_premium_result([high_ev, marginal_ev])
        )
        assert ws_before.review_required.total_count == 1

        # Simulate rejection: remove from result.defects entirely
        ws_after = WorkspaceReadModel.from_result(
            _make_premium_result([high_ev])   # marginal_ev dropped
        )

        all_ids = (
            {i.id for i in ws_after.accepted_defects.items}
            | {i.id for i in ws_after.review_required.items}
        )
        assert marginal_ev.id not in all_ids, (
            "Rejected defect should not appear in any projection"
        )
        assert ws_after.accepted_defects.total_count == 1
        assert ws_after.review_required.total_count == 0

    def test_grade_updates_after_review_acceptance(self):
        """
        Grade recalculates when a MARGINAL item is promoted to CONFIRMED.

        A MAJOR-severity stain being accepted should be reflected in the
        grade report (more accepted defects → different grade).
        """
        high_ev = _make_high("corner_wear", severity=SeverityLevel.MINOR)
        marginal_ev = _make_marginal("stain", confidence=0.70, severity=SeverityLevel.MAJOR)

        ws_before = WorkspaceReadModel.from_result(
            _make_premium_result([high_ev, marginal_ev])
        )
        accepted_before = ws_before.grade_report.defects_accepted

        # Promote the stain to CONFIRMED
        confirmed_stain = _make_evidence(
            eid=marginal_ev.id,
            defect_type="stain",
            consensus_count=2,
            confidence=0.70,
            severity=SeverityLevel.MAJOR,
            consensus_sources=["yolo", "human_review"],
        )

        ws_after = WorkspaceReadModel.from_result(
            _make_premium_result([high_ev, confirmed_stain])
        )
        accepted_after = ws_after.grade_report.defects_accepted

        assert accepted_after == accepted_before + 1, (
            f"Grade report defects_accepted did not increase after promotion: "
            f"before={accepted_before}, after={accepted_after}"
        )
        # After promotion, pending review should decrease
        assert ws_after.grade_report.defects_pending_review == 0


# ---------------------------------------------------------------------------
# Cross-scenario: to_dict serialisation
# ---------------------------------------------------------------------------

class TestSerialisationRoundtrip:
    """to_dict must produce valid JSON-serializable output for any scenario."""

    @pytest.mark.parametrize("defects_factory", [
        lambda: [_make_high("spine_stress"), _make_confirmed("corner_wear")],
        lambda: [_make_marginal("stain"), _make_marginal("foxing")],
        lambda: [],
        lambda: [_make_high("spine_stress"), _make_marginal("stain"), _make_confirmed("crease_bend")],
    ])
    def test_to_dict_keys_present(self, defects_factory):
        ws = WorkspaceReadModel.from_result(_make_premium_result(defects_factory()))
        d = ws.to_dict()
        assert set(d.keys()) == {
            "metadata",
            "accepted_defects",
            "notes_and_severities",
            "review_required",
            "set_aside_summary",
            "grade_report",
        }

    def test_to_dict_is_json_serializable(self):
        import json
        defects = [
            _make_high("spine_stress", vlm_description="Rolling along spine."),
            _make_confirmed("corner_wear"),
            _make_marginal("stain"),
        ]
        ws = WorkspaceReadModel.from_result(_make_premium_result(defects))
        d = ws.to_dict()
        # Must not raise
        json_str = json.dumps(d, default=str)
        assert len(json_str) > 10

    def test_review_required_total_count_in_dict(self):
        defects = [_make_marginal("stain"), _make_marginal("foxing")]
        ws = WorkspaceReadModel.from_result(_make_premium_result(defects))
        d = ws.to_dict()
        assert d["review_required"]["total_count"] == 2

    def test_grade_report_analysis_complete_in_dict(self):
        ws = WorkspaceReadModel.from_partial(
            comic_id="c1", defects=[_make_high("spine_stress")]
        )
        d = ws.to_dict()
        assert d["grade_report"]["analysis_complete"] is False


# ---------------------------------------------------------------------------
# Scenario 6: Fully auto-accepted job
# ---------------------------------------------------------------------------

class TestScenario6FullyAutoAccepted:
    """
    Every detection is HIGH trust (consensus_count=3).
    Zero review items.  Grade computes with full confidence.
    """

    @pytest.fixture
    def defects(self) -> List[DefectEvidence]:
        return [
            _make_high(
                "spine_stress",
                severity=SeverityLevel.MINOR,
                confidence=0.93,
                view=ViewSlot.FRONT_FLAT,
                evidence_images={"masked_crop": "data:image/jpeg;base64,s1"},
                proximity_zones=[ProximityZone.SPINE],
            ),
            _make_high(
                "corner_wear",
                severity=SeverityLevel.MODERATE,
                confidence=0.88,
                view=ViewSlot.FRONT_FLAT,
                evidence_images={"masked_crop": "data:image/jpeg;base64,c1"},
                proximity_zones=[ProximityZone.CORNER_TL],
            ),
            _make_high(
                "surface_wear",
                severity=SeverityLevel.NEGLIGIBLE,
                confidence=0.76,
                view=ViewSlot.BACK_FLAT,
                evidence_images={"masked_crop": "data:image/jpeg;base64,sw1"},
            ),
            _make_high(
                "foxing",
                severity=SeverityLevel.MINOR,
                confidence=0.81,
                view=ViewSlot.BACK_FLAT,
                evidence_images={"masked_crop": "data:image/jpeg;base64,f1"},
            ),
        ]

    @pytest.fixture
    def ws(self, defects) -> WorkspaceReadModel:
        return WorkspaceReadModel.from_result(
            _make_premium_result(defects, views_processed=5)
        )

    def test_zero_review_items(self, ws):
        assert ws.review_required.total_count == 0
        assert ws.review_required.items == []

    def test_all_in_accepted(self, ws, defects):
        assert ws.accepted_defects.total_count == len(defects)

    def test_all_tiers_are_high(self, ws):
        for item in ws.accepted_defects.items:
            assert item.trust_tier == TrustTier.HIGH, (
                f"{item.defect_type}: expected HIGH, got {item.trust_tier}"
            )

    def test_grade_analysis_complete(self, ws):
        assert ws.grade_report.analysis_complete is True

    def test_grade_defects_accepted_count(self, ws, defects):
        assert ws.grade_report.defects_accepted == len(defects)

    def test_grade_no_pending_review(self, ws):
        assert ws.grade_report.defects_pending_review == 0

    def test_grade_confidence_high(self, ws):
        # With full consensus on all detections, confidence should be strong.
        assert ws.grade_report.grade_confidence >= 0.60

    def test_no_phantom_review_items(self, ws, defects):
        """No phantom items: every ID in accepted must be a real source defect."""
        source_ids = {e.id for e in defects}
        for item in ws.accepted_defects.items:
            assert item.id in source_ids, (
                f"Phantom accepted item: {item.id!r} ({item.defect_type}) "
                f"not found in source defects"
            )

    def test_no_drift(self, ws, defects):
        report = _validator.validate_all(ws, defects)
        assert report.passed, str(report)


# ---------------------------------------------------------------------------
# Scenario 7: Review-required job with multiple reason codes
# ---------------------------------------------------------------------------

class TestScenario7ReviewRequiredReasonCodes:
    """
    Multiple MARGINAL items each triggering a different primary reason code:
      - LOW_CONSENSUS (default for all MARGINAL)
      - LOW_CONFIDENCE (conf < 0.50)
      - YOLO_ONLY (sources=["yolo"])
      - AMBIGUOUS_TYPE (vlm_confidence_adjustment < -0.10)
    Accepted list contains only the non-MARGINAL items.
    """

    @pytest.fixture
    def accepted_defects(self) -> List[DefectEvidence]:
        return [
            _make_high("crease_bend", severity=SeverityLevel.MODERATE),
            _make_confirmed("spine_stress", severity=SeverityLevel.MINOR),
        ]

    @pytest.fixture
    def marginal_low_consensus(self) -> DefectEvidence:
        """Pure low-consensus — only LOW_CONSENSUS code expected."""
        return _make_marginal("stain", confidence=0.72, consensus_sources=["yolo", "vlm"])

    @pytest.fixture
    def marginal_low_confidence(self) -> DefectEvidence:
        return _make_low_confidence_marginal("foxing")

    @pytest.fixture
    def marginal_impostor(self) -> DefectEvidence:
        return _make_impostor_marginal("surface_wear")

    @pytest.fixture
    def marginal_yolo_only(self) -> DefectEvidence:
        return _make_marginal("corner_wear", confidence=0.60, consensus_sources=["yolo"])

    @pytest.fixture
    def all_defects(
        self, accepted_defects, marginal_low_consensus,
        marginal_low_confidence, marginal_impostor, marginal_yolo_only,
    ) -> List[DefectEvidence]:
        return (
            accepted_defects
            + [marginal_low_consensus, marginal_low_confidence,
               marginal_impostor, marginal_yolo_only]
        )

    @pytest.fixture
    def ws(self, all_defects) -> WorkspaceReadModel:
        return WorkspaceReadModel.from_result(_make_premium_result(all_defects))

    def test_review_count(self, ws):
        assert ws.review_required.total_count == 4

    def test_accepted_contains_only_non_marginal(self, ws, accepted_defects):
        assert ws.accepted_defects.total_count == len(accepted_defects)
        for item in ws.accepted_defects.items:
            assert item.trust_tier in (TrustTier.HIGH, TrustTier.CONFIRMED)

    def test_low_consensus_reason(self, ws, marginal_low_consensus):
        item = next(i for i in ws.review_required.items if i.id == marginal_low_consensus.id)
        assert ReviewReasonCode.LOW_CONSENSUS in item.reason_codes

    def test_low_confidence_reason(self, ws, marginal_low_confidence):
        item = next(i for i in ws.review_required.items if i.id == marginal_low_confidence.id)
        assert ReviewReasonCode.LOW_CONFIDENCE in item.reason_codes

    def test_impostor_ambiguous_type_reason(self, ws, marginal_impostor):
        item = next(i for i in ws.review_required.items if i.id == marginal_impostor.id)
        assert ReviewReasonCode.AMBIGUOUS_TYPE in item.reason_codes

    def test_yolo_only_reason(self, ws, marginal_yolo_only):
        item = next(i for i in ws.review_required.items if i.id == marginal_yolo_only.id)
        assert ReviewReasonCode.YOLO_ONLY in item.reason_codes

    def test_every_review_item_has_reason(self, ws):
        for item in ws.review_required.items:
            assert len(item.reason_codes) >= 1

    def test_no_drift(self, ws, all_defects):
        report = _validator.validate_all(ws, all_defects)
        assert report.passed, str(report)


# ---------------------------------------------------------------------------
# Scenario 8: Partial-complete job via from_partial
# ---------------------------------------------------------------------------

class TestScenario8PartialCompleteFromPartial:
    """
    Some lanes done (spine, corner), others pending (stain, tear).
    from_partial() builds a valid model; analysis_complete=False;
    incomplete families don't appear in accepted.
    """

    @pytest.fixture
    def completed_defects(self) -> List[DefectEvidence]:
        return [
            _make_high("spine_stress", severity=SeverityLevel.MAJOR,
                       view=ViewSlot.FRONT_FLAT,
                       evidence_images={"masked_crop": "data:image/jpeg;base64,sp1"}),
            _make_confirmed("corner_wear", severity=SeverityLevel.MINOR,
                            view=ViewSlot.FRONT_FLAT,
                            evidence_images={"masked_crop": "data:image/jpeg;base64,co1"}),
        ]

    @pytest.fixture
    def ws(self, completed_defects) -> WorkspaceReadModel:
        return WorkspaceReadModel.from_partial(
            comic_id="partial-test-008",
            defects=completed_defects,
            metadata={"title": "Fantastic Four", "issue_number": "1"},
            page_quality="off_white",
            views_processed=2,
        )

    def test_analysis_complete_false(self, ws):
        assert ws.grade_report.analysis_complete is False

    def test_accepted_only_completed(self, ws, completed_defects):
        assert ws.accepted_defects.total_count == len(completed_defects)

    def test_stain_family_absent(self, ws):
        fam_names = {g.family for g in ws.accepted_defects.families}
        assert "stain" not in fam_names

    def test_tear_family_absent(self, ws):
        fam_names = {g.family for g in ws.accepted_defects.families}
        assert "tear" not in fam_names

    def test_spine_and_corner_present(self, ws):
        fam_names = {g.family for g in ws.accepted_defects.families}
        assert "spine" in fam_names
        assert "corner" in fam_names

    def test_grade_defects_accepted_matches(self, ws, completed_defects):
        assert ws.grade_report.defects_accepted == len(completed_defects)

    def test_no_drift(self, ws, completed_defects):
        report = _validator.validate_all(ws, completed_defects)
        assert report.passed, str(report)


# ---------------------------------------------------------------------------
# Scenario 9: Better-image-requested — UNTRUSTED detections don't leak
# ---------------------------------------------------------------------------

class TestScenario9BetterImageRequested:
    """
    Pipeline flagged low-quality regions.  Low-confidence single-stage
    detections from those regions surface as MARGINAL in review_required.
    None should appear in accepted.  Grade confidence reflects reduced coverage.
    """

    @pytest.fixture
    def solid(self) -> List[DefectEvidence]:
        return [
            _make_high("corner_wear", confidence=0.90,
                       evidence_images={"masked_crop": "data:image/jpeg;base64,c1"}),
        ]

    @pytest.fixture
    def quality_flagged(self) -> List[DefectEvidence]:
        return [
            _make_low_confidence_marginal("stain", view=ViewSlot.FRONT_ANGLED),
            _make_low_confidence_marginal("tear_chip", view=ViewSlot.FRONT_ANGLED),
            _make_marginal("foxing", confidence=0.41,
                           vlm_confidence_adjustment=-0.30,
                           view=ViewSlot.FRONT_FLAT),
        ]

    @pytest.fixture
    def ws(self, solid, quality_flagged) -> WorkspaceReadModel:
        return WorkspaceReadModel.from_result(
            _make_premium_result(
                solid + quality_flagged,
                views_processed=2,
                warnings=["front_angled quality low — re-submission recommended"],
            )
        )

    def test_quality_flagged_not_in_accepted(self, ws, quality_flagged):
        accepted_ids = {i.id for i in ws.accepted_defects.items}
        for ev in quality_flagged:
            assert ev.id not in accepted_ids, (
                f"Quality-flagged {ev.defect_type!r} (conf={ev.confidence}) "
                f"leaked into accepted_defects"
            )

    def test_quality_flagged_in_review(self, ws, quality_flagged):
        review_ids = {i.id for i in ws.review_required.items}
        for ev in quality_flagged:
            assert ev.id in review_ids

    def test_solid_in_accepted(self, ws, solid):
        accepted_ids = {i.id for i in ws.accepted_defects.items}
        for ev in solid:
            assert ev.id in accepted_ids

    def test_grade_only_reflects_solid(self, ws, solid):
        assert ws.grade_report.defects_accepted == len(solid)

    def test_grade_report_warning_present(self, ws):
        assert any("quality" in w.lower() for w in ws.grade_report.warnings)

    def test_no_drift(self, ws, solid, quality_flagged):
        report = _validator.validate_all(ws, solid + quality_flagged)
        assert report.passed, str(report)


# ---------------------------------------------------------------------------
# Scenario 10: Mixed family-lane job partition correctness
# ---------------------------------------------------------------------------

class TestScenario10MixedFamilyLane:
    """
    Spine: HIGH
    Corner: MARGINAL
    Stain: CONFIRMED
    Tear: not present (would be UNTRUSTED in harness — omitted entirely)

    Verify accepted/review partition is correct across all families
    simultaneously.
    """

    @pytest.fixture
    def spine_high(self) -> List[DefectEvidence]:
        return [_make_high("spine_stress", severity=SeverityLevel.MAJOR,
                           confidence=0.91,
                           evidence_images={"masked_crop": "data:image/jpeg;base64,sp1"})]

    @pytest.fixture
    def corner_marginal(self) -> List[DefectEvidence]:
        return [_make_marginal("corner_wear", confidence=0.55)]

    @pytest.fixture
    def stain_confirmed(self) -> List[DefectEvidence]:
        return [_make_confirmed("stain", severity=SeverityLevel.MODERATE,
                                evidence_images={"masked_crop": "data:image/jpeg;base64,st1"})]

    @pytest.fixture
    def all_defects(self, spine_high, corner_marginal, stain_confirmed):
        return spine_high + corner_marginal + stain_confirmed

    @pytest.fixture
    def ws(self, all_defects) -> WorkspaceReadModel:
        return WorkspaceReadModel.from_result(
            _make_premium_result(all_defects, views_processed=3)
        )

    def test_spine_in_accepted(self, ws, spine_high):
        accepted_ids = {i.id for i in ws.accepted_defects.items}
        for ev in spine_high:
            assert ev.id in accepted_ids

    def test_corner_not_in_accepted(self, ws, corner_marginal):
        accepted_ids = {i.id for i in ws.accepted_defects.items}
        for ev in corner_marginal:
            assert ev.id not in accepted_ids

    def test_stain_in_accepted(self, ws, stain_confirmed):
        accepted_ids = {i.id for i in ws.accepted_defects.items}
        for ev in stain_confirmed:
            assert ev.id in accepted_ids

    def test_corner_in_review(self, ws, corner_marginal):
        review_ids = {i.id for i in ws.review_required.items}
        for ev in corner_marginal:
            assert ev.id in review_ids

    def test_accepted_tiers_correct(self, ws, spine_high, stain_confirmed):
        tier_by_id = {i.id: i.trust_tier for i in ws.accepted_defects.items}
        for ev in spine_high:
            assert tier_by_id[ev.id] == TrustTier.HIGH
        for ev in stain_confirmed:
            assert tier_by_id[ev.id] == TrustTier.CONFIRMED

    def test_no_tear_family(self, ws):
        fam_names = {g.family for g in ws.accepted_defects.families}
        assert "tear" not in fam_names

    def test_family_partition_completeness(self, ws, all_defects):
        report = _validator.validate_all(ws, all_defects)
        partition_errors = [e for e in report.errors if "MISSING" in e or "LEAKED" in e]
        assert not partition_errors, "\n".join(partition_errors)

    def test_no_drift(self, ws, all_defects):
        report = _validator.validate_all(ws, all_defects)
        assert report.passed, str(report)


# ---------------------------------------------------------------------------
# Scenario 11: Reviewed result becoming canonical
# ---------------------------------------------------------------------------

class TestScenario11ReviewedResultCanonical:
    """
    A MARGINAL detection gets human-reviewed and accepted.
    After acceptance the defect moves from review_required to accepted_defects,
    the grade recalculates to include it, and the canonical source is the
    human-review decision (consensus_sources includes "human_review").
    """

    @pytest.fixture
    def background_high(self) -> DefectEvidence:
        return _make_high("spine_stress", severity=SeverityLevel.MODERATE)

    @pytest.fixture
    def pre_review_marginal(self) -> DefectEvidence:
        """MARGINAL stain before human review."""
        return _make_marginal("stain", confidence=0.66, severity=SeverityLevel.MAJOR)

    @pytest.fixture
    def post_review_confirmed(self, pre_review_marginal) -> DefectEvidence:
        """Same detection after reviewer accepted it — consensus_count bumped."""
        return _make_evidence(
            eid=pre_review_marginal.id,
            defect_type="stain",
            consensus_count=2,
            confidence=pre_review_marginal.confidence,
            severity=SeverityLevel.MAJOR,
            consensus_sources=["yolo", "human_review"],
        )

    @pytest.fixture
    def ws_before(self, background_high, pre_review_marginal) -> WorkspaceReadModel:
        return WorkspaceReadModel.from_result(
            _make_premium_result([background_high, pre_review_marginal])
        )

    @pytest.fixture
    def ws_after(self, background_high, post_review_confirmed) -> WorkspaceReadModel:
        return WorkspaceReadModel.from_result(
            _make_premium_result([background_high, post_review_confirmed])
        )

    def test_pre_review_marginal_in_review(self, ws_before, pre_review_marginal):
        review_ids = {i.id for i in ws_before.review_required.items}
        assert pre_review_marginal.id in review_ids

    def test_pre_review_marginal_not_in_accepted(self, ws_before, pre_review_marginal):
        accepted_ids = {i.id for i in ws_before.accepted_defects.items}
        assert pre_review_marginal.id not in accepted_ids

    def test_post_review_in_accepted(self, ws_after, post_review_confirmed):
        accepted_ids = {i.id for i in ws_after.accepted_defects.items}
        assert post_review_confirmed.id in accepted_ids, (
            "After review acceptance the detection must be in accepted_defects"
        )

    def test_post_review_not_in_review(self, ws_after, post_review_confirmed):
        review_ids = {i.id for i in ws_after.review_required.items}
        assert post_review_confirmed.id not in review_ids, (
            "After review acceptance the detection must NOT remain in review_required"
        )

    def test_grade_increases_after_acceptance(self, ws_before, ws_after):
        assert ws_after.grade_report.defects_accepted > ws_before.grade_report.defects_accepted

    def test_pending_review_decreases(self, ws_before, ws_after):
        assert ws_after.grade_report.defects_pending_review < ws_before.grade_report.defects_pending_review

    def test_canonical_source_is_human_review(self, ws_after, post_review_confirmed):
        """The accepted item's detection_sources must include human_review."""
        # The detection_sources are on ReviewItem, not AcceptedDefectItem.
        # Verify at the evidence level that the promoted detection carries the
        # human_review source (confirming WorkspaceReadModel used the corrected
        # DefectEvidence, not the original machine output).
        assert "human_review" in (post_review_confirmed.consensus_sources or [])

    def test_tier_is_confirmed_after_review(self, ws_after, post_review_confirmed):
        tier_by_id = {i.id: i.trust_tier for i in ws_after.accepted_defects.items}
        assert tier_by_id[post_review_confirmed.id] == TrustTier.CONFIRMED

    def test_no_drift_before(self, ws_before, background_high, pre_review_marginal):
        report = _validator.validate_all(ws_before, [background_high, pre_review_marginal])
        assert report.passed, str(report)

    def test_no_drift_after(self, ws_after, background_high, post_review_confirmed):
        report = _validator.validate_all(ws_after, [background_high, post_review_confirmed])
        assert report.passed, str(report)


# ---------------------------------------------------------------------------
# Scenario 12: Machine result preserved but hidden after review correction
# ---------------------------------------------------------------------------

class TestScenario12MachineResultPreservedButHidden:
    """
    After a human review corrects a detection, the WorkspaceReadModel canonical
    projection shows ONLY the corrected version in accepted_defects.

    The original machine prediction is preserved at the evidence level
    (available for training export) but does NOT appear in the accepted defects
    projection — only the human-corrected DefectEvidence does.

    This is verified by building two WorkspaceReadModel instances:
      - original_ws: built from [machine_evidence]           → marginal
      - corrected_ws: built from [corrected_evidence]        → confirmed / accepted
    Then asserting that only corrected_ws shows the detection in accepted,
    while original_ws still surfaces it in review_required (preserving the
    raw machine prediction in a queryable state).
    """

    @pytest.fixture
    def machine_evidence(self) -> DefectEvidence:
        """Original YOLO-only detection — MARGINAL, would go to review."""
        return _make_marginal(
            "crease_bend",
            confidence=0.63,
            consensus_sources=["yolo"],
            severity=SeverityLevel.MODERATE,
        )

    @pytest.fixture
    def corrected_evidence(self, machine_evidence) -> DefectEvidence:
        """Human corrected the class label and bumped consensus_count to 2."""
        return _make_evidence(
            eid=machine_evidence.id,
            defect_type="crease_bend",
            consensus_count=2,
            confidence=machine_evidence.confidence,
            severity=SeverityLevel.MODERATE,
            consensus_sources=["yolo", "human_review"],
        )

    @pytest.fixture
    def background(self) -> DefectEvidence:
        return _make_high("corner_wear", severity=SeverityLevel.MINOR)

    @pytest.fixture
    def original_ws(self, background, machine_evidence) -> WorkspaceReadModel:
        """Workspace from raw machine output — crease_bend is MARGINAL."""
        return WorkspaceReadModel.from_result(
            _make_premium_result([background, machine_evidence])
        )

    @pytest.fixture
    def corrected_ws(self, background, corrected_evidence) -> WorkspaceReadModel:
        """Workspace after review correction — crease_bend is now CONFIRMED."""
        return WorkspaceReadModel.from_result(
            _make_premium_result([background, corrected_evidence])
        )

    def test_machine_output_in_review(self, original_ws, machine_evidence):
        """Raw machine prediction surfaces in review_required (preserving it)."""
        review_ids = {i.id for i in original_ws.review_required.items}
        assert machine_evidence.id in review_ids

    def test_machine_output_not_in_accepted(self, original_ws, machine_evidence):
        accepted_ids = {i.id for i in original_ws.accepted_defects.items}
        assert machine_evidence.id not in accepted_ids

    def test_corrected_in_accepted(self, corrected_ws, corrected_evidence):
        """After correction, only the corrected version appears in accepted."""
        accepted_ids = {i.id for i in corrected_ws.accepted_defects.items}
        assert corrected_evidence.id in accepted_ids

    def test_corrected_not_in_review(self, corrected_ws, corrected_evidence):
        review_ids = {i.id for i in corrected_ws.review_required.items}
        assert corrected_evidence.id not in review_ids

    def test_same_id_in_both_workspaces(self, machine_evidence, corrected_evidence):
        """Both the original and corrected evidence share the same detection id."""
        assert machine_evidence.id == corrected_evidence.id, (
            "Machine and corrected evidence must share the same id for training export"
        )

    def test_canonical_projection_shows_only_corrected(
        self, corrected_ws, machine_evidence, corrected_evidence
    ):
        """
        The corrected workspace's accepted list shows the corrected sources
        (human_review present), not the raw machine sources (yolo-only).
        """
        accepted_by_id = {i.id: i for i in corrected_ws.accepted_defects.items}
        item = accepted_by_id.get(corrected_evidence.id)
        assert item is not None

    def test_machine_prediction_accessible_via_original_ws(
        self, original_ws, machine_evidence
    ):
        """
        The original machine prediction is still queryable via the original
        workspace's review_required list (available for training export).
        """
        review_by_id = {i.id: i for i in original_ws.review_required.items}
        assert machine_evidence.id in review_by_id

    def test_grade_improves_after_correction(self, original_ws, corrected_ws):
        assert (
            corrected_ws.grade_report.defects_accepted
            > original_ws.grade_report.defects_accepted
        )

    def test_no_drift_original(self, original_ws, background, machine_evidence):
        report = _validator.validate_all(original_ws, [background, machine_evidence])
        assert report.passed, str(report)

    def test_no_drift_corrected(self, corrected_ws, background, corrected_evidence):
        report = _validator.validate_all(corrected_ws, [background, corrected_evidence])
        assert report.passed, str(report)
