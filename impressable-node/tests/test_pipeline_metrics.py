"""
Tests for the pipeline metrics/observability layer.

Covers all seven operational metrics:
  1. Scout recall / ROI count
  2. Detector/challenger agreement by family
  3. Severity disagreement rates by family
  4. Review burden by family
  5. Trust-tier distribution
  6. False-positive families
  7. Cost/latency by stage

Also tests:
  - TrustTier inference
  - severity_gap helper
  - heuristic_severity_str replication
  - build_job_metrics_record ingestion helper
  - PipelineHealthReport serialisation
  - MetricsCollector thread-safety (basic)
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from app.services.pipeline_metrics import (
    ALL_CLASSES,
    DefectDecisionRecord,
    FamilyAgreementStats,
    FamilySeverityStats,
    JobMetricsRecord,
    MetricsCollector,
    PipelineHealthReport,
    ReviewBurdenStats,
    TrustTier,
    _heuristic_severity_str,
    build_job_metrics_record,
    infer_trust_tier,
    metrics_collector,
    severity_gap,
)


# ---------------------------------------------------------------------------
# Minimal DefectEvidence stub (avoids importing the full FastAPI stack)
# ---------------------------------------------------------------------------

@dataclass
class _GeometryStub:
    area_pct: float = 0.5
    area_px: float = 100.0


@dataclass
class _DefectStub:
    defect_type: str = "spine_stress"
    view: str = "front_flat"
    confidence: float = 0.75
    detection_source: Optional[str] = "bouncer"
    consensus_count: int = 2
    consensus_sources: List[str] = field(default_factory=lambda: ["yolo", "vlm"])
    vlm_severity: Optional[str] = None
    color_break: bool = False
    severity: str = "moderate"
    geometry: _GeometryStub = field(default_factory=_GeometryStub)
    is_duplicate: bool = False


def _make_defect(**kwargs) -> _DefectStub:
    return _DefectStub(**kwargs)


# ---------------------------------------------------------------------------
# Helpers to build JobMetricsRecord via build_job_metrics_record
# ---------------------------------------------------------------------------

def _record(
    job_id: str = "comic_001",
    defects: Optional[List[_DefectStub]] = None,
    class_survival: Optional[Dict] = None,
    rois_by_view: Optional[Dict] = None,
    total_yolo_proposals: int = 10,
    m2f_kept: int = 6,
    m2f_rejected: int = 2,
    critical_overrides: int = 1,
    passthrough_count: int = 1,
    yolo_ms: float = 500.0,
    m2f_ms: float = 1200.0,
    vlm_ms: float = 3000.0,
    total_ms: float = 5000.0,
    vlm_cost_usd: float = 0.002,
    vlm_call_count: int = 5,
) -> JobMetricsRecord:
    if defects is None:
        defects = [
            _make_defect(
                defect_type="spine_stress",
                detection_source="bouncer",
                consensus_count=2,
                consensus_sources=["yolo", "vlm"],
            )
        ]
    if class_survival is None:
        class_survival = {"spine_stress": (6, 8)}  # (kept, proposals)
    if rois_by_view is None:
        rois_by_view = {"front_flat": 8, "back_flat": 2}

    return build_job_metrics_record(
        job_id=job_id,
        defects=defects,
        class_survival=class_survival,
        rois_by_view=rois_by_view,
        total_yolo_proposals=total_yolo_proposals,
        m2f_kept=m2f_kept,
        m2f_rejected=m2f_rejected,
        critical_overrides=critical_overrides,
        passthrough_count=passthrough_count,
        yolo_ms=yolo_ms,
        m2f_ms=m2f_ms,
        vlm_ms=vlm_ms,
        total_ms=total_ms,
        vlm_cost_usd=vlm_cost_usd,
        vlm_call_count=vlm_call_count,
    )


# ===========================================================================
# TrustTier inference
# ===========================================================================

class TestInferTrustTier:
    def test_passthrough_is_untrusted(self):
        assert infer_trust_tier("passthrough", 0) == TrustTier.UNTRUSTED

    def test_passthrough_ignores_consensus(self):
        assert infer_trust_tier("passthrough", 3) == TrustTier.UNTRUSTED

    def test_critical_override_is_marginal(self):
        assert infer_trust_tier("critical_override", 0) == TrustTier.MARGINAL

    def test_critical_override_with_high_consensus_is_still_marginal(self):
        # Critical override means gate was bypassed; trust tier stays MARGINAL
        assert infer_trust_tier("critical_override", 3) == TrustTier.MARGINAL

    def test_bouncer_high_consensus_is_high(self):
        assert infer_trust_tier("bouncer", 2) == TrustTier.HIGH
        assert infer_trust_tier("bouncer", 3) == TrustTier.HIGH

    def test_bouncer_single_stage_is_confirmed(self):
        assert infer_trust_tier("bouncer", 1) == TrustTier.CONFIRMED
        assert infer_trust_tier("bouncer", 0) == TrustTier.CONFIRMED

    def test_classifier_source_follows_same_rules(self):
        assert infer_trust_tier("classifier", 2) == TrustTier.HIGH
        assert infer_trust_tier("classifier", 1) == TrustTier.CONFIRMED

    def test_none_source_follows_consensus(self):
        assert infer_trust_tier(None, 2) == TrustTier.HIGH
        assert infer_trust_tier(None, 0) == TrustTier.CONFIRMED


# ===========================================================================
# severity_gap
# ===========================================================================

class TestSeverityGap:
    def test_same_severity_zero_gap(self):
        assert severity_gap("minor", "minor") == 0

    def test_adjacent_severities(self):
        assert severity_gap("minor", "moderate") == 1
        assert severity_gap("moderate", "minor") == 1

    def test_large_gap(self):
        assert severity_gap("negligible", "severe") == 4

    def test_none_severity_zero_gap(self):
        assert severity_gap(None, "moderate") == 0
        assert severity_gap("moderate", None) == 0

    def test_unknown_severity_returns_zero(self):
        assert severity_gap("unknown_level", "moderate") == 0

    def test_case_insensitive(self):
        assert severity_gap("MINOR", "MODERATE") == 1


# ===========================================================================
# Heuristic severity replication
# ===========================================================================

class TestHeuristicSeverityStr:
    def test_generic_negligible(self):
        assert _heuristic_severity_str("spine_stress", 0.01) == "negligible"

    def test_generic_minor(self):
        assert _heuristic_severity_str("spine_stress", 0.1) == "minor"

    def test_generic_moderate(self):
        assert _heuristic_severity_str("corner_wear", 1.0) == "moderate"

    def test_generic_major(self):
        assert _heuristic_severity_str("foxing", 2.0) == "major"

    def test_generic_severe(self):
        assert _heuristic_severity_str("crease_bend", 6.0) == "severe"

    def test_tape_always_at_least_moderate(self):
        assert _heuristic_severity_str("tape", 0.1) == "moderate"

    def test_tape_major(self):
        assert _heuristic_severity_str("tape", 1.0) == "major"

    def test_tear_chip_moderate(self):
        assert _heuristic_severity_str("tear_chip", 0.2) == "moderate"

    def test_water_damage_moderate(self):
        assert _heuristic_severity_str("water_damage", 0.5) == "moderate"

    def test_color_break_bumps_severity(self):
        # Small area + color break → still at least moderate
        sev = _heuristic_severity_str("spine_stress", 0.01, color_break=True)
        assert sev == "moderate"

    def test_color_break_major(self):
        sev = _heuristic_severity_str("spine_stress", 0.5, color_break=True)
        assert sev == "major"

    def test_structural_defect_moderate_at_small_area(self):
        sev = _heuristic_severity_str("spine_issue", 0.1)
        assert sev == "moderate"


# ===========================================================================
# build_job_metrics_record
# ===========================================================================

class TestBuildJobMetricsRecord:
    def test_basic_structure(self):
        rec = _record()
        assert rec.job_id == "comic_001"
        assert rec.total_yolo_proposals == 10
        assert rec.total_m2f_confirmed == 7   # m2f_kept + critical_overrides
        assert rec.total_passthrough == 1
        assert isinstance(rec.timestamp, float)

    def test_rois_by_view_stored(self):
        rec = _record(rois_by_view={"front_flat": 8, "back_flat": 2})
        assert rec.rois_by_view["front_flat"] == 8
        assert rec.rois_by_view["back_flat"] == 2

    def test_scout_hit_rate_computed(self):
        # total_m2f_confirmed=7, passthrough=1, proposals=10 → hit=0.8
        rec = _record(
            total_yolo_proposals=10,
            m2f_kept=6,
            critical_overrides=1,
            passthrough_count=1,
        )
        assert rec.scout_hit_rate == pytest.approx(0.8, abs=0.01)

    def test_class_survival_populates_family_maps(self):
        rec = _record(class_survival={"spine_stress": (6, 8), "foxing": (2, 5)})
        assert rec.family_m2f_proposals["spine_stress"] == 8
        assert rec.family_m2f_confirmed["spine_stress"] == 6
        assert rec.family_m2f_rejected["spine_stress"] == 2
        assert rec.family_m2f_proposals["foxing"] == 5
        assert rec.family_m2f_confirmed["foxing"] == 2

    def test_empty_defects(self):
        rec = build_job_metrics_record("empty_job", defects=[])
        assert rec.decisions == []
        assert rec.trust_tier_counts == {}

    def test_trust_tier_high_counted(self):
        defects = [
            _make_defect(detection_source="bouncer", consensus_count=2),
            _make_defect(detection_source="bouncer", consensus_count=3),
        ]
        rec = build_job_metrics_record("job_h", defects=defects)
        assert rec.trust_tier_counts.get("high", 0) == 2

    def test_trust_tier_untrusted_counted(self):
        defects = [
            _make_defect(detection_source="passthrough", consensus_count=0),
        ]
        rec = build_job_metrics_record("job_u", defects=defects)
        assert rec.trust_tier_counts.get("untrusted", 0) == 1

    def test_trust_tier_marginal_counted(self):
        defects = [
            _make_defect(detection_source="critical_override", consensus_count=0),
        ]
        rec = build_job_metrics_record("job_m", defects=defects)
        assert rec.trust_tier_counts.get("marginal", 0) == 1

    def test_review_required_for_marginal_untrusted(self):
        defects = [
            _make_defect(detection_source="critical_override"),  # marginal
            _make_defect(detection_source="passthrough"),        # untrusted
            _make_defect(detection_source="bouncer", consensus_count=2),  # high
        ]
        rec = build_job_metrics_record("job_rev", defects=defects)
        review_count = sum(d.review_required for d in rec.decisions)
        assert review_count == 2

    def test_severity_disagreement_tracked(self):
        defects = [
            _make_defect(
                defect_type="spine_stress",
                vlm_severity="major",       # VLM says major
                geometry=_GeometryStub(area_pct=0.1),  # heuristic → minor
            ),
        ]
        rec = build_job_metrics_record("job_sev", defects=defects)
        assert rec.family_severity_compared.get("spine_stress", 0) == 1
        assert rec.family_severity_disagrees.get("spine_stress", 0) == 1
        assert rec.family_severity_gap_sum.get("spine_stress", 0) >= 1

    def test_no_severity_disagreement_when_vlm_matches(self):
        # area_pct=0.1 → heuristic minor for spine_stress
        defects = [
            _make_defect(
                defect_type="spine_stress",
                vlm_severity="minor",
                geometry=_GeometryStub(area_pct=0.1),
            ),
        ]
        rec = build_job_metrics_record("job_agree", defects=defects)
        assert rec.family_severity_disagrees.get("spine_stress", 0) == 0

    def test_no_severity_comparison_when_vlm_absent(self):
        defects = [_make_defect(vlm_severity=None)]
        rec = build_job_metrics_record("job_novlm", defects=defects)
        assert rec.family_severity_compared == {}

    def test_vlm_confirmed_tracked(self):
        defects = [
            _make_defect(
                defect_type="foxing",
                detection_source="bouncer",
                consensus_sources=["yolo", "vlm"],
            ),
        ]
        rec = build_job_metrics_record("job_vlm", defects=defects)
        assert rec.family_vlm_confirmed.get("foxing", 0) == 1
        assert rec.family_vlm_eligible.get("foxing", 0) == 1

    def test_vlm_refuted_when_not_in_sources(self):
        # Detection came from bouncer (eligible for VLM) but VLM not in sources
        defects = [
            _make_defect(
                defect_type="stain",
                detection_source="bouncer",
                consensus_sources=["yolo"],   # no "vlm"
            ),
        ]
        rec = build_job_metrics_record("job_ref", defects=defects)
        assert rec.family_vlm_refuted.get("stain", 0) == 1

    def test_passthrough_not_counted_as_vlm_eligible(self):
        defects = [
            _make_defect(
                detection_source="passthrough",
                consensus_sources=[],
                consensus_count=0,
            ),
        ]
        rec = build_job_metrics_record("job_pt", defects=defects)
        assert rec.family_vlm_eligible.get("spine_stress", 0) == 0

    def test_latency_fields_stored(self):
        rec = _record(yolo_ms=100.0, m2f_ms=200.0, vlm_ms=300.0, total_ms=600.0)
        assert rec.yolo_ms == 100.0
        assert rec.m2f_ms == 200.0
        assert rec.vlm_ms == 300.0
        assert rec.total_ms == 600.0

    def test_cost_and_call_count_stored(self):
        rec = _record(vlm_cost_usd=0.005, vlm_call_count=8)
        assert rec.vlm_cost_usd == 0.005
        assert rec.vlm_call_count == 8


# ===========================================================================
# MetricsCollector
# ===========================================================================

class TestMetricsCollector:
    def _fresh(self) -> MetricsCollector:
        return MetricsCollector(max_jobs=100)

    # ── record_job and window ────────────────────────────────────────────

    def test_record_and_window_basic(self):
        mc = self._fresh()
        r = _record()
        mc.record_job(r)
        assert len(mc._window(168)) == 1

    def test_window_excludes_old_records(self):
        mc = self._fresh()
        old = _record()
        old.timestamp = time.time() - 8 * 3600  # 8 hours ago
        mc.record_job(old)
        # 1-hour window should exclude it
        assert len(mc._window(1)) == 0

    def test_get_job_record(self):
        mc = self._fresh()
        mc.record_job(_record(job_id="abc"))
        mc.record_job(_record(job_id="xyz"))
        found = mc.get_job_record("abc")
        assert found is not None
        assert found.job_id == "abc"

    def test_get_job_record_missing(self):
        mc = self._fresh()
        assert mc.get_job_record("missing") is None

    def test_get_recent_jobs(self):
        mc = self._fresh()
        for i in range(5):
            mc.record_job(_record(job_id=f"j{i}"))
        recent = mc.get_recent_jobs(n=3)
        assert len(recent) == 3

    def test_no_data_returns_status_key(self):
        mc = self._fresh()
        result = mc.get_scout_stats(168)
        assert result.get("status") == "no_data"

    # ── Metric 1: scout stats ─────────────────────────────────────────────

    def test_scout_stats_totals(self):
        mc = self._fresh()
        mc.record_job(_record(
            total_yolo_proposals=10,
            rois_by_view={"front_flat": 8, "back_flat": 2},
        ))
        stats = mc.get_scout_stats(168)
        assert stats["total_proposals"] == 10
        assert stats["by_view"]["front_flat"]["proposals"] == 8
        assert stats["by_view"]["back_flat"]["proposals"] == 2

    def test_scout_stats_mean_proposals(self):
        mc = self._fresh()
        mc.record_job(_record(total_yolo_proposals=10))
        mc.record_job(_record(total_yolo_proposals=20))
        stats = mc.get_scout_stats(168)
        assert stats["mean_proposals_per_job"] == pytest.approx(15.0)

    def test_scout_stats_multiple_views(self):
        mc = self._fresh()
        mc.record_job(_record(rois_by_view={"front_flat": 10, "back_flat": 5}))
        mc.record_job(_record(rois_by_view={"front_flat": 6}))
        stats = mc.get_scout_stats(168)
        assert stats["by_view"]["front_flat"]["proposals"] == 16
        assert stats["by_view"]["front_flat"]["jobs"] == 2

    # ── Metric 2: agreement ───────────────────────────────────────────────

    def test_family_agreement_m2f_rates(self):
        mc = self._fresh()
        mc.record_job(_record(
            class_survival={"spine_stress": (6, 10)},
        ))
        agg = mc.get_family_agreement("spine_stress", window_hours=168)
        ss = agg["spine_stress"]
        assert ss.m2f_proposals == 10
        assert ss.m2f_confirmed == 6
        assert ss.m2f_confirm_rate == pytest.approx(0.6)
        assert ss.m2f_reject_rate == pytest.approx(0.4)

    def test_family_agreement_vlm_confirmed(self):
        mc = self._fresh()
        defects = [
            _make_defect(
                defect_type="foxing",
                detection_source="bouncer",
                consensus_sources=["yolo", "vlm"],
            ),
            _make_defect(
                defect_type="foxing",
                detection_source="bouncer",
                consensus_sources=["yolo"],  # VLM did not confirm
            ),
        ]
        rec = build_job_metrics_record("j", defects=defects)
        mc.record_job(rec)
        agg = mc.get_family_agreement("foxing", window_hours=168)
        fx = agg["foxing"]
        assert fx.vlm_eligible == 2
        assert fx.vlm_confirmed == 1
        assert fx.vlm_confirm_rate == pytest.approx(0.5)
        assert fx.vlm_refuted == 1

    def test_family_agreement_all_families_returned(self):
        mc = self._fresh()
        mc.record_job(_record())
        agg = mc.get_family_agreement(window_hours=168)
        assert len(agg) == len(ALL_CLASSES)

    def test_family_agreement_accumulates_across_jobs(self):
        mc = self._fresh()
        mc.record_job(_record(class_survival={"corner_wear": (4, 10)}))
        mc.record_job(_record(class_survival={"corner_wear": (6, 10)}))
        agg = mc.get_family_agreement("corner_wear", window_hours=168)
        cw = agg["corner_wear"]
        assert cw.m2f_proposals == 20
        assert cw.m2f_confirmed == 10

    # ── Metric 3: severity disagreement ──────────────────────────────────

    def test_severity_disagreement_rates(self):
        mc = self._fresh()
        defects = [
            _make_defect(
                defect_type="crease_bend",
                vlm_severity="major",
                geometry=_GeometryStub(area_pct=0.1),  # heuristic → minor
            ),
            _make_defect(
                defect_type="crease_bend",
                vlm_severity="minor",
                geometry=_GeometryStub(area_pct=0.1),  # heuristic → minor (agree)
            ),
        ]
        mc.record_job(build_job_metrics_record("j", defects=defects))
        sev = mc.get_severity_disagreement("crease_bend", window_hours=168)
        cb = sev["crease_bend"]
        assert cb.compared == 2
        assert cb.disagrees == 1
        assert cb.disagree_rate == pytest.approx(0.5)
        assert cb.mean_gap >= 1.0

    def test_severity_disagreement_no_vlm_means_no_data(self):
        mc = self._fresh()
        mc.record_job(_record(defects=[_make_defect(vlm_severity=None)]))
        sev = mc.get_severity_disagreement("spine_stress", window_hours=168)
        ss = sev["spine_stress"]
        assert ss.compared == 0
        assert ss.disagrees == 0

    def test_severity_disagreement_accumulates(self):
        mc = self._fresh()
        for _ in range(3):
            mc.record_job(build_job_metrics_record("j", defects=[
                _make_defect(
                    defect_type="stain",
                    vlm_severity="severe",
                    geometry=_GeometryStub(area_pct=0.01),  # heuristic → minor
                ),
            ]))
        sev = mc.get_severity_disagreement("stain", window_hours=168)
        assert sev["stain"].compared == 3
        assert sev["stain"].disagrees == 3

    # ── Metric 4: review burden ───────────────────────────────────────────

    def test_review_burden_marginal_and_untrusted(self):
        mc = self._fresh()
        defects = [
            _make_defect(defect_type="foxing", detection_source="critical_override"),
            _make_defect(defect_type="foxing", detection_source="passthrough"),
            _make_defect(defect_type="foxing", detection_source="bouncer", consensus_count=2),
        ]
        mc.record_job(build_job_metrics_record("j", defects=defects))
        burden = mc.get_review_burden("foxing", window_hours=168)
        fx = burden["foxing"]
        assert fx.total_detections == 3
        assert fx.review_required == 2
        assert fx.review_rate == pytest.approx(2 / 3, abs=0.01)

    def test_review_burden_zero_when_all_high(self):
        mc = self._fresh()
        defects = [
            _make_defect(detection_source="bouncer", consensus_count=2),
            _make_defect(detection_source="bouncer", consensus_count=3),
        ]
        mc.record_job(build_job_metrics_record("j", defects=defects))
        burden = mc.get_review_burden("spine_stress", window_hours=168)
        assert burden["spine_stress"].review_required == 0

    def test_review_burden_all_families_returned(self):
        mc = self._fresh()
        mc.record_job(_record())
        burden = mc.get_review_burden(window_hours=168)
        assert len(burden) == len(ALL_CLASSES)

    # ── Metric 5: trust-tier distribution ────────────────────────────────

    def test_trust_tier_distribution_counts(self):
        mc = self._fresh()
        defects = [
            _make_defect(detection_source="bouncer", consensus_count=2),     # HIGH
            _make_defect(detection_source="bouncer", consensus_count=1),     # CONFIRMED
            _make_defect(detection_source="critical_override"),               # MARGINAL
            _make_defect(detection_source="passthrough"),                     # UNTRUSTED
        ]
        mc.record_job(build_job_metrics_record("j", defects=defects))
        dist = mc.get_trust_tier_distribution(168)
        tiers = dist["tiers"]
        assert tiers["high"]["count"] == 1
        assert tiers["confirmed"]["count"] == 1
        assert tiers["marginal"]["count"] == 1
        assert tiers["untrusted"]["count"] == 1

    def test_trust_tier_percentages_sum_to_100(self):
        mc = self._fresh()
        defects = [
            _make_defect(detection_source="bouncer", consensus_count=2),
            _make_defect(detection_source="bouncer", consensus_count=1),
            _make_defect(detection_source="passthrough"),
            _make_defect(detection_source="critical_override"),
        ]
        mc.record_job(build_job_metrics_record("j", defects=defects))
        dist = mc.get_trust_tier_distribution(168)
        total_pct = sum(t["pct"] for t in dist["tiers"].values())
        assert total_pct == pytest.approx(100.0, abs=0.5)

    def test_trust_tier_accumulates_across_jobs(self):
        mc = self._fresh()
        for _ in range(3):
            mc.record_job(build_job_metrics_record("j", defects=[
                _make_defect(detection_source="bouncer", consensus_count=2),
            ]))
        dist = mc.get_trust_tier_distribution(168)
        assert dist["tiers"]["high"]["count"] == 3

    # ── Metric 6: false-positive families ────────────────────────────────

    def test_false_positive_rates_sorted_by_combined_rate(self):
        mc = self._fresh()
        # spine_stress: 8 proposed, 2 kept → high FP rate
        # foxing: 10 proposed, 9 kept → low FP rate
        mc.record_job(build_job_metrics_record(
            "j",
            defects=[],
            class_survival={
                "spine_stress": (2, 8),
                "foxing": (9, 10),
            },
        ))
        fp = mc.get_false_positive_rates(top_n=2, window_hours=168)
        families = fp["families"]
        # Highest FP family should come first
        assert families[0]["family"] == "spine_stress"
        assert families[0]["m2f_rejection_rate"] == pytest.approx(0.75)

    def test_false_positive_rates_top_n(self):
        mc = self._fresh()
        mc.record_job(_record())
        fp = mc.get_false_positive_rates(top_n=3, window_hours=168)
        assert len(fp["families"]) == 3

    def test_false_positive_rates_all_when_zero_top_n(self):
        mc = self._fresh()
        mc.record_job(_record())
        fp = mc.get_false_positive_rates(top_n=0, window_hours=168)
        assert len(fp["families"]) == len(ALL_CLASSES)

    def test_false_positive_vlm_refuted_included(self):
        mc = self._fresh()
        # 1 detection eligible for VLM, refuted by VLM
        defects = [
            _make_defect(
                defect_type="stain",
                detection_source="bouncer",
                consensus_sources=["yolo"],   # VLM ran but didn't confirm
            ),
        ]
        mc.record_job(build_job_metrics_record("j", defects=defects))
        fp = mc.get_false_positive_rates(top_n=0, window_hours=168)
        stain_entry = next(f for f in fp["families"] if f["family"] == "stain")
        assert stain_entry["vlm_refuted"] == 1
        assert stain_entry["vlm_refute_rate"] > 0

    # ── Metric 7: stage cost / latency ───────────────────────────────────

    def test_stage_latency_percentiles(self):
        mc = self._fresh()
        for yolo_ms in [100, 200, 300, 400, 500]:
            mc.record_job(_record(yolo_ms=float(yolo_ms)))
        stats = mc.get_stage_cost_latency(168)
        yolo = stats["latency_ms"]["yolo"]
        assert yolo["p50"] > 0
        assert yolo["p95"] >= yolo["p50"]
        assert yolo["p99"] >= yolo["p95"]

    def test_stage_cost_totals(self):
        mc = self._fresh()
        mc.record_job(_record(vlm_cost_usd=0.005, vlm_call_count=5))
        mc.record_job(_record(vlm_cost_usd=0.010, vlm_call_count=8))
        stats = mc.get_stage_cost_latency(168)
        cost = stats["vlm_cost"]
        assert cost["total_usd"] == pytest.approx(0.015, abs=1e-6)
        assert cost["total_calls"] == 13
        assert cost["mean_calls_per_job"] == pytest.approx(6.5)

    def test_stage_latency_all_stages_present(self):
        mc = self._fresh()
        mc.record_job(_record(yolo_ms=100, m2f_ms=200, vlm_ms=300, total_ms=600))
        stats = mc.get_stage_cost_latency(168)
        lat = stats["latency_ms"]
        assert "yolo" in lat
        assert "m2f" in lat
        assert "vlm" in lat
        assert "total" in lat

    # ── PipelineHealthReport ─────────────────────────────────────────────

    def test_get_health_report_structure(self):
        mc = self._fresh()
        mc.record_job(_record())
        report = mc.get_health_report(window_hours=168)
        assert isinstance(report, PipelineHealthReport)
        assert report.total_jobs == 1
        assert "by_view" in report.scout
        assert len(report.agreement) == len(ALL_CLASSES)
        assert "tiers" in report.trust_tiers
        assert "families" in report.false_positives

    def test_health_report_serialisable_to_dict(self):
        mc = self._fresh()
        mc.record_job(_record())
        report = mc.get_health_report(window_hours=168)
        d = report.to_dict()
        assert isinstance(d, dict)
        assert "total_jobs" in d
        assert "stage_cost" in d

    def test_health_report_empty_collector(self):
        mc = self._fresh()
        report = mc.get_health_report(window_hours=168)
        assert report.total_jobs == 0
        assert report.total_defects_in == 0

    # ── Thread safety ────────────────────────────────────────────────────

    def test_concurrent_record_job(self):
        mc = self._fresh()
        errors = []

        def worker():
            try:
                for _ in range(50):
                    mc.record_job(_record())
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == [], f"Thread errors: {errors}"
        # 5 threads × 50 records = 250, capped at max_jobs=100
        assert len(mc._records) == 100

    # ── Ring buffer eviction ─────────────────────────────────────────────

    def test_ring_buffer_evicts_oldest(self):
        mc = MetricsCollector(max_jobs=3)
        for i in range(5):
            mc.record_job(_record(job_id=f"j{i}"))
        # Should have kept last 3
        ids = [r.job_id for r in mc._records]
        assert ids == ["j2", "j3", "j4"]


# ===========================================================================
# Integration: log_job_metrics wires into MetricsCollector via telemetry
# ===========================================================================

class TestTelemetryIntegration:
    """Smoke-test that telemetry.log_job_metrics() reaches MetricsCollector."""

    def test_log_job_metrics_round_trip(self):
        from app.core.telemetry import telemetry
        from app.services.pipeline_metrics import metrics_collector

        before = len(metrics_collector._window(0.01))

        defects = [
            _make_defect(
                defect_type="spine_stress",
                detection_source="bouncer",
                consensus_count=2,
            )
        ]
        telemetry.log_job_metrics(
            job_id="telemetry_test_job",
            defects=defects,
            class_survival={"spine_stress": (3, 5)},
            rois_by_view={"front_flat": 5},
            total_yolo_proposals=5,
            yolo_ms=100.0,
            vlm_call_count=2,
        )

        after = len(metrics_collector._window(0.01))
        # The record should have been added within the last few seconds
        # (allow tolerance: if global collector has other records the delta is 1)
        assert after > before
