"""Audit-derived auto-accept calibration for premium harness detections."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Sequence, Set

from app.services.calibration_confidence import confidence_from_mapping
from app.services.trust_engine import DecisionRecord, ReasonCode, TrustTier

logger = logging.getLogger(__name__)

CALIBRATED_CONSENSUS_SOURCE = "audit_calibration"
DEFAULT_CALIBRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "config"
    / "premium_auto_accept_calibration.json"
)


@dataclass(frozen=True)
class AutoAcceptEvaluation:
    """Result of evaluating one detection against the audit calibration policy."""

    accepted: bool
    reason: str
    policy_version: Optional[str] = None
    consensus_source: str = CALIBRATED_CONSENSUS_SOURCE
    confidence: float = 0.0
    min_confidence: float = 0.0
    family: str = ""
    accept_rate: Optional[float] = None
    labeled_samples: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


class AuditAutoAcceptCalibrator:
    """Promote audited-safe single-source proposals to confirmed consensus.

    This service intentionally does not learn online from partially completed
    local audit state. It reads a versioned calibration artifact generated from
    completed audit exports, then applies that policy deterministically during
    harness lane analysis.
    """

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        *,
        enabled: Optional[bool] = None,
    ) -> None:
        self._config = dict(config or {})
        self._schema_version = str(self._config.get("schema_version") or "").strip()
        self._policy = dict(self._config.get("policy") or {})
        self._families = dict(self._config.get("families") or {})
        env_enabled = _bool_env("PREMIUM_ENABLE_AUDIT_AUTO_ACCEPT")
        if enabled is not None:
            self._enabled = enabled
        elif env_enabled is not None:
            self._enabled = env_enabled
        else:
            self._enabled = bool(self._policy.get("enabled", False))

        self._policy_version = str(self._config.get("policy_version") or "").strip() or None
        self._source_export = str(self._config.get("source_export") or "").strip() or None
        self._consensus_source = (
            str(self._policy.get("consensus_source") or CALIBRATED_CONSENSUS_SOURCE)
            .strip()
            or CALIBRATED_CONSENSUS_SOURCE
        )
        self._allowed_sources = _string_set(
            self._policy.get("allowed_detector_sources"),
            default={"detector", "fused", "rfdetr", "yolo", "yolo_sahi"},
        )
        self._excluded_sources = _string_set(
            self._policy.get("excluded_sources"),
            default={"clean_diff", "dino_reference_delta"},
        )

    @classmethod
    def load_default(cls) -> "AuditAutoAcceptCalibrator":
        override = os.getenv("PREMIUM_AUTO_ACCEPT_CALIBRATION_PATH", "").strip()
        path = Path(override) if override else DEFAULT_CALIBRATION_PATH
        try:
            return cls(json.loads(path.read_text()))
        except FileNotFoundError:
            logger.warning("Audit auto-accept calibration file missing: %s", path)
        except json.JSONDecodeError as exc:
            logger.warning("Audit auto-accept calibration file is invalid: %s", exc)
        except OSError as exc:
            logger.warning("Could not read audit auto-accept calibration: %s", exc)
        return cls({"policy": {"enabled": False}}, enabled=False)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def policy_version(self) -> Optional[str]:
        return self._policy_version

    @property
    def schema_version(self) -> str:
        return self._schema_version

    def training_export_eligible(self, family: str) -> bool:
        """Return the v3 training-truth tier; older artifacts default off."""
        if self._schema_version != "premium_auto_accept_calibration.v3":
            return False
        family_policy = dict(self._families.get(str(family or "").strip()) or {})
        return bool(family_policy.get("training_export_eligible", False))

    def evaluate(
        self,
        detection: Dict[str, Any],
        decision: Optional[DecisionRecord] = None,
    ) -> AutoAcceptEvaluation:
        if not self._enabled:
            return self._reject("policy_disabled")
        if decision is not None and decision.trust_tier == TrustTier.UNTRUSTED:
            return self._reject("trust_engine_untrusted")
        if detection.get("vlm_required_missing"):
            return self._reject("vlm_required_missing")
        if detection.get("vlm_uncertain"):
            return self._reject("vlm_uncertain")
        if _has_hard_refutation(detection):
            return self._reject("hard_refutation_present")

        consensus_sources = _string_set(detection.get("consensus_sources"), default=set())
        consensus_count = _int_value(detection.get("consensus_count"))
        # Reference signals (clean_diff / dino) are existence-evidence flags,
        # not consensus sources, so only a VLM verdict marks cross-stage
        # confirmation here.
        if consensus_count >= 2 and "vlm" in consensus_sources:
            return self._reject("already_cross_stage_confirmed")
        if consensus_count >= 2:
            return self._reject("already_confirmed")
        if detection.get("proposal_only"):
            return self._reject("proposal_only_requires_review")

        source_names = _detection_source_names(detection)
        if source_names & self._excluded_sources:
            return self._reject("source_excluded", metadata={"sources": sorted(source_names)})
        if not source_names & self._allowed_sources:
            return self._reject("source_not_calibrated", metadata={"sources": sorted(source_names)})

        family = str(
            detection.get("detector_class_name")
            or detection.get("class_name")
            or ""
        ).strip()
        family_policy = dict(self._families.get(family) or {})
        if not family_policy:
            return self._reject("family_not_in_calibration", family=family)
        if not bool(family_policy.get("auto_accept", False)):
            return self._reject(
                str(family_policy.get("reason") or "family_not_auto_accept_enabled"),
                family=family,
                family_policy=family_policy,
            )

        confidence = _calibration_confidence(detection)
        min_confidence = self._min_confidence_for(detection, family_policy)
        if confidence < min_confidence:
            return self._reject(
                "confidence_below_calibrated_floor",
                family=family,
                family_policy=family_policy,
                confidence=confidence,
                min_confidence=min_confidence,
            )

        return AutoAcceptEvaluation(
            accepted=True,
            reason=str(family_policy.get("reason") or "meets_audit_calibration"),
            policy_version=self._policy_version,
            consensus_source=self._consensus_source,
            confidence=confidence,
            min_confidence=min_confidence,
            family=family,
            accept_rate=_optional_float(family_policy.get("accept_rate")),
            labeled_samples=_int_value(family_policy.get("labeled_samples")),
            metadata={
                "source_export": self._source_export,
                "sources": sorted(source_names),
                "detector_positive": _int_value(family_policy.get("detector_positive")),
                "detector_negative": _int_value(family_policy.get("detector_negative")),
                "manual_positive": _int_value(family_policy.get("manual_positive")),
                "training_export_eligible": bool(
                    self._schema_version == "premium_auto_accept_calibration.v3"
                    and family_policy.get("training_export_eligible", False)
                ),
                "training_min_confidence": (
                    _optional_float(family_policy.get("training_min_confidence"))
                    if self._schema_version == "premium_auto_accept_calibration.v3"
                    else None
                ),
                "severity_gate_passed": (
                    bool(family_policy.get("severity_gate_passed", False))
                    if self._schema_version == "premium_auto_accept_calibration.v3"
                    else None
                ),
            },
        )

    def apply(
        self,
        detection: Dict[str, Any],
        decision: DecisionRecord,
    ) -> AutoAcceptEvaluation:
        evaluation = self.evaluate(detection, decision)
        if self._enabled:
            detection["auto_accept_evaluated"] = True
            detection["auto_accept_evaluation_reason"] = evaluation.reason
            detection["auto_accept_evaluation_family"] = evaluation.family or str(
                detection.get("detector_class_name")
                or detection.get("class_name")
                or "unknown"
            )
        if not evaluation.accepted:
            return evaluation

        sources = _string_set(detection.get("consensus_sources"), default=set())
        sources.add(evaluation.consensus_source)
        detection["consensus_sources"] = sorted(sources)
        detection["consensus_count"] = len(sources)
        detection["audit_auto_accept"] = True
        detection["auto_accept_policy_version"] = evaluation.policy_version
        detection["auto_accept_reason"] = evaluation.reason
        detection["auto_accept_accept_rate"] = evaluation.accept_rate
        detection["auto_accept_labeled_samples"] = evaluation.labeled_samples
        detection["auto_accept_min_confidence"] = evaluation.min_confidence
        detection["auto_accept_source_export"] = evaluation.metadata.get("source_export")
        detection["auto_accept_training_export_eligible"] = bool(
            evaluation.metadata.get("training_export_eligible", False)
        )
        detection["auto_accept_training_min_confidence"] = evaluation.metadata.get(
            "training_min_confidence"
        )
        detection["auto_accept_severity_gate_passed"] = evaluation.metadata.get(
            "severity_gate_passed"
        )
        description = _auto_accept_description(evaluation)
        current_description = str(detection.get("vlm_description") or "").strip()
        if not current_description or "VLM confirmation required but not run" in current_description:
            detection["vlm_description"] = description
        else:
            detection["vlm_description"] = f"{current_description} {description}"

        if decision.trust_tier == TrustTier.MARGINAL:
            decision.trust_tier = TrustTier.CONFIRMED
        if ReasonCode.CALIBRATED_AUTO_ACCEPT not in decision.reason_codes:
            decision.reason_codes.append(ReasonCode.CALIBRATED_AUTO_ACCEPT)
        decision.notes = _join_notes(decision.notes, description)
        return evaluation

    def _min_confidence_for(
        self,
        detection: Dict[str, Any],
        family_policy: Dict[str, Any],
    ) -> float:
        # The lower floor is earned only by independently corroborating
        # proposer identities.  ``source=fused`` and group-size/count hints
        # are structural metadata: same-source duplicate boxes can satisfy
        # them without supplying independent evidence.
        if detection.get("independent_corroboration") is True:
            return _float_value(
                family_policy.get("fused_min_confidence"),
                default=_float_value(
                    self._policy.get("fused_min_confidence"),
                    default=_float_value(self._policy.get("default_min_confidence"), 0.7),
                ),
            )
        return _float_value(
            family_policy.get("min_confidence"),
            default=_float_value(self._policy.get("default_min_confidence"), 0.7),
        )

    def _reject(
        self,
        reason: str,
        *,
        family: str = "",
        family_policy: Optional[Dict[str, Any]] = None,
        confidence: float = 0.0,
        min_confidence: float = 0.0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> AutoAcceptEvaluation:
        return AutoAcceptEvaluation(
            accepted=False,
            reason=reason,
            policy_version=self._policy_version,
            consensus_source=self._consensus_source,
            confidence=confidence,
            min_confidence=min_confidence,
            family=family,
            accept_rate=(
                _optional_float(family_policy.get("accept_rate"))
                if family_policy
                else None
            ),
            labeled_samples=(
                _int_value(family_policy.get("labeled_samples"))
                if family_policy
                else 0
            ),
            metadata=metadata or {},
        )


def _auto_accept_description(evaluation: AutoAcceptEvaluation) -> str:
    rate = (
        f"{evaluation.accept_rate:.3f}"
        if evaluation.accept_rate is not None
        else "unknown"
    )
    return (
        "Auto-accepted by audit calibration "
        f"{evaluation.policy_version or 'unknown'} "
        f"(family={evaluation.family}, confidence={evaluation.confidence:.3f}, "
        f"floor={evaluation.min_confidence:.3f}, audit_accept_rate={rate}, "
        f"n={evaluation.labeled_samples})."
    )


def _join_notes(existing: str, extra: str) -> str:
    existing = str(existing or "").strip()
    extra = str(extra or "").strip()
    if not existing:
        return extra
    if not extra:
        return existing
    return f"{existing} {extra}"


def _calibration_confidence(detection: Dict[str, Any]) -> float:
    """Confidence value in the same space used by calibration exports."""
    parsed = confidence_from_mapping(detection)
    return parsed if parsed is not None else 0.0


def _has_hard_refutation(detection: Dict[str, Any]) -> bool:
    return bool(
        detection.get("vlm_rejected")
        or detection.get("heuristic_rejected")
        or detection.get("heuristic_active_rejected")
    )


def _detection_source_names(detection: Dict[str, Any]) -> Set[str]:
    names = {
        _source_root(str(detection.get("source") or "")),
        *(_source_root(item) for item in _string_list(detection.get("proposal_sources"))),
        *(_source_root(item) for item in _string_list(detection.get("consensus_sources"))),
    }
    return {name for name in names if name}


def _source_root(value: str) -> str:
    return value.strip().split(":", 1)[0]


def _string_set(value: Any, *, default: Set[str]) -> Set[str]:
    items = _string_list(value)
    if not items:
        return set(default)
    return {item for item in items if item}


def _string_list(value: Any) -> Sequence[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, Iterable):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _float_value(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _optional_float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int_value(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _bool_env(name: str) -> Optional[bool]:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return None
    return raw.strip().lower() in {"1", "true", "yes", "on"}
