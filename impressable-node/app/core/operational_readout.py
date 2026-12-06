"""
Operational Readout — structured health report derived from MetricsCollector.

Wraps MetricsCollector outputs into a HealthSummary with:
  - Review burden by defect family
  - Challenger veto rate by family
  - Severity disagreement by family
  - Trust-tier distribution
  - Image quality failure rate
  - Stage latency distribution (p50/p95/p99)
  - Alert list (threshold violations)

Usage::

    from app.services.pipeline_metrics import metrics_collector
    from app.core.operational_readout import generate_readout

    summary = generate_readout(metrics_collector, window_hours=168)
    print(summary.to_text())
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# Alert threshold constants
# ---------------------------------------------------------------------------

ALERT_REVIEW_RATE_THRESHOLD = 0.40          # >40% → family too noisy
ALERT_VETO_RATE_THRESHOLD = 0.60            # >60% → detector unreliable
ALERT_SEVERITY_DISAGREE_THRESHOLD = 0.50    # >50% → calibration issue
ALERT_UNTRUSTED_PCT_THRESHOLD = 15.0        # >15% total → trust problem
ALERT_P99_LATENCY_MS_THRESHOLD = 30_000.0   # >30s p99 → SLO breach


# ---------------------------------------------------------------------------
# Table row dataclasses
# ---------------------------------------------------------------------------

@dataclass
class ReviewBurdenRow:
    family: str
    total_detections: int
    review_count: int
    review_rate: float
    trend: str = ""          # "↑" / "↓" / "—" — populated if enough history


@dataclass
class VetoRateRow:
    family: str
    challenges: int          # m2f proposals
    vetoes: int              # m2f rejected
    veto_rate: float


@dataclass
class SeverityDisagreementRow:
    family: str
    agreements: int
    disagreements: int
    disagree_rate: float
    mean_gap: float


@dataclass
class TrustTierRow:
    tier: str
    count: int
    pct: float


@dataclass
class StageLatencyRow:
    stage: str
    p50: float
    p95: float
    p99: float
    total_cost: float        # USD — only populated for vlm stage


@dataclass
class Alert:
    severity: str            # "WARN" | "CRIT"
    metric: str
    message: str
    value: float
    threshold: float


# ---------------------------------------------------------------------------
# HealthSummary
# ---------------------------------------------------------------------------

@dataclass
class HealthSummary:
    """Structured health snapshot produced by OperationalReadout.

    All tables are plain Python structures for easy serialisation.
    """
    generated_at: float
    window_hours: float
    total_jobs: int

    review_burden: List[ReviewBurdenRow] = field(default_factory=list)
    veto_rates: List[VetoRateRow] = field(default_factory=list)
    severity_disagreement: List[SeverityDisagreementRow] = field(default_factory=list)
    trust_tiers: List[TrustTierRow] = field(default_factory=list)

    # Image quality
    poor_image_count: int = 0
    image_quality_failure_rate: float = 0.0

    # Stage latency
    stage_latency: List[StageLatencyRow] = field(default_factory=list)

    # Alert list
    alerts: List[Alert] = field(default_factory=list)

    # ── Serialisation ────────────────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        import dataclasses
        return dataclasses.asdict(self)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    def to_text(self) -> str:
        """Human-readable tabular report suitable for log output / Slack."""
        lines: List[str] = []
        ts = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(self.generated_at))

        lines.append(f"=== Operational Health Report [{ts}] ===")
        lines.append(f"Window: {self.window_hours:.0f}h  Jobs: {self.total_jobs}")
        lines.append("")

        # Alerts
        if self.alerts:
            lines.append("── ALERTS ──────────────────────────────────────────────")
            for a in self.alerts:
                lines.append(f"  [{a.severity}] {a.metric}: {a.message}")
            lines.append("")

        # Review burden
        lines.append("── Review Burden by Family ─────────────────────────────")
        lines.append(f"  {'Family':<20} {'Total':>7} {'Review':>7} {'Rate':>7}  Trend")
        for r in sorted(self.review_burden, key=lambda x: -x.review_rate):
            flag = " !" if r.review_rate > ALERT_REVIEW_RATE_THRESHOLD else ""
            lines.append(
                f"  {r.family:<20} {r.total_detections:>7} {r.review_count:>7}"
                f" {r.review_rate:>6.1%}  {r.trend}{flag}"
            )
        lines.append("")

        # Challenger veto rates
        lines.append("── Challenger Veto Rate by Family ──────────────────────")
        lines.append(f"  {'Family':<20} {'Challenges':>10} {'Vetoes':>7} {'Rate':>7}")
        for r in sorted(self.veto_rates, key=lambda x: -x.veto_rate):
            flag = " !" if r.veto_rate > ALERT_VETO_RATE_THRESHOLD else ""
            lines.append(
                f"  {r.family:<20} {r.challenges:>10} {r.vetoes:>7}"
                f" {r.veto_rate:>6.1%}{flag}"
            )
        lines.append("")

        # Severity disagreement
        lines.append("── Severity Disagreement by Family ─────────────────────")
        lines.append(
            f"  {'Family':<20} {'Compared':>9} {'Disagree':>9} {'Rate':>7} {'Gap':>6}"
        )
        for r in sorted(self.severity_disagreement, key=lambda x: -x.disagree_rate):
            flag = " !" if r.disagree_rate > ALERT_SEVERITY_DISAGREE_THRESHOLD else ""
            lines.append(
                f"  {r.family:<20} {r.agreements + r.disagreements:>9}"
                f" {r.disagreements:>9} {r.disagree_rate:>6.1%}"
                f" {r.mean_gap:>5.2f}{flag}"
            )
        lines.append("")

        # Trust tiers
        lines.append("── Trust-Tier Distribution ─────────────────────────────")
        lines.append(f"  {'Tier':<15} {'Count':>8} {'Pct':>7}")
        for r in self.trust_tiers:
            flag = (
                " !"
                if r.tier == "UNTRUSTED" and r.pct > ALERT_UNTRUSTED_PCT_THRESHOLD
                else ""
            )
            lines.append(f"  {r.tier:<15} {r.count:>8} {r.pct:>6.1f}%{flag}")
        lines.append("")

        # Image quality
        lines.append("── Image Quality ───────────────────────────────────────")
        lines.append(
            f"  Poor-quality jobs: {self.poor_image_count}/{self.total_jobs}"
            f"  ({self.image_quality_failure_rate:.1%})"
        )
        lines.append("")

        # Stage latency
        lines.append("── Stage Latency (ms) ──────────────────────────────────")
        lines.append(f"  {'Stage':<10} {'p50':>8} {'p95':>8} {'p99':>8}  Cost (USD)")
        for r in self.stage_latency:
            cost_str = f"${r.total_cost:.4f}" if r.total_cost else "—"
            p99_flag = " !" if r.p99 > ALERT_P99_LATENCY_MS_THRESHOLD else ""
            lines.append(
                f"  {r.stage:<10} {r.p50:>8.0f} {r.p95:>8.0f} {r.p99:>8.0f}"
                f"  {cost_str}{p99_flag}"
            )

        return "\n".join(lines)


# ---------------------------------------------------------------------------
# OperationalReadout — wraps MetricsCollector
# ---------------------------------------------------------------------------

class OperationalReadout:
    """Derives a HealthSummary from MetricsCollector query results.

    Args:
        collector: A MetricsCollector instance.  Defaults to the process-global
            ``metrics_collector`` singleton if not supplied.
    """

    def __init__(self, collector=None):
        if collector is None:
            from app.services.pipeline_metrics import metrics_collector
            collector = metrics_collector
        self._collector = collector

    # ── Public API ───────────────────────────────────────────────────────────

    def build(self, window_hours: float = 168.0) -> HealthSummary:
        """Produce a HealthSummary for the given rolling window."""
        summary = HealthSummary(
            generated_at=time.time(),
            window_hours=window_hours,
            total_jobs=0,
        )

        self._populate_review_burden(summary, window_hours)
        self._populate_veto_rates(summary, window_hours)
        self._populate_severity_disagreement(summary, window_hours)
        self._populate_trust_tiers(summary, window_hours)
        self._populate_image_quality(summary, window_hours)
        self._populate_stage_latency(summary, window_hours)
        self._apply_alerts(summary)

        return summary

    # ── Private section builders ─────────────────────────────────────────────

    def _populate_review_burden(
        self, summary: HealthSummary, window_hours: float
    ) -> None:
        raw = self._collector.get_review_burden(window_hours=window_hours)
        if not raw:
            return

        # Compute trend using two sub-windows (first half vs second half)
        half = window_hours / 2.0
        raw_recent = self._collector.get_review_burden(window_hours=half)
        raw_older_all = self._collector.get_review_burden(window_hours=window_hours)

        for family, stats in raw.items():
            if stats.total_detections == 0:
                continue

            # Trend: compare recent half vs overall rate
            recent = raw_recent.get(family)
            overall_rate = stats.review_rate
            if recent and recent.total_detections > 0:
                recent_rate = recent.review_rate
                if recent_rate > overall_rate * 1.1:
                    trend = "↑"
                elif recent_rate < overall_rate * 0.9:
                    trend = "↓"
                else:
                    trend = "—"
            else:
                trend = "—"

            summary.review_burden.append(ReviewBurdenRow(
                family=family,
                total_detections=stats.total_detections,
                review_count=stats.review_required,
                review_rate=stats.review_rate,
                trend=trend,
            ))

        # Infer total_jobs from the underlying window (best available proxy)
        if not summary.total_jobs:
            fp_raw = self._collector.get_false_positive_rates(
                top_n=0, window_hours=window_hours
            )
            summary.total_jobs = fp_raw.get("total_jobs", 0)

    def _populate_veto_rates(
        self, summary: HealthSummary, window_hours: float
    ) -> None:
        raw = self._collector.get_false_positive_rates(
            top_n=0, window_hours=window_hours
        )
        if raw.get("status") == "no_data":
            return
        summary.total_jobs = raw.get("total_jobs", summary.total_jobs)

        for entry in raw.get("families", []):
            challenges = entry["m2f_proposals"]
            vetoes = entry["m2f_rejected"]
            if challenges == 0:
                continue
            summary.veto_rates.append(VetoRateRow(
                family=entry["family"],
                challenges=challenges,
                vetoes=vetoes,
                veto_rate=entry["m2f_rejection_rate"],
            ))

    def _populate_severity_disagreement(
        self, summary: HealthSummary, window_hours: float
    ) -> None:
        raw = self._collector.get_severity_disagreement(window_hours=window_hours)
        if not raw:
            return
        for family, stats in raw.items():
            if stats.compared == 0:
                continue
            agreements = stats.compared - stats.disagrees
            summary.severity_disagreement.append(SeverityDisagreementRow(
                family=family,
                agreements=agreements,
                disagreements=stats.disagrees,
                disagree_rate=stats.disagree_rate,
                mean_gap=stats.mean_gap,
            ))

    def _populate_trust_tiers(
        self, summary: HealthSummary, window_hours: float
    ) -> None:
        raw = self._collector.get_trust_tier_distribution(window_hours=window_hours)
        if raw.get("status") == "no_data":
            return
        if not summary.total_jobs:
            summary.total_jobs = raw.get("total_jobs", 0)

        for tier, data in raw.get("tiers", {}).items():
            summary.trust_tiers.append(TrustTierRow(
                tier=tier,
                count=data["count"],
                pct=data["pct"],
            ))

    def _populate_image_quality(
        self, summary: HealthSummary, window_hours: float
    ) -> None:
        """Derive image quality failure rate from jobs with zero YOLO proposals.

        A job with zero proposals is a strong proxy for a pipeline abort due
        to a quality gate failure (blur, low-res, cropped frame, etc.).
        """
        try:
            records = self._collector._window(window_hours)
        except Exception:
            return

        total = len(records)
        if not summary.total_jobs and total:
            summary.total_jobs = total

        poor = sum(1 for r in records if r.total_yolo_proposals == 0)
        summary.poor_image_count = poor
        summary.image_quality_failure_rate = poor / total if total > 0 else 0.0

    def _populate_stage_latency(
        self, summary: HealthSummary, window_hours: float
    ) -> None:
        raw = self._collector.get_stage_cost_latency(window_hours=window_hours)
        if raw.get("status") == "no_data":
            return

        latency = raw.get("latency_ms", {})
        vlm_cost = raw.get("vlm_cost", {}).get("total_usd", 0.0)

        stage_map = [
            ("yolo",  latency.get("yolo", {}),  0.0),
            ("m2f",   latency.get("m2f", {}),   0.0),
            ("vlm",   latency.get("vlm", {}),   vlm_cost),
            ("total", latency.get("total", {}), 0.0),
        ]
        for stage, data, cost in stage_map:
            if not data or data.get("n", 0) == 0:
                continue
            summary.stage_latency.append(StageLatencyRow(
                stage=stage,
                p50=data.get("p50", 0.0),
                p95=data.get("p95", 0.0),
                p99=data.get("p99", 0.0),
                total_cost=cost,
            ))

    # ── Alert evaluation ─────────────────────────────────────────────────────

    def _apply_alerts(self, summary: HealthSummary) -> None:
        alerts: List[Alert] = []

        # Review burden per family
        for row in summary.review_burden:
            if row.review_rate > ALERT_REVIEW_RATE_THRESHOLD:
                alerts.append(Alert(
                    severity="WARN",
                    metric="review_burden",
                    message=(
                        f"{row.family} review rate {row.review_rate:.0%} "
                        f"exceeds {ALERT_REVIEW_RATE_THRESHOLD:.0%} threshold"
                    ),
                    value=row.review_rate,
                    threshold=ALERT_REVIEW_RATE_THRESHOLD,
                ))

        # Challenger veto rate per family
        for row in summary.veto_rates:
            if row.veto_rate > ALERT_VETO_RATE_THRESHOLD:
                alerts.append(Alert(
                    severity="CRIT",
                    metric="veto_rate",
                    message=(
                        f"{row.family} veto rate {row.veto_rate:.0%} "
                        f"exceeds {ALERT_VETO_RATE_THRESHOLD:.0%} — detector unreliable"
                    ),
                    value=row.veto_rate,
                    threshold=ALERT_VETO_RATE_THRESHOLD,
                ))

        # Severity disagreement per family
        for row in summary.severity_disagreement:
            if row.disagree_rate > ALERT_SEVERITY_DISAGREE_THRESHOLD:
                alerts.append(Alert(
                    severity="WARN",
                    metric="severity_disagreement",
                    message=(
                        f"{row.family} severity disagreement {row.disagree_rate:.0%} "
                        f"exceeds {ALERT_SEVERITY_DISAGREE_THRESHOLD:.0%}"
                    ),
                    value=row.disagree_rate,
                    threshold=ALERT_SEVERITY_DISAGREE_THRESHOLD,
                ))

        # UNTRUSTED tier
        for row in summary.trust_tiers:
            if row.tier == "UNTRUSTED" and row.pct > ALERT_UNTRUSTED_PCT_THRESHOLD:
                alerts.append(Alert(
                    severity="CRIT",
                    metric="trust_tier",
                    message=(
                        f"UNTRUSTED tier at {row.pct:.1f}% "
                        f"exceeds {ALERT_UNTRUSTED_PCT_THRESHOLD:.0f}% threshold"
                    ),
                    value=row.pct,
                    threshold=ALERT_UNTRUSTED_PCT_THRESHOLD,
                ))

        # p99 latency per stage
        for row in summary.stage_latency:
            if row.p99 > ALERT_P99_LATENCY_MS_THRESHOLD:
                alerts.append(Alert(
                    severity="WARN",
                    metric="latency_p99",
                    message=(
                        f"{row.stage} p99={row.p99:.0f}ms "
                        f"exceeds {ALERT_P99_LATENCY_MS_THRESHOLD/1000:.0f}s SLO"
                    ),
                    value=row.p99,
                    threshold=ALERT_P99_LATENCY_MS_THRESHOLD,
                ))

        summary.alerts = alerts


# ---------------------------------------------------------------------------
# Convenience function
# ---------------------------------------------------------------------------

def generate_readout(collector=None, window_hours: float = 168.0) -> HealthSummary:
    """Build a HealthSummary from a MetricsCollector.

    Args:
        collector: MetricsCollector instance.  Defaults to the process-global
            singleton.
        window_hours: Rolling window to aggregate over (default 7 days).

    Returns:
        HealthSummary with all tables populated and alerts evaluated.
    """
    return OperationalReadout(collector).build(window_hours=window_hours)
