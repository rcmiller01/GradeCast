"""Shared class-family and adjacency policy for detection fusion."""

from __future__ import annotations

from typing import Mapping


CLASS_NAME_ALIASES: Mapping[str, str] = {
    "spine_split": "spine_issue",
}


FAMILY_BY_CLASS: Mapping[str, str] = {
    # edge_damage = tear_chip + color-breaking spine damage (benchmark v5,
    # WO-2026-07-29-A). Grading family key stays tear_chip_loss until the
    # grading_rules remap lands (WO step 3c).
    "edge_damage": "tear_chip_loss",
    "spine_stress": "spine_defects",
    "spine_issue": "spine_defects",
    "corner_wear": "corner_edge_wear",
    "crease_bend": "crease_fold_defects",
    "tear_chip": "tear_chip_loss",
    "missing_piece": "tear_chip_loss",
    "stain": "stain_discoloration",
    "water_damage": "stain_discoloration",
    "foxing": "foxing_aging",
    "surface_wear": "surface_wear",
    "writing_marking": "writing_markings",
    "tape": "tape_restoration",
    "staple_detached": "tape_restoration",
    "staple_issue": "tape_restoration",
    "detached_cover": "generic",
    "color_fading": "color_printing_defects",
}

FUSION_FAMILY_BY_CLASS: Mapping[str, str] = {
    # elongated_structural, deliberately: the elongated-separation guard
    # only engages when BOTH boxes are strip-like (aspect >= 3), so compact
    # tears fuse normally while parallel spine strips stay separate.
    "edge_damage": "elongated_structural",
    "stain": "diffuse",
    "water_damage": "diffuse",
    "foxing": "diffuse",
    "surface_wear": "diffuse",
    "color_fading": "diffuse",
    "spine_stress": "elongated_structural",
    "spine_issue": "elongated_structural",
    "crease_bend": "elongated_structural",
    "corner_wear": "structural_edge",
    "tear_chip": "structural_edge",
    "missing_piece": "structural_edge",
    "staple_issue": "structural_edge",
    "staple_detached": "structural_edge",
}


ADJACENT_CLASSES: Mapping[str, frozenset[str]] = {
    # Old names stay adjacent to edge_damage so consensus credit carries
    # across the v5 transition while old and new checkpoints coexist.
    "edge_damage": frozenset({
        "tear_chip", "spine_issue", "spine_stress", "missing_piece",
        "crease_bend",
    }),
    "crease_bend": frozenset({"spine_stress", "surface_wear", "tear_chip", "corner_wear", "edge_damage"}),
    "spine_stress": frozenset({"crease_bend"}),
    "tear_chip": frozenset({"missing_piece", "crease_bend"}),
    "missing_piece": frozenset({"tear_chip"}),
    "stain": frozenset({"foxing", "water_damage", "tape"}),
    "foxing": frozenset({"stain", "color_fading"}),
    "surface_wear": frozenset({"color_fading", "crease_bend", "corner_wear", "tape"}),
    "corner_wear": frozenset({"surface_wear", "crease_bend"}),
    "water_damage": frozenset({"stain", "color_fading"}),
    "color_fading": frozenset({"surface_wear", "foxing", "water_damage"}),
    "tape": frozenset({"stain", "surface_wear"}),
    "staple_issue": frozenset({"staple_detached"}),
    "staple_detached": frozenset({"staple_issue"}),
}


def normalize_class_name(class_name: str) -> str:
    normalized = str(class_name or "").strip().lower().replace("-", "_").replace(" ", "_")
    return CLASS_NAME_ALIASES.get(normalized, normalized)


def family_key_for_class(class_name: str) -> str:
    normalized = normalize_class_name(class_name)
    return FAMILY_BY_CLASS.get(normalized, normalized)


def fusion_family_for_class(class_name: str) -> str:
    normalized = normalize_class_name(class_name)
    return FUSION_FAMILY_BY_CLASS.get(normalized, "generic")


def classes_can_fuse_for_proposal(left: str, right: str) -> bool:
    left_name = normalize_class_name(left)
    right_name = normalize_class_name(right)
    if not left_name or not right_name:
        return False
    if left_name == right_name:
        return True
    return (
        are_adjacent_classes(left_name, right_name)
        and fusion_family_for_class(left_name) == fusion_family_for_class(right_name)
    )


def is_elongated_fusion_class(class_name: str) -> bool:
    return fusion_family_for_class(class_name) == "elongated_structural"


def are_adjacent_classes(left: str, right: str) -> bool:
    left_name = normalize_class_name(left)
    right_name = normalize_class_name(right)
    if not left_name or not right_name or left_name == right_name:
        return False
    return (
        right_name in ADJACENT_CLASSES.get(left_name, frozenset())
        or left_name in ADJACENT_CLASSES.get(right_name, frozenset())
    )


def class_consensus_credit(primary_class: str, observed_class: str) -> float:
    primary = normalize_class_name(primary_class)
    observed = normalize_class_name(observed_class)
    if not primary or not observed:
        return 0.0
    if primary == observed:
        return 1.0
    if are_adjacent_classes(primary, observed):
        return 0.75
    return 0.0
