from __future__ import annotations

from pathlib import Path

from app.harness.bridge.retirement_report import build_legacy_retirement_report


def test_retirement_report_current_repo_state():
    report = build_legacy_retirement_report(Path(__file__).resolve().parents[1])
    assert report.signals.family_coverage_rate == 8 / 11
    assert report.evidence["family_coverage"]["missing_families"] == [
        "tape_restoration",
        "color_printing_defects",
        "generic",
    ]
    assert report.signals.provenance_coverage_rate == 1.0
    assert report.signals.legacy_adapter_calls_7d == 0
    assert report.assessment.eligible is False
    assert report.assessment.failures == ["family_coverage_rate"]
