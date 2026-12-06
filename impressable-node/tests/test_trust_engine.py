"""
Tests for the Trust Engine — threshold-based trust tier assignment.

Exercises:
  - AcceptanceConfig defaults and custom overrides
  - compute_localization_agreement()
  - compute_class_consensus()
  - compute_severity_stability()
  - compute_refutation_score()
  - TrustAssigner.assign() for all tier paths
  - DecisionRecord carries quantitative evidence (not just reason labels)
  - Correct ReasonCode annotations per decision path
  - Custom AcceptanceConfig wires through to all decisions
"""

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.services.trust_engine import (
    AcceptanceConfig,
    ConsensusMetrics,
    DecisionRecord,
    ReasonCode,
    TrustAssigner,
    TrustTier,
    _degrade,
    compute_class_consensus,
    compute_localization_agreement,
    compute_refutation_score,
    compute_severity_stability,
)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

def _det(
    class_name: str = "crease_bend",
    confidence: float = 0.70,
    consensus_count: int = 1,
    consensus_sources: list | None = None,
    yolo_confidence: float | None = None,
    vlm_confidence_adjustment: float | None = None,
    vlm_rejected: bool = False,
    vlm_disagreement: bool = False,
    vlm_class: str | None = None,
    reclassified_class: str | None = None,
    vlm_severity: str | None = None,
    gemma_severity: int | None = None,
    mask_quality_score: float | None = None,
    heuristic_decision: str | None = None,
    heuristic_class_match: float | None = None,
    heuristic_severity_signal: float | None = None,
    matched_diff_iou: float | None = None,
    matched_vlm_iou: float | None = None,
    source: str = "yolo",
    detection_id: str = "det_001",
) -> dict:
    """Minimal detection dict factory for tests."""
    d: dict = {
        "id": detection_id,
        "class_name": class_name,
        "confidence": confidence,
        "consensus_count": consensus_count,
        "consensus_sources": consensus_sources if consensus_sources is not None else [source],
        "source": source,
        "yolo_confidence": yolo_confidence if yolo_confidence is not None else confidence,
    }
    if vlm_confidence_adjustment is not None:
        d["vlm_confidence_adjustment"] = vlm_confidence_adjustment
    if vlm_rejected:
        d["vlm_rejected"] = True
    if vlm_disagreement:
        d["vlm_disagreement"] = True
    if vlm_class:
        d["vlm_class"] = vlm_class
    if reclassified_class:
        d["reclassified_class"] = reclassified_class
    if vlm_severity:
        d["vlm_severity"] = vlm_severity
    if gemma_severity is not None:
        d["gemma_severity"] = gemma_severity
    if mask_quality_score is not None:
        d["mask_quality_score"] = mask_quality_score
    if heuristic_decision:
        d["heuristic_decision"] = heuristic_decision
    if heuristic_class_match is not None:
        d["heuristic_class_match"] = heuristic_class_match
    if heuristic_severity_signal is not None:
        d["heuristic_severity_signal"] = heuristic_severity_signal
    if matched_diff_iou is not None:
        d["matched_diff_iou"] = matched_diff_iou
    if matched_vlm_iou is not None:
        d["matched_vlm_iou"] = matched_vlm_iou
    return d


# ---------------------------------------------------------------------------
# AcceptanceConfig
# ---------------------------------------------------------------------------

class TestAcceptanceConfig:
    def test_defaults_match_pipeline_constants(self):
        cfg = AcceptanceConfig()
        # These values must match the constants in premium_pipeline.py and detection_fusion.py
        assert cfg.m2f_quality_threshold == 0.35
        assert cfg.critical_class_conf_override == 0.45
        assert cfg.min_yolo_only_conf == 0.50
        assert cfg.min_diff_only_conf == 0.40
        assert cfg.vlm_negative_adj_threshold == -0.10
        assert cfg.strong_yolo_conf == 0.60
        assert cfg.m2f_strong_quality == 0.50
        assert cfg.iou_yolo_diff_match == 0.20
        assert cfg.iou_yolo_vlm_match == 0.30
        assert cfg.override_share_alarm == 0.35

    def test_custom_override(self):
        cfg = AcceptanceConfig(m2f_quality_threshold=0.50, min_yolo_only_conf=0.60)
        assert cfg.m2f_quality_threshold == 0.50
        assert cfg.min_yolo_only_conf == 0.60
        # Unchanged fields keep defaults
        assert cfg.vlm_negative_adj_threshold == -0.10


# ---------------------------------------------------------------------------
# compute_localization_agreement
# ---------------------------------------------------------------------------

class TestComputeLocalizationAgreement:
    def test_single_stage_returns_none(self):
        det = _det()
        assert compute_localization_agreement(det) is None

    def test_diff_iou_stored(self):
        det = _det(matched_diff_iou=0.45)
        assert compute_localization_agreement(det) == pytest.approx(0.45)

    def test_vlm_iou_stored(self):
        det = _det(matched_vlm_iou=0.62)
        assert compute_localization_agreement(det) == pytest.approx(0.62)

    def test_returns_max_of_available_ious(self):
        det = _det(matched_diff_iou=0.40, matched_vlm_iou=0.55)
        assert compute_localization_agreement(det) == pytest.approx(0.55)

    def test_zero_iou_ignored(self):
        det = _det(matched_diff_iou=0.0)
        assert compute_localization_agreement(det) is None

    def test_invalid_value_skipped(self):
        det = _det()
        det["matched_diff_iou"] = "bad"
        assert compute_localization_agreement(det) is None


# ---------------------------------------------------------------------------
# compute_class_consensus
# ---------------------------------------------------------------------------

class TestComputeClassConsensus:
    def test_yolo_only_full_agreement(self):
        det = _det(class_name="crease_bend")
        # YOLO alone = 1.0
        assert compute_class_consensus(det) == pytest.approx(1.0)

    def test_vlm_agrees(self):
        det = _det(class_name="crease_bend", vlm_class="crease_bend")
        # YOLO + VLM both agree → 1.0
        assert compute_class_consensus(det) == pytest.approx(1.0)

    def test_vlm_reclassified_partial_credit(self):
        det = _det(class_name="crease_bend", vlm_class="spine_stress")
        # Adjacent VLM correction keeps partial agreement.
        assert compute_class_consensus(det) == pytest.approx(0.75)

    def test_non_adjacent_vlm_reclassification_disagrees(self):
        det = _det(class_name="crease_bend", vlm_class="stain")
        assert compute_class_consensus(det) == pytest.approx(0.0)

    def test_heuristic_accept_agrees(self):
        det = _det(class_name="crease_bend", heuristic_decision="accept")
        assert compute_class_consensus(det) == pytest.approx(1.0)

    def test_heuristic_reject_disagrees(self):
        det = _det(class_name="crease_bend", heuristic_decision="reject")
        assert compute_class_consensus(det) == pytest.approx(0.0)

    def test_heuristic_escalate_partial(self):
        det = _det(class_name="foxing", heuristic_decision="escalate")
        assert compute_class_consensus(det) == pytest.approx(0.5)

    def test_all_three_agree(self):
        det = _det(class_name="stain", vlm_class="stain", heuristic_decision="accept")
        # YOLO=1.0, VLM=1.0, heuristics=1.0 → 1.0
        assert compute_class_consensus(det) == pytest.approx(1.0)

    def test_all_three_disagree(self):
        det = _det(class_name="stain", vlm_class="foxing", heuristic_decision="reject")
        # Adjacent VLM label is plausible, but heuristic reject still pulls down.
        assert compute_class_consensus(det) == pytest.approx(0.375)

    def test_empty_class_name(self):
        det = _det(class_name="")
        assert compute_class_consensus(det) == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# compute_severity_stability
# ---------------------------------------------------------------------------

class TestComputeSeverityStability:
    def test_single_source_returns_none(self):
        det = _det(vlm_severity="minor")
        assert compute_severity_stability(det) is None

    def test_two_sources_agree(self):
        # minor=0.3, gemma=3 → (3-1)/9 ≈ 0.222; spread ≈ 0.078
        det = _det(vlm_severity="minor", gemma_severity=3)
        stab = compute_severity_stability(det)
        assert stab is not None
        assert stab > 0.85  # Very close values → stable

    def test_two_sources_wildly_disagree(self):
        # minor=0.3 vs severe=0.9; spread=0.6 → stability=0.4
        det = _det(vlm_severity="minor")
        det["heuristic_severity_signal"] = 0.9
        stab = compute_severity_stability(det)
        assert stab is not None
        assert stab == pytest.approx(0.4)

    def test_three_sources_agree(self):
        # moderate=0.5, gemma=6 → 5/9≈0.556, heuristic=0.5
        det = _det(vlm_severity="moderate", gemma_severity=6)
        det["heuristic_severity_signal"] = 0.5
        stab = compute_severity_stability(det)
        assert stab is not None
        assert stab > 0.90  # All very close to 0.5

    def test_invalid_gemma_severity_skipped(self):
        det = _det(vlm_severity="minor")
        det["gemma_severity"] = "bad"
        assert compute_severity_stability(det) is None

    def test_stability_floor_zero(self):
        # negligible=0.1, heuristic=1.0 → spread=0.9 → stability=0.1
        det = _det(vlm_severity="negligible")
        det["heuristic_severity_signal"] = 1.0
        stab = compute_severity_stability(det)
        assert stab == pytest.approx(0.1)


# ---------------------------------------------------------------------------
# compute_refutation_score
# ---------------------------------------------------------------------------

class TestComputeRefutationScore:
    def test_no_refutation_signals(self):
        cfg = AcceptanceConfig()
        det = _det()
        assert compute_refutation_score(det, cfg) == pytest.approx(0.0)

    def test_vlm_mild_negative_adjustment(self):
        cfg = AcceptanceConfig()
        # adj = -0.15, threshold = -0.10 → depth=0.05 → score=0.20+0.10=0.30
        det = _det(vlm_confidence_adjustment=-0.15)
        score = compute_refutation_score(det, cfg)
        assert score == pytest.approx(0.20 + 0.05 * 2.0, abs=1e-6)

    def test_vlm_strong_negative_adjustment(self):
        cfg = AcceptanceConfig()
        # adj = -0.40 → depth=0.30 → 0.20+0.60=0.80 → capped at 0.45
        det = _det(vlm_confidence_adjustment=-0.40)
        score = compute_refutation_score(det, cfg)
        assert score == pytest.approx(0.45, abs=1e-6)

    def test_vlm_explicit_rejection(self):
        cfg = AcceptanceConfig()
        det = _det(vlm_rejected=True)
        assert compute_refutation_score(det, cfg) == pytest.approx(0.40)

    def test_heuristic_rejection(self):
        cfg = AcceptanceConfig()
        det = _det(heuristic_decision="reject")
        assert compute_refutation_score(det, cfg) == pytest.approx(0.45)

    def test_vlm_rejected_plus_heuristic_reject_above_untrusted_threshold(self):
        # vlm_rejected (+0.40) + heuristic reject (+0.45) = 0.85
        # That exceeds the untrusted threshold (0.70) — the point is it drives UNTRUSTED
        cfg = AcceptanceConfig()
        det = _det(vlm_rejected=True, heuristic_decision="reject")
        score = compute_refutation_score(det, cfg)
        assert score == pytest.approx(0.85)
        assert score >= cfg.refutation_untrusted_threshold

    def test_low_mask_quality_contribution(self):
        cfg = AcceptanceConfig()
        # mask_quality=0.0, threshold=0.35 → deficiency=1.0 → +0.20
        det = _det(mask_quality_score=0.0)
        score = compute_refutation_score(det, cfg)
        assert score == pytest.approx(0.20)

    def test_mask_quality_above_threshold_no_contribution(self):
        cfg = AcceptanceConfig()
        det = _det(mask_quality_score=0.80)
        assert compute_refutation_score(det, cfg) == pytest.approx(0.0)

    def test_custom_threshold_changes_score(self):
        cfg = AcceptanceConfig(vlm_negative_adj_threshold=-0.20)
        # adj = -0.15 is now ABOVE the threshold → no refutation
        det = _det(vlm_confidence_adjustment=-0.15)
        assert compute_refutation_score(det, cfg) == pytest.approx(0.0)

    def test_explicit_zero_vlm_adjustment_does_not_fall_through_to_legacy_key(self):
        cfg = AcceptanceConfig()
        det = _det(vlm_confidence_adjustment=0.0)
        det["confidence_adjustment"] = -0.50

        assert compute_refutation_score(det, cfg) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# TrustAssigner — tier paths
# ---------------------------------------------------------------------------

class TestTrustAssignerTiers:
    def setup_method(self):
        self.assigner = TrustAssigner()

    # HIGH tier

    def test_three_stage_consensus_high(self):
        det = _det(
            confidence=0.80,
            consensus_count=3,
            consensus_sources=["yolo", "vlm", "clean_diff"],
            matched_diff_iou=0.55,
        )
        record = self.assigner.assign(det)
        assert record.trust_tier == TrustTier.HIGH
        assert record.accepted is True
        assert ReasonCode.FULL_CONSENSUS in record.reason_codes
        assert ReasonCode.DIFF_CONFIRMED in record.reason_codes

    # CONFIRMED tier

    def test_two_stage_confirmed(self):
        det = _det(
            confidence=0.72,
            consensus_count=2,
            consensus_sources=["yolo", "vlm"],
        )
        record = self.assigner.assign(det)
        assert record.trust_tier == TrustTier.CONFIRMED
        assert record.accepted is True
        assert ReasonCode.CROSS_STAGE_CONFIRMED in record.reason_codes

    def test_high_degraded_to_confirmed_by_mask_quality(self):
        det = _det(
            confidence=0.80,
            consensus_count=3,
            consensus_sources=["yolo", "vlm", "clean_diff"],
            matched_diff_iou=0.55,
            # Mask quality just below threshold
            mask_quality_score=0.20,
        )
        record = self.assigner.assign(det)
        assert record.trust_tier == TrustTier.CONFIRMED
        assert ReasonCode.MASK_QUALITY_LOW in record.reason_codes

    def test_high_degraded_to_confirmed_by_class_disagreement(self):
        det = _det(
            confidence=0.80,
            consensus_count=3,
            consensus_sources=["yolo", "vlm", "clean_diff"],
            matched_diff_iou=0.55,
            # VLM reclassified → class consensus = (1.0+0.5+0?)/n < 0.60
            vlm_class="surface_wear",
            heuristic_decision="reject",
        )
        record = self.assigner.assign(det)
        assert ReasonCode.CLASS_DISAGREEMENT in record.reason_codes
        # check the metric value is present
        assert record.metrics.class_consensus < self.assigner.config.class_consensus_threshold

    def test_high_degraded_to_confirmed_by_severity_unstable(self):
        det = _det(
            confidence=0.80,
            consensus_count=3,
            consensus_sources=["yolo", "vlm", "clean_diff"],
            matched_diff_iou=0.55,
            vlm_severity="minor",  # normalizes to 0.3
            gemma_severity=10,     # (10-1)/9 = 1.0 after norm → spread=0.7, stability=0.3
        )
        # spread=0.7 → stability=0.3 < threshold 0.4
        record = self.assigner.assign(det)
        assert ReasonCode.SEVERITY_UNSTABLE in record.reason_codes
        assert record.metrics.severity_stability is not None
        assert record.metrics.severity_stability < 0.40

    # MARGINAL tier

    def test_yolo_only_marginal(self):
        det = _det(
            confidence=0.60,
            consensus_count=1,
            consensus_sources=["yolo"],
        )
        record = self.assigner.assign(det)
        assert record.trust_tier == TrustTier.MARGINAL
        assert record.accepted is True
        assert ReasonCode.YOLO_ONLY in record.reason_codes

    def test_diff_only_marginal(self):
        det = _det(
            confidence=0.65,
            consensus_count=1,
            consensus_sources=["clean_diff"],
            source="clean_diff",
        )
        record = self.assigner.assign(det)
        assert record.trust_tier == TrustTier.MARGINAL
        assert ReasonCode.DIFF_ONLY in record.reason_codes

    def test_confirmed_degraded_to_marginal_by_bad_localization(self):
        det = _det(
            confidence=0.75,
            consensus_count=2,
            consensus_sources=["yolo", "clean_diff"],
            # Cross-stage IoU below localization threshold (0.30)
            matched_diff_iou=0.18,
        )
        record = self.assigner.assign(det)
        assert record.trust_tier == TrustTier.MARGINAL
        assert ReasonCode.LOCALIZATION_UNSTABLE in record.reason_codes
        assert record.metrics.localization_iou == pytest.approx(0.18)

    def test_mild_refutation_degrades_to_marginal(self):
        cfg = AcceptanceConfig(
            refutation_marginal_threshold=0.35,
            refutation_untrusted_threshold=0.70,
        )
        assigner = TrustAssigner(cfg)
        # mask quality 0.0 → refutation += 0.20 (below marginal threshold of 0.35)
        # VLM adj=-0.25 → depth=0.15 → 0.20+0.30=0.50... total > 0.35 → degrade
        det = _det(
            confidence=0.72,
            consensus_count=2,
            consensus_sources=["yolo", "vlm"],
            vlm_confidence_adjustment=-0.25,
            mask_quality_score=0.10,
        )
        record = assigner.assign(det)
        assert record.trust_tier == TrustTier.MARGINAL

    # UNTRUSTED tier

    def test_yolo_only_low_conf_untrusted(self):
        det = _det(
            confidence=0.35,  # below min_yolo_only_conf=0.50
            consensus_count=1,
            consensus_sources=["yolo"],
        )
        record = self.assigner.assign(det)
        assert record.trust_tier == TrustTier.UNTRUSTED
        assert record.accepted is False
        assert ReasonCode.EXISTENCE_GATE_FAILED in record.reason_codes
        assert ReasonCode.CONFIDENCE_LOW in record.reason_codes

    def test_heuristic_reject_plus_vlm_refuted_untrusted(self):
        det = _det(
            confidence=0.55,
            consensus_count=1,
            consensus_sources=["yolo"],
            heuristic_decision="reject",
            vlm_rejected=True,
        )
        record = self.assigner.assign(det)
        assert record.trust_tier == TrustTier.UNTRUSTED
        assert record.accepted is False
        assert ReasonCode.HEURISTIC_REJECT in record.reason_codes
        assert ReasonCode.VLM_REFUTED in record.reason_codes

    def test_active_heuristic_reject_untrusted_without_vlm(self):
        det = _det(
            confidence=0.92,
            consensus_count=1,
            consensus_sources=["yolo"],
            heuristic_decision="reject",
        )
        det["heuristic_active_rejected"] = True
        record = self.assigner.assign(det)
        assert record.trust_tier == TrustTier.UNTRUSTED
        assert record.accepted is False
        assert record.reason_codes == [ReasonCode.HEURISTIC_REJECT]

    def test_strong_vlm_refutation_untrusted(self):
        # VLM explicit rejection + negative adj → refutation >= untrusted threshold
        det = _det(
            confidence=0.55,
            consensus_count=1,
            consensus_sources=["yolo"],
            vlm_rejected=True,
            vlm_confidence_adjustment=-0.40,
        )
        record = self.assigner.assign(det)
        assert record.trust_tier == TrustTier.UNTRUSTED
        assert record.accepted is False

    def test_vlm_overruled_not_refuted_when_yolo_strong(self):
        # Strong YOLO + VLM disagrees → vlm_disagreement=True → VLM_OVERRULED not UNTRUSTED
        det = _det(
            confidence=0.75,
            consensus_count=2,
            consensus_sources=["yolo", "vlm"],
            yolo_confidence=0.75,  # > strong_yolo_conf=0.60
            vlm_confidence_adjustment=-0.20,
            vlm_disagreement=True,  # ThreeWayFusion set this
        )
        record = self.assigner.assign(det)
        # refutation from adj=-0.20: depth=0.10 → 0.20+0.20=0.40 → marginal range
        # should NOT be UNTRUSTED
        assert record.trust_tier != TrustTier.UNTRUSTED
        if ReasonCode.VLM_OVERRULED in record.reason_codes:
            assert ReasonCode.VLM_REFUTED not in record.reason_codes


# ---------------------------------------------------------------------------
# DecisionRecord carries quantitative evidence
# ---------------------------------------------------------------------------

class TestDecisionRecordEvidence:
    def test_record_carries_localization_iou(self):
        assigner = TrustAssigner()
        det = _det(
            consensus_count=2,
            consensus_sources=["yolo", "clean_diff"],
            matched_diff_iou=0.42,
        )
        record = assigner.assign(det)
        assert record.metrics.localization_iou == pytest.approx(0.42)

    def test_record_carries_class_consensus_value(self):
        assigner = TrustAssigner()
        det = _det(class_name="stain", vlm_class="foxing", heuristic_decision="reject")
        record = assigner.assign(det)
        assert record.metrics.class_consensus is not None
        assert record.metrics.class_consensus < 1.0

    def test_record_carries_refutation_score(self):
        assigner = TrustAssigner()
        det = _det(heuristic_decision="reject", vlm_rejected=True)
        record = assigner.assign(det)
        assert record.metrics.refutation_score > 0.0

    def test_record_carries_mask_quality(self):
        assigner = TrustAssigner()
        det = _det(mask_quality_score=0.28)
        record = assigner.assign(det)
        assert record.metrics.mask_quality == pytest.approx(0.28)

    def test_record_carries_threshold_snapshot(self):
        cfg = AcceptanceConfig(m2f_quality_threshold=0.40, min_yolo_only_conf=0.55)
        assigner = TrustAssigner(cfg)
        record = assigner.assign(_det())
        assert record.threshold_snapshot["m2f_quality_threshold"] == pytest.approx(0.40)
        assert record.threshold_snapshot["min_yolo_only_conf"] == pytest.approx(0.55)

    def test_threshold_snapshot_queryable(self):
        """Demonstrate the audit trail use-case: find decisions where IoU < 0.3."""
        assigner = TrustAssigner()
        detections = [
            _det("crease_bend", 0.72, matched_diff_iou=0.45, consensus_count=2,
                 consensus_sources=["yolo", "clean_diff"]),
            _det("stain", 0.60, matched_diff_iou=0.22, consensus_count=2,
                 consensus_sources=["yolo", "clean_diff"]),
            _det("foxing", 0.55, consensus_count=1, consensus_sources=["yolo"]),
        ]
        records = [assigner.assign(d) for d in detections]

        low_iou = [
            r for r in records
            if r.metrics.localization_iou is not None
            and r.metrics.localization_iou < 0.30
        ]
        assert len(low_iou) == 1
        assert low_iou[0].defect_class == "stain"
        assert ReasonCode.LOCALIZATION_UNSTABLE in low_iou[0].reason_codes

    def test_accepted_flag_false_for_untrusted(self):
        assigner = TrustAssigner()
        det = _det(confidence=0.30)  # below min_yolo_only_conf
        record = assigner.assign(det)
        assert record.accepted is False

    def test_accepted_flag_true_for_marginal(self):
        assigner = TrustAssigner()
        det = _det(confidence=0.60)
        record = assigner.assign(det)
        assert record.accepted is True


# ---------------------------------------------------------------------------
# Custom AcceptanceConfig wires through
# ---------------------------------------------------------------------------

class TestCustomConfig:
    def test_strict_iou_threshold_triggers_unstable(self):
        """Raising localization_iou_threshold from 0.30 to 0.60 should
        flag a detection with IoU=0.45 as LOCALIZATION_UNSTABLE."""
        cfg = AcceptanceConfig(localization_iou_threshold=0.60)
        assigner = TrustAssigner(cfg)
        det = _det(
            confidence=0.75,
            consensus_count=2,
            consensus_sources=["yolo", "clean_diff"],
            matched_diff_iou=0.45,  # above default 0.30 but below new 0.60
        )
        record = assigner.assign(det)
        assert ReasonCode.LOCALIZATION_UNSTABLE in record.reason_codes

    def test_lenient_iou_threshold_no_flag(self):
        """With threshold=0.10, IoU=0.22 should NOT trigger LOCALIZATION_UNSTABLE."""
        cfg = AcceptanceConfig(localization_iou_threshold=0.10)
        assigner = TrustAssigner(cfg)
        det = _det(
            confidence=0.75,
            consensus_count=2,
            consensus_sources=["yolo", "clean_diff"],
            matched_diff_iou=0.22,
        )
        record = assigner.assign(det)
        assert ReasonCode.LOCALIZATION_UNSTABLE not in record.reason_codes

    def test_strict_consensus_threshold(self):
        """Raising class_consensus_threshold to 0.90 flags any VLM reclassification."""
        cfg = AcceptanceConfig(class_consensus_threshold=0.90)
        assigner = TrustAssigner(cfg)
        # VLM agrees → consensus=1.0 → no flag
        det_ok = _det(vlm_class="crease_bend", class_name="crease_bend", confidence=0.70)
        record_ok = assigner.assign(det_ok)
        assert ReasonCode.CLASS_DISAGREEMENT not in record_ok.reason_codes

        # VLM reclassifies → consensus=0.75 < 0.90 → flag
        det_bad = _det(vlm_class="surface_wear", class_name="crease_bend", confidence=0.70)
        record_bad = assigner.assign(det_bad)
        assert ReasonCode.CLASS_DISAGREEMENT in record_bad.reason_codes

    def test_strict_refutation_threshold_keeps_marginal(self):
        """Raising refutation_untrusted_threshold means a single heuristic reject
        no longer pushes to UNTRUSTED."""
        cfg = AcceptanceConfig(refutation_untrusted_threshold=1.0)  # only reject with full score
        assigner = TrustAssigner(cfg)
        det = _det(heuristic_decision="reject", confidence=0.60)
        record = assigner.assign(det)
        # With threshold=1.0 and score=0.45, still MARGINAL not UNTRUSTED
        assert record.trust_tier != TrustTier.UNTRUSTED

    def test_lenient_yolo_only_conf_passes_low_conf(self):
        """Lowering min_yolo_only_conf allows weak YOLO detections through."""
        cfg = AcceptanceConfig(min_yolo_only_conf=0.20)
        assigner = TrustAssigner(cfg)
        det = _det(confidence=0.30, consensus_count=1, consensus_sources=["yolo"])
        record = assigner.assign(det)
        assert record.trust_tier != TrustTier.UNTRUSTED


# ---------------------------------------------------------------------------
# _degrade helper
# ---------------------------------------------------------------------------

class TestDegradeHelper:
    def test_degrade_high_to_confirmed(self):
        result = _degrade(TrustTier.HIGH, TrustTier.HIGH, TrustTier.CONFIRMED)
        assert result == TrustTier.CONFIRMED

    def test_degrade_confirmed_to_marginal(self):
        result = _degrade(TrustTier.CONFIRMED, TrustTier.CONFIRMED, TrustTier.MARGINAL)
        assert result == TrustTier.MARGINAL

    def test_no_degrade_below_from_tier(self):
        # Current=MARGINAL, from=CONFIRMED: since MARGINAL < CONFIRMED, no degrade
        result = _degrade(TrustTier.MARGINAL, TrustTier.CONFIRMED, TrustTier.MARGINAL)
        assert result == TrustTier.MARGINAL

    def test_no_upgrade(self):
        # from=MARGINAL, to=HIGH: should never upgrade
        result = _degrade(TrustTier.MARGINAL, TrustTier.MARGINAL, TrustTier.HIGH)
        assert result == TrustTier.MARGINAL

    def test_untrusted_not_changed(self):
        result = _degrade(TrustTier.UNTRUSTED, TrustTier.HIGH, TrustTier.CONFIRMED)
        assert result == TrustTier.UNTRUSTED


# ---------------------------------------------------------------------------
# build_metrics — smoke test for all ConsensusMetrics fields
# ---------------------------------------------------------------------------

class TestBuildMetrics:
    def test_full_detection_all_fields(self):
        assigner = TrustAssigner()
        det = _det(
            class_name="foxing",
            confidence=0.78,
            yolo_confidence=0.78,
            consensus_count=3,
            consensus_sources=["yolo", "vlm", "clean_diff"],
            matched_diff_iou=0.52,
            matched_vlm_iou=0.61,
            vlm_confidence_adjustment=0.05,
            vlm_severity="moderate",
            gemma_severity=5,
            mask_quality_score=0.68,
            heuristic_decision="accept",
            heuristic_class_match=0.72,
            heuristic_severity_signal=0.50,
        )
        det.update(
            {
                "dino_heat_score": "0.77",
                "dino_heat_percentile": 94,
                "dino_heat_overlap_min": "0.91",
            }
        )
        m = assigner.build_metrics(det)

        assert m.localization_iou == pytest.approx(0.61)  # max(0.52, 0.61)
        assert m.class_consensus == pytest.approx(1.0)    # all sources agree
        assert m.severity_stability is not None            # >=2 sources
        assert m.refutation_score == pytest.approx(0.0)   # no refutation signals
        assert m.stage_count == 3
        assert m.mask_quality == pytest.approx(0.68)
        assert m.has_mask is True
        assert m.yolo_confidence == pytest.approx(0.78)
        assert m.vlm_confidence_adjustment == pytest.approx(0.05)
        assert m.heuristic_decision == "accept"
        assert m.heuristic_class_match == pytest.approx(0.72)
        assert m.vlm_severity_normalized == pytest.approx(0.5)
        assert m.gemma_severity_normalized is not None
        assert m.dino_heat_score == pytest.approx(0.77)
        assert m.dino_heat_percentile == pytest.approx(94.0)
        assert m.dino_heat_overlap_min == pytest.approx(0.91)

    def test_minimal_detection_no_optionals(self):
        assigner = TrustAssigner()
        det = {"class_name": "stain", "confidence": 0.60}
        m = assigner.build_metrics(det)

        assert m.localization_iou is None
        assert m.severity_stability is None
        assert m.mask_quality is None
        assert m.has_mask is False
        assert m.vlm_confidence_adjustment is None
        assert m.heuristic_decision is None
        assert m.dino_heat_score is None
        assert m.dino_heat_percentile is None
        assert m.dino_heat_overlap_min is None
        assert m.stage_count == 0

    def test_metrics_preserve_explicit_zero_vlm_adjustment_over_legacy_key(self):
        assigner = TrustAssigner()
        det = _det(vlm_confidence_adjustment=0.0)
        det["confidence_adjustment"] = -0.50

        m = assigner.build_metrics(det)

        assert m.vlm_confidence_adjustment == pytest.approx(0.0)
        assert m.refutation_score == pytest.approx(0.0)

    def test_detection_id_fallback(self):
        assigner = TrustAssigner()
        det = {"class_name": "stain", "confidence": 0.60, "detection_id": "abc123"}
        record = assigner.assign(det)
        assert record.detection_id == "abc123"


# ---------------------------------------------------------------------------
# Reference existence-evidence tier (clean_diff_evidence / dino_reference_evidence)
# ---------------------------------------------------------------------------

class TestReferenceEvidenceTier:
    """Reference signals corroborate trust but never grading consensus.

    clean_diff_evidence / dino_reference_evidence are flags set by the harness
    merge stages; they must lift the trust tier and exempt the existence gate
    while consensus_count (the grading bar) stays untouched.
    """

    def setup_method(self):
        self.assigner = TrustAssigner()

    def test_diff_evidence_lifts_marginal_to_confirmed(self):
        base = _det(confidence=0.80, consensus_count=1, consensus_sources=["yolo"])
        corroborated = dict(base, clean_diff_evidence=True, matched_diff_iou=0.45)

        plain_record = self.assigner.assign(base)
        corroborated_record = self.assigner.assign(corroborated)

        assert plain_record.trust_tier == TrustTier.MARGINAL
        assert corroborated_record.trust_tier == TrustTier.CONFIRMED
        assert ReasonCode.DIFF_CONFIRMED in corroborated_record.reason_codes

    def test_dino_evidence_lifts_marginal_to_confirmed(self):
        det = _det(confidence=0.80, consensus_count=1, consensus_sources=["yolo"])
        det["dino_reference_evidence"] = True
        det["matched_dino_iou"] = 0.40

        record = self.assigner.assign(det)
        assert record.trust_tier == TrustTier.CONFIRMED
        assert ReasonCode.DINO_CORROBORATED in record.reason_codes

    def test_dino_evidence_lifts_detector_vlm_to_high(self):
        det = _det(
            confidence=0.80,
            consensus_count=2,
            consensus_sources=["vlm", "yolo"],
            matched_vlm_iou=0.60,
        )
        det["dino_reference_evidence"] = True
        det["matched_dino_iou"] = 0.50

        record = self.assigner.assign(det)
        assert record.trust_tier == TrustTier.HIGH
        assert ReasonCode.FULL_CONSENSUS in record.reason_codes

    def test_reference_evidence_exempts_existence_gate(self):
        det = _det(confidence=0.30, consensus_count=1, consensus_sources=["yolo"])
        det["dino_reference_evidence"] = True

        record = self.assigner.assign(det)
        assert record.trust_tier != TrustTier.UNTRUSTED
        assert ReasonCode.EXISTENCE_GATE_FAILED not in record.reason_codes

    def test_uncorroborated_low_conf_still_gated(self):
        det = _det(confidence=0.30, consensus_count=1, consensus_sources=["yolo"])
        record = self.assigner.assign(det)
        assert record.trust_tier == TrustTier.UNTRUSTED
        assert ReasonCode.EXISTENCE_GATE_FAILED in record.reason_codes

    def test_no_double_bump_when_reference_source_in_consensus(self):
        # Standalone diff detections carry clean_diff in consensus_sources;
        # the evidence flag must not add a second synthetic stage on top.
        det = _det(
            confidence=0.70,
            consensus_count=1,
            consensus_sources=["clean_diff"],
            source="clean_diff",
        )
        det["clean_diff_evidence"] = True

        record = self.assigner.assign(det)
        assert record.trust_tier == TrustTier.MARGINAL
        assert ReasonCode.DIFF_ONLY in record.reason_codes

    def test_localization_agreement_reads_matched_dino_iou(self):
        det = _det(confidence=0.70)
        det["matched_dino_iou"] = 0.42
        assert compute_localization_agreement(det) == pytest.approx(0.42)

    def test_low_dino_iou_degrades_localization(self):
        det = _det(confidence=0.80, consensus_count=2, consensus_sources=["vlm", "yolo"])
        det["dino_reference_evidence"] = True
        det["matched_dino_iou"] = 0.10  # below localization_iou_threshold 0.30

        record = self.assigner.assign(det)
        assert ReasonCode.LOCALIZATION_UNSTABLE in record.reason_codes
        # HIGH (effective 3 stages) degraded one step by unstable localization.
        assert record.trust_tier == TrustTier.CONFIRMED
