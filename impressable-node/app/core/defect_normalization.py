"""
Defect Type Normalization.

Maps free-text VLM defect names to the 14 canonical YOLO classes used throughout
the grading pipeline.  Pure data + pure function — no external dependencies.
"""

# fmt: off
DEFECT_TYPE_NORMALIZE: dict[str, str] = {
    # → spine_stress (folded premium structural-spine classes)
    "spine_tick": "spine_stress",
    "stress_lines": "spine_stress",
    "spine_roll": "spine_stress",
    "spine_split": "spine_stress",
    "spine_issue": "spine_stress",
    "spine_separation": "spine_stress",
    "crushed_spine": "spine_stress",
    "brittleness_splitting": "spine_stress",
    # → corner_wear
    "corner_blunt": "corner_wear",
    "corner_blunting": "corner_wear",
    "corner_chip": "corner_wear",
    "edge_wear": "corner_wear",
    # → crease_bend
    "corner_crease": "crease_bend",
    "edge_crease": "crease_bend",
    "surface_crease": "crease_bend",
    "finger_bends": "crease_bend",
    "subscription_crease": "crease_bend",
    "reader_crease": "crease_bend",
    "indent": "crease_bend",
    # → tear_chip
    "tearing": "tear_chip",
    "edge_tear": "tear_chip",
    "cover_tear": "tear_chip",
    # → stain (general discoloration)
    "colour_break": "stain",
    "color_break": "stain",
    "water_stain": "stain",
    "oil_stain": "stain",
    "food_stain": "stain",
    "smoke_damage": "stain",
    "mold": "stain",
    # → surface_wear
    "surface_scratch": "surface_wear",
    "soiling": "surface_wear",
    "scuff": "surface_wear",
    "gloss_loss": "surface_wear",
    "fingerprints": "surface_wear",
    # → writing_marking
    "writing": "writing_marking",
    "name_on_cover": "writing_marking",
    "stamp": "writing_marking",
    "distribution_ink": "writing_marking",
    # → tape
    "tape_residue": "tape",
    "tape_pull": "tape",
    "tape_stain": "tape",
    "tape_glue": "tape",
    "sticker": "tape",
    # → detached_cover
    "loose_cover": "detached_cover",
    "cover_detached": "detached_cover",
    # → missing_piece
    "hole": "missing_piece",
    "chews": "missing_piece",
    "wormhole": "missing_piece",
    "punch_hole": "missing_piece",
    "bindery_chip": "missing_piece",
    "burn": "missing_piece",
    # → water_damage
    "warping": "water_damage",
    "rippling": "water_damage",
    "cockling": "water_damage",
    "butterfly": "water_damage",
    # → color_fading
    "fading": "color_fading",
    "tanning": "color_fading",
    "browning": "color_fading",
    "color_loss": "color_fading",
    # → staple_issue (folded: staple_detached)
    "staple_rust": "staple_issue",
    "rust_migration": "staple_issue",
    "staple_missing": "staple_issue",
    "staple_oxidation": "staple_issue",
    "misaligned_staple": "staple_issue",
    "staple_recessed": "staple_issue",
    "staple_detached": "staple_issue",
    "staple_tear": "staple_issue",
    "burst_staple": "staple_issue",
}
# fmt: on


def normalize_defect_type(type_name: str) -> str:
    """Normalize defect type to canonical form."""
    return DEFECT_TYPE_NORMALIZE.get(type_name.lower(), type_name.lower())
