"""Stable operational health snapshot for CI and internal reporting."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from app.harness.bridge.retirement_report import build_legacy_retirement_report
from app.services.pipeline_metrics import MetricsCollector


def build_operational_health_snapshot(
    collector: MetricsCollector,
    repo_root: Path,
    *,
    window_hours: float = 168,
    top_n: int = 5,
) -> Dict[str, Any]:
    """Return a normalized snapshot of the highest-signal operational metrics."""
    readout = collector.get_operational_readout(window_hours=window_hours, top_n=top_n)
    trust = collector.get_trust_tier_distribution(window_hours)
    severity = collector.get_severity_disagreement(window_hours=window_hours)
    retirement = build_legacy_retirement_report(repo_root)
    severity_families = sorted(
        (
            {
                "family": family,
                "compared": stats.compared,
                "disagrees": stats.disagrees,
                "disagree_rate": stats.disagree_rate,
                "mean_gap": stats.mean_gap,
            }
            for family, stats in severity.items()
            if stats.compared > 0
        ),
        key=lambda entry: (
            entry["disagree_rate"],
            entry["mean_gap"],
            entry["disagrees"],
        ),
        reverse=True,
    )[:top_n]

    return {
        "schema_version": 1,
        "window_hours": window_hours,
        "headline": _normalize_headline(readout.headline),
        "review_burden_by_family": _normalize_review_families(readout.top_review_families),
        "challenger_veto_rate_by_family": _normalize_false_positive_families(
            readout.top_false_positive_families
        ),
        "severity_disagreement_by_family": _normalize_severity_families(severity_families),
        "top_impostors_by_family": _normalize_impostors(readout.top_impostor_hypotheses),
        "trust_tier_distribution": _normalize_trust_tiers(trust.get("tiers", {})),
        "provenance_coverage_rate": _round(retirement.signals.provenance_coverage_rate),
        "bridge_retirement_eligible": retirement.assessment.eligible,
        "bridge_retirement_failures": list(retirement.assessment.failures),
    }


def _normalize_headline(headline: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "total_jobs": int(headline.get("total_jobs", 0)),
        "total_defects_in": int(headline.get("total_defects_in", 0)),
        "total_defects_out": int(headline.get("total_defects_out", 0)),
        "high_trust_pct": _round(headline.get("high_trust_pct", 0.0)),
        "review_queue_families": int(headline.get("review_queue_families", 0)),
    }


def _normalize_review_families(families: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "family": str(entry["family"]),
            "review_required": int(entry["review_required"]),
            "review_rate": _round(entry["review_rate"]),
        }
        for entry in families
    ]


def _normalize_false_positive_families(
    families: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    return [
        {
            "family": str(entry["family"]),
            "combined_fp_rate": _round(entry["combined_fp_rate"]),
            "m2f_rejection_rate": _round(entry["m2f_rejection_rate"]),
            "vlm_refute_rate": _round(entry["vlm_refute_rate"]),
        }
        for entry in families
    ]


def _normalize_severity_families(
    families: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    return [
        {
            "family": str(entry["family"]),
            "compared": int(entry.get("compared", entry.get("disagrees", 0))),
            "disagrees": int(entry["disagrees"]),
            "disagree_rate": _round(entry["disagree_rate"]),
            "mean_gap": _round(entry["mean_gap"]),
        }
        for entry in families
    ]


def _normalize_impostors(impostors: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "family": str(entry["family"]),
            "impostor_hypothesis": str(entry["impostor_hypothesis"]),
            "count": int(entry["count"]),
        }
        for entry in impostors
    ]


def _normalize_trust_tiers(tiers: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    return {
        name: {
            "count": int(payload.get("count", 0)),
            "pct": _round(payload.get("pct", 0.0)),
        }
        for name, payload in sorted(tiers.items())
    }


def _round(value: Any) -> float:
    return round(float(value), 4)
