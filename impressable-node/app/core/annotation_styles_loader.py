"""Loader utilities for annotation style metadata shared across UI layers."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict

from app.core.grading_rules_loader import load_grading_rules

STYLES_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "styles" / "annotation_styles.json"
)


def _taxonomy_ids(rules: Dict[str, Any]) -> set[str]:
    taxonomy = rules.get("defect_taxonomy", {})
    identifiers: set[str] = set()
    for group in taxonomy.values():
        for defect in group.get("defect_types", []):
            defect_id = defect.get("id")
            if defect_id:
                identifiers.add(defect_id)
    return identifiers


def _validate_styles(styles: Dict[str, Any]) -> None:
    if not isinstance(styles, dict):
        raise ValueError("Annotation styles payload must be a dictionary")

    rules = load_grading_rules()
    required_ids = _taxonomy_ids(rules)
    defined_ids = set(styles.keys())

    missing = required_ids - defined_ids
    if missing:
        raise ValueError(
            f"Annotation styles missing definitions for: {sorted(missing)}"
        )

    extra = defined_ids - required_ids
    if extra:
        raise ValueError(
            f"Annotation styles define unknown defect ids: {sorted(extra)}"
        )

    for defect_id, payload in styles.items():
        if not isinstance(payload, dict):
            raise ValueError(f"Annotation style for {defect_id} must be an object")
        for key in ("label", "category", "stroke", "fill"):
            if key not in payload:
                raise ValueError(f"Annotation style for {defect_id} missing '{key}'")


@lru_cache(maxsize=1)
def load_annotation_styles() -> Dict[str, Any]:
    """Read the canonical annotation styles JSON and validate consistency."""
    if not STYLES_PATH.exists():
        raise FileNotFoundError(f"Annotation styles file not found at {STYLES_PATH}")
    with STYLES_PATH.open("r", encoding="utf-8") as handle:
        styles = json.load(handle)
    _validate_styles(styles)
    return styles


def annotation_style_for(defect_id: str) -> Dict[str, Any] | None:
    """Convenience helper that returns a single style entry if it exists."""
    styles = load_annotation_styles()
    return styles.get(defect_id)
