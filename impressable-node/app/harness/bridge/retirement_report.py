"""Static retirement assessment for legacy bridge and compatibility paths.

The passing state of this report is the expected repo baseline. Treat any new
non-bridge callsite or compatibility reference as a regression unless the
retirement threshold is intentionally revised.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

from app.harness.bridge.retirement import (
    LegacyRetirementAssessment,
    LegacyRetirementCriteria,
    LegacyRetirementSignals,
    assess_legacy_retirement,
)
from app.harness.schemas.enums import FamilyBucket

BRIDGE_SYMBOLS = [
    "detection_to_trust_tier",
    "acceptance_tier_to_trust_tier",
    "detection_to_acceptance_tier",
    "defect_evidence_to_family_result",
    "compute_localization_agreement",
    "compute_class_consensus",
    "consensus_to_decision_record",
    "detection_to_existence_gate_result",
]

PRODUCT_SURFACE_FILES = [
    "app/api/routes_premium_grading.py",
    "app/api/routes_premium_jobs.py",
]


@dataclass(frozen=True)
class LegacyRetirementReport:
    """Computed retirement assessment plus supporting evidence."""

    signals: LegacyRetirementSignals
    assessment: LegacyRetirementAssessment
    evidence: Dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, object]:
        return {
            "signals": self.signals.__dict__,
            "assessment": self.assessment.to_dict(),
            "evidence": dict(self.evidence),
        }


def build_legacy_retirement_report(
    repo_root: Path,
    criteria: LegacyRetirementCriteria | None = None,
    replay_match_rate: float = 1.0,
    review_queue_rate: float = 0.0,
    open_blockers: int = 0,
) -> LegacyRetirementReport:
    """Assess bridge retirement readiness from current repo state."""
    criteria = criteria or LegacyRetirementCriteria()
    repo_root = repo_root.resolve()

    active_bridge_calls = _scan_active_bridge_calls(repo_root)
    acceptance_tier_calls = _scan_acceptance_tier_calls(repo_root)
    family_coverage = _scan_family_coverage(repo_root)
    surface_coverage = _scan_product_surface_coverage(repo_root)

    legacy_calls = sum(len(paths) for paths in active_bridge_calls.values()) + len(acceptance_tier_calls)
    provenance_coverage_rate = (
        surface_coverage["surfaces_with_projection"] / surface_coverage["surface_count"]
        if surface_coverage["surface_count"]
        else 0.0
    )

    signals = LegacyRetirementSignals(
        replay_match_rate=replay_match_rate,
        family_coverage_rate=family_coverage["coverage_rate"],
        provenance_coverage_rate=provenance_coverage_rate,
        legacy_adapter_calls_7d=legacy_calls,
        open_blockers=open_blockers,
        review_queue_rate=review_queue_rate,
    )
    assessment = assess_legacy_retirement(signals, criteria)
    evidence = {
        "active_bridge_calls": active_bridge_calls,
        "acceptance_tier_calls": acceptance_tier_calls,
        "family_coverage": family_coverage,
        "product_surface_coverage": surface_coverage,
    }
    return LegacyRetirementReport(signals=signals, assessment=assessment, evidence=evidence)


def _scan_active_bridge_calls(repo_root: Path) -> Dict[str, List[str]]:
    app_root = repo_root / "app"
    results: Dict[str, List[str]] = {symbol: [] for symbol in BRIDGE_SYMBOLS}
    for path in app_root.rglob("*.py"):
        rel = path.relative_to(repo_root).as_posix()
        if rel.startswith("app/harness/bridge/"):
            continue
        module = _parse_module(path)
        if module is None:
            continue
        symbols = _collect_symbol_references(module)
        for symbol in BRIDGE_SYMBOLS:
            if symbol in symbols:
                results[symbol].append(rel)
    return {symbol: paths for symbol, paths in results.items() if paths}


def _scan_acceptance_tier_calls(repo_root: Path) -> List[str]:
    app_root = repo_root / "app"
    hits: List[str] = []
    for path in app_root.rglob("*.py"):
        rel = path.relative_to(repo_root).as_posix()
        if rel.startswith("app/harness/bridge/"):
            continue
        module = _parse_module(path)
        if module is None:
            continue
        if "AcceptanceTier" in _collect_symbol_references(module):
            hits.append(rel)
    return hits


def _scan_family_coverage(repo_root: Path) -> Dict[str, object]:
    families = [bucket.value for bucket in FamilyBucket]
    families_root = repo_root / "app" / "harness" / "families"
    rubrics_root = families_root / "rubrics"

    covered: List[str] = []
    missing: List[str] = []
    for family in families:
        module_exists = (families_root / f"{family}.py").exists()
        rubric_exists = (rubrics_root / f"{family}_v1.yaml").exists()
        if module_exists and rubric_exists:
            covered.append(family)
        else:
            missing.append(family)

    return {
        "covered_families": covered,
        "missing_families": missing,
        "coverage_rate": len(covered) / len(families) if families else 0.0,
    }


def _scan_product_surface_coverage(repo_root: Path) -> Dict[str, int | List[str]]:
    surfaces_with_projection = 0
    missing_projection: List[str] = []
    for rel in PRODUCT_SURFACE_FILES:
        text = (repo_root / rel).read_text(encoding="utf-8")
        if "project_premium_payload" in text:
            surfaces_with_projection += 1
        else:
            missing_projection.append(rel)
    return {
        "surface_count": len(PRODUCT_SURFACE_FILES),
        "surfaces_with_projection": surfaces_with_projection,
        "missing_projection": missing_projection,
    }


def _parse_module(path: Path) -> ast.AST | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return None


def _collect_symbol_references(module: ast.AST) -> set[str]:
    bridge_names: set[str] = set()
    bridge_modules: set[str] = set()
    refs: set[str] = set()
    for node in ast.walk(module):
        if isinstance(node, ast.ImportFrom):
            if _is_bridge_module(node.module):
                for alias in node.names:
                    bridge_names.add(alias.asname or alias.name)
            for alias in node.names:
                refs.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                local_name = alias.asname or alias.name.split(".")[-1]
                refs.add(local_name)
                if _is_bridge_module(alias.name):
                    bridge_modules.add(local_name)
        elif isinstance(node, ast.Call):
            name = _call_name(node.func, bridge_names, bridge_modules)
            if name:
                refs.add(name)
        elif (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in bridge_names
        ):
            refs.add(node.id)
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, ast.Load)
            and isinstance(node.value, ast.Name)
            and node.value.id in bridge_modules
        ):
            refs.add(node.attr)
    return refs


def _call_name(
    node: ast.AST,
    bridge_names: set[str],
    bridge_modules: set[str],
) -> str | None:
    if isinstance(node, ast.Name) and node.id in bridge_names:
        return node.id
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in bridge_modules
    ):
        return node.attr
    return None


def _is_bridge_module(module_name: str | None) -> bool:
    if not module_name:
        return False
    return module_name == "app.harness.bridge" or module_name.startswith("app.harness.bridge.")
