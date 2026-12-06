#!/usr/bin/env python3
"""Compare a Codex visual audit progress file with completed Postgres QA.

The Codex progress file captures the assistant-proposed audit workspace. The
Postgres audit tables capture Robert's completed QA after sync. This script
rebuilds the durable comparison report without relying on temporary files.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.models.db_models import AuditEvent, AuditProposal, AuditSession


REPO_ROOT = Path(__file__).resolve().parents[2]
NODE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_JSON_OUT = REPO_ROOT / "artifacts" / "audit_comparisons" / "2026-06-09_codex_vs_robert_audit_diff.json"
DEFAULT_MD_OUT = REPO_ROOT / "docs" / "reports" / "2026-06-09_codex_vs_robert_audit_diff.md"
SOURCE_BUCKET_ALIASES: dict[str, tuple[str, ...]] = {
    "qwen": ("qwen", "qwq"),
    "minimax": ("minimax", "mini-max"),
    "nemotron": ("nemotron",),
    "gpt": ("gpt", "openai"),
    "gemini": ("gemini", "google"),
    "claude": ("claude", "anthropic"),
    "dino": ("dino",),
    "yolo": ("yolo", "sahi"),
    "rfdetr": ("rfdetr", "rf-detr", "rf_detr"),
    "sam": ("sam", "sam2", "sam3"),
    "clean_diff": ("clean_diff", "clean-diff", "reference_delta", "reference-delta"),
    "manual": ("manual", "human"),
    "vlm": ("vlm", "vision-language"),
}
UNIQUE_SOURCE_IGNORED_BUCKETS = {"vlm", "nemotron"}
SOURCE_METRIC_BUCKETS = (
    "qwen",
    "minimax",
    "nemotron",
    "gpt",
    "gemini",
    "claude",
    "dino",
    "yolo",
    "rfdetr",
    "sam",
    "clean_diff",
    "manual",
)


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _database_url() -> str:
    _load_dotenv(NODE_ROOT / ".env")
    return os.environ.get(
        "DATABASE_URL",
        "postgresql://dev:devpassword@127.0.0.1:5434/comic_grader",
    )


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=True)
        f.write("\n")


def _same_bbox(first: list[Any] | None, second: list[Any] | None) -> bool:
    if not first or not second or len(first) != 4 or len(second) != 4:
        return False
    return all(abs(float(a) - float(b)) <= 0.5 for a, b in zip(first, second))


def _proposal_key(session_id: str, proposal_id: str) -> tuple[str, str]:
    return (session_id, proposal_id)


def _counter_dict(counter: Counter[Any]) -> dict[str, int]:
    return {str(key): int(value) for key, value in sorted(counter.items())}


def _top_change_dict(counter: Counter[tuple[str, str]], limit: int = 20) -> list[dict[str, Any]]:
    return [
        {"from": source, "to": target, "count": count}
        for (source, target), count in counter.most_common(limit)
    ]


def _rate(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round(float(numerator) / float(denominator), 6)


def _source_model_buckets(proposal: dict[str, Any], case: dict[str, Any] | None = None) -> set[str]:
    buckets: set[str] = set()
    for text in _source_model_strings(proposal, case):
        lowered = text.lower()
        for bucket, aliases in SOURCE_BUCKET_ALIASES.items():
            if any(alias in lowered for alias in aliases):
                buckets.add(bucket)

    source = str(proposal.get("source") or "").lower()
    if source == "dino_vlm":
        buckets.update({"dino", "vlm"})
    if proposal.get("vlm"):
        buckets.add("vlm")
    return buckets


def _source_model_strings(
    proposal: dict[str, Any],
    case: dict[str, Any] | None = None,
) -> Iterable[str]:
    del case
    for key in (
        "source",
        "proposal_source",
        "proposalSource",
        "proposal_sources",
        "proposalSources",
        "model",
        "model_id",
        "modelId",
        "provider",
        "origin",
        "provenance",
        "specialist_source",
        "specialistSource",
        "sourceModels",
        "source_models",
    ):
        yield from _strings_from_value(proposal.get(key))

    vlm = proposal.get("vlm")
    if isinstance(vlm, dict):
        for key in ("model", "provider", "source", "mode"):
            yield from _strings_from_value(vlm.get(key))


def _strings_from_value(value: Any) -> Iterable[str]:
    if value is None:
        return
    if isinstance(value, str):
        if value:
            yield value
        return
    if isinstance(value, dict):
        for child in value.values():
            yield from _strings_from_value(child)
        return
    if isinstance(value, (list, tuple, set)):
        for child in value:
            yield from _strings_from_value(child)
        return
    yield str(value)


def _is_unique_to_bucket(buckets: set[str], bucket: str) -> bool:
    if bucket not in buckets:
        return False
    return not (buckets - {bucket} - UNIQUE_SOURCE_IGNORED_BUCKETS)


def _source_model_metrics(
    *,
    proposed: Counter[str],
    final_accepted: Counter[str],
    unique_final_accepted: Counter[str],
    accepted_reference_count: int,
) -> dict[str, Any]:
    bucket_rows: dict[str, dict[str, Any]] = {}
    for bucket in SOURCE_METRIC_BUCKETS:
        bucket_rows[bucket] = {
            "codex_proposals": int(proposed.get(bucket, 0)),
            "final_accepted": int(final_accepted.get(bucket, 0)),
            "unique_final_accepted": int(unique_final_accepted.get(bucket, 0)),
            "unique_recall": _rate(int(unique_final_accepted.get(bucket, 0)), accepted_reference_count),
        }
    return {
        "accepted_reference_count": int(accepted_reference_count),
        "unique_definition": (
            "Accepted Robert-QA boxes from Codex proposals whose saved provenance "
            "contains the bucket and no other non-generic source/model bucket."
        ),
        "buckets": bucket_rows,
    }


def _percent(value: float) -> str:
    return f"{value * 100:.1f}%"


def build_comparison(db: Session, codex_progress_path: Path, generated_at: str) -> dict[str, Any]:
    codex_payload = _load_json(codex_progress_path)
    codex_cases = codex_payload.get("cases") or []
    codex_case_by_id = {case["id"]: case for case in codex_cases}
    codex_case_ids = {case["id"] for case in codex_cases}
    codex_proposals = {
        _proposal_key(case["id"], proposal["id"]): proposal
        for case in codex_cases
        for proposal in case.get("proposals", []) or []
    }

    db_sessions = {
        session.audit_session_id: session
        for session in db.query(AuditSession).order_by(AuditSession.audit_session_id.asc()).all()
    }
    matched_session_ids = sorted(codex_case_ids & set(db_sessions))
    matched_session_set = set(matched_session_ids)

    db_proposals = {
        _proposal_key(proposal.audit_session_id, proposal.proposal_id): proposal
        for proposal in (
            db.query(AuditProposal)
            .filter(AuditProposal.audit_session_id.in_(matched_session_ids))
            .all()
        )
    }
    deleted_keys = {
        _proposal_key(event.audit_session_id, event.proposal_id)
        for event in (
            db.query(AuditEvent)
            .filter(
                AuditEvent.audit_session_id.in_(matched_session_ids),
                AuditEvent.event_type == "box_deleted",
            )
            .all()
        )
        if event.proposal_id
    }

    active_by_family: Counter[str] = Counter()
    final_accepted_by_family: Counter[str] = Counter()
    rejected_by_family: Counter[str] = Counter()
    accepted_not_in_codex_by_family: Counter[str] = Counter()
    status_counts: Counter[str] = Counter()
    family_corrections: Counter[tuple[str, str]] = Counter()
    source_proposed: Counter[str] = Counter()
    source_final_accepted: Counter[str] = Counter()
    source_unique_final_accepted: Counter[str] = Counter()
    missing_proposals: list[dict[str, Any]] = []

    active_count = 0
    final_accepted_count = 0
    pending_or_review_count = 0
    rejected_or_deleted_count = 0
    missing_count = 0
    active_family_changed_count = 0
    active_bbox_changed_count = 0

    for key, codex_proposal in codex_proposals.items():
        session_id, proposal_id = key
        if session_id not in matched_session_set:
            continue
        db_proposal = db_proposals.get(key)
        codex_family = codex_proposal.get("family") or "unknown"
        source_buckets = _source_model_buckets(codex_proposal, codex_case_by_id.get(session_id))
        for bucket in source_buckets:
            source_proposed[bucket] += 1

        if key in deleted_keys or (db_proposal and db_proposal.status == "rejected"):
            rejected_or_deleted_count += 1
            rejected_by_family[codex_family] += 1
            status_counts["rejected_or_deleted"] += 1
            continue

        if db_proposal:
            active_count += 1
            active_by_family[codex_family] += 1
            status_counts[f"active_{db_proposal.status}"] += 1
            if db_proposal.status == "accepted":
                final_accepted_count += 1
                final_accepted_by_family[codex_family] += 1
                for bucket in source_buckets:
                    source_final_accepted[bucket] += 1
                    if _is_unique_to_bucket(source_buckets, bucket):
                        source_unique_final_accepted[bucket] += 1
            else:
                pending_or_review_count += 1
            if db_proposal.family != codex_family:
                active_family_changed_count += 1
                family_corrections[(codex_family, db_proposal.family or "unknown")] += 1
            if not _same_bbox(codex_proposal.get("bbox"), db_proposal.bbox):
                active_bbox_changed_count += 1
            continue

        missing_count += 1
        status_counts["missing"] += 1
        missing_proposals.append(
            {
                "audit_session_id": session_id,
                "proposal_id": proposal_id,
                "family": codex_family,
                "status": codex_proposal.get("status"),
            }
        )

    for key, db_proposal in db_proposals.items():
        if db_proposal.status != "accepted" or key in codex_proposals:
            continue
        accepted_not_in_codex_by_family[db_proposal.family or "unknown"] += 1

    extra_db_sessions = sorted(set(db_sessions) - codex_case_ids)
    accepted_reference_count = final_accepted_count + sum(accepted_not_in_codex_by_family.values())
    source_metrics = _source_model_metrics(
        proposed=source_proposed,
        final_accepted=source_final_accepted,
        unique_final_accepted=source_unique_final_accepted,
        accepted_reference_count=accepted_reference_count,
    )
    qwen_unique_accepted = int(source_metrics["buckets"]["qwen"]["unique_final_accepted"])
    minimax_unique_accepted = int(source_metrics["buckets"]["minimax"]["unique_final_accepted"])

    return {
        "schema_version": "codex_robert_audit_comparison.v1",
        "generated_at": generated_at,
        "codex_progress_path": str(codex_progress_path),
        "matched_session_count": len(matched_session_ids),
        "extra_db_session_ids": extra_db_sessions,
        "summary": {
            "codex_session_count": len(codex_cases),
            "codex_proposals_in_matched_sessions": sum(
                1 for session_id, _ in codex_proposals if session_id in matched_session_set
            ),
            "codex_proposals_active_in_robert_qa": active_count,
            "codex_proposals_final_accepted": final_accepted_count,
            "codex_proposals_still_pending_or_review": pending_or_review_count,
            "codex_proposals_rejected_or_deleted": rejected_or_deleted_count,
            "codex_proposals_missing_from_db_comparison": missing_count,
            "accepted_boxes_not_in_codex_json": sum(accepted_not_in_codex_by_family.values()),
            "total_robert_accepted_in_matched_sessions": accepted_reference_count,
            "active_codex_boxes_family_changed": active_family_changed_count,
            "active_codex_boxes_bbox_changed": active_bbox_changed_count,
            "qwen_unique_accepted": qwen_unique_accepted,
            "qwen_unique_recall": source_metrics["buckets"]["qwen"]["unique_recall"],
            "minimax_unique_accepted": minimax_unique_accepted,
            "minimax_unique_recall": source_metrics["buckets"]["minimax"]["unique_recall"],
        },
        "status_counts": _counter_dict(status_counts),
        "active_by_codex_family": _counter_dict(active_by_family),
        "final_accepted_by_codex_family": _counter_dict(final_accepted_by_family),
        "rejected_or_deleted_by_codex_family": _counter_dict(rejected_by_family),
        "accepted_not_in_codex_by_final_family": _counter_dict(accepted_not_in_codex_by_family),
        "family_corrections": _top_change_dict(family_corrections),
        "source_model_metrics": source_metrics,
        "missing_proposals": missing_proposals,
    }


def _markdown_table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" if idx == 0 else "---:" for idx, _ in enumerate(headers)) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(value) for value in row) + " |")
    return lines


def render_markdown(comparison: dict[str, Any]) -> str:
    summary = comparison["summary"]
    families = sorted(
        set(comparison["active_by_codex_family"])
        | set(comparison["rejected_or_deleted_by_codex_family"])
        | set(comparison["accepted_not_in_codex_by_final_family"]),
        key=lambda family: (
            -int(comparison["active_by_codex_family"].get(family, 0)),
            family,
        ),
    )

    lines = [
        "# 2026-06-09 Codex vs Robert Audit Diff",
        "",
        "Source comparison:",
        "",
        f"- Codex pass: `{comparison['codex_progress_path']}`",
        "- Robert completed QA: Postgres `audit_sessions`, `audit_proposals`, and `audit_events`",
        f"- Scope: {comparison['matched_session_count']} matching sessions from the Codex JSON.",
        f"- Generated at: `{comparison['generated_at']}`",
        "",
        "Postgres also had these sessions not present in the Codex JSON:",
        "",
    ]
    for session_id in comparison["extra_db_session_ids"]:
        lines.append(f"- `{session_id}`")
    lines.extend(
        [
            "",
            "## Summary",
            "",
        ]
    )
    lines.extend(
        _markdown_table(
            ["Metric", "Count"],
            [
                ["Codex proposals in matched sessions", summary["codex_proposals_in_matched_sessions"]],
                ["Codex proposals active/kept by Robert", summary["codex_proposals_active_in_robert_qa"]],
                ["Codex proposals final accepted", summary["codex_proposals_final_accepted"]],
                ["Codex proposals still pending/needs-review", summary["codex_proposals_still_pending_or_review"]],
                ["Codex proposals rejected/deleted by Robert", summary["codex_proposals_rejected_or_deleted"]],
                ["Codex proposals missing from DB comparison", summary["codex_proposals_missing_from_db_comparison"]],
                ["Accepted boxes not in Codex JSON", summary["accepted_boxes_not_in_codex_json"]],
                ["Total Robert-accepted boxes in scope", summary["total_robert_accepted_in_matched_sessions"]],
                ["Active Codex boxes with family changed", summary["active_codex_boxes_family_changed"]],
                ["Active Codex boxes with bbox changed", summary["active_codex_boxes_bbox_changed"]],
                ["Qwen-unique accepted boxes", summary["qwen_unique_accepted"]],
                ["Qwen-unique recall", _percent(summary["qwen_unique_recall"])],
                ["MiniMax-unique accepted boxes", summary["minimax_unique_accepted"]],
                ["MiniMax-unique recall", _percent(summary["minimax_unique_recall"])],
            ],
        )
    )
    lines.extend(
        [
            "",
            "Interpretation:",
            "",
            "- Codex was directionally useful, but not complete enough for automation.",
            "- Robert's QA materially increased recall, especially for edge defects.",
            "- The most important improvement is not just being more conservative; it is being more systematic about edge/spine scans and tighter box placement.",
            "",
            "## Corrections By Family",
            "",
        ]
    )
    lines.extend(
        _markdown_table(
            ["Family", "Codex Active/Kept", "Codex Rejected/Deleted", "Accepted Not In Codex"],
            [
                [
                    family,
                    comparison["active_by_codex_family"].get(family, 0),
                    comparison["rejected_or_deleted_by_codex_family"].get(family, 0),
                    comparison["accepted_not_in_codex_by_final_family"].get(family, 0),
                ]
                for family in families
            ],
        )
    )
    lines.extend(["", "## Common Family Corrections", ""])
    lines.extend(
        _markdown_table(
            ["Change", "Count"],
            [
                [f"{row['from']} -> {row['to']}", row["count"]]
                for row in comparison["family_corrections"][:10]
            ],
        )
    )
    lines.extend(
        [
            "",
            "## Source/Model Unique Recall",
            "",
            "Unique recall is the share of Robert-accepted boxes in scope that came from a Codex proposal whose saved provenance names that source/model bucket and no other non-generic bucket.",
            "",
        ]
    )
    source_metrics = comparison.get("source_model_metrics") or {}
    bucket_metrics = source_metrics.get("buckets") or {}
    lines.extend(
        _markdown_table(
            ["Bucket", "Codex Proposals", "Final Accepted", "Unique Accepted", "Unique Recall"],
            [
                [
                    bucket,
                    metrics["codex_proposals"],
                    metrics["final_accepted"],
                    metrics["unique_final_accepted"],
                    _percent(metrics["unique_recall"]),
                ]
                for bucket, metrics in bucket_metrics.items()
                if metrics["codex_proposals"]
                or metrics["final_accepted"]
                or metrics["unique_final_accepted"]
                or bucket in {"qwen", "minimax"}
            ],
        )
    )
    lines.extend(
        [
            "",
            "## Practical Takeaways",
            "",
            "- Run a full edge sweep before patching: top, right, bottom, spine, corners.",
            "- Add more small `tear_chip` boxes along top/right/bottom edges instead of assuming the spine/corner boxes cover them.",
            "- Add more localized spine/stress defects when the spine strip is not enough.",
            "- Do not use large `stain` boxes as a catch-all for bottom or side toning.",
            "- Keep `water_damage` when localized staining has a moisture/tideline pattern; do not convert every subtle water candidate to `stain`.",
            "- Tighten corner boxes to the visible paper corner, not the scan border.",
            "- Inspect dark covers for `surface_wear` and `crease_bend`; these were common misses.",
            "",
            "## Suggested Next Run Procedure",
            "",
            "1. Patch 5-10 pairs, not the whole batch, then pause for Robert QA.",
            "2. Export or query the completed QA state.",
            "3. Compare accepted/rejected/added/family-changed/bbox-changed boxes.",
            "4. Update `docs/CODEX_VISUAL_AUDIT_GUIDELINES.md`.",
            "5. Continue the next chunk with the revised guideline loaded.",
            "",
        ]
    )
    return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex-progress", type=Path, required=True, help="Codex progress JSON path")
    parser.add_argument("--json-out", type=Path, default=DEFAULT_JSON_OUT, help="Output JSON comparison artifact")
    parser.add_argument("--md-out", type=Path, default=DEFAULT_MD_OUT, help="Output markdown report")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    engine = create_engine(_database_url())
    SessionLocal = sessionmaker(bind=engine)
    generated_at = _utc_now()
    with SessionLocal() as db:
        comparison = build_comparison(db, args.codex_progress.resolve(), generated_at)
    _write_json(args.json_out.resolve(), comparison)
    args.md_out.resolve().parent.mkdir(parents=True, exist_ok=True)
    args.md_out.resolve().write_text(render_markdown(comparison), encoding="utf-8")
    print(json.dumps(comparison["summary"], indent=2, sort_keys=True))
    print(f"Wrote JSON: {args.json_out}")
    print(f"Wrote markdown: {args.md_out}")


if __name__ == "__main__":
    main()
