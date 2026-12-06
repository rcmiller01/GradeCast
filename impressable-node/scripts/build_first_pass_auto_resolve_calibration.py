#!/usr/bin/env python3
"""Build a dormant per-family audit first-pass auto-resolution candidate."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SCRIPT_PATH = Path(__file__).resolve()
NODE_ROOT = _SCRIPT_PATH.parents[1]
if str(NODE_ROOT) not in sys.path:
    sys.path.insert(0, str(NODE_ROOT))

from app.core.audit_family_policy import severity_required_for_audit_family


DEFAULT_EXCLUDED_FAMILIES = {
    "color_fading",
    "foxing",
    "surface_wear",
    "water_damage",
}


def _reason(*, excluded: bool, samples: int, minimum: int, lower: float | None, target: float) -> str:
    if excluded:
        return "family_hard_gated"
    if samples < minimum:
        return "insufficient_first_pass_samples"
    if lower is None or lower < target:
        return "wilson_lower_bound_below_target"
    return "first_pass_wilson_precision_met"


def build_calibration(
    agreement: dict[str, Any],
    *,
    source_evidence: str,
    policy_version: str,
    accept_target: float = 0.90,
    reject_target: float = 0.90,
    training_target: float = 0.95,
    min_samples: int = 50,
    min_training_samples: int = 300,
    qa_sample_rate: float = 0.10,
    excluded_families: set[str] | None = None,
    allow_auto_reject: bool = False,
) -> dict[str, Any]:
    excluded = set(DEFAULT_EXCLUDED_FAMILIES if excluded_families is None else excluded_families)
    rows = (agreement.get("first_pass_agreement") or {}).get("by_family") or []
    families: dict[str, dict[str, Any]] = {}
    for row in rows:
        family = str(row.get("family") or "").strip()
        if not family:
            continue
        family_excluded = family in excluded
        accept_samples = int(row.get("codex_accepted") or 0)
        accept_lower = row.get("accept_agreement_wilson_lower_95")
        reject_samples = int(row.get("codex_rejected") or 0)
        reject_lower = row.get("reject_agreement_wilson_lower_95")
        severity_comparable = int(row.get("accepted_severity_comparable") or 0)
        severity_missing = int(row.get("accepted_severity_missing") or 0)
        severity_within_one = row.get("accepted_severity_within_one_agreement")
        severity_required = severity_required_for_audit_family(family)
        severity_gate_passed = bool(
            not severity_required
            or (
                severity_comparable > 0
                and severity_within_one is not None
                and float(severity_within_one) >= 0.85
            )
        )
        accept_reason = _reason(
            excluded=family_excluded,
            samples=accept_samples,
            minimum=min_samples,
            lower=accept_lower,
            target=accept_target,
        )
        reject_reason = _reason(
            excluded=family_excluded,
            samples=reject_samples,
            minimum=min_samples,
            lower=reject_lower,
            target=reject_target,
        )
        accept_precision_qualified = accept_reason == "first_pass_wilson_precision_met"
        accept_enabled = bool(accept_precision_qualified and severity_gate_passed)
        if accept_precision_qualified and not severity_gate_passed:
            accept_reason = "first_pass_severity_agreement_below_gate"
        reject_qualified = reject_reason == "first_pass_wilson_precision_met"
        training_eligible = bool(
            accept_enabled
            and accept_samples >= min_training_samples
            and accept_lower is not None
            and float(accept_lower) >= training_target
        )
        families[family] = {
            "hard_gated": family_excluded,
            "auto_resolve_accept": accept_enabled,
            "accept_reason": accept_reason,
            "accept_agreement": row.get("accept_agreement"),
            "accept_wilson_lower_95": accept_lower,
            "accept_labeled_samples": accept_samples,
            "accepted_to_accepted": int(row.get("accepted_to_accepted") or 0),
            "accepted_to_rejected": int(row.get("accepted_to_rejected") or 0),
            "severity_required": severity_required,
            "accepted_severity_comparable": severity_comparable,
            "accepted_severity_missing": severity_missing,
            "accepted_severity_exact_agreement": row.get(
                "accepted_severity_exact_agreement"
            ),
            "accepted_severity_within_one_agreement": severity_within_one,
            "severity_gate_passed": severity_gate_passed,
            "auto_resolve_reject": bool(allow_auto_reject and reject_qualified),
            "reject_qualified": reject_qualified,
            "reject_reason": (
                reject_reason if allow_auto_reject or not reject_qualified else "auto_reject_not_approved"
            ),
            "reject_agreement": row.get("reject_agreement"),
            "reject_wilson_lower_95": reject_lower,
            "reject_labeled_samples": reject_samples,
            "rejected_to_rejected": int(row.get("rejected_to_rejected") or 0),
            "rejected_to_accepted": int(row.get("rejected_to_accepted") or 0),
            "training_export_eligible": training_eligible,
            "training_reason": (
                "first_pass_training_truth_gate_met"
                if training_eligible
                else "first_pass_training_truth_gate_not_met"
            ),
        }

    recoverability = agreement.get("first_pass_recoverability") or {}
    return {
        "schema_version": "premium_audit_first_pass_calibration.v1",
        "policy_version": policy_version,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "source_evidence": source_evidence,
        "source_evidence_schema": agreement.get("schema_version"),
        "source_recoverability": recoverability,
        "policy": {
            "enabled": False,
            "decision_unit": "codex_first_pass_verdict",
            "accept_target_wilson_lower_95": accept_target,
            "reject_target_wilson_lower_95": reject_target,
            "min_labeled_samples": min_samples,
            "training_target_wilson_lower_95": training_target,
            "min_training_samples": min_training_samples,
            "qa_sample_rate": qa_sample_rate,
            "auto_reject_approved": allow_auto_reject,
            "excluded_families": sorted(excluded),
        },
        "families": dict(sorted(families.items())),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agreement", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--policy-version", default="first-pass-candidate-2026-07-19")
    parser.add_argument("--accept-target", type=float, default=0.90)
    parser.add_argument("--reject-target", type=float, default=0.90)
    parser.add_argument("--training-target", type=float, default=0.95)
    parser.add_argument("--min-samples", type=int, default=50)
    parser.add_argument("--min-training-samples", type=int, default=300)
    parser.add_argument("--qa-sample-rate", type=float, default=0.10)
    parser.add_argument("--allow-auto-reject", action="store_true")
    parser.add_argument("--exclude-family", action="append")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    payload = json.loads(args.agreement.read_text(encoding="utf-8"))
    calibration = build_calibration(
        payload,
        source_evidence=str(args.agreement),
        policy_version=args.policy_version,
        accept_target=args.accept_target,
        reject_target=args.reject_target,
        training_target=args.training_target,
        min_samples=args.min_samples,
        min_training_samples=args.min_training_samples,
        qa_sample_rate=args.qa_sample_rate,
        excluded_families=set(args.exclude_family) if args.exclude_family else None,
        allow_auto_reject=args.allow_auto_reject,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(calibration, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({
        "out": str(args.out),
        "accept_families": [
            family for family, row in calibration["families"].items()
            if row["auto_resolve_accept"]
        ],
        "reject_families": [
            family for family, row in calibration["families"].items()
            if row["auto_resolve_reject"]
        ],
        "training_families": [
            family for family, row in calibration["families"].items()
            if row["training_export_eligible"]
        ],
    }, indent=2))


if __name__ == "__main__":
    main()
