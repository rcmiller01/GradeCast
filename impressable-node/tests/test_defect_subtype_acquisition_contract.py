"""Regression tests for the frozen acquisition subtype contract."""
from __future__ import annotations

import json
from pathlib import Path

from app.core.taxonomy import CANONICAL_CLASSES


TAXONOMY_PATH = Path(__file__).parents[1] / "data" / "defect_taxonomy.json"

FROZEN_SUBTYPE_FAMILIES = {
    "spine_roll": "spine_stress",
    "spine_split": "spine_stress",
    "staple_detached": "staple_issue",
    "wormhole": "missing_piece",
    "detached_cover_partial": "detached_cover",
    "detached_cover_complete": "detached_cover",
}


def _load_taxonomy() -> dict:
    with TAXONOMY_PATH.open(encoding="utf-8") as taxonomy_file:
        return json.load(taxonomy_file)


def _subtypes(taxonomy: dict) -> list[dict]:
    return [
        defect
        for category in taxonomy["categories"]
        for defect in category["defects"]
    ]


def test_acquisition_taxonomy_is_bound_to_the_14_family_contract():
    taxonomy = _load_taxonomy()

    assert taxonomy["version"] == "3.1"
    assert taxonomy["yolo_classes"] == list(CANONICAL_CLASSES)
    assert len(taxonomy["yolo_classes"]) == 14


def test_frozen_acquisition_subtypes_map_to_existing_family_heads():
    subtype_families = {
        subtype["type"]: subtype["yolo_class"]
        for subtype in _subtypes(_load_taxonomy())
    }

    for subtype, expected_family in FROZEN_SUBTYPE_FAMILIES.items():
        assert subtype_families[subtype] == expected_family

    assert "insect_damage" not in subtype_families


def test_subtype_identifiers_are_unique_and_family_mappings_are_valid():
    taxonomy = _load_taxonomy()
    subtypes = _subtypes(taxonomy)
    subtype_ids = [subtype["type"] for subtype in subtypes]
    canonical_families = set(CANONICAL_CLASSES)

    assert len(subtype_ids) == len(set(subtype_ids))
    assert all(
        subtype.get("yolo_class") is None
        or subtype["yolo_class"] in canonical_families
        for subtype in subtypes
    )
    assert {
        subtype["yolo_class"]
        for subtype in subtypes
        if subtype.get("yolo_class") is not None
    } == canonical_families


def test_default_taxonomy_severities_remain_in_the_five_band_scale():
    subtype_severities = {
        subtype["type"]: subtype["severity"]
        for subtype in _subtypes(_load_taxonomy())
    }

    assert all(1 <= severity <= 5 for severity in subtype_severities.values())
    assert subtype_severities["spine_split"] == 4
    assert subtype_severities["detached_cover_partial"] == 4
    assert subtype_severities["detached_cover_complete"] == 5
