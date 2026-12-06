#!/usr/bin/env python3
"""Build premium auto-accept calibration from completed audit exports."""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

NODE_ROOT = Path(__file__).resolve().parents[1]
if str(NODE_ROOT) not in sys.path:
    sys.path.insert(0, str(NODE_ROOT))

from app.services.calibration_confidence import confidence_from_audit_state
from export_audit_training_candidates import load_pair_filter_keys

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = (
    REPO_ROOT
    / "impressable-node"
    / "app"
    / "config"
    / "premium_auto_accept_calibration.json"
)
DEFAULT_THRESHOLDS = [round(value / 100.0, 2) for value in range(50, 96, 5)]
DEFAULT_ALLOWED_SOURCES = {"detector", "fused", "rfdetr", "yolo", "yolo_sahi", "dino_vlm"}
DEFAULT_EXCLUDED_SOURCES = {"clean_diff", "dino_reference_delta", "manual"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=True)
        f.write("\n")


def _float_value(value: Any, default: float = 0.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def _candidate_keys(candidate: dict[str, Any]) -> set[str]:
    keys = {
        str(candidate.get("pair_group_key") or ""),
        str(candidate.get("book_key") or ""),
        str(candidate.get("audit_session_id") or ""),
        str(candidate.get("collection_item_id") or ""),
        str(candidate.get("rl_group_id") or ""),
        str(candidate.get("premium_job_id") or ""),
    }
    audit_session_id = str(candidate.get("audit_session_id") or "")
    if audit_session_id:
        keys.add(
            audit_session_id.removeprefix("audit:")
            .removesuffix(":front_flat")
            .removesuffix(":back_flat")
        )
    return {key for key in keys if key}


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _state_evidence(state: dict[str, Any]) -> dict[str, Any]:
    return _mapping(state.get("evidence"))


def _source_root(source: Any) -> str:
    return str(source or "").strip().lower().split(":", 1)[0]


def _proposal_source(candidate: dict[str, Any]) -> str:
    original = candidate.get("original") or {}
    final = candidate.get("final") or {}
    for state in (original, final):
        evidence = _state_evidence(state)
        source = evidence.get("source") or state.get("source")
        if source:
            return _source_root(source)
    return "detector"


def _proposal_source_roots(candidate: dict[str, Any]) -> set[str]:
    roots = {_proposal_source(candidate)}
    original = candidate.get("original") or {}
    final = candidate.get("final") or {}
    for state in (original, final):
        evidence = _state_evidence(state)
        for source in evidence.get("proposal_sources") or []:
            root = _source_root(source)
            if root:
                roots.add(root)
    return {root for root in roots if root}


def _confidence(candidate: dict[str, Any]) -> float | None:
    original = candidate.get("original") or {}
    final = candidate.get("final") or {}
    for state in (original, final):
        parsed = confidence_from_audit_state(state)
        if parsed is not None:
            return parsed
    return None


def _is_detector_candidate(candidate: dict[str, Any]) -> bool:
    targets = set(candidate.get("training_targets") or [])
    if "manual_positive" in targets:
        return False
    original = candidate.get("original") or {}
    if not original.get("proposal_exists", True):
        return False
    source_roots = _proposal_source_roots(candidate)
    primary_source = _proposal_source(candidate)
    if primary_source in DEFAULT_EXCLUDED_SOURCES:
        return False
    return bool(source_roots & DEFAULT_ALLOWED_SOURCES)


def _candidate_label(candidate: dict[str, Any]) -> tuple[str, bool] | None:
    if not _is_detector_candidate(candidate):
        return None
    original = candidate.get("original") or {}
    final = candidate.get("final") or {}
    family = str(original.get("family") or "").strip()
    if not family:
        return None

    accepted_same_family = (
        final.get("proposal_exists", True) is True
        and final.get("status") == "accepted"
        and str(final.get("family") or "").strip() == family
    )
    return family, accepted_same_family


def wilson_lower_bound(positive: int, total: int, z: float = 1.96) -> float:
    if total <= 0:
        return 0.0
    phat = positive / total
    denom = 1 + (z * z / total)
    center = phat + (z * z / (2 * total))
    margin = z * math.sqrt((phat * (1 - phat) + z * z / (4 * total)) / total)
    return max(0.0, (center - margin) / denom)


def validate_holdout_exclusion(
    export_payload: dict[str, Any],
    holdout_keys: set[str],
) -> None:
    if not holdout_keys:
        return
    contaminated = sorted(
        {
            key
            for candidate in export_payload.get("candidates") or []
            for key in (_candidate_keys(candidate) & holdout_keys)
        }
    )
    if contaminated:
        preview = ", ".join(contaminated[:8])
        raise ValueError(f"Calibration export includes holdout pairs: {preview}")


def validate_confidence_coverage(
    calibration: dict[str, Any],
    *,
    max_missing_confidence_ratio: float,
) -> None:
    if max_missing_confidence_ratio < 0:
        return

    failures: list[str] = []
    for family, policy in sorted((calibration.get("families") or {}).items()):
        labeled = int(policy.get("labeled_samples") or 0)
        missing = int(policy.get("missing_confidence_samples") or 0)
        if labeled <= 0 or missing <= 0:
            continue
        ratio = missing / labeled
        if ratio > max_missing_confidence_ratio:
            failures.append(f"{family}: {missing}/{labeled} missing ({ratio:.1%})")

    if failures:
        preview = "; ".join(failures[:8])
        raise ValueError(
            "Calibration confidence coverage is too low. "
            f"Max missing ratio={max_missing_confidence_ratio:.1%}; {preview}"
        )


def validate_resolution_consistency(
    export_payload: dict[str, Any],
    *,
    expected_resolution_mode: str | None = None,
    allow_mixed_resolution: bool = False,
) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for candidate in export_payload.get("candidates") or []:
        mode = str(
            candidate.get("resolution_mode")
            or ((candidate.get("original") or {}).get("evidence") or {}).get("resolution_mode")
            or ((candidate.get("final") or {}).get("evidence") or {}).get("resolution_mode")
            or ""
        ).strip()
        if mode:
            counts[mode] += 1

    if not counts:
        return {}

    modes = set(counts)
    if expected_resolution_mode:
        expected = expected_resolution_mode.strip()
        unexpected = sorted(mode for mode in modes if mode != expected)
        if unexpected:
            raise ValueError(
                "Calibration export contains unexpected resolution modes: "
                f"{unexpected}; expected {expected!r}"
            )

    if len(modes) > 1 and not allow_mixed_resolution:
        raise ValueError(
            "Calibration export mixes detector resolution modes: "
            f"{dict(sorted(counts.items()))}. Re-export or pass "
            "--allow-mixed-resolution for diagnostics only."
        )
    return dict(sorted(counts.items()))


def build_calibration(
    export_payload: dict[str, Any],
    *,
    source_export: str,
    target_precision: float = 0.90,
    training_target_precision: float = 0.95,
    min_labeled_samples: int = 50,
    thresholds: list[float] | None = None,
    excluded_pair_group_keys: set[str] | None = None,
    holdout_seed: str | None = None,
    policy_version: str | None = None,
    resolution_mode_counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    thresholds = thresholds or DEFAULT_THRESHOLDS
    by_family: dict[str, list[tuple[float | None, bool]]] = defaultdict(list)
    severity_by_family: dict[str, list[tuple[int, int]]] = defaultdict(list)
    manual_positive_by_family: Counter[str] = Counter()
    for candidate in export_payload.get("candidates") or []:
        targets = set(candidate.get("training_targets") or [])
        final_family = str((candidate.get("final") or {}).get("family") or "").strip()
        if "manual_positive" in targets and final_family:
            manual_positive_by_family[final_family] += 1

        label = _candidate_label(candidate)
        if label is None:
            continue
        family, accepted = label
        by_family[family].append((_confidence(candidate), accepted))
        if accepted:
            original_band = (candidate.get("original") or {}).get("severity_band")
            final_band = (candidate.get("final") or {}).get("severity_band")
            try:
                if original_band is not None and final_band is not None:
                    severity_by_family[family].append((int(original_band), int(final_band)))
            except (TypeError, ValueError):
                pass

    families: dict[str, dict[str, Any]] = {}
    for family in sorted(set(by_family) | set(manual_positive_by_family)):
        observations = by_family.get(family, [])
        scored_observations = [
            (confidence, accepted)
            for confidence, accepted in observations
            if confidence is not None
        ]
        positives = sum(1 for _, accepted in observations if accepted)
        negatives = len(observations) - positives
        threshold_rows: list[dict[str, Any]] = []
        for threshold in thresholds:
            subset = [
                accepted
                for confidence, accepted in scored_observations
                if confidence >= threshold
            ]
            total = len(subset)
            positive = sum(1 for accepted in subset if accepted)
            accept_rate = positive / total if total else 0.0
            lower = wilson_lower_bound(positive, total)
            row = {
                "min_confidence": threshold,
                "labeled_samples": total,
                "detector_positive": positive,
                "detector_negative": total - positive,
                "accept_rate": round(accept_rate, 3),
                "wilson_lower_95": round(lower, 3),
            }
            threshold_rows.append(row)

        selected_row = next(
            (
                row
                for row in threshold_rows
                if row["labeled_samples"] >= min_labeled_samples
                and wilson_lower_bound(
                    row["detector_positive"], row["labeled_samples"]
                ) >= target_precision
            ),
            None,
        )
        training_selected_row = next(
            (
                row
                for row in threshold_rows
                if row["labeled_samples"] >= min_labeled_samples
                and wilson_lower_bound(
                    row["detector_positive"], row["labeled_samples"]
                ) >= training_target_precision
            ),
            None,
        )

        if selected_row is None:
            if observations and not scored_observations:
                reason = "missing_confidence_scores"
            elif len(observations) < min_labeled_samples:
                reason = "insufficient_labeled_samples"
            else:
                reason = "wilson_precision_below_target"
            auto_accept = False
        else:
            reason = "wilson_precision_floor_met"
            auto_accept = True

        severity_pairs = severity_by_family.get(family, [])
        severity_exact = sum(1 for original, final in severity_pairs if original == final)
        severity_within_one = sum(
            1 for original, final in severity_pairs if abs(original - final) <= 1
        )
        severity_comparable = len(severity_pairs)
        severity_exact_agreement = (
            severity_exact / severity_comparable if severity_comparable else None
        )
        severity_within_one_agreement = (
            severity_within_one / severity_comparable if severity_comparable else None
        )
        severity_gate_passed = bool(
            severity_within_one_agreement is not None
            and severity_within_one_agreement >= 0.85
        )

        training_export_eligible = bool(training_selected_row and severity_gate_passed)
        if training_selected_row is None:
            if observations and not scored_observations:
                training_reason = "missing_confidence_scores"
            elif len(observations) < min_labeled_samples:
                training_reason = "insufficient_labeled_samples"
            else:
                training_reason = "wilson_precision_below_training_target"
        elif not severity_gate_passed:
            training_reason = "severity_agreement_below_gate"
        else:
            training_reason = "training_wilson_precision_floor_met"

        accept_rate_all = positives / len(observations) if observations else 0.0
        family_payload: dict[str, Any] = {
            "auto_accept": auto_accept,
            "reason": reason,
            "detector_positive": positives,
            "detector_negative": negatives,
            "manual_positive": manual_positive_by_family[family],
            "labeled_samples": len(observations),
            "confidence_labeled_samples": len(scored_observations),
            "missing_confidence_samples": len(observations) - len(scored_observations),
            "accept_rate": round(accept_rate_all, 3),
            "target_precision": target_precision,
            "training_export_eligible": training_export_eligible,
            "training_reason": training_reason,
            "training_target_precision": training_target_precision,
            "severity_comparable_samples": severity_comparable,
            "severity_exact_agreement": (
                round(severity_exact_agreement, 3)
                if severity_exact_agreement is not None
                else None
            ),
            "severity_within_one_agreement": (
                round(severity_within_one_agreement, 3)
                if severity_within_one_agreement is not None
                else None
            ),
            "severity_gate_passed": severity_gate_passed,
            "confidence_bins": threshold_rows,
        }
        if selected_row is not None:
            family_payload["min_confidence"] = selected_row["min_confidence"]
            family_payload["fused_min_confidence"] = max(
                0.0,
                round(selected_row["min_confidence"] - 0.08, 2),
            )
            family_payload["wilson_lower_95"] = selected_row["wilson_lower_95"]
        if training_selected_row is not None:
            family_payload["training_min_confidence"] = training_selected_row[
                "min_confidence"
            ]
            family_payload["training_wilson_lower_95"] = training_selected_row[
                "wilson_lower_95"
            ]
        families[family] = family_payload

    return {
        "schema_version": "premium_auto_accept_calibration.v3",
        "policy_version": policy_version or f"audit_calibration_{_utc_now()}",
        "generated_at": _utc_now(),
        "source_export": source_export,
        "source_export_metadata": {
            "exported_at": export_payload.get("exported_at"),
            "schema_version": export_payload.get("schema_version"),
            "candidate_count": export_payload.get("candidate_count"),
            "excluded_pair_group_keys": sorted(excluded_pair_group_keys or []),
            "holdout_seed": holdout_seed,
            "export_filters": export_payload.get("export_filters") or {},
            "resolution_mode_counts": resolution_mode_counts
            or export_payload.get("resolution_mode_counts")
            or {},
        },
        "notes": [
            "Generated from completed audit records with holdout enforcement.",
            "Auto-accept floors use cumulative confidence thresholds and Wilson 95% lower bounds.",
            "Manual positives are retained as recall signal but excluded from detector precision.",
        ],
        "policy": {
            "enabled": True,
            "consensus_source": "audit_calibration",
            "default_min_confidence": 0.70,
            "fused_min_confidence": 0.62,
            "min_labeled_samples": min_labeled_samples,
            "target_precision": target_precision,
            "training_target_precision": training_target_precision,
            "allowed_detector_sources": sorted(DEFAULT_ALLOWED_SOURCES - {"dino_vlm"}),
            "excluded_sources": sorted(DEFAULT_EXCLUDED_SOURCES - {"manual"}),
        },
        "families": families,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", required=True, type=Path, help="Audit training candidate export JSON")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output calibration JSON path")
    parser.add_argument("--holdout-csv", type=Path, default=None, help="Holdout CSV to validate exclusion against")
    parser.add_argument("--holdout-lane", default="holdout", help="Lane name(s) in the holdout CSV to exclude, comma-separated")
    parser.add_argument("--target-precision", type=float, default=0.90)
    parser.add_argument("--training-target-precision", type=float, default=0.95)
    parser.add_argument("--min-labeled-samples", type=int, default=50)
    parser.add_argument(
        "--max-missing-confidence-ratio",
        type=float,
        default=0.05,
        help="Fail if any family has a higher missing-confidence ratio. Use -1 to disable.",
    )
    parser.add_argument("--policy-version", default=None)
    parser.add_argument(
        "--expected-resolution-mode",
        default=None,
        help="Fail if labeled candidates were not generated in this detector resolution mode.",
    )
    parser.add_argument(
        "--allow-mixed-resolution",
        action="store_true",
        help="Allow mixed native/working resolution inputs. Intended for diagnostics only.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    export_payload = _load_json(args.export)
    excluded_keys: set[str] = set(export_payload.get("excluded_pair_group_keys") or [])
    holdout_seed = None
    if args.holdout_csv:
        lanes = {part.strip() for part in args.holdout_lane.split(",") if part.strip()}
        holdout_keys, metadata = load_pair_filter_keys(args.holdout_csv, lanes=lanes)
        excluded_keys.update(holdout_keys)
        seeds = metadata.get("holdout_seeds") or []
        holdout_seed = seeds[0] if len(seeds) == 1 else ",".join(seeds)
        validate_holdout_exclusion(export_payload, holdout_keys)

    resolution_mode_counts = validate_resolution_consistency(
        export_payload,
        expected_resolution_mode=args.expected_resolution_mode,
        allow_mixed_resolution=args.allow_mixed_resolution,
    )

    calibration = build_calibration(
        export_payload,
        source_export=str(args.export),
        target_precision=args.target_precision,
        training_target_precision=args.training_target_precision,
        min_labeled_samples=args.min_labeled_samples,
        excluded_pair_group_keys=excluded_keys,
        holdout_seed=holdout_seed,
        policy_version=args.policy_version,
        resolution_mode_counts=resolution_mode_counts,
    )
    validate_confidence_coverage(
        calibration,
        max_missing_confidence_ratio=args.max_missing_confidence_ratio,
    )
    _write_json(args.out, calibration)
    print(json.dumps({
        "out": str(args.out),
        "families": len(calibration["families"]),
        "auto_accept_families": sorted(
            family
            for family, policy in calibration["families"].items()
            if policy.get("auto_accept")
        ),
    }, indent=2))


if __name__ == "__main__":
    main()
