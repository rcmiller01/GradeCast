from __future__ import annotations

from app.services.auto_accept_calibration import AuditAutoAcceptCalibrator
from app.services.proposal_fusion import fuse_same_view_proposals
from app.services.trust_engine import ReasonCode, TrustAssigner, TrustTier


def _detection(
    *,
    class_name: str = "spine_stress",
    confidence: float = 0.72,
    source: str = "yolo",
    consensus_sources: list[str] | None = None,
    proposal_sources: list[str] | None = None,
    proposal_source_count: int = 1,
    fused_group_size: int = 1,
    independent_corroboration: bool = False,
    **extra,
) -> dict:
    det = {
        "detection_id": "det-auto-1",
        "class_name": class_name,
        "class_id": 0,
        "bbox": [20.0, 30.0, 12.0, 90.0],
        "confidence": confidence,
        "source": source,
        "consensus_sources": consensus_sources or [source],
        "consensus_count": 1,
        "proposal_sources": proposal_sources or [source],
        "proposal_source_count": proposal_source_count,
        "fused_group_size": fused_group_size,
        "independent_corroboration": independent_corroboration,
    }
    det.update(extra)
    return det


def _apply(det: dict):
    assigner = TrustAssigner()
    decision = assigner.assign(det)
    evaluation = AuditAutoAcceptCalibrator.load_default().apply(det, decision)
    return evaluation, decision


def _seed_policy_config() -> dict:
    return {
        "policy_version": "unit-seed-policy",
        "policy": {
            "enabled": True,
            "consensus_source": "audit_calibration",
            "default_min_confidence": 0.7,
            "fused_min_confidence": 0.62,
            "allowed_detector_sources": ["detector", "fused", "rfdetr", "yolo", "yolo_sahi"],
            "excluded_sources": ["clean_diff", "dino_reference_delta"],
        },
        "families": {
            "spine_stress": {
                "auto_accept": True,
                "reason": "unit_precision_floor_met",
                "min_confidence": 0.7,
                "fused_min_confidence": 0.62,
                "detector_positive": 80,
                "detector_negative": 5,
                "manual_positive": 0,
                "labeled_samples": 85,
                "accept_rate": 0.941,
            },
            "tear_chip": {
                "auto_accept": True,
                "reason": "unit_precision_floor_met",
                "min_confidence": 0.7,
                "fused_min_confidence": 0.62,
                "detector_positive": 80,
                "detector_negative": 5,
                "manual_positive": 0,
                "labeled_samples": 85,
                "accept_rate": 0.941,
            },
            "corner_wear": {
                "auto_accept": True,
                "reason": "unit_precision_floor_met",
                "min_confidence": 0.7,
                "fused_min_confidence": 0.62,
                "detector_positive": 80,
                "detector_negative": 5,
                "manual_positive": 0,
                "labeled_samples": 85,
                "accept_rate": 0.941,
            },
        },
    }


def _apply_with_seed_policy(det: dict):
    assigner = TrustAssigner()
    decision = assigner.assign(det)
    evaluation = AuditAutoAcceptCalibrator(_seed_policy_config()).apply(det, decision)
    return evaluation, decision


def test_calibrated_structural_family_promotes_to_confirmed(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = _detection(class_name="spine_stress", confidence=0.75)

    evaluation, decision = _apply_with_seed_policy(det)

    assert evaluation.accepted is True
    assert decision.trust_tier == TrustTier.CONFIRMED
    assert ReasonCode.CALIBRATED_AUTO_ACCEPT in decision.reason_codes
    assert det["audit_auto_accept"] is True
    assert det["consensus_count"] == 2
    assert det["consensus_sources"] == ["audit_calibration", "yolo"]
    assert det["auto_accept_accept_rate"] == 0.941


def test_v2_calibration_keeps_training_tier_off(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    config = _seed_policy_config()
    config["schema_version"] = "premium_auto_accept_calibration.v2"
    config["families"]["spine_stress"]["training_export_eligible"] = True
    calibrator = AuditAutoAcceptCalibrator(config)

    assert calibrator.training_export_eligible("spine_stress") is False


def test_v3_calibration_stamps_training_and_severity_policy(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    config = _seed_policy_config()
    config["schema_version"] = "premium_auto_accept_calibration.v3"
    config["families"]["spine_stress"].update({
        "training_export_eligible": True,
        "training_min_confidence": 0.8,
        "severity_gate_passed": True,
    })
    calibrator = AuditAutoAcceptCalibrator(config)
    det = _detection(class_name="spine_stress", confidence=0.92)
    decision = TrustAssigner().assign(det)

    evaluation = calibrator.apply(det, decision)

    assert evaluation.accepted is True
    assert calibrator.training_export_eligible("spine_stress") is True
    assert det["auto_accept_training_export_eligible"] is True
    assert det["auto_accept_training_min_confidence"] == 0.8
    assert det["auto_accept_severity_gate_passed"] is True


def test_fused_detector_group_uses_lower_calibrated_floor(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = _detection(
        class_name="tear_chip",
        confidence=0.63,
        source="fused",
        consensus_sources=["detector"],
        proposal_sources=["rfdetr:tear_chip_v1", "yolo"],
        proposal_source_count=2,
        fused_group_size=2,
        independent_corroboration=True,
    )

    evaluation, decision = _apply_with_seed_policy(det)

    assert evaluation.accepted is True
    assert evaluation.min_confidence == 0.62
    assert decision.trust_tier == TrustTier.CONFIRMED
    assert det["consensus_sources"] == ["audit_calibration", "detector"]


def test_calibration_uses_pre_fusion_confidence_not_boosted_confidence(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = _detection(
        class_name="tear_chip",
        confidence=0.94,
        pre_fusion_confidence=0.55,
        source="fused",
        consensus_sources=["detector"],
        proposal_sources=["rfdetr:tear_chip_v1", "yolo"],
        proposal_source_count=2,
        fused_group_size=2,
        independent_corroboration=True,
    )

    evaluation, decision = _apply_with_seed_policy(det)

    assert evaluation.accepted is False
    assert evaluation.reason == "confidence_below_calibrated_floor"
    assert evaluation.confidence == 0.55
    assert evaluation.min_confidence == 0.62
    assert decision.trust_tier == TrustTier.MARGINAL
    assert "audit_auto_accept" not in det


def test_same_source_fusion_hints_do_not_earn_lower_floor(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = _detection(
        class_name="tear_chip",
        confidence=0.63,
        source="fused",
        consensus_sources=["detector"],
        proposal_sources=["yolo"],
        proposal_source_count=2,
        fused_group_size=2,
        independent_corroboration=False,
    )

    evaluation, decision = _apply_with_seed_policy(det)

    assert evaluation.accepted is False
    assert evaluation.reason == "confidence_below_calibrated_floor"
    assert evaluation.min_confidence == 0.7
    assert decision.trust_tier == TrustTier.MARGINAL


def test_real_same_source_fusion_does_not_earn_lower_floor(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = fuse_same_view_proposals(
        [
            _detection(confidence=0.63, source="yolo", detection_id="yolo-a"),
            _detection(confidence=0.60, source="yolo", detection_id="yolo-b"),
        ]
    )[0]

    evaluation, _decision = _apply_with_seed_policy(det)

    assert det["independent_corroboration"] is False
    assert evaluation.accepted is False
    assert evaluation.min_confidence == 0.7


def test_real_distinct_source_fusion_earns_lower_floor(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = fuse_same_view_proposals(
        [
            _detection(confidence=0.63, source="yolo", detection_id="yolo-a"),
            _detection(confidence=0.60, source="rfdetr", detection_id="rfdetr-a"),
        ]
    )[0]

    evaluation, decision = _apply_with_seed_policy(det)

    assert det["independent_corroboration"] is True
    assert evaluation.accepted is True
    assert evaluation.min_confidence == 0.62
    assert decision.trust_tier == TrustTier.CONFIRMED


def test_legacy_multi_source_hints_without_explicit_flag_do_not_earn_lower_floor(
    monkeypatch,
):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = _detection(
        class_name="tear_chip",
        confidence=0.63,
        source="fused",
        consensus_sources=["detector"],
        proposal_sources=["rfdetr:tear_chip_v1", "yolo"],
        proposal_source_count=2,
        fused_group_size=2,
    )
    det.pop("independent_corroboration")

    evaluation, _decision = _apply_with_seed_policy(det)

    assert evaluation.accepted is False
    assert evaluation.min_confidence == 0.7


def test_calibration_prefers_detector_confidence_over_fusion_scores(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = _detection(
        class_name="spine_stress",
        confidence=0.94,
        detector_confidence=0.56,
        pre_fusion_confidence=0.91,
        post_fusion_confidence=0.94,
    )

    evaluation, decision = _apply_with_seed_policy(det)

    assert evaluation.accepted is False
    assert evaluation.reason == "confidence_below_calibrated_floor"
    assert evaluation.confidence == 0.56
    assert evaluation.min_confidence == 0.7
    assert decision.trust_tier == TrustTier.MARGINAL
    assert "audit_auto_accept" not in det


def test_diffuse_family_stays_review_only_despite_high_confidence(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = _detection(class_name="water_damage", confidence=0.96)

    evaluation, decision = _apply(det)

    assert evaluation.accepted is False
    assert evaluation.reason == "missing_confidence_scores"
    assert decision.trust_tier == TrustTier.MARGINAL
    assert det["consensus_count"] == 1
    assert "audit_auto_accept" not in det


def test_staple_issue_stays_review_only_until_wilson_backed(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = _detection(class_name="staple_issue", confidence=0.96)

    evaluation, decision = _apply(det)

    assert evaluation.accepted is False
    assert evaluation.reason == "missing_confidence_scores"
    assert decision.trust_tier == TrustTier.MARGINAL
    assert det["consensus_count"] == 1
    assert "audit_auto_accept" not in det


def test_calibrated_family_stays_review_when_below_confidence_floor(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = _detection(class_name="corner_wear", confidence=0.64)

    evaluation, decision = _apply_with_seed_policy(det)

    assert evaluation.accepted is False
    assert evaluation.reason == "confidence_below_calibrated_floor"
    assert evaluation.min_confidence == 0.7
    assert decision.trust_tier == TrustTier.MARGINAL


def test_vlm_uncertain_blocks_calibrated_auto_accept(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = _detection(
        class_name="spine_stress",
        confidence=0.91,
        vlm_uncertain=True,
        vlm_description="VLM requested manual review.",
    )

    evaluation, decision = _apply_with_seed_policy(det)

    assert evaluation.accepted is False
    assert evaluation.reason == "vlm_uncertain"
    assert decision.trust_tier == TrustTier.MARGINAL
    assert "audit_auto_accept" not in det


def test_calibration_family_uses_detector_original_class(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = _detection(
        class_name="tape",
        detector_class_name="spine_stress",
        confidence=0.75,
    )

    evaluation, decision = _apply_with_seed_policy(det)

    assert evaluation.accepted is True
    assert evaluation.family == "spine_stress"
    assert decision.trust_tier == TrustTier.CONFIRMED
    assert det["audit_auto_accept"] is True


def test_excluded_reference_source_does_not_auto_accept(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = _detection(
        class_name="spine_stress",
        confidence=0.92,
        source="clean_diff",
        consensus_sources=["clean_diff"],
        proposal_sources=["clean_diff"],
    )

    evaluation, decision = _apply(det)

    assert evaluation.accepted is False
    assert evaluation.reason == "source_excluded"
    assert decision.trust_tier == TrustTier.MARGINAL


def test_untrusted_decision_blocks_auto_accept_before_policy_floor(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = _detection(class_name="spine_stress", confidence=0.20)
    decision = TrustAssigner().assign(det)

    evaluation = AuditAutoAcceptCalibrator(_seed_policy_config()).apply(det, decision)

    assert decision.trust_tier == TrustTier.UNTRUSTED
    assert ReasonCode.CALIBRATED_AUTO_ACCEPT not in decision.reason_codes
    assert evaluation.accepted is False
    assert evaluation.reason == "trust_engine_untrusted"
    assert "audit_auto_accept" not in det


def test_hard_refutation_blocks_auto_accept_even_without_decision(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    det = _detection(
        class_name="spine_stress",
        confidence=0.92,
        vlm_rejected=True,
    )

    evaluation = AuditAutoAcceptCalibrator(_seed_policy_config()).evaluate(det)

    assert evaluation.accepted is False
    assert evaluation.reason == "hard_refutation_present"


def test_load_default_corrupt_config_disables_policy(tmp_path, monkeypatch):
    corrupt_path = tmp_path / "premium_auto_accept_calibration.json"
    corrupt_path.write_text("{not valid json", encoding="utf-8")
    monkeypatch.setenv("PREMIUM_AUTO_ACCEPT_CALIBRATION_PATH", str(corrupt_path))
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)

    calibrator = AuditAutoAcceptCalibrator.load_default()
    evaluation = calibrator.evaluate(_detection(class_name="spine_stress", confidence=0.92))

    assert calibrator.enabled is False
    assert evaluation.accepted is False
    assert evaluation.reason == "policy_disabled"


def test_env_toggle_overrides_config_enabled_flag(monkeypatch):
    det = _detection(class_name="spine_stress", confidence=0.92)
    disabled_config = _seed_policy_config()
    disabled_config["policy"]["enabled"] = False

    monkeypatch.setenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", "true")
    enabled_eval = AuditAutoAcceptCalibrator(disabled_config).evaluate(det)
    assert enabled_eval.accepted is True

    monkeypatch.setenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", "false")
    disabled_eval = AuditAutoAcceptCalibrator(_seed_policy_config()).evaluate(det)
    assert disabled_eval.accepted is False
    assert disabled_eval.reason == "policy_disabled"


def test_auto_accept_rejects_missing_required_vlm(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)
    missing_description = _detection(
        class_name="spine_stress",
        confidence=0.92,
        vlm_required_missing=True,
        vlm_description="VLM confirmation required but not run for this proposal",
    )

    evaluation, decision = _apply_with_seed_policy(missing_description)

    assert evaluation.accepted is False
    assert evaluation.reason == "vlm_required_missing"
    assert decision.trust_tier == TrustTier.MARGINAL
    assert ReasonCode.CALIBRATED_AUTO_ACCEPT not in decision.reason_codes
    assert missing_description["vlm_required_missing"] is True
    assert "vlm_required_missing_overridden" not in missing_description
    assert missing_description["vlm_description"].startswith(
        "VLM confirmation required"
    )


def test_auto_accept_sets_or_appends_vlm_description(monkeypatch):
    monkeypatch.delenv("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT", raising=False)

    existing_description = _detection(
        class_name="spine_stress",
        confidence=0.92,
        vlm_description="Manual review note.",
    )
    evaluation, _decision = _apply_with_seed_policy(existing_description)

    assert evaluation.accepted is True
    assert existing_description["vlm_description"].startswith("Manual review note.")
    assert "Auto-accepted by audit calibration" in existing_description["vlm_description"]
