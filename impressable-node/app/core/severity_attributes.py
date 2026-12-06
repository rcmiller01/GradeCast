"""Binary severity attributes + deterministic banding (2026-07-05 plan, step 2).

Severity stops being a model opinion: the VLM answers per-family *binary*
visual questions (dramatically more answerable than ordinal ratings, and
independently auditable), and this module combines the geometric extent
band with the true attributes deterministically:

    final_band = clamp(extent_band + sum(band_shift of true attributes), 1, 5)

The attribute schema lives in `app/config/severity_attributes_v1.json`;
shifts are v1 starting points to be calibrated against the human severity
anchors. Prompt integration is flag-gated and separately screened — this
module is the pure rules half.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from typing import Any, Dict, List, Mapping

from app.core.type_guards import is_strict_int

MIN_BAND = 1
MAX_BAND = 5

_SCHEMA_PATH = os.path.join(
    os.path.dirname(__file__), "..", "config", "severity_attributes_v1.json"
)


@lru_cache(maxsize=1)
def load_attribute_schema() -> Dict[str, List[Dict[str, Any]]]:
    with open(_SCHEMA_PATH, "r", encoding="utf-8") as fh:
        payload = json.load(fh)
    if payload.get("schema_version") != 1:
        raise ValueError("severity_attributes schema_version != 1")
    families = payload.get("families")
    if not isinstance(families, dict) or not families:
        raise ValueError("severity_attributes families missing/empty")
    for family, attributes in families.items():
        if not isinstance(attributes, list):
            raise ValueError(f"attributes for {family!r} must be a list")
        seen: set[str] = set()
        for attr in attributes:
            name = attr.get("name")
            if not name or name in seen:
                raise ValueError(f"bad/duplicate attribute name in {family!r}: {name!r}")
            seen.add(name)
            if not is_strict_int(attr.get("band_shift")):
                raise ValueError(f"{family}.{name}: band_shift must be an int")
            if not str(attr.get("question") or "").strip():
                raise ValueError(f"{family}.{name}: question is required")
    return families


def attributes_for(class_name: str) -> List[Dict[str, Any]]:
    """Attribute definitions for a family ([] when none are defined)."""
    return list(load_attribute_schema().get(str(class_name), ()))


def band_from_attributes(
    class_name: str,
    extent_band: int,
    attributes: Mapping[str, bool],
) -> int:
    """Combine the geometric extent band with binary attribute answers.

    Unknown attribute names raise — every attribute in play must be in the
    tracked schema so the banding stays auditable.
    """
    defined = {a["name"]: int(a["band_shift"]) for a in attributes_for(class_name)}
    unknown = sorted(set(attributes) - set(defined))
    if unknown:
        raise ValueError(
            f"unknown severity attributes for {class_name!r}: {unknown}"
        )
    band = int(extent_band)
    if band < MIN_BAND or band > MAX_BAND:
        raise ValueError(f"extent_band must be in [{MIN_BAND}, {MAX_BAND}], got {extent_band}")
    for name, is_true in attributes.items():
        if is_true:
            band += defined[name]
    return max(MIN_BAND, min(MAX_BAND, band))


def render_attribute_questions(class_name: str) -> str:
    """Prompt block asking the family's binary questions (for the gated,
    separately-screened prompt integration; not wired into the locked
    judge prompt here)."""
    attrs = attributes_for(class_name)
    if not attrs:
        return ""
    lines = [
        "Answer these binary severity attributes for the confirmed defect "
        "(true/false each, based only on what is visible):"
    ]
    for attr in attrs:
        lines.append(f'- "{attr["name"]}": {attr["question"]}')
    return "\n".join(lines)
