#!/usr/bin/env python3
"""Emit a redacted, aggregate-only B6 acquisition readiness census.

This is intentionally an operations report, not a calibration input.  It
never outputs submission IDs, user IDs, titles, image identifiers, paths,
hashes, or defect-family claims.  Family/linker readiness remains explicitly
WAITING_FOR_DATA until the separately governed human-truth programme supplies
an audited aggregate join.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from typing import Any, Iterable


ACQUISITION_CONTRACT = "acquisition_event_v1"
ACQUISITION_EVENT_TYPES = (
    "session_started", "shutter_completed", "review_accepted", "review_rejected",
    "required_complete", "archive_receipt_verified", "archive_receipt_mismatch",
    "submission_complete_queued", "upload_retry", "upload_terminal_failure",
)
ACQUISITION_SLOTS = (
    "front_flat", "back_flat", "front_angled", "back_angled", "centerfold",
)
FACT_VALUES = {
    "detector_state": {"AVAILABLE", "UNAVAILABLE", "CAPABILITY_FLOOR"},
    "correction_id": {
        "NO_BOOK", "SQUARE_ON", "ROLL_CW", "ROLL_CCW", "TILT_BOOK", "MORE_ANGLE",
        "LESS_ANGLE", "NEEDS_CALIBRATION", "CENTERFOLD_SQUARE_ON", "SHOW_GUTTER",
        "GUTTER_HIGH", "GUTTER_LOW", "OUTSIDE_TARGET", "EDGE_LOCK", "HOLD_STEADY",
        "FLOOR", "DETECTOR_UNAVAILABLE", "UNKNOWN",
    },
    "registration": {"UNKNOWN", "ALIGNED", "MISALIGNED"},
    "frame_latency": {"UNKNOWN", "LT_34MS", "MS_34_66", "MS_67_133", "GE_134MS"},
    "time_in_slot": {"LT_10S", "S_10_29", "S_30_59", "GE_60S"},
    "quality_score": {"UNKNOWN", "LOW", "MEDIUM", "HIGH"},
    "review_outcome": {"ACCEPTED_COMPLETE", "ACCEPTED_UNRATED"},
    "retake_reason": {
        "EDGE_CLIPPED", "BORDER_TOO_SMALL", "GLARE_REFLECTION", "BLUR_MOTION",
        "ORIENTATION_COMPOSITION", "OTHER_UNSPECIFIED",
    },
}


def build_census(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Build only aggregate funnel and slot counts from already-redacted rows."""
    scans: dict[tuple[str, str], set[str]] = defaultdict(set)
    slots: Counter[tuple[str, str, str]] = Counter()
    facts: Counter[tuple[str, str | None, str, str, str]] = Counter()
    coverage: Counter[tuple[str, str | None, str, str]] = Counter()

    for row in rows:
        payload = row.get("payload") or {}
        if payload.get("contract_version") != ACQUISITION_CONTRACT:
            continue
        plan = str(row.get("capture_plan") or "unknown")
        scan_key = str(row.get("submission_id") or "")
        if not scan_key:
            continue
        event_type = str(row.get("event_type") or "")
        if event_type not in ACQUISITION_EVENT_TYPES:
            continue
        scans[(plan, event_type)].add(scan_key)
        raw_slot = payload.get("slot")
        slot = raw_slot if raw_slot in ACQUISITION_SLOTS else None
        if slot is not None:
            slots[(plan, slot, event_type)] += 1
        raw_facts = payload.get("facts")
        safe_facts = raw_facts if isinstance(raw_facts, dict) else {}
        for fact, allowed in FACT_VALUES.items():
            raw_value = safe_facts.get(fact)
            value = raw_value if isinstance(raw_value, str) and raw_value in allowed else "MISSING_OR_INVALID"
            facts[(plan, slot, event_type, fact, value)] += 1
            coverage[(plan, slot, event_type, fact)] += int(value != "MISSING_OR_INVALID")

    plans = sorted({plan for plan, _ in scans} | {plan for plan, _, _ in slots})
    funnel = []
    for plan in plans:
        event_counts = {
            event_type: len(scans[(plan, event_type)])
            for event_type in ACQUISITION_EVENT_TYPES
        }
        funnel.append({"capture_plan": plan, **event_counts})

    slot_rows = [
        {"capture_plan": plan, "slot": slot, "event_type": event_type, "count": count}
        for (plan, slot, event_type), count in sorted(slots.items())
    ]
    fact_rows = [
        {
            "capture_plan": plan,
            "slot": slot,
            "event_type": event_type,
            "fact": fact,
            "value": value,
            "count": count,
        }
        for (plan, slot, event_type, fact, value), count in sorted(
            facts.items(), key=lambda item: tuple("" if value is None else value for value in item[0])
        )
    ]
    coverage_rows = []
    for plan, slot, event_type, fact in sorted(
        coverage, key=lambda item: tuple("" if value is None else value for value in item)
    ):
        event_count = sum(
            count for (p, s, e, f, _), count in facts.items()
            if (p, s, e, f) == (plan, slot, event_type, fact)
        )
        coverage_rows.append({
            "capture_plan": plan,
            "slot": slot,
            "event_type": event_type,
            "fact": fact,
            "valid_value_events": coverage[(plan, slot, event_type, fact)],
            "event_count": event_count,
        })
    # Event payloads contain no family.  Returning null support avoids turning
    # acquisition counts into invented scorer evidence.
    linker_support = [
        {
            "capture_plan": plan,
            "view": view,
            "family": None,
            "status": "WAITING_FOR_DATA",
            "audited_truth_supported_observations": None,
            "scorer_support": None,
        }
        for plan in plans
        for view in ACQUISITION_SLOTS
    ]
    return {
        "contract_version": ACQUISITION_CONTRACT,
        "funnel": funnel,
        "slot_counts": slot_rows,
        "fact_distributions": fact_rows,
        "fact_coverage": coverage_rows,
        "linker_scorer_support": linker_support,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", required=True, help="Read-only capture database URL")
    args = parser.parse_args()

    from sqlalchemy import create_engine, select
    from app.models.db_models import CaptureEvent, CaptureSubmission

    engine = create_engine(args.database_url)
    with engine.connect() as connection:
        rows = connection.execute(
            select(
                CaptureEvent.submission_id,
                CaptureEvent.event_type,
                CaptureEvent.payload,
                CaptureSubmission.capture_plan,
            ).join(CaptureSubmission, CaptureSubmission.id == CaptureEvent.submission_id)
        ).mappings().all()
    print(json.dumps(build_census(rows), sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
