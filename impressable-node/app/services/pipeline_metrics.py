"""
Pipeline Metrics — observability layer for the premium grading pipeline.

Consumes JobMetricsRecord events emitted once per grading job and
provides queryable rolling-window aggregates across the seven operational
metrics the task spec calls out.

Seven metrics:
  1. Scout recall     — YOLO ROI proposals vs confirmed hits, by view type
  2. Agreement        — M2F challenger confirm/refute rates by defect family
  3. Severity gap     — Heuristic vs VLM severity disagreement, by family
  4. Review burden    — MEDIUM/LOW trust detections needing human review
  5. Trust tiers      — HIGH/CONFIRMED/MARGINAL/UNTRUSTED distribution
  6. FP families      — Rejection/refutation rates by defect family
  7. Stage cost       — Latency and estimated API spend per pipeline stage

Design:
  - MetricsCollector stores JobMetricsRecord objects in a thread-safe ring
    buffer (deque with maxlen).
  - record_job() is the single ingestion point; the pipeline calls it once
    per completed grading run, passing the DefectEvidence list, the
    BouncerHealthMetrics struct, and class-level survival data that the
    existing telemetry already produces.
  - All seven metric queries are time-windowed: pass window_hours= to any
    getter. Defaults to 168 h (7 days).
  - PipelineHealthReport is a fully serialisable snapshot for dashboards
    or scheduled health checks.

Relationship to MetricsAccumulator:
  MetricsAccumulator (metrics_accumulator.py) tracks bouncer gate rates and
  latency percentiles at the YOLO / M2F level.  MetricsCollector adds the
  richer per-family, trust-tier, severity-gap, and cost-tracking metrics
  that require per-defect information.  They feed from independent call
  sites and can both be queried independently.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

# TrustTier is canonical in trust_engine — import from there to avoid duplication.
from app.services.trust_engine import TrustTier  # noqa: F401 (re-exported)
from app.core.type_guards import is_strict_number

# ---------------------------------------------------------------------------
# Public constants
# ---------------------------------------------------------------------------

ALL_CLASSES = [
    "spine_stress", "corner_wear", "crease_bend", "tear_chip",
    "stain", "foxing", "surface_wear", "writing_marking",
    "tape", "spine_issue", "staple_detached", "detached_cover",
    "missing_piece", "water_damage", "color_fading", "staple_issue",
]

_SEVERITY_ORDER: Dict[str, int] = {
    "negligible": 0, "minor": 1, "moderate": 2, "major": 3, "severe": 4,
}


# TrustTier is imported from trust_engine above — no local definition needed.


def infer_trust_tier(detection_source: Optional[str], consensus_count: int) -> TrustTier:
    """Map a detection's source tag and consensus count to a TrustTier.

    Args:
        detection_source: The ``detection_source`` field of DefectEvidence
            ('bouncer', 'classifier', 'critical_override', 'passthrough',
            'bouncer_no_gate', 'vlm', 'clean_diff', 'fused', or None).
        consensus_count:  The ``consensus_count`` field of DefectEvidence
            (0–3: how many pipeline stages confirmed this detection).
    """
    if detection_source == "passthrough":
        return TrustTier.UNTRUSTED
    if detection_source == "critical_override":
        return TrustTier.MARGINAL
    # bouncer / classifier / bouncer_no_gate / vlm / clean_diff / fused / None
    if consensus_count >= 2:
        return TrustTier.HIGH
    return TrustTier.CONFIRMED


def severity_gap(s1: Optional[str], s2: Optional[str]) -> int:
    """Ordinal distance between two SeverityLevel strings (0–4 scale)."""
    if s1 is None or s2 is None:
        return 0
    v1 = _SEVERITY_ORDER.get(s1.lower(), -1)
    v2 = _SEVERITY_ORDER.get(s2.lower(), -1)
    if v1 < 0 or v2 < 0:
        return 0
    return abs(v1 - v2)


# ---------------------------------------------------------------------------
# Per-detection decision snapshot
# ---------------------------------------------------------------------------

@dataclass
class DefectDecisionRecord:
    """Snapshot of a single defect detection's journey through the pipeline.

    Built from a DefectEvidence object immediately after the pipeline
    finalises its output.  Stored inside JobMetricsRecord.
    """
    defect_family: str               # defect_type class name
    view: str                        # ViewSlot value
    yolo_confidence: float           # raw detector confidence
    detection_source: Optional[str]  # bouncer / passthrough / critical_override / …
    consensus_count: int             # 0–3
    consensus_sources: List[str]     # ['yolo', 'vlm', 'clean_diff']
    trust_tier: TrustTier
    # Severity
    heuristic_severity: Optional[str]  # severity BEFORE any VLM override
    vlm_severity: Optional[str]        # VLM-assessed severity (None if VLM skipped)
    final_severity: str                # severity stored in DefectEvidence
    severity_gap_magnitude: int        # abs ordinal gap between heuristic and VLM
    impostor_hypothesis: Optional[str] # challenger-implied alternative explanation
    # Review burden classification
    review_required: bool              # True when tier is MARGINAL or UNTRUSTED


# ---------------------------------------------------------------------------
# Per-job metrics record (the unit of storage)
# ---------------------------------------------------------------------------

@dataclass
class JobMetricsRecord:
    """Full metrics snapshot for one grading job.

    Emitted once after run_pipeline() completes.  Stored in the ring buffer
    and aggregated by MetricsCollector query methods.
    """
    timestamp: float
    job_id: str  # comic_id

    # ── Metric 1: Scout recall ────────────────────────────────────────────
    # Per-view YOLO proposal counts (before any M2F filtering)
    rois_by_view: Dict[str, int] = field(default_factory=dict)
    total_yolo_proposals: int = 0   # sum across all views
    total_m2f_confirmed: int = 0    # proposals that passed M2F (kept + override)
    total_passthrough: int = 0      # proposals that skipped M2F entirely
    scout_hit_rate: float = 0.0     # (confirmed + passthrough) / proposals

    # ── Metric 2: Detector / challenger agreement (by family) ─────────────
    # Populated from class_survival: {class: (m2f_kept, m2f_selected)}
    # Augmented with VLM confirmation from defect decisions.
    family_m2f_proposals: Dict[str, int] = field(default_factory=dict)
    family_m2f_confirmed: Dict[str, int] = field(default_factory=dict)
    family_vlm_confirmed: Dict[str, int] = field(default_factory=dict)
    family_vlm_eligible: Dict[str, int] = field(default_factory=dict)

    # ── Metric 3: Severity disagreement (by family) ───────────────────────
    family_severity_compared: Dict[str, int] = field(default_factory=dict)
    family_severity_disagrees: Dict[str, int] = field(default_factory=dict)
    family_severity_gap_sum: Dict[str, float] = field(default_factory=dict)

    # ── Metric 4: Review burden (by family) ───────────────────────────────
    family_review_burden: Dict[str, int] = field(default_factory=dict)

    # ── Metric 5: Trust-tier distribution ────────────────────────────────
    trust_tier_counts: Dict[str, int] = field(default_factory=dict)

    # ── Metric 6: False-positive family rates ─────────────────────────────
    # Captured from class_survival (m2f rejections) + VLM refutations
    family_m2f_rejected: Dict[str, int] = field(default_factory=dict)
    family_vlm_refuted: Dict[str, int] = field(default_factory=dict)

    # ── Metric 7: Stage cost / latency ────────────────────────────────────
    yolo_ms: float = 0.0
    m2f_ms: float = 0.0
    vlm_ms: float = 0.0
    total_ms: float = 0.0
    vlm_cost_usd: float = 0.0
    vlm_call_count: int = 0

    # ── Per-detection decisions (rich detail) ─────────────────────────────
    decisions: List[DefectDecisionRecord] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Aggregated query result types
# ---------------------------------------------------------------------------

@dataclass
class FamilyAgreementStats:
    """Detector/challenger agreement for one defect family."""
    family: str
    m2f_proposals: int
    m2f_confirmed: int
    m2f_confirm_rate: float      # m2f_confirmed / m2f_proposals
    m2f_reject_rate: float       # 1 - confirm_rate
    vlm_eligible: int
    vlm_confirmed: int
    vlm_confirm_rate: float      # vlm_confirmed / vlm_eligible
    vlm_refuted: int
    vlm_refute_rate: float


@dataclass
class FamilySeverityStats:
    """Severity agreement statistics for one defect family."""
    family: str
    compared: int           # detections where both heuristic + VLM severity known
    disagrees: int
    disagree_rate: float    # disagrees / compared
    mean_gap: float         # mean ordinal gap (0–4) over disagreements


@dataclass
class ReviewBurdenStats:
    """Review burden breakdown for one defect family."""
    family: str
    total_detections: int
    review_required: int
    review_rate: float


@dataclass
class PipelineHealthReport:
    """Fully serialisable health snapshot for dashboard consumption.

    Produced by MetricsCollector.get_health_report().  Contains all seven
    operational metrics aggregated over the requested time window.
    """
    generated_at: float
    window_hours: float
    total_jobs: int
    total_defects_in: int    # YOLO proposals
    total_defects_out: int   # surviving detections

    # Metric 1 — Scout recall
    scout: Dict[str, Any] = field(default_factory=dict)

    # Metric 2 — Detector/challenger agreement by family
    agreement: Dict[str, FamilyAgreementStats] = field(default_factory=dict)

    # Metric 3 — Severity disagreement by family
    severity: Dict[str, FamilySeverityStats] = field(default_factory=dict)

    # Metric 4 — Review burden by family
    review_burden: Dict[str, ReviewBurdenStats] = field(default_factory=dict)

    # Metric 5 — Trust-tier distribution
    trust_tiers: Dict[str, Any] = field(default_factory=dict)

    # Metric 6 — False-positive families (highest rejection rates)
    false_positives: Dict[str, Any] = field(default_factory=dict)

    # Metric 7 — Stage cost / latency
    stage_cost: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Serialise to a plain dict (JSON-safe)."""
        import dataclasses
        return dataclasses.asdict(self)


@dataclass
class OperationalReadout:
    """Compact internal summary derived from PipelineHealthReport."""

    generated_at: float
    window_hours: float
    headline: Dict[str, Any] = field(default_factory=dict)
    cards: List[Dict[str, Any]] = field(default_factory=list)
    top_review_families: List[Dict[str, Any]] = field(default_factory=list)
    top_false_positive_families: List[Dict[str, Any]] = field(default_factory=list)
    top_severity_disagreement_families: List[Dict[str, Any]] = field(default_factory=list)
    top_impostor_hypotheses: List[Dict[str, Any]] = field(default_factory=list)
    spend: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        import dataclasses
        return dataclasses.asdict(self)


# ---------------------------------------------------------------------------
# Heuristic severity helper (mirrors classify_severity logic)
# ---------------------------------------------------------------------------

def _heuristic_severity_str(
    defect_type: str,
    area_pct: float,
    color_break: bool = False,
) -> str:
    """Replicate classify_severity() to recover the pre-VLM severity level.

    We use this to compare against vlm_severity when the final severity
    has already been overridden by VLM.  Kept in sync with premium_pipeline
    by unit tests.
    """
    if color_break:
        if area_pct > 1.0:
            return "severe"
        if area_pct > 0.3:
            return "major"
        return "moderate"

    if defect_type in ("spine_issue", "detached_cover", "missing_piece"):
        if area_pct > 1.0:
            return "severe"
        if area_pct > 0.3:
            return "major"
        if area_pct > 0.05:
            return "moderate"
        return "minor"

    if defect_type == "tape":
        if area_pct > 2.0:
            return "severe"
        if area_pct > 0.5:
            return "major"
        return "moderate"

    if defect_type in ("staple_detached", "staple_issue"):
        if area_pct > 1.0:
            return "severe"
        if area_pct > 0.3:
            return "major"
        if area_pct > 0.05:
            return "moderate"
        return "minor"

    if defect_type in ("tear_chip", "stain"):
        if area_pct > 2.0:
            return "severe"
        if area_pct > 0.5:
            return "major"
        if area_pct > 0.1:
            return "moderate"
        return "minor"

    if defect_type == "water_damage":
        if area_pct > 3.0:
            return "severe"
        if area_pct > 1.0:
            return "major"
        if area_pct > 0.2:
            return "moderate"
        return "minor"

    # Generic (spine_stress, corner_wear, crease_bend, foxing, surface_wear,
    #          writing_marking, color_fading, …)
    if area_pct > 5.0:
        return "severe"
    if area_pct > 1.5:
        return "major"
    if area_pct > 0.3:
        return "moderate"
    if area_pct > 0.05:
        return "minor"
    return "negligible"


# ---------------------------------------------------------------------------
# Ingest helper: build JobMetricsRecord from pipeline outputs
# ---------------------------------------------------------------------------

def build_job_metrics_record(
    job_id: str,
    defects: List[Any],                          # List[DefectEvidence]
    class_survival: Optional[Dict[str, Tuple[int, int]]] = None,
    rois_by_view: Optional[Dict[str, int]] = None,
    total_yolo_proposals: int = 0,
    m2f_kept: int = 0,
    m2f_rejected: int = 0,
    critical_overrides: int = 0,
    passthrough_count: int = 0,
    yolo_ms: float = 0.0,
    m2f_ms: float = 0.0,
    vlm_ms: float = 0.0,
    total_ms: float = 0.0,
    vlm_cost_usd: float = 0.0,
    vlm_call_count: int = 0,
) -> JobMetricsRecord:
    """Construct a JobMetricsRecord from pipeline outputs.

    Called once per grading run, after all views are processed.

    Args:
        job_id:              Comic ID / grading session identifier.
        defects:             List of DefectEvidence objects (pipeline output).
        class_survival:      {class_name: (m2f_kept, m2f_selected)} from the
                             bouncer.  Used for Metrics 2 and 6.
        rois_by_view:        {view_slot_value: yolo_proposal_count}.
        total_yolo_proposals: Aggregate YOLO proposal count (all views).
        m2f_kept:            M2F-confirmed detections.
        m2f_rejected:        M2F-rejected detections.
        critical_overrides:  Detections that bypassed the M2F gate.
        passthrough_count:   Raw YOLO passthroughs (not M2F eligible).
        yolo_ms, m2f_ms, vlm_ms, total_ms: Stage latencies.
        vlm_cost_usd:        Estimated VLM API spend for this job.
        vlm_call_count:      Number of VLM API calls made.
    """
    rec = JobMetricsRecord(
        timestamp=time.time(),
        job_id=job_id,
        rois_by_view=rois_by_view or {},
        total_yolo_proposals=total_yolo_proposals,
        total_m2f_confirmed=m2f_kept + critical_overrides,
        total_passthrough=passthrough_count,
        yolo_ms=yolo_ms,
        m2f_ms=m2f_ms,
        vlm_ms=vlm_ms,
        total_ms=total_ms,
        vlm_cost_usd=vlm_cost_usd,
        vlm_call_count=vlm_call_count,
    )

    total_out = max(total_yolo_proposals, 1)
    rec.scout_hit_rate = round(
        (rec.total_m2f_confirmed + passthrough_count) / total_out, 4
    )

    # ── Metrics 2 & 6: class-level M2F agreement / rejection ─────────────
    if class_survival:
        for cls, (kept, selected) in class_survival.items():
            rec.family_m2f_proposals[cls] = selected
            rec.family_m2f_confirmed[cls] = kept
            rec.family_m2f_rejected[cls] = selected - kept

    # ── Per-detection decisions → Metrics 3, 4, 5, and VLM parts of 2/6 ──
    for ev in defects:
        fam = getattr(ev, "defect_type", None) or "unknown"
        view = getattr(ev, "view", None)
        view_str = view.value if hasattr(view, "value") else str(view) if view else ""
        conf = getattr(ev, "confidence", 0.0)
        detection_source = getattr(ev, "detection_source", None)
        consensus_count = getattr(ev, "consensus_count", 0)
        consensus_sources = list(getattr(ev, "consensus_sources", []) or [])
        vlm_sev = getattr(ev, "vlm_severity", None)
        color_break = getattr(ev, "color_break", False)
        final_sev = getattr(ev, "severity", None)
        final_sev_str = (
            final_sev.value if hasattr(final_sev, "value")
            else str(final_sev) if final_sev else "minor"
        )

        # Recover heuristic severity from geometry (pre-VLM)
        geom = getattr(ev, "geometry", None)
        area_pct = geom.area_pct if geom else 0.0
        heur_sev = _heuristic_severity_str(fam, area_pct, color_break)

        tier = infer_trust_tier(detection_source, consensus_count)

        # Build decision record
        gap = severity_gap(heur_sev, vlm_sev) if vlm_sev else 0
        decision = DefectDecisionRecord(
            defect_family=fam,
            view=view_str,
            yolo_confidence=conf,
            detection_source=detection_source,
            consensus_count=consensus_count,
            consensus_sources=consensus_sources,
            trust_tier=tier,
            heuristic_severity=heur_sev,
            vlm_severity=vlm_sev,
            final_severity=final_sev_str,
            severity_gap_magnitude=gap,
            impostor_hypothesis=getattr(ev, "impostor_hypothesis", None),
            review_required=(tier in (TrustTier.MARGINAL, TrustTier.UNTRUSTED)),
        )
        rec.decisions.append(decision)

        # Metric 5: trust-tier counts
        rec.trust_tier_counts[tier.value] = (
            rec.trust_tier_counts.get(tier.value, 0) + 1
        )

        # Metric 4: review burden by family
        if decision.review_required:
            rec.family_review_burden[fam] = (
                rec.family_review_burden.get(fam, 0) + 1
            )

        # Metric 3: severity disagreement
        if vlm_sev is not None:
            rec.family_severity_compared[fam] = (
                rec.family_severity_compared.get(fam, 0) + 1
            )
            if gap > 0:
                rec.family_severity_disagrees[fam] = (
                    rec.family_severity_disagrees.get(fam, 0) + 1
                )
                rec.family_severity_gap_sum[fam] = (
                    rec.family_severity_gap_sum.get(fam, 0.0) + gap
                )

        # Metrics 2 & 6: VLM confirmation / refutation by family
        # Eligible = any detection that went through M2F (not passthrough)
        if detection_source not in ("passthrough", None) or consensus_count > 0:
            rec.family_vlm_eligible[fam] = (
                rec.family_vlm_eligible.get(fam, 0) + 1
            )
            if "vlm" in consensus_sources:
                rec.family_vlm_confirmed[fam] = (
                    rec.family_vlm_confirmed.get(fam, 0) + 1
                )
            else:
                # VLM ran but did not confirm (refuted) — or VLM was skipped.
                # We only count as "refuted" when detection_source indicates
                # VLM was expected to run (priority != passthrough).
                if detection_source in (
                    "bouncer", "classifier", "critical_override",
                    "bouncer_no_gate",
                ):
                    rec.family_vlm_refuted[fam] = (
                        rec.family_vlm_refuted.get(fam, 0) + 1
                    )

    return rec


# ---------------------------------------------------------------------------
# MetricsCollector — the main aggregation engine
# ---------------------------------------------------------------------------


class MetricsCollector:
    """Rolling-window aggregation engine for pipeline observability.

    Usage:
        from app.services.pipeline_metrics import metrics_collector

        # Record a completed job (called by premium_pipeline):
        rec = build_job_metrics_record(comic_id, defects, class_survival, ...)
        metrics_collector.record_job(rec)

        # Query:
        report = metrics_collector.get_health_report(window_hours=168)
        agreement = metrics_collector.get_family_agreement("spine_stress")
    """

    def __init__(self, max_jobs: int = 5_000):
        self._records: deque = deque(maxlen=max_jobs)
        self._lock = threading.Lock()

    # ── Ingestion ────────────────────────────────────────────────────────

    def record_job(self, record: JobMetricsRecord) -> None:
        """Add a completed-job record to the ring buffer."""
        with self._lock:
            self._records.append(record)

    # ── Windowed record access ───────────────────────────────────────────

    def _window(self, window_hours: float) -> List[JobMetricsRecord]:
        cutoff = time.time() - window_hours * 3600
        with self._lock:
            return [r for r in self._records if r.timestamp >= cutoff]

    # ── Metric 1: Scout recall ───────────────────────────────────────────

    def get_scout_stats(self, window_hours: float = 168) -> Dict[str, Any]:
        """ROI proposal counts, hit rate, and per-view breakdown.

        Returns:
            {
              total_jobs, total_proposals, total_confirmed, total_passthrough,
              mean_proposals_per_job, mean_confirmed_per_job,
              hit_rate_mean,
              by_view: {view_slot: {proposals, jobs}},
            }
        """
        records = self._window(window_hours)
        if not records:
            return {"status": "no_data", "window_hours": window_hours}

        total_proposals = sum(r.total_yolo_proposals for r in records)
        total_confirmed = sum(r.total_m2f_confirmed for r in records)
        total_passthrough = sum(r.total_passthrough for r in records)
        hit_rate_sum = sum(r.scout_hit_rate for r in records)

        by_view: Dict[str, Dict[str, int]] = defaultdict(
            lambda: {"proposals": 0, "jobs": 0}
        )
        for r in records:
            for view, count in r.rois_by_view.items():
                by_view[view]["proposals"] += count
                by_view[view]["jobs"] += 1

        n = len(records)
        return {
            "window_hours": window_hours,
            "total_jobs": n,
            "total_proposals": total_proposals,
            "total_confirmed": total_confirmed,
            "total_passthrough": total_passthrough,
            "mean_proposals_per_job": round(total_proposals / n, 1),
            "mean_confirmed_per_job": round(total_confirmed / n, 1),
            "hit_rate_mean": round(hit_rate_sum / n, 4),
            "by_view": {v: dict(s) for v, s in by_view.items()},
        }

    # ── Metric 2: Detector / challenger agreement ───────────────────────

    def get_family_agreement(
        self,
        family: Optional[str] = None,
        window_hours: float = 168,
    ) -> Dict[str, FamilyAgreementStats]:
        """Detector/challenger agree rates, optionally filtered by family.

        Returns a dict keyed by defect family name.  If ``family`` is given,
        returns a single-entry dict for that family only.
        """
        if is_strict_number(family) and window_hours == 168:
            window_hours = float(family)
            family = None
        records = self._window(window_hours)
        if not records:
            return {}

        families = [family] if family else ALL_CLASSES

        result: Dict[str, FamilyAgreementStats] = {}
        for fam in families:
            m2f_proposals = sum(r.family_m2f_proposals.get(fam, 0) for r in records)
            m2f_confirmed = sum(r.family_m2f_confirmed.get(fam, 0) for r in records)
            m2f_rejected = sum(r.family_m2f_rejected.get(fam, 0) for r in records)
            vlm_eligible = sum(r.family_vlm_eligible.get(fam, 0) for r in records)
            vlm_confirmed = sum(r.family_vlm_confirmed.get(fam, 0) for r in records)
            vlm_refuted = sum(r.family_vlm_refuted.get(fam, 0) for r in records)

            m2f_confirm_rate = (
                m2f_confirmed / m2f_proposals if m2f_proposals > 0 else 0.0
            )
            vlm_confirm_rate = (
                vlm_confirmed / vlm_eligible if vlm_eligible > 0 else 0.0
            )
            vlm_refute_rate = (
                vlm_refuted / vlm_eligible if vlm_eligible > 0 else 0.0
            )

            result[fam] = FamilyAgreementStats(
                family=fam,
                m2f_proposals=m2f_proposals,
                m2f_confirmed=m2f_confirmed,
                m2f_confirm_rate=round(m2f_confirm_rate, 4),
                m2f_reject_rate=round(1 - m2f_confirm_rate, 4),
                vlm_eligible=vlm_eligible,
                vlm_confirmed=vlm_confirmed,
                vlm_confirm_rate=round(vlm_confirm_rate, 4),
                vlm_refuted=vlm_refuted,
                vlm_refute_rate=round(vlm_refute_rate, 4),
            )

        return result

    # ── Metric 3: Severity disagreement ─────────────────────────────────

    def get_severity_disagreement(
        self,
        family: Optional[str] = None,
        window_hours: float = 168,
    ) -> Dict[str, FamilySeverityStats]:
        """Heuristic vs VLM severity disagreement rates, by defect family."""
        if is_strict_number(family) and window_hours == 168:
            window_hours = float(family)
            family = None
        records = self._window(window_hours)
        if not records:
            return {}

        families = [family] if family else ALL_CLASSES

        result: Dict[str, FamilySeverityStats] = {}
        for fam in families:
            compared = sum(r.family_severity_compared.get(fam, 0) for r in records)
            disagrees = sum(r.family_severity_disagrees.get(fam, 0) for r in records)
            gap_sum = sum(r.family_severity_gap_sum.get(fam, 0.0) for r in records)

            disagree_rate = disagrees / compared if compared > 0 else 0.0
            mean_gap = gap_sum / disagrees if disagrees > 0 else 0.0

            result[fam] = FamilySeverityStats(
                family=fam,
                compared=compared,
                disagrees=disagrees,
                disagree_rate=round(disagree_rate, 4),
                mean_gap=round(mean_gap, 3),
            )

        return result

    # ── Metric 4: Review burden ──────────────────────────────────────────

    def get_review_burden(
        self,
        family: Optional[str] = None,
        window_hours: float = 168,
    ) -> Dict[str, ReviewBurdenStats]:
        """MEDIUM/LOW trust detections requiring human review, by family."""
        if is_strict_number(family) and window_hours == 168:
            window_hours = float(family)
            family = None
        records = self._window(window_hours)
        if not records:
            return {}

        # Aggregate total detections per family from decisions list
        families = [family] if family else ALL_CLASSES

        # Count total detections and review-required from decision records
        total_by_fam: Dict[str, int] = defaultdict(int)
        burden_by_fam: Dict[str, int] = defaultdict(int)

        for r in records:
            for d in r.decisions:
                if family and d.defect_family != family:
                    continue
                total_by_fam[d.defect_family] += 1
                if d.review_required:
                    burden_by_fam[d.defect_family] += 1

        result: Dict[str, ReviewBurdenStats] = {}
        for fam in families:
            total = total_by_fam.get(fam, 0)
            burden = burden_by_fam.get(fam, 0)
            result[fam] = ReviewBurdenStats(
                family=fam,
                total_detections=total,
                review_required=burden,
                review_rate=round(burden / total if total > 0 else 0.0, 4),
            )

        return result

    # ── Metric 5: Trust-tier distribution ───────────────────────────────

    def get_trust_tier_distribution(
        self,
        window_hours: float = 168,
    ) -> Dict[str, Any]:
        """Counts and percentages of HIGH/CONFIRMED/MARGINAL/UNTRUSTED.

        Returns:
            {
              total_detections,
              tiers: {tier: {count, pct}},
              by_job: [  {job_id, timestamp, ...tier counts}  ]  # last 50
            }
        """
        records = self._window(window_hours)
        if not records:
            return {"status": "no_data", "window_hours": window_hours}

        agg: Dict[str, int] = defaultdict(int)
        for r in records:
            for tier, count in r.trust_tier_counts.items():
                agg[tier] += count

        total = max(sum(agg.values()), 1)

        tiers = {
            tier.value: {
                "count": agg.get(tier.value, 0),
                "pct": round(agg.get(tier.value, 0) / total * 100, 1),
            }
            for tier in TrustTier
        }

        return {
            "window_hours": window_hours,
            "total_jobs": len(records),
            "total_detections": total,
            "tiers": tiers,
        }

    # ── Metric 6: False-positive families ───────────────────────────────

    def get_false_positive_rates(
        self,
        top_n: int = 5,
        window_hours: float = 168,
    ) -> Dict[str, Any]:
        """Rejection and refutation rates by defect family.

        Returns families sorted by combined rejection rate (highest first).

        Args:
            top_n: Return the top-N highest-FP families (0 = all).
        """
        records = self._window(window_hours)
        if not records:
            return {"status": "no_data", "window_hours": window_hours}

        rates: List[Dict[str, Any]] = []
        for fam in ALL_CLASSES:
            proposals = sum(r.family_m2f_proposals.get(fam, 0) for r in records)
            rejected = sum(r.family_m2f_rejected.get(fam, 0) for r in records)
            vlm_refuted = sum(r.family_vlm_refuted.get(fam, 0) for r in records)
            vlm_eligible = sum(r.family_vlm_eligible.get(fam, 0) for r in records)

            m2f_rejection_rate = rejected / proposals if proposals > 0 else 0.0
            vlm_refute_rate = (
                vlm_refuted / vlm_eligible if vlm_eligible > 0 else 0.0
            )
            combined_fp_rate = (
                (rejected + vlm_refuted) / max(proposals + vlm_eligible, 1)
            )

            rates.append({
                "family": fam,
                "m2f_proposals": proposals,
                "m2f_rejected": rejected,
                "m2f_rejection_rate": round(m2f_rejection_rate, 4),
                "vlm_eligible": vlm_eligible,
                "vlm_refuted": vlm_refuted,
                "vlm_refute_rate": round(vlm_refute_rate, 4),
                "combined_fp_rate": round(combined_fp_rate, 4),
            })

        rates.sort(key=lambda x: x["combined_fp_rate"], reverse=True)
        if top_n > 0:
            rates = rates[:top_n]

        return {
            "window_hours": window_hours,
            "total_jobs": len(records),
            "families": rates,
        }

    def get_impostor_hypothesis_summary(
        self,
        window_hours: float = 168,
        top_n: int = 8,
    ) -> Dict[str, Any]:
        """Aggregate challenger/impostor hypotheses by family and label."""
        records = self._window(window_hours)
        if not records:
            return {"status": "no_data", "window_hours": window_hours}

        counts: Dict[Tuple[str, str], int] = defaultdict(int)
        for record in records:
            for decision in record.decisions:
                if not decision.impostor_hypothesis:
                    continue
                counts[(decision.defect_family, decision.impostor_hypothesis)] += 1

        entries = [
            {"family": family, "impostor_hypothesis": hypothesis, "count": count}
            for (family, hypothesis), count in counts.items()
        ]
        entries.sort(
            key=lambda entry: (entry["count"], entry["family"], entry["impostor_hypothesis"]),
            reverse=True,
        )
        if top_n > 0:
            entries = entries[:top_n]

        return {
            "window_hours": window_hours,
            "total_jobs": len(records),
            "hypotheses": entries,
        }

    # ── Metric 7: Stage cost / latency ───────────────────────────────────

    def get_stage_cost_latency(
        self,
        window_hours: float = 168,
    ) -> Dict[str, Any]:
        """Time and API cost per pipeline stage, aggregated over the window.

        Returns per-stage p50/p95/p99 latency and cost totals.
        """
        records = self._window(window_hours)
        if not records:
            return {"status": "no_data", "window_hours": window_hours}

        def _pct(vals: List[float], p: float) -> float:
            if not vals:
                return 0.0
            sorted_v = sorted(vals)
            idx = min(int(len(sorted_v) * p), len(sorted_v) - 1)
            return round(sorted_v[idx], 1)

        yolo_vals = [r.yolo_ms for r in records if r.yolo_ms > 0]
        m2f_vals = [r.m2f_ms for r in records if r.m2f_ms > 0]
        vlm_vals = [r.vlm_ms for r in records if r.vlm_ms > 0]
        total_vals = [r.total_ms for r in records if r.total_ms > 0]
        cost_vals = [r.vlm_cost_usd for r in records]
        call_vals = [r.vlm_call_count for r in records]

        def _stage(vals: List[float]) -> Dict[str, float]:
            if not vals:
                return {"p50": 0.0, "p95": 0.0, "p99": 0.0, "mean": 0.0, "n": 0}
            return {
                "p50": _pct(vals, 0.50),
                "p95": _pct(vals, 0.95),
                "p99": _pct(vals, 0.99),
                "mean": round(sum(vals) / len(vals), 1),
                "n": len(vals),
            }

        n = len(records)
        total_cost = sum(cost_vals)
        total_calls = sum(call_vals)

        return {
            "window_hours": window_hours,
            "total_jobs": n,
            "latency_ms": {
                "yolo": _stage(yolo_vals),
                "m2f": _stage(m2f_vals),
                "vlm": _stage(vlm_vals),
                "total": _stage(total_vals),
            },
            "vlm_cost": {
                "total_usd": round(total_cost, 6),
                "mean_per_job_usd": round(total_cost / n, 6),
                "total_calls": total_calls,
                "mean_calls_per_job": round(total_calls / n, 2),
            },
        }

    # ── Composite health report ───────────────────────────────────────────

    def get_health_report(
        self,
        window_hours: float = 168,
        top_fp_families: int = 5,
    ) -> PipelineHealthReport:
        """Full serialisable health snapshot covering all seven metrics."""
        records = self._window(window_hours)
        n = len(records)
        total_in = sum(r.total_yolo_proposals for r in records)
        total_out = sum(len(r.decisions) for r in records)

        report = PipelineHealthReport(
            generated_at=time.time(),
            window_hours=window_hours,
            total_jobs=n,
            total_defects_in=total_in,
            total_defects_out=total_out,
            scout=self.get_scout_stats(window_hours),
            agreement=self.get_family_agreement(window_hours=window_hours),
            severity=self.get_severity_disagreement(window_hours=window_hours),
            review_burden=self.get_review_burden(window_hours=window_hours),
            trust_tiers=self.get_trust_tier_distribution(window_hours),
            false_positives=self.get_false_positive_rates(top_fp_families, window_hours),
            stage_cost=self.get_stage_cost_latency(window_hours),
        )
        return report

    def get_operational_readout(
        self,
        window_hours: float = 168,
        top_n: int = 3,
    ) -> OperationalReadout:
        """Return a compact dashboard/readout summary for internal consumers."""
        report = self.get_health_report(window_hours=window_hours, top_fp_families=top_n)

        scout = report.scout
        trust = report.trust_tiers
        spend = report.stage_cost.get("vlm_cost", {})

        review_families = sorted(
            (
                {
                    "family": fam,
                    "review_required": stats.review_required,
                    "review_rate": stats.review_rate,
                }
                for fam, stats in report.review_burden.items()
                if stats.review_required > 0
            ),
            key=lambda entry: (entry["review_required"], entry["review_rate"]),
            reverse=True,
        )[:top_n]

        severity_families = sorted(
            (
                {
                    "family": fam,
                    "disagrees": stats.disagrees,
                    "disagree_rate": stats.disagree_rate,
                    "mean_gap": stats.mean_gap,
                }
                for fam, stats in report.severity.items()
                if stats.compared > 0
            ),
            key=lambda entry: (entry["disagree_rate"], entry["mean_gap"], entry["disagrees"]),
            reverse=True,
        )[:top_n]

        impostor_hypotheses = self.get_impostor_hypothesis_summary(
            window_hours=window_hours,
            top_n=top_n,
        ).get("hypotheses", [])

        cards = [
            {
                "id": "throughput",
                "label": "Throughput",
                "value": report.total_jobs,
                "detail": f"{report.total_defects_out} output defects from {report.total_defects_in} proposals",
            },
            {
                "id": "scout_hit_rate",
                "label": "Scout Hit Rate",
                "value": scout.get("hit_rate_mean", 0.0),
                "detail": f"{scout.get('total_confirmed', 0)} confirmed + {scout.get('total_passthrough', 0)} passthrough",
            },
            {
                "id": "review_queue",
                "label": "Review Burden",
                "value": sum(item["review_required"] for item in review_families),
                "detail": ", ".join(
                    f"{item['family']} {item['review_required']}" for item in review_families
                ) or "No review-heavy families",
            },
            {
                "id": "vlm_spend",
                "label": "VLM Spend",
                "value": spend.get("total_usd", 0.0),
                "detail": f"{spend.get('total_calls', 0)} calls in window",
            },
        ]

        return OperationalReadout(
            generated_at=report.generated_at,
            window_hours=report.window_hours,
            headline={
                "total_jobs": report.total_jobs,
                "total_defects_in": report.total_defects_in,
                "total_defects_out": report.total_defects_out,
                "high_trust_pct": trust.get("tiers", {}).get(TrustTier.HIGH.value, {}).get("pct", 0.0),
                "review_queue_families": len(review_families),
            },
            cards=cards,
            top_review_families=review_families,
            top_false_positive_families=report.false_positives.get("families", [])[:top_n],
            top_severity_disagreement_families=severity_families,
            top_impostor_hypotheses=impostor_hypotheses,
            spend=spend,
        )

    # ── Query by job ─────────────────────────────────────────────────────

    def get_job_record(self, job_id: str) -> Optional[JobMetricsRecord]:
        """Return the most recent record for a given job ID."""
        with self._lock:
            for r in reversed(self._records):
                if r.job_id == job_id:
                    return r
        return None

    def get_recent_jobs(
        self, n: int = 20, window_hours: float = 168
    ) -> List[JobMetricsRecord]:
        """Return the N most recent job records within the time window."""
        records = self._window(window_hours)
        return records[-n:]


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

metrics_collector = MetricsCollector()


def format_operational_readout(readout: OperationalReadout) -> str:
    """Render a compact human-readable operational summary."""
    lines = [
        f"Operational readout ({readout.window_hours}h)",
        f"Jobs: {readout.headline.get('total_jobs', 0)}",
        f"Defects: {readout.headline.get('total_defects_out', 0)} / {readout.headline.get('total_defects_in', 0)} proposals",
    ]

    for card in readout.cards:
        lines.append(f"{card['label']}: {card['value']} ({card['detail']})")

    if readout.top_review_families:
        top = ", ".join(
            f"{entry['family']} {entry['review_required']}" for entry in readout.top_review_families
        )
        lines.append(f"Top review families: {top}")

    if readout.top_false_positive_families:
        top = ", ".join(
            f"{entry['family']} {entry['combined_fp_rate']:.1%}"
            for entry in readout.top_false_positive_families
        )
        lines.append(f"Top FP families: {top}")

    if readout.top_impostor_hypotheses:
        top = ", ".join(
            f"{entry['family']}:{entry['impostor_hypothesis']} {entry['count']}"
            for entry in readout.top_impostor_hypotheses
        )
        lines.append(f"Top impostors: {top}")

    return "\n".join(lines)
