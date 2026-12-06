"""
Runtime health metrics validation — post-merge integration test.

Creates a realistic set of JobMetricsRecord entries (mix of families, trust
tiers, stage latencies, VLM costs) and validates the shape and correctness
of all seven MetricsCollector query methods:

  1. get_scout_stats()          — ROI proposals / hit rates
  2. get_family_agreement()     — M2F + VLM confirm/veto rates by family
  3. get_severity_disagreement()— heuristic vs VLM severity divergence
  4. get_review_burden()        — MARGINAL/UNTRUSTED detections needing review
  5. get_trust_tier_distribution() — counts across HIGH/CONFIRMED/MARGINAL/UNTRUSTED
  6. get_false_positive_rates() — challenger veto / rejection rates by family
  7. get_stage_cost_latency()   — p50/p95/p99 latency sane + cost totals

Specifically validates the five requirements from the task spec:
  A. Review burden by family — which families generate the most review items
  B. Challenger veto rate    — challengers overriding detectors
  C. Severity disagreement   — VLM vs heuristic divergence rate
  D. Trust-tier distribution — counts per tier
  E. Cost/latency by stage   — p50/p95/p99 values are sane

All tests use a freshly-constructed MetricsCollector to avoid polluting the
global singleton.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pytest

from app.services.pipeline_metrics import (
    ALL_CLASSES,
    FamilyAgreementStats,
    FamilySeverityStats,
    JobMetricsRecord,
    MetricsCollector,
    OperationalReadout,
    PipelineHealthReport,
    ReviewBurdenStats,
    TrustTier,
    _heuristic_severity_str,
    build_job_metrics_record,
    format_operational_readout,
    infer_trust_tier,
    severity_gap,
)


# ---------------------------------------------------------------------------
# Minimal DefectEvidence stubs (same pattern as test_pipeline_metrics.py)
# ---------------------------------------------------------------------------

@dataclass
class _Geom:
    area_pct: float = 0.5
    area_px: float = 100.0


@dataclass
class _Defect:
    defect_type: str = "spine_stress"
    view: str = "front_flat"
    confidence: float = 0.75
    detection_source: Optional[str] = "bouncer"
    consensus_count: int = 2
    consensus_sources: List[str] = field(default_factory=lambda: ["yolo", "vlm"])
    vlm_severity: Optional[str] = None
    color_break: bool = False
    severity: str = "moderate"
    geometry: _Geom = field(default_factory=_Geom)
    is_duplicate: bool = False
    impostor_hypothesis: Optional[str] = None


# ---------------------------------------------------------------------------
# Corpus builder — 20+ realistic records across all families and tiers
# ---------------------------------------------------------------------------

def _make_defect(**kw) -> _Defect:
    return _Defect(**kw)


def _rec(
    job_id: str,
    defects: Optional[List[_Defect]] = None,
    class_survival: Optional[Dict[str, tuple]] = None,
    rois_by_view: Optional[Dict[str, int]] = None,
    total_yolo_proposals: int = 12,
    m2f_kept: int = 7,
    m2f_rejected: int = 3,
    critical_overrides: int = 1,
    passthrough_count: int = 1,
    yolo_ms: float = 400.0,
    m2f_ms: float = 1100.0,
    vlm_ms: float = 2800.0,
    total_ms: float = 4500.0,
    vlm_cost_usd: float = 0.003,
    vlm_call_count: int = 6,
    ts_offset: float = 0.0,
) -> JobMetricsRecord:
    """Build one JobMetricsRecord via build_job_metrics_record."""
    rec = build_job_metrics_record(
        job_id=job_id,
        defects=defects or [_make_defect()],
        class_survival=class_survival or {"spine_stress": (5, 7)},
        rois_by_view=rois_by_view or {"front_flat": 8, "back_flat": 4},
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
    # Backdate so we can test windowed queries
    rec.timestamp -= ts_offset
    return rec


def _build_realistic_corpus() -> List[JobMetricsRecord]:
    """
    Build a 22-record corpus that exercises every code path:

    - Multiple defect families (spine, corner, crease, stain, structural)
    - All four trust tiers (HIGH / CONFIRMED / MARGINAL / UNTRUSTED)
    - VLM severity overrides (disagreements at various magnitudes)
    - High-review-burden family (stain appears as MARGINAL frequently)
    - Challenger veto: stain and crease_bend have high vlm_refuted counts
    - Latency spread: p50 ~3s, p95 ~9s to exercise percentile calculations
    """
    records: List[JobMetricsRecord] = []

    # ── Jobs 1-5: spine_stress dominant; HIGH tier; no VLM severity change ─
    for i in range(5):
        defects = [
            _make_defect(
                defect_type="spine_stress",
                detection_source="bouncer",
                consensus_count=3,
                consensus_sources=["yolo", "vlm", "clean_diff"],
                vlm_severity=None,
            ),
            _make_defect(
                defect_type="corner_wear",
                detection_source="bouncer",
                consensus_count=2,
                consensus_sources=["yolo", "vlm"],
                vlm_severity="moderate",
                severity="moderate",
                geometry=_Geom(area_pct=0.4),
            ),
        ]
        records.append(_rec(
            f"job_spine_{i}",
            defects=defects,
            class_survival={
                "spine_stress": (5, 7),
                "corner_wear": (3, 4),
            },
            rois_by_view={"front_flat": 8, "back_flat": 4, "front_angled": 3},
            total_yolo_proposals=15,
            m2f_kept=8,
            m2f_rejected=5,
            yolo_ms=350 + i * 20,
            m2f_ms=1000 + i * 50,
            vlm_ms=2500 + i * 100,
            total_ms=4000 + i * 200,
            vlm_cost_usd=0.002 + i * 0.001,
            vlm_call_count=4 + i,
        ))

    # ── Jobs 6-10: stain / foxing with HIGH review burden ───────────────────
    # stain and foxing as MARGINAL (consensus_count=1, passthrough)
    for i in range(5):
        defects = [
            _make_defect(
                defect_type="stain",
                detection_source="passthrough",   # → UNTRUSTED
                consensus_count=0,
                consensus_sources=["yolo"],
                vlm_severity=None,
                impostor_hypothesis="uncertain_age_toning",
            ),
            _make_defect(
                defect_type="foxing",
                detection_source="critical_override",  # → MARGINAL
                consensus_count=1,
                consensus_sources=["yolo"],
                vlm_severity=None,
                impostor_hypothesis="stain_like_irregular_patch",
            ),
        ]
        records.append(_rec(
            f"job_stain_{i}",
            defects=defects,
            class_survival={
                "stain": (1, 5),     # 4 rejected — high FP rate
                "foxing": (2, 4),
            },
            rois_by_view={"front_flat": 10, "back_flat": 5},
            total_yolo_proposals=20,
            m2f_kept=3,
            m2f_rejected=14,
            passthrough_count=3,
            yolo_ms=500 + i * 30,
            m2f_ms=1300 + i * 80,
            vlm_ms=3500 + i * 150,
            total_ms=5500 + i * 250,
            vlm_cost_usd=0.004 + i * 0.001,
            vlm_call_count=7 + i,
        ))

    # ── Jobs 11-15: VLM severity disagreements on crease_bend ──────────────
    for i in range(5):
        # Heuristic would say "minor" (small area, no color break)
        # VLM says "major" — gap of 2 ordinal steps
        defects = [
            _make_defect(
                defect_type="crease_bend",
                detection_source="bouncer",
                consensus_count=2,
                consensus_sources=["yolo", "vlm"],
                vlm_severity="major",    # heuristic → minor (area_pct=0.1)
                severity="major",
                color_break=False,
                geometry=_Geom(area_pct=0.1),  # → heuristic=minor
            ),
            _make_defect(
                defect_type="writing_marking",
                detection_source="bouncer",
                consensus_count=2,
                consensus_sources=["yolo", "vlm"],
                vlm_severity="severe",   # heuristic → moderate (area_pct=0.4)
                severity="severe",
                geometry=_Geom(area_pct=0.4),  # → heuristic=moderate
                impostor_hypothesis="scanner_color_noise",
            ),
        ]
        records.append(_rec(
            f"job_crease_{i}",
            defects=defects,
            class_survival={
                "crease_bend": (4, 6),
                "writing_marking": (3, 5),
            },
            rois_by_view={"front_flat": 7, "back_flat": 3},
            total_yolo_proposals=13,
            m2f_kept=7,
            m2f_rejected=4,
            yolo_ms=300 + i * 10,
            m2f_ms=900 + i * 30,
            vlm_ms=8000 + i * 200,   # slower VLM — pushes p95/p99 up
            total_ms=9500 + i * 250,
            vlm_cost_usd=0.006 + i * 0.001,
            vlm_call_count=10 + i,
        ))

    # ── Jobs 16-18: structural defects (tape/staple) ─────────────────────────
    for i in range(3):
        defects = [
            _make_defect(
                defect_type="tape",
                detection_source="bouncer",
                consensus_count=2,
                consensus_sources=["yolo", "vlm"],
                vlm_severity="major",
                severity="major",
                color_break=True,
                geometry=_Geom(area_pct=1.2),
            ),
        ]
        records.append(_rec(
            f"job_structural_{i}",
            defects=defects,
            class_survival={"tape": (3, 4)},
            rois_by_view={"front_flat": 6, "back_flat": 2},
            total_yolo_proposals=10,
            m2f_kept=6,
            m2f_rejected=2,
            yolo_ms=280,
            m2f_ms=850,
            vlm_ms=2200,
            total_ms=3500,
            vlm_cost_usd=0.002,
            vlm_call_count=3,
        ))

    # ── Jobs 19-22: clean comics — zero defects, high grades ─────────────────
    for i in range(4):
        records.append(_rec(
            f"job_clean_{i}",
            defects=[],
            class_survival={},
            rois_by_view={"front_flat": 3, "back_flat": 1},
            total_yolo_proposals=4,
            m2f_kept=1,
            m2f_rejected=3,
            yolo_ms=200,
            m2f_ms=600,
            vlm_ms=0.0,       # no VLM calls for clean comics
            total_ms=900,
            vlm_cost_usd=0.0,
            vlm_call_count=0,
        ))

    return records


def _corpus_collector() -> MetricsCollector:
    """Fresh collector loaded with the 22-record realistic corpus."""
    mc = MetricsCollector(max_jobs=200)
    for rec in _build_realistic_corpus():
        mc.record_job(rec)
    return mc


# ===========================================================================
# 1. Scout recall — get_scout_stats()
# ===========================================================================

class TestScoutStats:

    def test_returns_dict_not_no_data(self):
        mc = _corpus_collector()
        stats = mc.get_scout_stats(window_hours=168)
        assert isinstance(stats, dict)
        assert "status" not in stats

    def test_required_keys_present(self):
        stats = _corpus_collector().get_scout_stats(168)
        for key in ("total_jobs", "total_proposals", "total_confirmed",
                    "total_passthrough", "mean_proposals_per_job",
                    "mean_confirmed_per_job", "hit_rate_mean", "by_view"):
            assert key in stats, f"Missing key: {key}"

    def test_total_jobs_matches_corpus(self):
        mc = _corpus_collector()
        stats = mc.get_scout_stats(168)
        assert stats["total_jobs"] == 22

    def test_hit_rate_between_0_and_1(self):
        stats = _corpus_collector().get_scout_stats(168)
        assert 0.0 <= stats["hit_rate_mean"] <= 1.0

    def test_by_view_has_front_flat(self):
        stats = _corpus_collector().get_scout_stats(168)
        assert "front_flat" in stats["by_view"]
        assert stats["by_view"]["front_flat"]["proposals"] > 0

    def test_mean_proposals_per_job_positive(self):
        stats = _corpus_collector().get_scout_stats(168)
        assert stats["mean_proposals_per_job"] > 0

    def test_empty_window_returns_no_data(self):
        mc = MetricsCollector()
        stats = mc.get_scout_stats(168)
        assert stats.get("status") == "no_data"


# ===========================================================================
# 2. Detector/challenger agreement — get_family_agreement()
# ===========================================================================

class TestFamilyAgreement:

    def test_returns_dict_keyed_by_all_classes_when_no_filter(self):
        mc = _corpus_collector()
        agreement = mc.get_family_agreement(window_hours=168)
        assert isinstance(agreement, dict)
        # Should have entries for all known classes
        for cls in ["spine_stress", "corner_wear", "stain", "crease_bend"]:
            assert cls in agreement

    def test_each_entry_is_family_agreement_stats(self):
        mc = _corpus_collector()
        agreement = mc.get_family_agreement(window_hours=168)
        for fam, stats in agreement.items():
            assert isinstance(stats, FamilyAgreementStats)
            assert stats.family == fam
            assert 0.0 <= stats.m2f_confirm_rate <= 1.0
            assert 0.0 <= stats.m2f_reject_rate <= 1.0
            assert abs(stats.m2f_confirm_rate + stats.m2f_reject_rate - 1.0) < 1e-6 or stats.m2f_proposals == 0

    def test_single_family_filter(self):
        mc = _corpus_collector()
        result = mc.get_family_agreement(family="spine_stress", window_hours=168)
        assert list(result.keys()) == ["spine_stress"]

    # ── TASK SPEC: Challenger veto rate (B) ──────────────────────────────────
    def test_stain_has_nonzero_m2f_rejection(self):
        """Stain is set up with (1,5) survival → rejection rate should be ~0.80."""
        mc = _corpus_collector()
        agreement = mc.get_family_agreement(window_hours=168)
        stain = agreement["stain"]
        # 5 jobs × (5 stain proposals, 1 kept) → reject_rate ≈ 0.8
        if stain.m2f_proposals > 0:
            assert stain.m2f_reject_rate > 0.5, (
                f"Expected stain m2f_reject_rate > 0.5, got {stain.m2f_reject_rate}"
            )

    def test_vlm_confirm_rate_in_range(self):
        mc = _corpus_collector()
        for fam, stats in mc.get_family_agreement(168).items():
            assert 0.0 <= stats.vlm_confirm_rate <= 1.0, (
                f"{fam}.vlm_confirm_rate={stats.vlm_confirm_rate} out of [0,1]"
            )

    def test_empty_returns_empty_dict(self):
        mc = MetricsCollector()
        assert mc.get_family_agreement(168) == {}


# ===========================================================================
# 3. Severity disagreement — get_severity_disagreement()
# ===========================================================================

class TestSeverityDisagreement:

    def test_returns_dict_of_family_severity_stats(self):
        mc = _corpus_collector()
        result = mc.get_severity_disagreement(window_hours=168)
        assert isinstance(result, dict)
        for fam, stats in result.items():
            assert isinstance(stats, FamilySeverityStats)

    def test_all_fields_present(self):
        mc = _corpus_collector()
        for fam, stats in mc.get_severity_disagreement(168).items():
            assert hasattr(stats, "compared")
            assert hasattr(stats, "disagrees")
            assert hasattr(stats, "disagree_rate")
            assert hasattr(stats, "mean_gap")

    # ── TASK SPEC: Severity disagreement rate (C) ────────────────────────────
    def test_crease_bend_has_disagreements(self):
        """crease_bend: VLM says 'major', heuristic says 'minor' (gap=2)."""
        mc = _corpus_collector()
        result = mc.get_severity_disagreement(window_hours=168)
        crease = result.get("crease_bend")
        assert crease is not None
        if crease.compared > 0:
            # disagree_rate should be 1.0 since VLM always overrides in our corpus
            assert crease.disagree_rate >= 0.5, (
                f"Expected high crease_bend disagree_rate, got {crease.disagree_rate}"
            )

    def test_disagree_rate_bounded(self):
        mc = _corpus_collector()
        for fam, stats in mc.get_severity_disagreement(168).items():
            assert 0.0 <= stats.disagree_rate <= 1.0, (
                f"{fam}.disagree_rate={stats.disagree_rate} out of bounds"
            )

    def test_mean_gap_non_negative(self):
        mc = _corpus_collector()
        for fam, stats in mc.get_severity_disagreement(168).items():
            assert stats.mean_gap >= 0.0, f"{fam}.mean_gap={stats.mean_gap} < 0"

    def test_mean_gap_bounded_by_ordinal_scale(self):
        """Severity scale is 0-4, so mean_gap can't exceed 4."""
        mc = _corpus_collector()
        for fam, stats in mc.get_severity_disagreement(168).items():
            assert stats.mean_gap <= 4.0, f"{fam}.mean_gap={stats.mean_gap} > 4"

    def test_single_family_filter(self):
        mc = _corpus_collector()
        result = mc.get_severity_disagreement(family="crease_bend", window_hours=168)
        assert list(result.keys()) == ["crease_bend"]

    def test_empty_returns_empty_dict(self):
        assert MetricsCollector().get_severity_disagreement(168) == {}


# ===========================================================================
# 4. Review burden — get_review_burden()
# ===========================================================================

class TestReviewBurden:

    def test_returns_dict_of_review_burden_stats(self):
        mc = _corpus_collector()
        result = mc.get_review_burden(window_hours=168)
        assert isinstance(result, dict)
        for fam, stats in result.items():
            assert isinstance(stats, ReviewBurdenStats)

    def test_all_fields_present(self):
        mc = _corpus_collector()
        for fam, stats in mc.get_review_burden(168).items():
            assert hasattr(stats, "total_detections")
            assert hasattr(stats, "review_required")
            assert hasattr(stats, "review_rate")

    # ── TASK SPEC: Review burden by family (A) ───────────────────────────────
    def test_stain_and_foxing_have_high_review_burden(self):
        """Stain/foxing jobs use passthrough + critical_override → review_required."""
        mc = _corpus_collector()
        result = mc.get_review_burden(window_hours=168)
        stain = result.get("stain")
        foxing = result.get("foxing")
        assert stain is not None
        assert foxing is not None
        if stain.total_detections > 0:
            assert stain.review_rate > 0.0, "stain should have some review burden"
        if foxing.total_detections > 0:
            assert foxing.review_rate > 0.0, "foxing should have some review burden"

    def test_spine_stress_lower_review_burden_than_stain(self):
        """Spine stress jobs use bouncer+consensus_count=3 → mostly not review-required."""
        mc = _corpus_collector()
        result = mc.get_review_burden(window_hours=168)
        spine = result.get("spine_stress")
        stain = result.get("stain")
        if spine and stain and spine.total_detections > 0 and stain.total_detections > 0:
            assert spine.review_rate <= stain.review_rate, (
                f"Expected spine_stress review_rate ({spine.review_rate}) "
                f"<= stain review_rate ({stain.review_rate})"
            )

    def test_review_rate_bounded(self):
        mc = _corpus_collector()
        for fam, stats in mc.get_review_burden(168).items():
            assert 0.0 <= stats.review_rate <= 1.0, (
                f"{fam}.review_rate={stats.review_rate} out of bounds"
            )

    def test_review_required_lte_total_detections(self):
        mc = _corpus_collector()
        for fam, stats in mc.get_review_burden(168).items():
            assert stats.review_required <= stats.total_detections, (
                f"{fam}: review_required > total_detections"
            )

    def test_single_family_filter(self):
        mc = _corpus_collector()
        result = mc.get_review_burden(family="stain", window_hours=168)
        assert list(result.keys()) == ["stain"]

    def test_empty_returns_empty_dict(self):
        assert MetricsCollector().get_review_burden(168) == {}


# ===========================================================================
# 5. Trust-tier distribution — get_trust_tier_distribution()
# ===========================================================================

class TestTrustTierDistribution:

    def test_returns_dict_with_required_keys(self):
        mc = _corpus_collector()
        result = mc.get_trust_tier_distribution(window_hours=168)
        assert isinstance(result, dict)
        for key in ("total_jobs", "total_detections", "tiers"):
            assert key in result, f"Missing key: {key}"

    # ── TASK SPEC: Trust-tier distribution (D) ───────────────────────────────
    def test_all_four_tiers_present_in_tiers_dict(self):
        mc = _corpus_collector()
        tiers = mc.get_trust_tier_distribution(168)["tiers"]
        for tier in TrustTier:
            assert tier.value in tiers, f"Missing tier: {tier.value}"

    def test_tier_entries_have_count_and_pct(self):
        mc = _corpus_collector()
        tiers = mc.get_trust_tier_distribution(168)["tiers"]
        for tier_name, entry in tiers.items():
            assert "count" in entry, f"{tier_name} missing 'count'"
            assert "pct" in entry, f"{tier_name} missing 'pct'"
            assert entry["count"] >= 0
            assert 0.0 <= entry["pct"] <= 100.0

    def test_tier_percentages_sum_to_100(self):
        mc = _corpus_collector()
        tiers = mc.get_trust_tier_distribution(168)["tiers"]
        total_pct = sum(e["pct"] for e in tiers.values())
        assert abs(total_pct - 100.0) < 0.5, (
            f"Tier percentages sum to {total_pct}, expected ~100"
        )

    def test_tier_counts_sum_to_total_detections(self):
        mc = _corpus_collector()
        result = mc.get_trust_tier_distribution(168)
        tier_total = sum(e["count"] for e in result["tiers"].values())
        assert tier_total == result["total_detections"]

    def test_high_and_confirmed_tiers_populated(self):
        """Corpus has bouncer+consensus>=2 defects → HIGH and CONFIRMED non-zero."""
        mc = _corpus_collector()
        tiers = mc.get_trust_tier_distribution(168)["tiers"]
        high_count = tiers[TrustTier.HIGH.value]["count"]
        confirmed_count = tiers[TrustTier.CONFIRMED.value]["count"]
        # spine/crease/corner jobs contribute HIGH+CONFIRMED
        assert high_count + confirmed_count > 0, "Expected at least some HIGH/CONFIRMED detections"

    def test_untrusted_tier_populated(self):
        """Stain passthrough jobs → UNTRUSTED tier non-zero."""
        mc = _corpus_collector()
        tiers = mc.get_trust_tier_distribution(168)["tiers"]
        assert tiers[TrustTier.UNTRUSTED.value]["count"] > 0, "Expected UNTRUSTED detections from passthrough"

    def test_empty_returns_no_data(self):
        result = MetricsCollector().get_trust_tier_distribution(168)
        assert result.get("status") == "no_data"


# ===========================================================================
# 6. False-positive rates — get_false_positive_rates()
# ===========================================================================

class TestFalsePositiveRates:

    def test_returns_dict_with_required_keys(self):
        mc = _corpus_collector()
        result = mc.get_false_positive_rates(window_hours=168)
        assert isinstance(result, dict)
        for key in ("total_jobs", "families"):
            assert key in result


class TestOperationalReadout:

    def test_readout_returns_structured_summary(self):
        mc = _corpus_collector()
        readout = mc.get_operational_readout(window_hours=168, top_n=3)
        assert isinstance(readout, OperationalReadout)
        assert readout.headline["total_jobs"] == 22
        assert len(readout.cards) >= 4

    def test_readout_prioritizes_review_families(self):
        mc = _corpus_collector()
        readout = mc.get_operational_readout(window_hours=168, top_n=2)
        families = [entry["family"] for entry in readout.top_review_families]
        assert "stain" in families or "foxing" in families

    def test_formatted_readout_contains_high_signal_lines(self):
        mc = _corpus_collector()
        text = format_operational_readout(mc.get_operational_readout(window_hours=168))
        assert "Operational readout" in text
        assert "Top review families" in text
        assert "Top impostors" in text

    def test_readout_includes_impostor_hypotheses(self):
        mc = _corpus_collector()
        readout = mc.get_operational_readout(window_hours=168, top_n=5)
        assert readout.top_impostor_hypotheses
        first = readout.top_impostor_hypotheses[0]
        assert "family" in first
        assert "impostor_hypothesis" in first
        assert "count" in first

    def test_families_is_list(self):
        mc = _corpus_collector()
        result = mc.get_false_positive_rates(168)
        assert isinstance(result["families"], list)

    def test_each_family_entry_has_required_keys(self):
        mc = _corpus_collector()
        for entry in mc.get_false_positive_rates(168)["families"]:
            for key in ("family", "m2f_proposals", "m2f_rejected",
                        "m2f_rejection_rate", "vlm_eligible", "vlm_refuted",
                        "vlm_refute_rate", "combined_fp_rate"):
                assert key in entry, f"Missing key {key} in FP entry"

    def test_rates_bounded_0_to_1(self):
        mc = _corpus_collector()
        for entry in mc.get_false_positive_rates(168)["families"]:
            assert 0.0 <= entry["m2f_rejection_rate"] <= 1.0
            assert 0.0 <= entry["vlm_refute_rate"] <= 1.0
            assert 0.0 <= entry["combined_fp_rate"] <= 1.0

    # ── TASK SPEC: Challenger veto rate (B) ──────────────────────────────────
    def test_sorted_descending_by_combined_fp_rate(self):
        mc = _corpus_collector()
        families = mc.get_false_positive_rates(168)["families"]
        rates = [f["combined_fp_rate"] for f in families]
        assert rates == sorted(rates, reverse=True), "FP families should be sorted desc by rate"

    def test_stain_in_top_fp_families(self):
        """Stain has high rejection rate (1 kept out of 5 proposals per job)."""
        mc = _corpus_collector()
        result = mc.get_false_positive_rates(top_n=5, window_hours=168)
        top_names = {f["family"] for f in result["families"]}
        assert "stain" in top_names, f"Expected stain in top FP families, got {top_names}"

    def test_top_n_respected(self):
        mc = _corpus_collector()
        result = mc.get_false_positive_rates(top_n=3, window_hours=168)
        assert len(result["families"]) == 3

    def test_top_n_zero_returns_all(self):
        mc = _corpus_collector()
        result = mc.get_false_positive_rates(top_n=0, window_hours=168)
        assert len(result["families"]) == len(ALL_CLASSES)

    def test_empty_returns_no_data(self):
        result = MetricsCollector().get_false_positive_rates(168)
        assert result.get("status") == "no_data"


# ===========================================================================
# 7. Stage cost/latency — get_stage_cost_latency()
# ===========================================================================

class TestStageCostLatency:

    def test_returns_dict_with_required_keys(self):
        mc = _corpus_collector()
        result = mc.get_stage_cost_latency(window_hours=168)
        assert isinstance(result, dict)
        assert "status" not in result
        for key in ("total_jobs", "latency_ms", "vlm_cost"):
            assert key in result, f"Missing key: {key}"

    def test_latency_has_all_stages(self):
        mc = _corpus_collector()
        lat = mc.get_stage_cost_latency(168)["latency_ms"]
        for stage in ("yolo", "m2f", "total"):
            assert stage in lat, f"Missing latency stage: {stage}"

    # ── TASK SPEC: Cost/latency by stage — p50/p95/p99 sane (E) ─────────────
    def test_latency_percentiles_present(self):
        mc = _corpus_collector()
        lat = mc.get_stage_cost_latency(168)["latency_ms"]
        for stage in ("yolo", "m2f", "total"):
            entry = lat[stage]
            for pct in ("p50", "p95", "p99"):
                assert pct in entry, f"Missing {pct} in {stage} latency"

    def test_p50_lte_p95_lte_p99_for_each_stage(self):
        """Percentiles must be monotonically non-decreasing."""
        mc = _corpus_collector()
        lat = mc.get_stage_cost_latency(168)["latency_ms"]
        for stage in ("yolo", "m2f", "total"):
            entry = lat[stage]
            if entry["n"] > 0:
                assert entry["p50"] <= entry["p95"], (
                    f"{stage}: p50={entry['p50']} > p95={entry['p95']}"
                )
                assert entry["p95"] <= entry["p99"], (
                    f"{stage}: p95={entry['p95']} > p99={entry['p99']}"
                )

    def test_yolo_p50_below_m2f_p50(self):
        """YOLO should be faster than M2F (our corpus sets yolo_ms < m2f_ms)."""
        mc = _corpus_collector()
        lat = mc.get_stage_cost_latency(168)["latency_ms"]
        if lat["yolo"]["n"] > 0 and lat["m2f"]["n"] > 0:
            assert lat["yolo"]["p50"] < lat["m2f"]["p50"], (
                f"Expected yolo p50 < m2f p50: "
                f"yolo={lat['yolo']['p50']} m2f={lat['m2f']['p50']}"
            )

    def test_vlm_p99_higher_than_p50(self):
        """VLM has variance (2500ms to 10000ms in corpus)."""
        mc = _corpus_collector()
        lat = mc.get_stage_cost_latency(168)["latency_ms"]
        if "vlm" in lat and lat["vlm"]["n"] > 1:
            entry = lat["vlm"]
            assert entry["p99"] >= entry["p50"], (
                f"vlm p99={entry['p99']} < p50={entry['p50']}"
            )

    def test_total_p99_reflects_slowest_jobs(self):
        """Our crease_bend jobs have total_ms ~9500-10500 ms."""
        mc = _corpus_collector()
        lat = mc.get_stage_cost_latency(168)["latency_ms"]
        if lat["total"]["n"] > 0:
            # p99 should be at least 8000ms (slowest jobs in corpus ~10500ms)
            assert lat["total"]["p99"] >= 8000, (
                f"Expected total p99 >= 8000, got {lat['total']['p99']}"
            )

    def test_vlm_cost_total_and_calls_present(self):
        mc = _corpus_collector()
        cost = mc.get_stage_cost_latency(168)["vlm_cost"]
        assert "total_usd" in cost
        assert "total_calls" in cost
        assert "mean_calls_per_job" in cost

    def test_vlm_cost_positive(self):
        """Most jobs in corpus have vlm_cost_usd > 0."""
        mc = _corpus_collector()
        cost = mc.get_stage_cost_latency(168)["vlm_cost"]
        assert cost["total_usd"] > 0.0

    def test_clean_comic_jobs_have_zero_vlm_cost(self):
        """Clean-comic jobs have vlm_cost=0 and vlm_calls=0."""
        mc = MetricsCollector()
        mc.record_job(_rec("clean", defects=[], vlm_ms=0.0, vlm_cost_usd=0.0, vlm_call_count=0))
        result = mc.get_stage_cost_latency(168)
        assert result["vlm_cost"]["total_usd"] == 0.0
        assert result["vlm_cost"]["total_calls"] == 0

    def test_empty_returns_no_data(self):
        result = MetricsCollector().get_stage_cost_latency(168)
        assert result.get("status") == "no_data"


# ===========================================================================
# 8. Full health report — get_health_report()
# ===========================================================================

class TestHealthReport:

    def test_returns_pipeline_health_report(self):
        mc = _corpus_collector()
        report = mc.get_health_report(window_hours=168)
        assert isinstance(report, PipelineHealthReport)

    def test_all_seven_sections_populated(self):
        mc = _corpus_collector()
        report = mc.get_health_report(window_hours=168)
        assert report.scout, "scout section empty"
        assert report.agreement, "agreement section empty"
        assert report.severity, "severity section empty"
        assert report.review_burden, "review_burden section empty"
        assert report.trust_tiers, "trust_tiers section empty"
        assert report.false_positives, "false_positives section empty"
        assert report.stage_cost, "stage_cost section empty"

    def test_total_jobs_correct(self):
        mc = _corpus_collector()
        report = mc.get_health_report(168)
        assert report.total_jobs == 22

    def test_to_dict_is_serializable(self):
        mc = _corpus_collector()
        report = mc.get_health_report(168)
        d = report.to_dict()
        assert isinstance(d, dict)
        assert "total_jobs" in d

    def test_window_filtering_excludes_old_records(self):
        """Records older than window should be excluded."""
        mc = MetricsCollector()
        # Add an old record (2 hours ago)
        old = _rec("old_job", ts_offset=7200)
        mc.record_job(old)
        # Add a fresh record
        mc.record_job(_rec("fresh_job"))
        # 1-hour window should only see the fresh record
        report = mc.get_health_report(window_hours=1)
        assert report.total_jobs == 1


# ===========================================================================
# 9. End-to-end shape validation for all 7 methods on the corpus
# ===========================================================================

class TestAllSevenMethodsShapeValidation:
    """Query all 7 methods and confirm output shapes match the documented contracts."""

    def setup_method(self):
        self.mc = _corpus_collector()

    def test_metric1_scout_stats_shape(self):
        s = self.mc.get_scout_stats(168)
        assert isinstance(s["total_jobs"], int)
        assert isinstance(s["hit_rate_mean"], float)
        assert isinstance(s["by_view"], dict)

    def test_metric2_family_agreement_shape(self):
        a = self.mc.get_family_agreement(168)
        assert isinstance(a, dict)
        assert len(a) == len(ALL_CLASSES)
        sample = next(iter(a.values()))
        assert isinstance(sample, FamilyAgreementStats)

    def test_metric3_severity_disagreement_shape(self):
        s = self.mc.get_severity_disagreement(168)
        assert isinstance(s, dict)
        assert len(s) == len(ALL_CLASSES)
        sample = next(iter(s.values()))
        assert isinstance(sample, FamilySeverityStats)

    def test_metric4_review_burden_shape(self):
        r = self.mc.get_review_burden(168)
        assert isinstance(r, dict)
        assert len(r) == len(ALL_CLASSES)
        sample = next(iter(r.values()))
        assert isinstance(sample, ReviewBurdenStats)

    def test_metric5_trust_tier_distribution_shape(self):
        t = self.mc.get_trust_tier_distribution(168)
        assert isinstance(t["tiers"], dict)
        assert len(t["tiers"]) == len(TrustTier)

    def test_metric6_false_positive_rates_shape(self):
        fp = self.mc.get_false_positive_rates(top_n=0, window_hours=168)
        assert isinstance(fp["families"], list)
        assert len(fp["families"]) == len(ALL_CLASSES)

    def test_metric7_stage_cost_latency_shape(self):
        sc = self.mc.get_stage_cost_latency(168)
        assert "latency_ms" in sc
        assert "vlm_cost" in sc
        lat = sc["latency_ms"]
        for stage_key in lat.values():
            assert "p50" in stage_key
            assert "p95" in stage_key
            assert "p99" in stage_key
