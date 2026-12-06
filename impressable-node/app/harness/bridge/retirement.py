"""Explicit gate criteria for retiring the legacy bridge/helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass(frozen=True)
class LegacyRetirementCriteria:
    """Thresholds that must be met before bridge removal is allowed."""

    minimum_replay_match_rate: float = 0.99
    minimum_family_coverage_rate: float = 1.0
    minimum_provenance_coverage_rate: float = 1.0
    maximum_legacy_adapter_calls_7d: int = 0
    maximum_open_blockers: int = 0
    maximum_review_queue_rate: float = 0.25


@dataclass(frozen=True)
class LegacyRetirementSignals:
    """Observed rollout metrics evaluated against the criteria."""

    replay_match_rate: float
    family_coverage_rate: float
    provenance_coverage_rate: float
    legacy_adapter_calls_7d: int
    open_blockers: int
    review_queue_rate: float


@dataclass(frozen=True)
class LegacyRetirementAssessment:
    """Outcome of evaluating retirement readiness."""

    eligible: bool
    gate_results: Dict[str, bool]
    failures: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "eligible": self.eligible,
            "gate_results": dict(self.gate_results),
            "failures": list(self.failures),
        }


def assess_legacy_retirement(
    signals: LegacyRetirementSignals,
    criteria: LegacyRetirementCriteria | None = None,
) -> LegacyRetirementAssessment:
    """Evaluate whether the legacy bridge/helpers can be retired safely."""
    criteria = criteria or LegacyRetirementCriteria()

    gate_results = {
        "replay_match_rate": signals.replay_match_rate >= criteria.minimum_replay_match_rate,
        "family_coverage_rate": signals.family_coverage_rate >= criteria.minimum_family_coverage_rate,
        "provenance_coverage_rate": (
            signals.provenance_coverage_rate >= criteria.minimum_provenance_coverage_rate
        ),
        "legacy_adapter_calls_7d": (
            signals.legacy_adapter_calls_7d <= criteria.maximum_legacy_adapter_calls_7d
        ),
        "open_blockers": signals.open_blockers <= criteria.maximum_open_blockers,
        "review_queue_rate": signals.review_queue_rate <= criteria.maximum_review_queue_rate,
    }

    failures = [name for name, passed in gate_results.items() if not passed]
    return LegacyRetirementAssessment(
        eligible=not failures,
        gate_results=gate_results,
        failures=failures,
    )
