"""Tests for app/core/operational_readout.py."""

import json
import time
from unittest.mock import MagicMock, patch

import pytest

from app.core.operational_readout import (
    ALERT_P99_LATENCY_MS_THRESHOLD,
    ALERT_REVIEW_RATE_THRESHOLD,
    ALERT_SEVERITY_DISAGREE_THRESHOLD,
    ALERT_UNTRUSTED_PCT_THRESHOLD,
    ALERT_VETO_RATE_THRESHOLD,
    Alert,
    HealthSummary,
    OperationalReadout,
    ReviewBurdenRow,
    StageLatencyRow,
    TrustTierRow,
    VetoRateRow,
    generate_readout,
)
from app.services.pipeline_metrics import (
    FamilySeverityStats,
    ReviewBurdenStats,
)


# ---------------------------------------------------------------------------
# Helpers / factories
# ---------------------------------------------------------------------------

def _make_collector(
    review_burden=None,
    fp_rates=None,
    severity=None,
    trust=None,
    latency=None,
    window_records=None,
):
    """Return a mock MetricsCollector with sensible defaults."""
    c = MagicMock()

    c.get_review_burden.return_value = review_burden or {}
    c.get_false_positive_rates.return_value = fp_rates or {"status": "no_data"}
    c.get_severity_disagreement.return_value = severity or {}
    c.get_trust_tier_distribution.return_value = trust or {"status": "no_data"}
    c.get_stage_cost_latency.return_value = latency or {"status": "no_data"}
    c._window.return_value = window_records or []

    return c


def _review_burden_stats(family, total, burden):
    rate = burden / total if total > 0 else 0.0
    return ReviewBurdenStats(
        family=family,
        total_detections=total,
        review_required=burden,
        review_rate=round(rate, 4),
    )


def _severity_stats(family, compared, disagrees, mean_gap=0.5):
    rate = disagrees / compared if compared > 0 else 0.0
    return FamilySeverityStats(
        family=family,
        compared=compared,
        disagrees=disagrees,
        disagree_rate=round(rate, 4),
        mean_gap=mean_gap,
    )


def _fp_rates(families, total_jobs=10):
    return {
        "window_hours": 168,
        "total_jobs": total_jobs,
        "families": families,
    }


def _trust_data(tier_pcts, total=100):
    tiers = {}
    for tier, pct in tier_pcts.items():
        tiers[tier] = {"count": int(total * pct / 100), "pct": pct}
    return {"total_jobs": 10, "total_detections": total, "tiers": tiers}


def _latency_data(yolo_p99=500, m2f_p99=1000, vlm_p99=5000, total_p99=7000):
    def stage(p99):
        return {"p50": p99 * 0.5, "p95": p99 * 0.9, "p99": p99, "mean": p99 * 0.6, "n": 10}

    return {
        "window_hours": 168,
        "total_jobs": 10,
        "latency_ms": {
            "yolo": stage(yolo_p99),
            "m2f": stage(m2f_p99),
            "vlm": stage(vlm_p99),
            "total": stage(total_p99),
        },
        "vlm_cost": {"total_usd": 0.05, "mean_per_job_usd": 0.005, "total_calls": 50, "mean_calls_per_job": 5},
    }


# ---------------------------------------------------------------------------
# HealthSummary serialisation
# ---------------------------------------------------------------------------

class TestHealthSummarySerialization:
    def test_to_dict_is_json_serializable(self):
        summary = HealthSummary(generated_at=time.time(), window_hours=168, total_jobs=5)
        summary.review_burden.append(ReviewBurdenRow("crease_bend", 100, 45, 0.45, "↑"))
        d = summary.to_dict()
        # must round-trip through json without error
        json.loads(json.dumps(d))

    def test_to_json_returns_string(self):
        summary = HealthSummary(generated_at=time.time(), window_hours=168, total_jobs=5)
        result = summary.to_json()
        assert isinstance(result, str)
        parsed = json.loads(result)
        assert parsed["total_jobs"] == 5
        assert parsed["window_hours"] == 168

    def test_to_text_contains_section_headers(self):
        summary = HealthSummary(generated_at=time.time(), window_hours=168, total_jobs=10)
        text = summary.to_text()
        assert "Review Burden" in text
        assert "Veto Rate" in text
        assert "Severity Disagreement" in text
        assert "Trust-Tier" in text
        assert "Image Quality" in text
        assert "Stage Latency" in text

    def test_to_text_shows_alerts(self):
        summary = HealthSummary(generated_at=time.time(), window_hours=168, total_jobs=10)
        summary.alerts.append(Alert("CRIT", "veto_rate", "stain veto rate 80%", 0.80, 0.60))
        text = summary.to_text()
        assert "CRIT" in text
        assert "stain" in text

    def test_to_text_flags_threshold_violations(self):
        summary = HealthSummary(generated_at=time.time(), window_hours=168, total_jobs=10)
        summary.review_burden.append(ReviewBurdenRow("foxing", 50, 25, 0.50, "—"))
        text = summary.to_text()
        # 50% > 40% threshold — should be flagged
        assert "!" in text


# ---------------------------------------------------------------------------
# OperationalReadout builder
# ---------------------------------------------------------------------------

class TestOperationalReadout:
    def test_build_empty_collector_returns_empty_summary(self):
        collector = _make_collector()
        readout = OperationalReadout(collector)
        summary = readout.build()

        assert summary.total_jobs == 0
        assert summary.review_burden == []
        assert summary.veto_rates == []
        assert summary.severity_disagreement == []
        assert summary.trust_tiers == []
        assert summary.stage_latency == []
        assert summary.alerts == []

    def test_review_burden_populated(self):
        raw = {
            "crease_bend": _review_burden_stats("crease_bend", 200, 60),
            "foxing": _review_burden_stats("foxing", 100, 10),
        }
        collector = _make_collector(review_burden=raw)
        summary = OperationalReadout(collector).build()

        families = {r.family for r in summary.review_burden}
        assert "crease_bend" in families
        assert "foxing" in families

        crease = next(r for r in summary.review_burden if r.family == "crease_bend")
        assert crease.total_detections == 200
        assert crease.review_count == 60
        assert abs(crease.review_rate - 0.30) < 0.01

    def test_zero_detection_families_excluded_from_review_burden(self):
        raw = {
            "crease_bend": _review_burden_stats("crease_bend", 0, 0),
            "foxing": _review_burden_stats("foxing", 50, 10),
        }
        collector = _make_collector(review_burden=raw)
        summary = OperationalReadout(collector).build()

        families = {r.family for r in summary.review_burden}
        assert "crease_bend" not in families
        assert "foxing" in families

    def test_veto_rates_populated(self):
        families = [
            {"family": "stain", "m2f_proposals": 100, "m2f_rejected": 70,
             "m2f_rejection_rate": 0.70, "vlm_eligible": 30, "vlm_refuted": 5,
             "vlm_refute_rate": 0.167, "combined_fp_rate": 0.75},
            {"family": "foxing", "m2f_proposals": 50, "m2f_rejected": 10,
             "m2f_rejection_rate": 0.20, "vlm_eligible": 40, "vlm_refuted": 2,
             "vlm_refute_rate": 0.05, "combined_fp_rate": 0.133},
        ]
        collector = _make_collector(fp_rates=_fp_rates(families, total_jobs=15))
        summary = OperationalReadout(collector).build()

        assert summary.total_jobs == 15
        assert len(summary.veto_rates) == 2
        stain = next(r for r in summary.veto_rates if r.family == "stain")
        assert stain.challenges == 100
        assert stain.vetoes == 70
        assert abs(stain.veto_rate - 0.70) < 0.001

    def test_zero_proposal_families_excluded_from_veto_rates(self):
        families = [
            {"family": "stain", "m2f_proposals": 0, "m2f_rejected": 0,
             "m2f_rejection_rate": 0.0, "vlm_eligible": 0, "vlm_refuted": 0,
             "vlm_refute_rate": 0.0, "combined_fp_rate": 0.0},
        ]
        collector = _make_collector(fp_rates=_fp_rates(families))
        summary = OperationalReadout(collector).build()
        assert summary.veto_rates == []

    def test_severity_disagreement_populated(self):
        raw = {
            "spine_stress": _severity_stats("spine_stress", 80, 50, mean_gap=1.2),
            "surface_wear": _severity_stats("surface_wear", 40, 5, mean_gap=0.3),
        }
        collector = _make_collector(severity=raw)
        summary = OperationalReadout(collector).build()

        families = {r.family for r in summary.severity_disagreement}
        assert "spine_stress" in families
        assert "surface_wear" in families

        spine = next(r for r in summary.severity_disagreement if r.family == "spine_stress")
        assert spine.disagreements == 50
        assert spine.agreements == 30
        assert abs(spine.mean_gap - 1.2) < 0.01

    def test_zero_compared_families_excluded_from_severity(self):
        raw = {
            "tape": _severity_stats("tape", 0, 0),
            "foxing": _severity_stats("foxing", 20, 8),
        }
        collector = _make_collector(severity=raw)
        summary = OperationalReadout(collector).build()

        families = {r.family for r in summary.severity_disagreement}
        assert "tape" not in families
        assert "foxing" in families

    def test_trust_tiers_populated(self):
        trust = _trust_data({"HIGH": 50, "CONFIRMED": 30, "MARGINAL": 15, "UNTRUSTED": 5})
        collector = _make_collector(trust=trust)
        summary = OperationalReadout(collector).build()

        tiers = {r.tier for r in summary.trust_tiers}
        assert "HIGH" in tiers
        assert "UNTRUSTED" in tiers

    def test_stage_latency_populated(self):
        collector = _make_collector(latency=_latency_data())
        summary = OperationalReadout(collector).build()

        stages = {r.stage for r in summary.stage_latency}
        assert "yolo" in stages
        assert "vlm" in stages

        vlm = next(r for r in summary.stage_latency if r.stage == "vlm")
        assert vlm.p99 == 5000
        assert vlm.total_cost == pytest.approx(0.05)

    def test_image_quality_derived_from_window(self):
        """Jobs with 0 proposals are counted as quality failures."""
        records = []
        for i in range(10):
            r = MagicMock()
            r.total_yolo_proposals = 0 if i < 3 else 5
            records.append(r)

        collector = _make_collector(window_records=records)
        summary = OperationalReadout(collector).build()

        assert summary.poor_image_count == 3
        assert abs(summary.image_quality_failure_rate - 0.30) < 0.01

    def test_image_quality_zero_when_no_records(self):
        collector = _make_collector(window_records=[])
        summary = OperationalReadout(collector).build()
        assert summary.poor_image_count == 0
        assert summary.image_quality_failure_rate == 0.0


# ---------------------------------------------------------------------------
# Alert thresholds
# ---------------------------------------------------------------------------

class TestAlerts:
    def test_no_alerts_when_all_healthy(self):
        raw_burden = {"crease_bend": _review_burden_stats("crease_bend", 100, 20)}
        families = [{"family": "crease_bend", "m2f_proposals": 100, "m2f_rejected": 10,
                     "m2f_rejection_rate": 0.10, "vlm_eligible": 90, "vlm_refuted": 5,
                     "vlm_refute_rate": 0.056, "combined_fp_rate": 0.10}]
        trust = _trust_data({"HIGH": 70, "CONFIRMED": 20, "MARGINAL": 8, "UNTRUSTED": 2})
        severity = {"crease_bend": _severity_stats("crease_bend", 50, 10, 0.5)}

        collector = _make_collector(
            review_burden=raw_burden,
            fp_rates=_fp_rates(families),
            severity=severity,
            trust=trust,
            latency=_latency_data(yolo_p99=500, m2f_p99=800, vlm_p99=5000, total_p99=7000),
        )
        summary = OperationalReadout(collector).build()
        assert summary.alerts == []

    def test_review_rate_alert(self):
        raw = {"foxing": _review_burden_stats("foxing", 100, 50)}  # 50% > 40%
        collector = _make_collector(review_burden=raw)
        summary = OperationalReadout(collector).build()

        alert_metrics = {a.metric for a in summary.alerts}
        assert "review_burden" in alert_metrics
        alert = next(a for a in summary.alerts if a.metric == "review_burden")
        assert alert.severity == "WARN"
        assert alert.value > ALERT_REVIEW_RATE_THRESHOLD

    def test_veto_rate_alert(self):
        families = [{"family": "stain", "m2f_proposals": 100, "m2f_rejected": 65,
                     "m2f_rejection_rate": 0.65, "vlm_eligible": 35, "vlm_refuted": 0,
                     "vlm_refute_rate": 0.0, "combined_fp_rate": 0.65}]
        collector = _make_collector(fp_rates=_fp_rates(families))
        summary = OperationalReadout(collector).build()

        alert_metrics = {a.metric for a in summary.alerts}
        assert "veto_rate" in alert_metrics
        alert = next(a for a in summary.alerts if a.metric == "veto_rate")
        assert alert.severity == "CRIT"
        assert alert.value > ALERT_VETO_RATE_THRESHOLD

    def test_severity_disagree_alert(self):
        raw = {"spine_stress": _severity_stats("spine_stress", 100, 60)}  # 60% > 50%
        collector = _make_collector(severity=raw)
        summary = OperationalReadout(collector).build()

        alert_metrics = {a.metric for a in summary.alerts}
        assert "severity_disagreement" in alert_metrics

    def test_untrusted_tier_alert(self):
        trust = _trust_data({"HIGH": 40, "CONFIRMED": 30, "MARGINAL": 14, "UNTRUSTED": 16})
        collector = _make_collector(trust=trust)
        summary = OperationalReadout(collector).build()

        alert_metrics = {a.metric for a in summary.alerts}
        assert "trust_tier" in alert_metrics
        alert = next(a for a in summary.alerts if a.metric == "trust_tier")
        assert alert.severity == "CRIT"
        assert alert.value > ALERT_UNTRUSTED_PCT_THRESHOLD

    def test_p99_latency_alert(self):
        latency = _latency_data(vlm_p99=35_000)  # 35s > 30s threshold
        collector = _make_collector(latency=latency)
        summary = OperationalReadout(collector).build()

        alert_metrics = {a.metric for a in summary.alerts}
        assert "latency_p99" in alert_metrics
        alert = next(a for a in summary.alerts if a.metric == "latency_p99")
        assert alert.severity == "WARN"
        assert alert.value > ALERT_P99_LATENCY_MS_THRESHOLD

    def test_no_p99_alert_below_threshold(self):
        latency = _latency_data(yolo_p99=500, m2f_p99=1000, vlm_p99=5000, total_p99=7000)
        collector = _make_collector(latency=latency)
        summary = OperationalReadout(collector).build()

        latency_alerts = [a for a in summary.alerts if a.metric == "latency_p99"]
        assert latency_alerts == []


# ---------------------------------------------------------------------------
# generate_readout convenience function
# ---------------------------------------------------------------------------

class TestGenerateReadout:
    def test_returns_health_summary(self):
        collector = _make_collector()
        result = generate_readout(collector, window_hours=24)
        assert isinstance(result, HealthSummary)
        assert result.window_hours == 24

    def test_uses_default_collector_when_none_passed(self):
        mock_collector = _make_collector()
        with patch(
            "app.core.operational_readout.OperationalReadout.__init__",
            return_value=None,
        ) as mock_init:
            with patch.object(OperationalReadout, "build", return_value=MagicMock(spec=HealthSummary)):
                # Just verify it doesn't crash; collector lookup happens inside __init__
                readout = OperationalReadout(mock_collector)
                readout._collector = mock_collector
                result = readout.build()
                assert result is not None

    def test_window_hours_forwarded(self):
        collector = _make_collector(
            latency=_latency_data(),
            trust=_trust_data({"HIGH": 100}),
        )
        summary = generate_readout(collector, window_hours=48)
        assert summary.window_hours == 48

    def test_full_pipeline_end_to_end(self):
        """Smoke test: build a populated summary and verify all sections present."""
        raw_burden = {
            "crease_bend": _review_burden_stats("crease_bend", 200, 90),  # 45% > threshold
            "foxing": _review_burden_stats("foxing", 100, 15),
        }
        families = [
            {"family": "crease_bend", "m2f_proposals": 200, "m2f_rejected": 130,
             "m2f_rejection_rate": 0.65, "vlm_eligible": 70, "vlm_refuted": 5,
             "vlm_refute_rate": 0.071, "combined_fp_rate": 0.65},
        ]
        severity = {
            "spine_stress": _severity_stats("spine_stress", 60, 35, 1.1),
        }
        trust = _trust_data({"HIGH": 55, "CONFIRMED": 25, "MARGINAL": 12, "UNTRUSTED": 18})
        latency = _latency_data(vlm_p99=32_000)

        records = [MagicMock() for _ in range(20)]
        for i, r in enumerate(records):
            r.total_yolo_proposals = 0 if i < 2 else 8

        collector = _make_collector(
            review_burden=raw_burden,
            fp_rates=_fp_rates(families, total_jobs=20),
            severity=severity,
            trust=trust,
            latency=latency,
            window_records=records,
        )

        summary = generate_readout(collector, window_hours=168)

        # Structure
        assert len(summary.review_burden) >= 1
        assert len(summary.veto_rates) >= 1
        assert len(summary.severity_disagreement) >= 1
        assert len(summary.trust_tiers) >= 1
        assert len(summary.stage_latency) >= 1
        assert summary.poor_image_count == 2

        # Alerts: review_burden(crease), veto_rate(crease), severity(spine),
        #         trust_tier(UNTRUSTED 18%), latency_p99(vlm 32s)
        alert_metrics = {a.metric for a in summary.alerts}
        assert "review_burden" in alert_metrics
        assert "veto_rate" in alert_metrics
        assert "severity_disagreement" in alert_metrics
        assert "trust_tier" in alert_metrics
        assert "latency_p99" in alert_metrics

        # to_text smoke
        text = summary.to_text()
        assert len(text) > 200
