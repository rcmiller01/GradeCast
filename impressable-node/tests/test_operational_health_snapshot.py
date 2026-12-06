from __future__ import annotations

import json
from pathlib import Path

from app.services.operational_health_snapshot import build_operational_health_snapshot
from tests.test_metrics_health_validation import _corpus_collector


def test_operational_health_snapshot_matches_expected_fixture():
    repo_root = Path(__file__).resolve().parents[1]
    fixture_path = repo_root / "tests" / "fixtures" / "metrics" / "operational_health_snapshot.json"

    snapshot = build_operational_health_snapshot(_corpus_collector(), repo_root, top_n=5)
    expected = json.loads(fixture_path.read_text(encoding="utf-8"))

    assert snapshot == expected


def test_operational_health_snapshot_captures_required_regression_lines():
    repo_root = Path(__file__).resolve().parents[1]
    snapshot = build_operational_health_snapshot(_corpus_collector(), repo_root, top_n=5)

    assert snapshot["bridge_retirement_eligible"] is False
    assert snapshot["bridge_retirement_failures"] == ["family_coverage_rate"]
    assert snapshot["provenance_coverage_rate"] == 1.0
    assert snapshot["review_burden_by_family"][0]["family"] in {"stain", "foxing"}
    assert snapshot["top_impostors_by_family"][0]["impostor_hypothesis"] == "scanner_color_noise"
    assert any(
        entry["family"] == "writing_marking"
        for entry in snapshot["challenger_veto_rate_by_family"]
    )
