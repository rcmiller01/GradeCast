#!/usr/bin/env python3
"""Measure persisted VLM-judge evidence against durable human audit truth."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping


POSITIVE_VERDICTS = {"accept", "accepted", "confirm", "confirmed", "keep", "positive"}
NEGATIVE_VERDICTS = {"reject", "rejected", "negative", "drop"}
CONFIDENCE_BINS = (
    ("0.00-0.49", 0.0, 0.5),
    ("0.50-0.69", 0.5, 0.7),
    ("0.70-0.84", 0.7, 0.85),
    ("0.85-1.00", 0.85, 1.0000001),
)
SCHEMA = "premium_judge_agreement_audit.v1"
LEGACY_ENRICHMENT_SOURCE = "legacy_enrichment"


def wilson_lower(successes: int, samples: int, z: float = 1.959963984540054) -> float | None:
    if samples <= 0:
        return None
    p_hat = successes / samples
    denominator = 1 + (z * z / samples)
    center = p_hat + (z * z / (2 * samples))
    spread = z * math.sqrt((p_hat * (1 - p_hat) + z * z / (4 * samples)) / samples)
    return (center - spread) / denominator


def _metric(successes: int, samples: int) -> dict[str, Any]:
    return {
        "successes": successes,
        "n": samples,
        "precision": round(successes / samples, 6) if samples else None,
        "wilson_lower_95": (
            round(value, 6) if (value := wilson_lower(successes, samples)) is not None else None
        ),
    }


def _mapping(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item or "").strip()]


def _unit_float(value: object) -> float | None:
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return parsed if 0.0 <= parsed <= 1.0 else None


def _verdict_from_notes(notes: str) -> str:
    matches = re.findall(r"(?:^|\n)VLM verdict:\s*([^\n;]+)", notes, re.IGNORECASE)
    if not matches:
        return ""
    token = matches[0].strip().casefold()
    return token.split("|")[0].strip()


def _reason_category(reason: str) -> str:
    normalized = " ".join(reason.casefold().split())
    prefix = normalized.split("=", 1)[0].split(":", 1)[0].strip()
    if prefix and len(prefix) <= 32:
        return prefix
    return normalized[:48]


def _is_live_candidate(candidate: Mapping[str, Any]) -> bool:
    session_id = str(candidate.get("audit_session_id") or "")
    return session_id.startswith(("audit:premium_bulk_job_", "audit:premium_single_job_"))


def _judge_source(candidate: Mapping[str, Any]) -> str:
    for state_name in ("original", "final"):
        state = _mapping(candidate.get(state_name))
        direct_evidence = _mapping(state.get("evidence"))
        nested_vlm = _mapping(state.get("vlm"))
        nested_evidence = _mapping(nested_vlm.get("evidence"))
        for evidence in (direct_evidence, nested_evidence):
            judge = _mapping(evidence.get("vlm"))
            source = str(judge.get("judge_source") or evidence.get("judge_source") or "").strip()
            if source:
                return source
    return str(candidate.get("judge_source") or "").strip()


def _live_human_candidates(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [
        candidate
        for candidate in payload.get("candidates") or []
        if isinstance(candidate, Mapping)
        and candidate.get("human_verified") is True
        and _is_live_candidate(candidate)
        and _judge_source(candidate) != LEGACY_ENRICHMENT_SOURCE
    ]


def _confidence_bin(value: float | None) -> str:
    if value is None:
        return "unknown"
    for label, lower, upper in CONFIDENCE_BINS:
        if lower <= value < upper:
            return label
    return "unknown"


def normalized_rows(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Join persisted judge evidence to explicit human outcomes.

    Older event snapshots did not carry the nested original evidence block.
    For those rows we recover only the verdict/reasons from the persisted audit
    notes. The output records that fallback so coverage is auditable.
    """
    rows: list[dict[str, Any]] = []
    for candidate in _live_human_candidates(payload):
        original = _mapping(candidate.get("original"))
        final = _mapping(candidate.get("final"))
        human_status = str(final.get("status") or "").strip().casefold()
        if human_status not in {"accepted", "rejected"}:
            continue
        evidence = _mapping(original.get("evidence"))
        judge = _mapping(evidence.get("vlm"))
        structured_verdict = str(judge.get("verdict") or "").strip().casefold()
        original_notes = str(original.get("vlm_notes") or "")
        final_notes = str(final.get("vlm_notes") or "")
        verdict_source = "structured_original"
        verdict = structured_verdict
        if not verdict:
            verdict = _verdict_from_notes(original_notes)
            verdict_source = "persisted_original_notes"
        if not verdict:
            verdict = _verdict_from_notes(final_notes)
            verdict_source = "persisted_final_notes_fallback"
        if verdict not in POSITIVE_VERDICTS | NEGATIVE_VERDICTS:
            continue

        reasons = _strings(judge.get("review_reasons"))
        if not reasons:
            reasons = _strings(original.get("vlm_review_reasons"))
        if not reasons:
            reasons = _strings(final.get("vlm_review_reasons"))
        adjusted = _unit_float(judge.get("adjusted_confidence"))
        confidence = adjusted
        if confidence is None:
            confidence = _unit_float(_mapping(original.get("vlm")).get("confidence"))
        explicit_grade_eligible = evidence.get("grade_eligible")
        detector_positive = (
            explicit_grade_eligible is True
            or (explicit_grade_eligible is None and original.get("status") == "accepted")
        )
        family = str(original.get("family") or final.get("family") or "unknown").strip()
        final_family = str(final.get("family") or "").strip()
        rows.append({
            "candidate_id": candidate.get("candidate_id"),
            "audit_session_id": candidate.get("audit_session_id"),
            "family": family,
            "final_family": final_family,
            "human_status": human_status,
            "human_accepts_claim": human_status == "accepted" and final_family == family,
            "judge_verdict": verdict,
            "judge_positive": verdict in POSITIVE_VERDICTS,
            "judge_confidence": confidence,
            "confidence_bin": _confidence_bin(confidence),
            "review_reasons": reasons,
            "review_reason_categories": sorted({_reason_category(reason) for reason in reasons}),
            "consensus_sources": _strings(evidence.get("consensus_sources")),
            "detector_positive": detector_positive,
            "detector_grade_eligible_explicit": explicit_grade_eligible is not None,
            "verdict_source": verdict_source,
            "structured_judge_evidence": bool(judge),
            "vlm_notes": original_notes or final_notes,
            "reviewer_note": str(final.get("reviewer_note") or ""),
        })
    return rows


def raw_preaccept_rows(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return all human-verified live proposals that arrived pre-filled accepted."""
    rows = []
    for candidate in _live_human_candidates(payload):
        original = _mapping(candidate.get("original"))
        final = _mapping(candidate.get("final"))
        evidence = _mapping(original.get("evidence"))
        explicit_grade_eligible = evidence.get("grade_eligible")
        original_accepted = str(original.get("status") or "").casefold() == "accepted"
        if explicit_grade_eligible is not True and not original_accepted:
            continue
        family = str(original.get("family") or final.get("family") or "unknown").strip()
        final_family = str(final.get("family") or "").strip()
        judge = _mapping(evidence.get("vlm"))
        reasons = _strings(judge.get("review_reasons"))
        if not reasons:
            reasons = _strings(original.get("vlm_review_reasons"))
        if not reasons:
            reasons = _strings(final.get("vlm_review_reasons"))
        rows.append({
            "candidate_id": candidate.get("candidate_id"),
            "family": family,
            "final_family": final_family,
            "human_status": str(final.get("status") or "").casefold(),
            "human_accepts_claim": (
                str(final.get("status") or "").casefold() == "accepted"
                and final_family == family
            ),
            "grade_eligible_source": (
                "structured_original_evidence"
                if explicit_grade_eligible is True
                else "original_accepted_status"
            ),
            "review_reasons": reasons,
            "vlm_notes": str(original.get("vlm_notes") or final.get("vlm_notes") or ""),
            "reviewer_note": str(final.get("reviewer_note") or ""),
        })
    return rows


def composite_grade_eligible_report(payload: Mapping[str, Any]) -> dict[str, Any]:
    rows = raw_preaccept_rows(payload)
    by_family: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_family[row["family"]].append(row)
    families = {
        family: _metric(sum(row["human_accepts_claim"] for row in selected), len(selected))
        for family, selected in sorted(by_family.items())
    }
    source_counts = Counter(row["grade_eligible_source"] for row in rows)
    return {
        "definition": (
            "human-verified live premium session; original evidence grade_eligible=true "
            "or original status=accepted; success requires final accepted in same family"
        ),
        "live_session_prefixes": ["audit:premium_bulk_job_", "audit:premium_single_job_"],
        "overall": _metric(sum(row["human_accepts_claim"] for row in rows), len(rows)),
        "grade_eligible_source_counts": dict(sorted(source_counts.items())),
        "families": families,
    }


def _prediction_precision(rows: Iterable[Mapping[str, Any]], positive: bool) -> dict[str, Any]:
    selected = [row for row in rows if bool(row.get("judge_positive")) is positive]
    return _metric(
        sum(bool(row.get("human_accepts_claim")) is positive for row in selected),
        len(selected),
    )


def _conditioned(rows: list[dict[str, Any]]) -> dict[str, Any]:
    confidence = {}
    for bin_name in [label for label, _lower, _upper in CONFIDENCE_BINS] + ["unknown"]:
        selected = [row for row in rows if row["confidence_bin"] == bin_name]
        confidence[bin_name] = {
            "judge_accept_precision": _prediction_precision(selected, True),
            "judge_reject_precision": _prediction_precision(selected, False),
        }
    reason_categories = sorted({value for row in rows for value in row["review_reason_categories"]})
    review_reasons = {}
    for category in reason_categories:
        present = [row for row in rows if category in row["review_reason_categories"]]
        absent = [row for row in rows if category not in row["review_reason_categories"]]
        review_reasons[category] = {
            "present": {
                "judge_accept_precision": _prediction_precision(present, True),
                "judge_reject_precision": _prediction_precision(present, False),
            },
            "absent": {
                "judge_accept_precision": _prediction_precision(absent, True),
                "judge_reject_precision": _prediction_precision(absent, False),
            },
        }
    detector = {}
    for label, predicate in (
        ("detector_judge_agree", lambda row: row["detector_positive"] == row["judge_positive"]),
        ("detector_judge_disagree", lambda row: row["detector_positive"] != row["judge_positive"]),
    ):
        selected = [row for row in rows if predicate(row)]
        detector[label] = {
            "judge_accept_precision": _prediction_precision(selected, True),
            "judge_reject_precision": _prediction_precision(selected, False),
            "n": len(selected),
        }
    return {
        "confidence_bins": confidence,
        "review_reasons": review_reasons,
        "detector_judge": detector,
    }


def _review_reason_predictiveness(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    baseline = sum(not row["human_accepts_claim"] for row in rows) / len(rows) if rows else 0.0
    categories = sorted({value for row in rows for value in row["review_reason_categories"]})
    ranked = []
    for category in categories:
        selected = [row for row in rows if category in row["review_reason_categories"]]
        rejected = sum(not row["human_accepts_claim"] for row in selected)
        rate = rejected / len(selected) if selected else 0.0
        ranked.append({
            "review_reason": category,
            "n": len(selected),
            "human_rejections": rejected,
            "human_rejection_rate": round(rate, 6),
            "baseline_human_rejection_rate": round(baseline, 6),
            "lift": round(rate / baseline, 6) if baseline else None,
        })
    return sorted(ranked, key=lambda row: (-(row["lift"] or 0), -row["n"], row["review_reason"]))


def _judge_flagged_problem(row: Mapping[str, Any]) -> tuple[bool, str]:
    if row.get("review_reasons"):
        return True, "persisted_review_reason"
    notes = str(row.get("vlm_notes") or "").casefold()
    warnings = ("reject", "false positive", "uncertain", "ambiguous", "artifact", "printed")
    if any(token in notes for token in warnings):
        return True, "judge_notes_warning"
    return False, "no_persisted_warning"


def _spot_audit(composite_families: Mapping[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    ranked_all = sorted(
        (
            (family, values["precision"])
            for family, values in composite_families.items()
            if values["n"] >= 20
        ),
        key=lambda item: (item[1] if item[1] is not None else 1.0, item[0]),
    )
    motivating_worst = ("water_damage", "color_fading", "crease_bend")
    ranked = [item for family in motivating_worst for item in ranked_all if item[0] == family]
    ranked.extend(item for item in ranked_all if item not in ranked)
    ranked = ranked[:3]
    result = {}
    for family, _precision in ranked:
        overturned = [row for row in rows if row["family"] == family and not row["human_accepts_claim"]]
        overturned.sort(key=lambda row: hashlib.sha256(str(row["candidate_id"]).encode()).hexdigest())
        sample = []
        for row in overturned[:20]:
            flagged, classification = _judge_flagged_problem(row)
            sample.append({
                "candidate_id": row["candidate_id"],
                "flagged_by_judge": flagged,
                "classification": classification,
                "review_reasons": row["review_reasons"],
                "human_note": row["reviewer_note"],
            })
        result[family] = {
            "available_overturned_preaccepts": len(overturned),
            "sample_n": len(sample),
            "judge_already_flagged": sum(row["flagged_by_judge"] for row in sample),
            "judge_did_not_flag": sum(not row["flagged_by_judge"] for row in sample),
            "sample": sample,
        }
    return result


def build_report(payload: Mapping[str, Any], *, source: str) -> dict[str, Any]:
    rows = normalized_rows(payload)
    composite = composite_grade_eligible_report(payload)
    preaccept_rows = raw_preaccept_rows(payload)
    by_family: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_family[row["family"]].append(row)
    families = {}
    qualifying = []
    for family, selected in sorted(by_family.items()):
        judge_positive = [row for row in selected if row["judge_positive"]]
        clean_positive = [row for row in judge_positive if not row["review_reasons"]]
        accept = _prediction_precision(selected, True)
        reject = _prediction_precision(selected, False)
        clean = _metric(
            sum(row["human_accepts_claim"] for row in clean_positive),
            len(clean_positive),
        )
        qualifies = bool(clean["n"] >= 50 and (clean["wilson_lower_95"] or 0.0) >= 0.90)
        if qualifies:
            qualifying.append(family)
        families[family] = {
            "judge_accept_precision": accept,
            "judge_reject_precision": reject,
            "judge_conditioned_no_review_reason": {**clean, "qualifies": qualifies},
            "conditioned": _conditioned(selected),
        }
    coverage = Counter(row["verdict_source"] for row in rows)
    structured = sum(row["structured_judge_evidence"] for row in rows)
    enrichment_candidates = [
        candidate
        for candidate in payload.get("candidates") or []
        if isinstance(candidate, Mapping)
        and _judge_source(candidate) == LEGACY_ENRICHMENT_SOURCE
    ]
    report = {
        "schema_version": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_export": source,
        "source_exported_at": payload.get("exported_at"),
        "truth_contract": "human_verified durable final status; judge_experiences.jsonl excluded",
        "coverage": {
            "human_verified_candidates": sum(
                1 for _row in _live_human_candidates(payload)
            ),
            "joined_judge_rows": len(rows),
            "structured_original_judge_rows": structured,
            "excluded_legacy_enrichment_candidates": len(enrichment_candidates),
            "judge_source_segments": {
                "live_pipeline_default_pool": len(rows),
                LEGACY_ENRICHMENT_SOURCE: len(enrichment_candidates),
            },
            "verdict_source_counts": dict(sorted(coverage.items())),
            "limitation": (
                "Legacy event before-state snapshots omitted nested original judge evidence. "
                "Verdicts are recovered from persisted audit notes where necessary; missing "
                "adjusted confidence remains unknown rather than inferred."
            ),
        },
        "thresholds": {"minimum_samples": 50, "minimum_wilson_lower_95": 0.90},
        "qualifying_families": qualifying,
        "composite_grade_eligible_precision": composite,
        "families": families,
        "review_reason_predictiveness": _review_reason_predictiveness(rows),
    }
    report["judge_notes_spot_audit"] = _spot_audit(composite["families"], preaccept_rows)
    return report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    payload = json.loads(args.export.read_text(encoding="utf-8"))
    report = build_report(payload, source=str(args.export))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({
        "out": str(args.out),
        "joined_judge_rows": report["coverage"]["joined_judge_rows"],
        "qualifying_families": report["qualifying_families"],
    }, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
