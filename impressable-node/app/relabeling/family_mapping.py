from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Mapping, Optional

import yaml

TARGET_FAMILIES = [
    "spine_defects",
    "corner_edge_wear",
    "crease_fold_defects",
    "tear_chip_loss",
    "stain_discoloration",
    "foxing_aging",
    "surface_wear",
    "writing_markings",
    "tape_restoration",
    "color_printing_defects",
]

FAMILY_DISPLAY_NAMES = {
    "spine_defects": "Spine Defects",
    "corner_edge_wear": "Corner Edge Wear",
    "crease_fold_defects": "Crease Fold Defects",
    "tear_chip_loss": "Tear Chip Loss",
    "stain_discoloration": "Stain Discoloration",
    "foxing_aging": "Foxing Aging",
    "surface_wear": "Surface Wear",
    "writing_markings": "Writing Markings",
    "tape_restoration": "Tape Restoration",
    "color_printing_defects": "Color Printing Defects",
}

CLASS_TO_FAMILY = {
    "spine_stress": "spine_defects",
    "spine_issue": "spine_defects",
    "staple_stress_visible": "spine_defects",
    "spine_tick": "spine_defects",
    "spine_roll": "spine_defects",
    "corner_wear": "corner_edge_wear",
    "corner_crease": "corner_edge_wear",
    "corner_blunt": "corner_edge_wear",
    "edge_wear": "corner_edge_wear",
    "edge_nick": "corner_edge_wear",
    "edge_fray": "corner_edge_wear",
    "edge_wave": "corner_edge_wear",
    "crease_bend": "crease_fold_defects",
    "crease": "crease_fold_defects",
    "surface_crease": "crease_fold_defects",
    "fold": "crease_fold_defects",
    "tear_chip": "tear_chip_loss",
    "missing_piece": "tear_chip_loss",
    "edge_chip": "tear_chip_loss",
    "chip_out": "tear_chip_loss",
    "tear": "tear_chip_loss",
    "stain": "stain_discoloration",
    "water_damage": "stain_discoloration",
    "discoloration": "stain_discoloration",
    "surface_dirt": "stain_discoloration",
    "foxing": "foxing_aging",
    "tanning": "foxing_aging",
    "surface_wear": "surface_wear",
    "scuff": "surface_wear",
    "abrasion": "surface_wear",
    "rub": "surface_wear",
    "gloss_loss": "surface_wear",
    "writing_marking": "writing_markings",
    "writing": "writing_markings",
    "pen": "writing_markings",
    "pencil": "writing_markings",
    "marker": "writing_markings",
    "arrival_mark": "writing_markings",
    "date_stamp": "writing_markings",
    "signature_unknown": "writing_markings",
    "tape": "tape_restoration",
    "staple_detached": "tape_restoration",
    "staple_issue": "tape_restoration",
    "glue_residue": "tape_restoration",
    "restoration_mark": "tape_restoration",
    "color_fading": "color_printing_defects",
    "color_loss": "color_printing_defects",
    "ink_loss": "color_printing_defects",
    "color_shift": "color_printing_defects",
}

FAMILY_TO_SUBTYPES = {
    "spine_defects": [
        "spine_tick",
        "spine_stress",
        "spine_issue",
        "spine_roll_visible",
        "staple_stress_visible",
    ],
    "corner_edge_wear": [
        "corner_blunt",
        "corner_rounding",
        "corner_crease",
        "corner_fold",
        "corner_chip",
        "edge_wear",
        "edge_nick",
        "edge_fray",
        "edge_wave",
    ],
    "crease_fold_defects": [
        "crease",
        "bend",
        "fold",
        "non_color_break_indent",
        "color_break_crease",
    ],
    "tear_chip_loss": [
        "tear",
        "chip",
        "missing_piece",
        "split_edge",
        "puncture",
    ],
    "stain_discoloration": [
        "stain",
        "water_damage",
        "moisture_wave",
        "discoloration",
        "tanning",
    ],
    "foxing_aging": [
        "foxing",
        "aging_spotting",
        "browning_cluster",
    ],
    "surface_wear": [
        "surface_wear",
        "scuff",
        "abrasion",
        "rub",
        "gloss_loss",
    ],
    "writing_markings": [
        "pen",
        "pencil",
        "marker",
        "date_stamp",
        "arrival_mark",
        "signature_unknown",
    ],
    "tape_restoration": [
        "tape",
        "staple_detached",
        "staple_issue",
        "glue_residue",
        "restoration_mark",
    ],
    "color_printing_defects": [
        "color_fading",
        "print_rub",
        "ink_loss",
        "color_shift",
    ],
}

CONFIDENCE_BUCKETS = {
    "high": 0.70,
    "medium": 0.35,
}

_SURFACE_WEAR_POLICY_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "surface_wear_policy.yaml"
)


@lru_cache(maxsize=1)
def load_surface_wear_policy() -> dict:
    with _SURFACE_WEAR_POLICY_PATH.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return data.get("surface_wear", {})


def _metadata_text(metadata: Optional[Mapping[str, object]] = None) -> str:
    if not metadata:
        return ""
    values: list[str] = []
    for key in ("description", "notes", "source"):
        value = metadata.get(key)
        if isinstance(value, str):
            values.append(value.lower())
    return " ".join(values)


def _matches_policy_patterns(
    metadata: Optional[Mapping[str, object]],
    *,
    include_patterns: list[str],
    exclude_patterns: list[str],
) -> bool:
    text = _metadata_text(metadata)
    if not text:
        return False
    if any(pattern.lower() in text for pattern in exclude_patterns):
        return False
    return any(pattern.lower() in text for pattern in include_patterns)


def _classify_surface_wear_policy(
    class_name: str,
    metadata: Optional[Mapping[str, object]] = None,
) -> Optional[str]:
    policy = load_surface_wear_policy()
    include_classes = set(policy.get("include_classes", []))
    exclude_classes = set(policy.get("exclude_classes", []))
    conditional_classes = policy.get("conditional_classes", {})

    if class_name in exclude_classes:
        return None
    if class_name in include_classes:
        return "surface_wear"

    conditional = conditional_classes.get(class_name)
    if not conditional:
        return None

    rule = conditional.get("rule")
    include_patterns = list(conditional.get("include_patterns", []))
    exclude_patterns = list(conditional.get("exclude_patterns", []))

    if rule in {"require_pattern_match", "require_non_removable_pattern"}:
        if _matches_policy_patterns(
            metadata,
            include_patterns=include_patterns,
            exclude_patterns=exclude_patterns,
        ):
            return "surface_wear"
    return None


def classify_family(
    class_name: str,
    metadata: Optional[Mapping[str, object]] = None,
) -> Optional[str]:
    policy_family = _classify_surface_wear_policy(class_name, metadata)
    if policy_family is not None:
        return policy_family
    return CLASS_TO_FAMILY.get(class_name)


def bucket_confidence(confidence: float) -> str:
    if confidence >= CONFIDENCE_BUCKETS["high"]:
        return "high"
    if confidence >= CONFIDENCE_BUCKETS["medium"]:
        return "medium"
    return "low"
