import json
import os
from typing import Any, Dict

from app.core.type_guards import is_strict_number

RULES_PATH = os.path.join(
    os.path.dirname(__file__), "..", "config", "grading_rules.json"
)

_RULES_CACHE = None


def load_grading_rules() -> Dict[str, Any]:
    """
    Load and validate the grading rules from the JSON configuration file.
    Returns the rules dictionary.
    """
    global _RULES_CACHE
    if _RULES_CACHE is not None:
        return _RULES_CACHE

    if not os.path.exists(RULES_PATH):
        raise FileNotFoundError(f"Grading rules file not found at {RULES_PATH}")

    with open(RULES_PATH, "r", encoding="utf-8") as f:
        rules = json.load(f)

    _validate_rules(rules)
    _RULES_CACHE = rules
    return rules


def reload_grading_rules() -> Dict[str, Any]:
    """Drop the cache and re-load from disk (tests / dev config edits)."""
    global _RULES_CACHE
    _RULES_CACHE = None
    return load_grading_rules()


def _validate_rules(rules: Dict[str, Any]):
    """
    Validate structure of the grading rules (schema-level checks live here;
    numeric invariants are enforced by
    app.core.condition_grading.validate_grading_rules).
    """
    required_keys = [
        "metadata",
        "score_bands",
        "roles",
        "page_quality",
        "defects",
        "defect_taxonomy",
        "aggregation",
    ]
    for key in required_keys:
        if key not in rules:
            raise ValueError(f"Grading rules missing required key: {key}")

    # Validate page_quality
    for pq, details in rules["page_quality"].items():
        if "score_cap" not in details:
            raise ValueError(f"Page quality {pq} missing score_cap")
        if not is_strict_number(details["score_cap"]):
            raise ValueError(f"Page quality {pq} score_cap must be a number")

    # Validate defects
    for defect_type, details in rules["defects"].items():
        if "category" not in details:
            raise ValueError(f"Defect {defect_type} missing category")
        if "pressable" not in details:
            raise ValueError(f"Defect {defect_type} missing pressable flag")

    # Validate taxonomy alignment
    taxonomy = rules["defect_taxonomy"]
    if not isinstance(taxonomy, dict) or not taxonomy:
        raise ValueError("defect_taxonomy must be a non-empty object")
    for group_key, group in taxonomy.items():
        if "defect_types" not in group:
            raise ValueError(f"Taxonomy group {group_key} missing defect_types")
        for entry in group.get("defect_types", []):
            if "id" not in entry:
                raise ValueError(f"Taxonomy entry in {group_key} missing id")

    # Numeric invariants (band coverage/monotonicity, deduction ranges,
    # cap-to-table references)
    from app.core.condition_grading import validate_grading_rules

    validate_grading_rules(rules)
