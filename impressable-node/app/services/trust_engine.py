"""
Trust Engine — Per-detection trust tier assignment and audit ledger.

Centralizes acceptance policy for the premium pipeline:
  - AcceptanceConfig: all numeric thresholds in one configurable struct
  - ConsensusMetrics: quantitative signals per detection from all stages
  - TrustTier: computed trust level (HIGH/CONFIRMED/MARGINAL/UNTRUSTED)
  - ReasonCode: typed audit codes explaining every decision
  - DecisionRecord: immutable audit record per detection with both
    the reason codes AND the raw metric values that drove them
  - TrustAssigner: computes TrustTier from ConsensusMetrics + AcceptanceConfig

Design principles:
  - Every decision has a quantitative reason, not just a label
  - DecisionRecord is queryable: "all decisions where localization_iou < 0.3"
  - AcceptanceConfig is the single source of truth for thresholds —
    the pipeline reads them from here, not from its own inline constants
  - TrustTier is *computed* from metrics, not manually assigned

Usage:
    from app.services.trust_engine import TrustAssigner, AcceptanceConfig

    assigner = TrustAssigner()           # default AcceptanceConfig
    record = assigner.assign(detection)  # fused detection dict
    if not record.accepted:
        continue  # drop from grade computation
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from app.services.defect_class_relationships import class_consensus_credit
from app.core.type_guards import is_strict_int


# ---------------------------------------------------------------------------
# Acceptance Configuration
# ---------------------------------------------------------------------------

@dataclass
class AcceptanceConfig:
    """Single source of truth for all acceptance thresholds.

    All numeric decision gates for the premium pipeline live here.
    The pipeline (detection_fusion, premium_pipeline, heuristics_engine)
    imports and reads these values rather than defining inline constants.

    Fields are grouped by the pipeline stage they govern.
    """

    # ── Stage 1: YOLO proposal gates ──────────────────────────────────────
    # Minimum YOLO confidence for low-priority detections to qualify for VLM
    yolo_low_priority_min_conf: float = 0.50
    # YOLO confidence above which critical-class detections bypass the M2F gate
    critical_class_conf_override: float = 0.45

    # ── Stage 1.5: M2F bouncer gate ────────────────────────────────────────
    # Minimum mask quality composite score to pass the bouncer
    m2f_quality_threshold: float = 0.35
    # M2F mask quality above this = "strong mask" for VLM arbitration
    m2f_strong_quality: float = 0.50

    # ── Stage 2: VLM arbitration ───────────────────────────────────────────
    # VLM confidence adjustment below this = "disagrees" (negative signal)
    vlm_negative_adj_threshold: float = -0.10
    # YOLO confidence above this = "strong YOLO" (can overrule VLM rejection)
    strong_yolo_conf: float = 0.60

    # ── Fusion: cross-stage IoU matching ──────────────────────────────────
    # Minimum IoU to match YOLO detection against clean diff region
    iou_yolo_diff_match: float = 0.20
    # Minimum IoU to match YOLO detection against VLM detection
    iou_yolo_vlm_match: float = 0.30
    # IoU below this triggers LOCALIZATION_UNSTABLE in TrustAssigner
    localization_iou_threshold: float = 0.30

    # ── Fusion: confidence floors ──────────────────────────────────────────
    # YOLO-only detections below this are dropped (existence gate)
    min_yolo_only_conf: float = 0.50
    # Diff-only detections below this are dropped
    min_diff_only_conf: float = 0.40

    # ── Trust tier assignment ──────────────────────────────────────────────
    # class_consensus score below this triggers CLASS_DISAGREEMENT reason code
    class_consensus_threshold: float = 0.60
    # severity_stability score below this triggers SEVERITY_UNSTABLE reason code
    severity_stability_threshold: float = 0.40
    # refutation_score at or above this → UNTRUSTED (hard reject)
    refutation_untrusted_threshold: float = 0.70
    # refutation_score at or above this → MARGINAL (soft degrade)
    refutation_marginal_threshold: float = 0.35

    # ── SLO alarms (observability only, not per-detection gates) ──────────
    # override_share above this triggers job-level health alarm
    override_share_alarm: float = 0.35


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class TrustTier(str, Enum):
    """Computed trust level for a detection.

    Driven entirely by ConsensusMetrics + AcceptanceConfig thresholds.
    Assignment is deterministic given the same detection dict and config.
    """
    HIGH = "high"            # 3 stages agree, stable localization + severity
    CONFIRMED = "confirmed"  # 2 stages agree, adequate signals
    MARGINAL = "marginal"    # 1 stage, or weak/inconsistent signals
    UNTRUSTED = "untrusted"  # Refuted or degenerate (not forwarded to grader)


class ReasonCode(str, Enum):
    """Typed audit code explaining why a trust tier was assigned.

    Multiple codes can apply to a single detection.  Each code corresponds
    to a specific metric threshold being crossed, making the audit trail
    queryable: GROUP BY reason_code WHERE tier = MARGINAL.
    """
    # ── Positive signals ──────────────────────────────────────────────────
    FULL_CONSENSUS = "full_consensus"               # 3/3 stages confirm
    CROSS_STAGE_CONFIRMED = "cross_stage_confirmed"  # 2/3 stages confirm
    DIFF_CONFIRMED = "diff_confirmed"               # Clean cover diff matched
    DINO_CORROBORATED = "dino_corroborated"         # DINO anomaly overlap matched
    DIFF_ONLY = "diff_only"                         # Only diff, no YOLO
    CRITICAL_OVERRIDE = "critical_override"         # Critical class bypassed gate
    CALIBRATED_AUTO_ACCEPT = "calibrated_auto_accept"  # Audit-calibrated accepted tier

    # ── Neutral / routing ─────────────────────────────────────────────────
    YOLO_ONLY = "yolo_only"                         # Only YOLO, no VLM or diff
    HEURISTIC_ESCALATE = "heuristic_escalate"       # Heuristics flagged as ambiguous

    # ── Degrading signals ─────────────────────────────────────────────────
    VLM_REFUTED = "vlm_refuted"                     # VLM conf adj < threshold
    VLM_OVERRULED = "vlm_overruled"                 # VLM refuted but YOLO/M2F strong
    LOCALIZATION_UNSTABLE = "localization_unstable"  # Cross-stage IoU < threshold
    CLASS_DISAGREEMENT = "class_disagreement"       # Sources disagree on class label
    SEVERITY_UNSTABLE = "severity_unstable"         # Severity signals diverge
    MASK_QUALITY_LOW = "mask_quality_low"           # M2F mask quality < threshold
    HEURISTIC_REJECT = "heuristic_reject"           # Heuristics rejected this class
    CONFIDENCE_LOW = "confidence_low"               # Base confidence below floor
    EXISTENCE_GATE_FAILED = "existence_gate_failed"  # YOLO-only below conf floor


# ---------------------------------------------------------------------------
# Consensus Metrics
# ---------------------------------------------------------------------------

@dataclass
class ConsensusMetrics:
    """Quantitative signals computed per detection from all pipeline stages.

    All values are in [0, 1] unless noted.  Fields are None when the
    corresponding stage did not run or did not produce data for this detection.
    """
    # Best cross-stage localization IoU (matched_diff_iou or matched_vlm_iou).
    # None when the detection was only seen by one stage.
    localization_iou: Optional[float]

    # Fraction of pipeline sources agreeing on the class label (0=all disagree).
    class_consensus: float

    # How stable severity estimates are across sources (0=wild spread, 1=fully stable).
    # None when fewer than 2 severity sources are available.
    severity_stability: Optional[float]

    # Strength of refutation signals (0=no refutation, 1=unanimously rejected).
    refutation_score: float

    # Number of pipeline stages that confirmed this detection (0-3).
    stage_count: int

    # M2F mask quality composite score (None if M2F was not run).
    mask_quality: Optional[float]

    # Whether any valid mask is present.
    has_mask: bool

    # Raw YOLO confidence before fusion adjustments.
    yolo_confidence: float

    # VLM confidence adjustment; negative = VLM disagrees.
    vlm_confidence_adjustment: Optional[float]

    # Heuristics engine routing decision ("accept" / "escalate" / "reject").
    heuristic_decision: Optional[str]

    # Heuristics class match score (0-1).
    heuristic_class_match: Optional[float]

    # VLM severity string normalized to 0-1 scale.
    vlm_severity_normalized: Optional[float]

    # Gemma severity (1-10 integer) normalized to 0-1 scale.
    gemma_severity_normalized: Optional[float]

    # Highest overlapping DINO reference tile heat for this detection bbox.
    dino_heat_score: Optional[float]
    dino_heat_percentile: Optional[float]
    dino_heat_overlap_min: Optional[float]


# ---------------------------------------------------------------------------
# Decision Record
# ---------------------------------------------------------------------------

@dataclass
class DecisionRecord:
    """Immutable audit record for a single per-detection trust decision.

    Carries both the typed reason codes AND the quantitative metric values
    that drove them.  The audit trail is queryable:

        records = [r for r in ledger if ReasonCode.LOCALIZATION_UNSTABLE in r.reason_codes]
        low_iou = [r for r in ledger if r.metrics.localization_iou is not None
                   and r.metrics.localization_iou < 0.3]
    """
    detection_id: str
    defect_class: str
    trust_tier: TrustTier
    reason_codes: List[ReasonCode]

    # The actual metric values that drove the decision.
    metrics: ConsensusMetrics

    # Post-fusion confidence (after all stage adjustments).
    final_confidence: float

    # Whether this detection flows to grade computation.
    # UNTRUSTED → False.  All other tiers → True.
    accepted: bool

    # Snapshot of thresholds applied at decision time (for config diff auditing).
    threshold_snapshot: Dict[str, float]

    # Optional human-readable note (e.g. "VLM overruled: YOLO conf=0.72 > 0.60").
    notes: str = ""


# ---------------------------------------------------------------------------
# Severity normalisation helpers
# ---------------------------------------------------------------------------

_SEVERITY_STRING_TO_FLOAT: Dict[str, float] = {
    "negligible": 0.1,
    "minor": 0.3,
    "moderate": 0.5,
    "major": 0.7,
    "severe": 0.9,
}


def _normalize_vlm_severity(severity: Any) -> Optional[float]:
    if severity is None:
        return None
    if isinstance(severity, str):
        return _SEVERITY_STRING_TO_FLOAT.get(severity.lower())
    return None


def _normalize_gemma_severity(severity: Any) -> Optional[float]:
    if severity is None:
        return None
    try:
        clamped = max(1.0, min(10.0, float(severity)))
        return (clamped - 1.0) / 9.0
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Metric computation functions
# ---------------------------------------------------------------------------

def compute_localization_agreement(detection: Dict[str, Any]) -> Optional[float]:
    """Compute cross-stage localization IoU from a fused detection dict.

    Reads:
      - ``matched_diff_iou``: stored when a clean-cover diff region matched
      - ``matched_vlm_iou``: stored when a VLM bbox was compared to the YOLO bbox
      - ``matched_dino_iou``: stored when a DINO reference anomaly matched

    Returns the best observed cross-stage IoU, or None if the detection was
    only seen by one stage (localization stability is then unknown).
    """
    ious: List[float] = []

    for key in ("matched_diff_iou", "matched_vlm_iou", "matched_dino_iou"):
        raw = detection.get(key)
        if raw is None:
            continue
        try:
            v = float(raw)
            if v > 0:
                ious.append(v)
        except (TypeError, ValueError):
            pass

    return max(ious) if ious else None


def compute_class_consensus(detection: Dict[str, Any]) -> float:
    """Compute fraction of pipeline sources agreeing on the class label.

    Sources considered:
      - VLM class via ``vlm_class`` or ``reclassified_class``
        (same class = 1.0, adjacent reclassification = 0.75, unrelated = 0.0)
      - Heuristics via ``heuristic_decision``
        (accept = 1.0, escalate = 0.5, reject = 0.0)

    Returns 0.0–1.0 where 1.0 means all sources agree.
    """
    primary_class = detection.get("class_name", "")
    if not primary_class:
        return 0.5  # No class info — neutral

    votes: List[float] = []

    # VLM agreement
    vlm_class = detection.get("vlm_class") or detection.get("reclassified_class")
    if vlm_class is not None:
        votes.append(class_consensus_credit(primary_class, str(vlm_class)))

    # Heuristics agreement
    heuristic_decision = detection.get("heuristic_decision")
    if heuristic_decision == "accept":
        votes.append(1.0)
    elif heuristic_decision == "escalate":
        votes.append(0.5)
    elif heuristic_decision == "reject":
        votes.append(0.0)
    # None → no heuristics data, don't add a vote

    if not votes:
        return 1.0
    return sum(votes) / len(votes)


def compute_severity_stability(detection: Dict[str, Any]) -> Optional[float]:
    """Compute stability of severity estimates across pipeline sources.

    Normalizes all severity signals to [0, 1]:
      - VLM severity strings: negligible=0.1, minor=0.3, moderate=0.5,
        major=0.7, severe=0.9
      - Gemma severity (int 1–10): (value − 1) / 9
      - Heuristics ``heuristic_severity_signal``: already 0–1

    Returns 1.0 when all sources agree, approaching 0.0 for maximum spread.
    Returns None when fewer than 2 severity sources are available.
    """
    signals: List[float] = []

    vlm_sev = _normalize_vlm_severity(detection.get("vlm_severity"))
    if vlm_sev is not None:
        signals.append(vlm_sev)

    gemma_sev = _normalize_gemma_severity(detection.get("gemma_severity"))
    if gemma_sev is not None:
        signals.append(gemma_sev)

    h_sev = detection.get("heuristic_severity_signal")
    if h_sev is not None:
        try:
            signals.append(float(h_sev))
        except (TypeError, ValueError):
            pass

    if len(signals) < 2:
        return None  # Can't measure stability with only one source

    spread = max(signals) - min(signals)
    return max(0.0, 1.0 - spread)


def _first_present(detection: Dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = detection.get(key)
        if value is not None:
            return value
    return None


def _optional_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def compute_refutation_score(
    detection: Dict[str, Any],
    config: AcceptanceConfig,
) -> float:
    """Compute the combined refutation strength for a detection.

    Accumulates weighted evidence that this detection is a false positive:
      - VLM negative confidence adjustment below threshold (+0.20–0.45)
      - VLM explicit rejection flag (+0.40)
      - Heuristics rejection decision (+0.45)
      - M2F mask quality well below threshold (+0.00–0.20)

    Returns 0.0 (no refutation) to 1.0 (unanimously rejected).
    """
    score = 0.0

    # VLM confidence adjustment refutation
    vlm_adj = _first_present(
        detection,
        "vlm_confidence_adjustment",
        "confidence_adjustment",
    )
    if vlm_adj is not None:
        try:
            adj = float(vlm_adj)
            if adj < config.vlm_negative_adj_threshold:
                depth = abs(adj - config.vlm_negative_adj_threshold)
                score += min(0.45, 0.20 + depth * 2.0)
        except (TypeError, ValueError):
            pass

    # VLM explicit rejection
    if detection.get("vlm_rejected"):
        score += 0.40

    # Heuristics rejection
    if detection.get("heuristic_decision") == "reject":
        score += 0.45

    # M2F mask quality deficiency
    mask_quality = detection.get("mask_quality_score")
    if mask_quality is not None:
        try:
            mq = float(mask_quality)
            if mq < config.m2f_quality_threshold:
                deficiency = (config.m2f_quality_threshold - mq) / config.m2f_quality_threshold
                score += 0.20 * deficiency
        except (TypeError, ValueError):
            pass

    return min(1.0, score)


# ---------------------------------------------------------------------------
# Trust Assigner
# ---------------------------------------------------------------------------

class TrustAssigner:
    """Computes TrustTier from ConsensusMetrics using AcceptanceConfig thresholds.

    The single place where trust assignment logic lives.  After all pipeline
    stages have run, call ``assign()`` for each detection to get a
    DecisionRecord that can be forwarded to the grade engine or dropped.

    Example::

        assigner = TrustAssigner()
        records = [assigner.assign(d) for d in fused_detections]
        accepted = [r for r in records if r.accepted]
    """

    def __init__(self, config: Optional[AcceptanceConfig] = None) -> None:
        self.config = config or AcceptanceConfig()

    # ── Public API ──────────────────────────────────────────────────────────

    def build_metrics(self, detection: Dict[str, Any]) -> ConsensusMetrics:
        """Extract and compute all consensus metrics from a fused detection dict."""
        cfg = self.config

        localization_iou = compute_localization_agreement(detection)
        class_consensus = compute_class_consensus(detection)
        severity_stability = compute_severity_stability(detection)
        refutation_score = compute_refutation_score(detection, cfg)

        stage_count = detection.get("consensus_count", 0)
        if not is_strict_int(stage_count):
            stage_count = int(stage_count) if stage_count else 0

        mask_quality = detection.get("mask_quality_score")
        try:
            mask_quality = float(mask_quality) if mask_quality is not None else None
        except (TypeError, ValueError):
            mask_quality = None
        has_mask = mask_quality is not None and mask_quality > 0

        # Use yolo_confidence if available; fall back to current confidence
        yolo_conf = detection.get("yolo_confidence", detection.get("confidence", 0.0))
        try:
            yolo_conf = float(yolo_conf)
        except (TypeError, ValueError):
            yolo_conf = 0.0

        vlm_adj_raw = _first_present(
            detection,
            "vlm_confidence_adjustment",
            "confidence_adjustment",
        )
        try:
            vlm_adj: Optional[float] = float(vlm_adj_raw) if vlm_adj_raw is not None else None
        except (TypeError, ValueError):
            vlm_adj = None

        return ConsensusMetrics(
            localization_iou=localization_iou,
            class_consensus=class_consensus,
            severity_stability=severity_stability,
            refutation_score=refutation_score,
            stage_count=stage_count,
            mask_quality=mask_quality,
            has_mask=has_mask,
            yolo_confidence=yolo_conf,
            vlm_confidence_adjustment=vlm_adj,
            heuristic_decision=detection.get("heuristic_decision"),
            heuristic_class_match=(
                float(detection["heuristic_class_match"])
                if detection.get("heuristic_class_match") is not None else None
            ),
            vlm_severity_normalized=_normalize_vlm_severity(detection.get("vlm_severity")),
            gemma_severity_normalized=_normalize_gemma_severity(detection.get("gemma_severity")),
            dino_heat_score=_optional_float(detection.get("dino_heat_score")),
            dino_heat_percentile=_optional_float(detection.get("dino_heat_percentile")),
            dino_heat_overlap_min=_optional_float(detection.get("dino_heat_overlap_min")),
        )

    def assign(
        self,
        detection: Dict[str, Any],
        detection_id: Optional[str] = None,
    ) -> DecisionRecord:
        """Compute TrustTier and build an audit DecisionRecord.

        Args:
            detection: Fused detection dict from ThreeWayFusion (or raw YOLO dict).
                       Must have at minimum: ``class_name``, ``confidence``.
            detection_id: Optional override for the record ID.
                          Defaults to ``detection["id"]`` or ``detection["detection_id"]``.
        """
        det_id = (
            detection_id
            or detection.get("id")
            or detection.get("detection_id")
            or ""
        )
        defect_class = detection.get("class_name", "unknown")
        base_conf = 0.0
        try:
            base_conf = float(detection.get("confidence", 0.0))
        except (TypeError, ValueError):
            pass

        metrics = self.build_metrics(detection)
        tier, reason_codes = self._compute_tier(metrics, detection, base_conf)

        return DecisionRecord(
            detection_id=det_id,
            defect_class=defect_class,
            trust_tier=tier,
            reason_codes=reason_codes,
            metrics=metrics,
            final_confidence=base_conf,
            accepted=(tier != TrustTier.UNTRUSTED),
            threshold_snapshot=self._threshold_snapshot(),
        )

    # ── Internal helpers ────────────────────────────────────────────────────

    def _threshold_snapshot(self) -> Dict[str, float]:
        cfg = self.config
        return {
            "localization_iou_threshold": cfg.localization_iou_threshold,
            "class_consensus_threshold": cfg.class_consensus_threshold,
            "severity_stability_threshold": cfg.severity_stability_threshold,
            "refutation_untrusted_threshold": cfg.refutation_untrusted_threshold,
            "refutation_marginal_threshold": cfg.refutation_marginal_threshold,
            "m2f_quality_threshold": cfg.m2f_quality_threshold,
            "m2f_strong_quality": cfg.m2f_strong_quality,
            "min_yolo_only_conf": cfg.min_yolo_only_conf,
            "vlm_negative_adj_threshold": cfg.vlm_negative_adj_threshold,
            "strong_yolo_conf": cfg.strong_yolo_conf,
            "critical_class_conf_override": cfg.critical_class_conf_override,
        }

    def _compute_tier(
        self,
        metrics: ConsensusMetrics,
        detection: Dict[str, Any],
        base_conf: float,
    ) -> Tuple[TrustTier, List[ReasonCode]]:
        """Core tier computation.

        Precedence:
          1. Hard-reject conditions → UNTRUSTED immediately
          2. Compute base tier from stage_count
          3. Apply degrading signals (localization, class, severity, mild refutation)
          4. Annotate positive signals (diff confirmed, critical override)
        """
        codes: List[ReasonCode] = []
        cfg = self.config

        # ── 1. Hard rejects → UNTRUSTED ────────────────────────────────────

        if detection.get("heuristic_active_rejected") or detection.get("heuristic_rejected"):
            codes.append(ReasonCode.HEURISTIC_REJECT)
            return TrustTier.UNTRUSTED, codes

        if metrics.refutation_score >= cfg.refutation_untrusted_threshold:
            if detection.get("heuristic_decision") == "reject":
                codes.append(ReasonCode.HEURISTIC_REJECT)
            is_vlm_refuted = (
                detection.get("vlm_rejected")
                or (
                    metrics.vlm_confidence_adjustment is not None
                    and metrics.vlm_confidence_adjustment < cfg.vlm_negative_adj_threshold
                )
            )
            if is_vlm_refuted:
                code = (
                    ReasonCode.VLM_OVERRULED
                    if detection.get("vlm_disagreement")
                    else ReasonCode.VLM_REFUTED
                )
                codes.append(code)
            if not codes:
                # Refutation score hit threshold but no specific source flagged —
                # use the mask quality deficiency as the driver.
                codes.append(ReasonCode.MASK_QUALITY_LOW)
            return TrustTier.UNTRUSTED, codes

        # Reference signals (clean-cover diff / DINO anomaly overlap) form an
        # existence-only corroboration tier: they exempt the existence gate and
        # lift the trust tier, but never count toward the grading consensus bar
        # (consensus_count), which requires a VLM verdict.
        sources = detection.get("consensus_sources", [])
        source_set = {str(source) for source in sources}
        has_clean_diff_evidence = bool(detection.get("clean_diff_evidence"))
        has_dino_evidence = bool(detection.get("dino_reference_evidence"))
        has_reference_evidence = has_clean_diff_evidence or has_dino_evidence
        has_reference_consensus_source = bool(
            {"clean_diff", "dino_reference_delta"} & source_set
        )
        reference_localization_ok = (
            metrics.localization_iou is None
            or metrics.localization_iou >= cfg.localization_iou_threshold
        )
        reference_evidence_can_lift = (
            has_reference_evidence
            and not has_reference_consensus_source
            and reference_localization_ok
        )
        reference_only_localization = (
            has_reference_evidence
            and not has_reference_consensus_source
            and detection.get("matched_vlm_iou") is None
        )

        # Low-confidence YOLO-only: existence gate
        is_yolo_only = (
            metrics.stage_count <= 1
            and "vlm" not in source_set
            and "clean_diff" not in source_set
            and not reference_evidence_can_lift
        )
        if is_yolo_only and base_conf < cfg.min_yolo_only_conf:
            codes.append(ReasonCode.EXISTENCE_GATE_FAILED)
            codes.append(ReasonCode.CONFIDENCE_LOW)
            return TrustTier.UNTRUSTED, codes

        # ── 2. Base tier from stage count ───────────────────────────────────

        # Reference corroboration counts as one extra agreeing stage for trust
        # purposes only (unless a reference source already sits in
        # consensus_sources, as for standalone diff/DINO detections).
        effective_stage_count = metrics.stage_count
        if reference_evidence_can_lift:
            effective_stage_count += 1

        if effective_stage_count >= 3:
            tier: TrustTier = TrustTier.HIGH
            codes.append(ReasonCode.FULL_CONSENSUS)
        elif effective_stage_count == 2:
            tier = TrustTier.CONFIRMED
            codes.append(ReasonCode.CROSS_STAGE_CONFIRMED)
        else:
            tier = TrustTier.MARGINAL
            if sources == ["clean_diff"]:
                codes.append(ReasonCode.DIFF_ONLY)
            else:
                codes.append(ReasonCode.YOLO_ONLY)

        # Positive annotations (don't change tier, just document)
        if "clean_diff" in sources or has_clean_diff_evidence:
            codes.append(ReasonCode.DIFF_CONFIRMED)
        if has_dino_evidence:
            codes.append(ReasonCode.DINO_CORROBORATED)
        if detection.get("source") == "critical_override":
            codes.append(ReasonCode.CRITICAL_OVERRIDE)

        # ── 3. Degrading signals ─────────────────────────────────────────────

        # Mask quality below threshold
        if (
            metrics.mask_quality is not None
            and metrics.mask_quality < cfg.m2f_quality_threshold
        ):
            codes.append(ReasonCode.MASK_QUALITY_LOW)
            tier = _degrade(tier, TrustTier.HIGH, TrustTier.CONFIRMED)

        # Localization stability
        if (
            metrics.localization_iou is not None
            and metrics.localization_iou < cfg.localization_iou_threshold
        ):
            codes.append(ReasonCode.LOCALIZATION_UNSTABLE)
            if not reference_only_localization:
                tier = _degrade(tier, TrustTier.CONFIRMED, TrustTier.MARGINAL)

        # Class consensus
        if metrics.class_consensus < cfg.class_consensus_threshold:
            codes.append(ReasonCode.CLASS_DISAGREEMENT)
            tier = _degrade(tier, TrustTier.HIGH, TrustTier.CONFIRMED)

        # Severity stability
        if (
            metrics.severity_stability is not None
            and metrics.severity_stability < cfg.severity_stability_threshold
        ):
            codes.append(ReasonCode.SEVERITY_UNSTABLE)
            tier = _degrade(tier, TrustTier.HIGH, TrustTier.CONFIRMED)

        # Mild refutation → degrade but don't UNTRUSTED
        if metrics.refutation_score >= cfg.refutation_marginal_threshold:
            if detection.get("heuristic_decision") == "escalate":
                codes.append(ReasonCode.HEURISTIC_ESCALATE)
            is_vlm_neg = (
                metrics.vlm_confidence_adjustment is not None
                and metrics.vlm_confidence_adjustment < cfg.vlm_negative_adj_threshold
            )
            if is_vlm_neg:
                code = (
                    ReasonCode.VLM_OVERRULED
                    if detection.get("vlm_disagreement")
                    else ReasonCode.VLM_REFUTED
                )
                if code not in codes:
                    codes.append(code)
            if tier not in (TrustTier.UNTRUSTED, TrustTier.MARGINAL):
                tier = TrustTier.MARGINAL
        elif detection.get("heuristic_decision") == "escalate":
            codes.append(ReasonCode.HEURISTIC_ESCALATE)

        # Low confidence annotation (informational — already caught by existence gate)
        if base_conf < cfg.yolo_low_priority_min_conf and ReasonCode.CONFIDENCE_LOW not in codes:
            codes.append(ReasonCode.CONFIDENCE_LOW)

        return tier, codes


def _degrade(
    current: TrustTier,
    from_tier: TrustTier,
    to_tier: TrustTier,
) -> TrustTier:
    """Degrade ``current`` from ``from_tier`` to ``to_tier`` if applicable.

    Only degrades if current tier is at or above ``from_tier`` and the
    resulting tier would be a downgrade (never upgrades).
    """
    tier_order = [TrustTier.UNTRUSTED, TrustTier.MARGINAL, TrustTier.CONFIRMED, TrustTier.HIGH]
    current_rank = tier_order.index(current)
    from_rank = tier_order.index(from_tier)
    to_rank = tier_order.index(to_tier)

    # Only degrade if we're at or above the from_tier and to_tier is lower
    if current_rank >= from_rank and to_rank < current_rank:
        return to_tier
    return current
