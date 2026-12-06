#!/usr/bin/env python3
"""Compute severity and Codex-first-pass agreement for auto-accept review."""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


def severity_agreement(payload: dict[str, Any]) -> list[dict[str, Any]]:
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    for candidate in payload.get("candidates") or []:
        original = candidate.get("original") or {}
        final = candidate.get("final") or {}
        family = str(original.get("family") or "").strip()
        accepted_same_family = (
            family
            and final.get("proposal_exists", True) is True
            and final.get("status") == "accepted"
            and str(final.get("family") or "").strip() == family
        )
        if not accepted_same_family:
            continue
        original_band = original.get("severity_band")
        final_band = final.get("severity_band")
        if original_band is None or final_band is None:
            counts[family]["missing_band"] += 1
            continue
        try:
            delta = abs(int(original_band) - int(final_band))
        except (TypeError, ValueError):
            counts[family]["missing_band"] += 1
            continue
        counts[family]["comparable"] += 1
        if delta == 0:
            counts[family]["exact"] += 1
        if delta <= 1:
            counts[family]["within_one"] += 1

    rows: list[dict[str, Any]] = []
    for family, values in sorted(counts.items()):
        comparable = values["comparable"]
        rows.append({
            "family": family,
            "comparable_samples": comparable,
            "missing_band_samples": values["missing_band"],
            "exact_matches": values["exact"],
            "within_one_matches": values["within_one"],
            "severity_exact_agreement": round(values["exact"] / comparable, 6) if comparable else None,
            "severity_within_one_agreement": round(values["within_one"] / comparable, 6) if comparable else None,
        })
    return rows


FIRST_PASS_SUFFIX_PREFERENCE = (
    "codex_first_pass_audit.json",
    "codex_first_pass.json",
    "codex_first_pass_recovery.json",
    "codex_first_pass_summary.json",
)


def wilson_lower_bound(
    successes: int,
    total: int,
    z: float = 1.959963984540054,
) -> float | None:
    if total <= 0:
        return None
    observed = successes / total
    denominator = 1 + (z * z / total)
    center = observed + (z * z / (2 * total))
    spread = z * math.sqrt(
        (observed * (1 - observed) / total) + (z * z / (4 * total * total))
    )
    return (center - spread) / denominator


def _first_pass_lane_key(path: Path) -> str | None:
    for suffix in FIRST_PASS_SUFFIX_PREFERENCE:
        if path.name.endswith(suffix):
            return path.name[: -len(suffix)].rstrip("_") or "default"
    return None


def discover_first_pass_files(wave_root: Path) -> tuple[list[Path], dict[str, Any]]:
    """Find one best durable artifact for every independently-audited wave lane."""
    files: list[Path] = []
    recoverable_waves: set[str] = set()
    discovered_lanes: list[dict[str, str]] = []
    wave_dirs = sorted(
        path for path in wave_root.glob("legacy_gold_wave*") if path.is_dir()
    )
    for wave_dir in wave_dirs:
        lane_candidates: dict[str, list[Path]] = defaultdict(list)
        for path in wave_dir.glob("*codex_first_pass*.json"):
            lane = _first_pass_lane_key(path)
            if lane is not None:
                lane_candidates[lane].append(path)
        for lane, candidates in sorted(lane_candidates.items()):
            selected = min(
                candidates,
                key=lambda path: FIRST_PASS_SUFFIX_PREFERENCE.index(
                    next(
                        suffix
                        for suffix in FIRST_PASS_SUFFIX_PREFERENCE
                        if path.name.endswith(suffix)
                    )
                ),
            )
            files.append(selected)
            recoverable_waves.add(wave_dir.name)
            discovered_lanes.append({
                "wave": wave_dir.name,
                "lane": lane,
                "path": str(selected),
            })

    wave_numbers = sorted(
        int(match.group(1))
        for path in wave_dirs
        if (match := re.search(r"wave(\d+)$", path.name))
    )
    return files, {
        "wave_directories": len(wave_dirs),
        "highest_wave_number": max(wave_numbers, default=0),
        "recoverable_wave_count": len(recoverable_waves),
        "recoverable_waves": sorted(recoverable_waves),
        "recoverable_lane_count": len(discovered_lanes),
        "lanes": discovered_lanes,
    }


def first_pass_agreement(
    export_payload: dict[str, Any],
    first_pass_files: list[Path],
) -> dict[str, Any]:
    human: dict[tuple[str, str], dict[str, Any]] = {}
    human_by_proposal_id: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for candidate in export_payload.get("candidates") or []:
        session_id = str(candidate.get("audit_session_id") or "").strip()
        proposal_id = str(candidate.get("proposal_id") or "").strip()
        final = candidate.get("final") or {}
        original = candidate.get("original") or {}
        if session_id and proposal_id and final.get("status") in {"accepted", "rejected"}:
            human[(session_id, proposal_id)] = final
            human_by_proposal_id[proposal_id] = (original, final)

    counts: dict[str, Counter[str]] = defaultdict(Counter)
    file_rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for path in first_pass_files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        matched = 0
        unmatched = 0
        for case in payload.get("cases") or []:
            session_id = str(case.get("id") or "").strip()
            proposals = case.get("proposals") or case.get("decisions") or []
            for proposal in proposals:
                proposal_id = str(proposal.get("id") or proposal.get("proposal_id") or "").strip()
                codex_status = str(proposal.get("status") or "").strip()
                fallback = human_by_proposal_id.get(proposal_id)
                family = str(
                    proposal.get("family")
                    or ((fallback or ({}, {}))[0]).get("family")
                    or ""
                ).strip()
                if not proposal_id or not family or codex_status not in {"accepted", "rejected"}:
                    continue
                key = (session_id or "proposal-id-only", proposal_id)
                if key in seen:
                    continue
                seen.add(key)
                human_state = human.get((session_id, proposal_id)) if session_id else None
                if human_state is None and fallback is not None:
                    human_state = fallback[1]
                if human_state is None:
                    unmatched += 1
                    counts[family]["unmatched"] += 1
                    continue
                human_status = str(human_state.get("status") or "").strip()
                matched += 1
                counts[family]["compared"] += 1
                if human_status == codex_status:
                    counts[family]["agreed"] += 1
                counts[family][f"{codex_status}_to_{human_status}"] += 1
                if codex_status == "accepted" and human_status == "accepted":
                    codex_band = (
                        proposal.get("severityBand")
                        or proposal.get("severity_band")
                        or proposal.get("severity")
                    )
                    human_band = human_state.get("severity_band")
                    if codex_band is None or human_band is None:
                        counts[family]["accepted_severity_missing"] += 1
                    else:
                        try:
                            delta = abs(int(codex_band) - int(human_band))
                        except (TypeError, ValueError):
                            counts[family]["accepted_severity_missing"] += 1
                        else:
                            counts[family]["accepted_severity_comparable"] += 1
                            if delta == 0:
                                counts[family]["accepted_severity_exact"] += 1
                            if delta <= 1:
                                counts[family]["accepted_severity_within_one"] += 1
        file_rows.append({"path": str(path), "matched": matched, "unmatched": unmatched})

    family_rows: list[dict[str, Any]] = []
    for family, values in sorted(counts.items()):
        compared = values["compared"]
        codex_accepted = values["accepted_to_accepted"] + values["accepted_to_rejected"]
        codex_rejected = values["rejected_to_rejected"] + values["rejected_to_accepted"]
        accepted_agreement = values["accepted_to_accepted"] / codex_accepted if codex_accepted else None
        rejected_agreement = values["rejected_to_rejected"] / codex_rejected if codex_rejected else None
        severity_comparable = values["accepted_severity_comparable"]
        family_rows.append({
            "family": family,
            "compared": compared,
            "agreed": values["agreed"],
            "decision_agreement": round(values["agreed"] / compared, 6) if compared else None,
            "decision_agreement_wilson_lower_95": (
                round(wilson_lower_bound(values["agreed"], compared), 6) if compared else None
            ),
            "codex_accepted": codex_accepted,
            "accepted_to_accepted": values["accepted_to_accepted"],
            "accepted_to_rejected": values["accepted_to_rejected"],
            "accept_agreement": round(accepted_agreement, 6) if accepted_agreement is not None else None,
            "accept_agreement_wilson_lower_95": (
                round(
                    wilson_lower_bound(values["accepted_to_accepted"], codex_accepted),
                    6,
                )
                if codex_accepted else None
            ),
            "codex_rejected": codex_rejected,
            "rejected_to_rejected": values["rejected_to_rejected"],
            "rejected_to_accepted": values["rejected_to_accepted"],
            "reject_agreement": round(rejected_agreement, 6) if rejected_agreement is not None else None,
            "reject_agreement_wilson_lower_95": (
                round(
                    wilson_lower_bound(values["rejected_to_rejected"], codex_rejected),
                    6,
                )
                if codex_rejected else None
            ),
            "accepted_severity_comparable": severity_comparable,
            "accepted_severity_missing": values["accepted_severity_missing"],
            "accepted_severity_exact": values["accepted_severity_exact"],
            "accepted_severity_within_one": values["accepted_severity_within_one"],
            "accepted_severity_exact_agreement": (
                round(values["accepted_severity_exact"] / severity_comparable, 6)
                if severity_comparable else None
            ),
            "accepted_severity_within_one_agreement": (
                round(values["accepted_severity_within_one"] / severity_comparable, 6)
                if severity_comparable else None
            ),
            "unmatched": values["unmatched"],
        })
    return {
        "files": file_rows,
        "matched": sum(row["matched"] for row in file_rows),
        "unmatched": sum(row["unmatched"] for row in file_rows),
        "by_family": family_rows,
    }


def build_report(
    export_payload: dict[str, Any],
    *,
    wave_root: Path,
) -> dict[str, Any]:
    files, coverage = discover_first_pass_files(wave_root)
    return {
        "schema_version": "auto_accept_agreement_evidence.v2",
        "source_exported_at": export_payload.get("exported_at"),
        "severity_agreement": severity_agreement(export_payload),
        "first_pass_recoverability": coverage,
        "first_pass_agreement": first_pass_agreement(export_payload, files),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", required=True, type=Path)
    parser.add_argument("--wave-root", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    payload = json.loads(args.export.read_text(encoding="utf-8"))
    report = build_report(payload, wave_root=args.wave_root)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({
        "out": str(args.out),
        "severity_families": len(report["severity_agreement"]),
        "first_pass_families": len(report["first_pass_agreement"]["by_family"]),
        "first_pass_files": len(report["first_pass_agreement"]["files"]),
    }, indent=2))


if __name__ == "__main__":
    main()
