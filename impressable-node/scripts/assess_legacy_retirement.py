from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.harness.bridge.retirement_report import build_legacy_retirement_report


def main() -> None:
    report = build_legacy_retirement_report(REPO_ROOT)
    print(json.dumps(report.to_dict(), indent=2))


if __name__ == "__main__":
    main()
