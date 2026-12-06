from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.services.operational_health_snapshot import build_operational_health_snapshot
from app.services.pipeline_metrics import metrics_collector


def main() -> None:
    collector = metrics_collector
    if "--fixture-corpus" in sys.argv[1:]:
        from tests.test_metrics_health_validation import _corpus_collector

        collector = _corpus_collector()

    snapshot = build_operational_health_snapshot(collector, REPO_ROOT)
    print(json.dumps(snapshot, indent=2))


if __name__ == "__main__":
    main()
