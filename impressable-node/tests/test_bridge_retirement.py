from __future__ import annotations

from app.harness.bridge import (
    LegacyRetirementCriteria,
    LegacyRetirementSignals,
    assess_legacy_retirement,
)


def test_legacy_retirement_passes_when_all_gates_clear():
    result = assess_legacy_retirement(
        LegacyRetirementSignals(
            replay_match_rate=1.0,
            family_coverage_rate=1.0,
            provenance_coverage_rate=1.0,
            legacy_adapter_calls_7d=0,
            open_blockers=0,
            review_queue_rate=0.1,
        )
    )
    assert result.eligible is True
    assert result.failures == []


def test_legacy_retirement_reports_failed_gates():
    result = assess_legacy_retirement(
        LegacyRetirementSignals(
            replay_match_rate=0.95,
            family_coverage_rate=0.75,
            provenance_coverage_rate=0.8,
            legacy_adapter_calls_7d=3,
            open_blockers=1,
            review_queue_rate=0.4,
        ),
        LegacyRetirementCriteria(),
    )
    assert result.eligible is False
    assert "replay_match_rate" in result.failures
    assert "legacy_adapter_calls_7d" in result.failures
