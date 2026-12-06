#!/usr/bin/env python3
"""Report calibration-confidence coverage by family and audit-session date."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

NODE_ROOT = Path(__file__).resolve().parents[1]
if str(NODE_ROOT) not in sys.path:
    sys.path.insert(0, str(NODE_ROOT))

from build_auto_accept_calibration import _candidate_label, _confidence


def _date_bucket(candidate: dict[str, Any]) -> str:
    value = str(candidate.get("audit_session_created_at") or "").strip()
    return value[:10] if len(value) >= 10 else "unknown"


def build_coverage_report(payload: dict[str, Any]) -> dict[str, Any]:
    by_family: dict[str, Counter[str]] = defaultdict(Counter)
    by_date: dict[str, Counter[str]] = defaultdict(Counter)
    by_family_date: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    confidence_sessions: set[str] = set()
    missing_sessions: set[str] = set()

    for candidate in payload.get("candidates") or []:
        label = _candidate_label(candidate)
        if label is None:
            continue
        family, _accepted = label
        date = _date_bucket(candidate)
        session_id = str(candidate.get("audit_session_id") or "").strip()
        state = "with_confidence" if _confidence(candidate) is not None else "missing_confidence"
        by_family[family][state] += 1
        by_date[date][state] += 1
        by_family_date[(family, date)][state] += 1
        if session_id:
            (confidence_sessions if state == "with_confidence" else missing_sessions).add(session_id)

    def rows(mapping: dict[Any, Counter[str]], key_names: tuple[str, ...]) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        for key, counts in sorted(mapping.items()):
            keys = key if isinstance(key, tuple) else (key,)
            present = counts["with_confidence"]
            missing = counts["missing_confidence"]
            total = present + missing
            output.append({
                **dict(zip(key_names, keys)),
                "detector_candidates": total,
                "with_confidence": present,
                "missing_confidence": missing,
                "coverage_ratio": round(present / total, 6) if total else 0.0,
            })
        return output

    family_rows = rows(by_family, ("family",))
    date_rows = rows(by_date, ("audit_session_date",))
    family_date_rows = rows(by_family_date, ("family", "audit_session_date"))
    total = sum(row["detector_candidates"] for row in family_rows)
    present = sum(row["with_confidence"] for row in family_rows)
    reliable_dates = [
        row["audit_session_date"]
        for row in date_rows
        if row["detector_candidates"] >= 50 and row["coverage_ratio"] >= 0.95
    ]
    return {
        "schema_version": "auto_accept_confidence_coverage.v1",
        "source_export": payload.get("source"),
        "source_exported_at": payload.get("exported_at"),
        "summary": {
            "detector_candidates": total,
            "with_confidence": present,
            "missing_confidence": total - present,
            "coverage_ratio": round(present / total, 6) if total else 0.0,
            "sessions_with_any_confidence": len(confidence_sessions),
            "sessions_with_missing_confidence": len(missing_sessions),
            "reliable_date_buckets": reliable_dates,
            "cutover_identified": bool(reliable_dates),
        },
        "by_family": family_rows,
        "by_audit_session_date": date_rows,
        "by_family_and_audit_session_date": family_date_rows,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    payload = json.loads(args.export.read_text(encoding="utf-8"))
    report = build_coverage_report(payload)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(args.out), **report["summary"]}, indent=2))


if __name__ == "__main__":
    main()
