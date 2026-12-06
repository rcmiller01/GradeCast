"""Per-family geometric extent measurement for severity (2026-07-05 plan).

Severity here is deterministic rules over measured extent plus binary
attributes — never a model's ordinal opinion. This module supplies the
measurement half: given a confirmed detection's bbox and the cover
dimensions, compute the family-relevant extent (length along the family's
axis for linear defects, area fraction for tonal/area defects), convert to
physical units, band it, and render a prompt-ready physical-scale line so
the judge is never asked to guess whether a tear is 2 mm or 2 inches.

Extent comes from the bbox today (validated against intensity scoring on
the 217-anchor LOO check); a SAM mask upgrade is adopted per family only
where it beats box extent on the same check.

Physical scale: absent DPI metadata, a standard US comic cover is assumed
to be ~260 mm tall; mm values are derived from the bbox fraction of cover
height. This is approximate by design — the rules bands are coarse.
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional, Sequence

# Standard US comic cover height. Golden-age books vary slightly; the mm
# scale only needs to be right to the band boundary, not the millimeter.
DEFAULT_COVER_HEIGHT_MM = 260.0

# Measurement kind per canonical class. Classes absent here fall back to
# "area_fraction" (safe: it always yields a defined measurement).
FAMILY_MEASURE_KIND = {
    "spine_stress": "spine_length",
    "spine_issue": "spine_length",
    "tear_chip": "edge_length",
    "crease_bend": "edge_length",
    "missing_piece": "edge_length",
    "corner_wear": "corner_length",
    "stain": "area_fraction",
    "foxing": "area_fraction",
    "water_damage": "area_fraction",
    "color_fading": "area_fraction",
    "surface_wear": "area_fraction",
    "tape": "area_fraction",
    "writing_marking": "area_fraction",
    "staple_issue": "edge_length",
    "detached_cover": "spine_length",
}

# Canonical class -> grading_rules.json defects key carrying max_length_mm
# bands. Only linear families have physical bands in the rules today.
# wo20260821A round-3: extended to the full detection taxonomy so extent-
# resolved severity bands price through real rules entries instead of falling
# back to contribution-based pricing for most families.
RULES_DEFECT_FOR_CLASS = {
    "spine_stress": "spine_tick",
    "spine_issue": "spine_issue",
    "tear_chip": "cover_tear",
    "crease_bend": "corner_crease",
    "corner_wear": "corner_blunting",
    "surface_wear": "surface_dirt",
    "color_fading": "color_loss",
    "stain": "stain",
    "foxing": "foxing",
    "water_damage": "stain",
    "tape": "tape_glue",
    "writing_marking": "ink_touchup",
    "missing_piece": "cover_tear",
    "staple_issue": "staple_rust",
    "detached_cover": "detached_cover",
}

# Default ordinal (1-5) thresholds for families whose rules bands carry no
# physical key. Values are starting points to be calibrated against the
# 217 human severity anchors — do not treat as ground truth.
AREA_FRACTION_BANDS: Sequence[tuple[float, int]] = (
    (0.004, 1),
    (0.015, 2),
    (0.05, 3),
    (0.12, 4),
)
LENGTH_FRACTION_BANDS: Sequence[tuple[float, int]] = (
    (0.04, 1),
    (0.10, 2),
    (0.22, 3),
    (0.45, 4),
)


@dataclass(frozen=True)
class ExtentMeasure:
    class_name: str
    kind: str
    fraction: float           # of the family-relevant cover dimension/area
    length_mm: Optional[float]  # linear kinds only
    ordinal_band: int          # 1-5 severity suggestion from geometry
    rules_band_id: Optional[str]  # grading_rules band id when physical bands exist
    prompt_text: str           # physical-scale line for the judge prompt


def _rules_path() -> str:
    return os.path.join(os.path.dirname(__file__), "..", "config", "grading_rules.json")


@lru_cache(maxsize=1)
def _physical_bands() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for defect_id, entry in _full_rules().items():
        bands = (entry or {}).get("severity_bands") or []
        if any("max_length_mm" in b for b in bands):
            out[defect_id] = bands
    return out


@lru_cache(maxsize=1)
def _full_rules() -> dict:
    """Full rules defects map, cached (round-3 nit fix: no per-call parse)."""
    with open(_rules_path(), "r", encoding="utf-8") as fh:
        return (json.load(fh) or {}).get("defects") or {}


def _band_from_thresholds(value: float, thresholds: Sequence[tuple[float, int]]) -> int:
    for limit, band in thresholds:
        if value <= limit:
            return band
    return 5


def _rules_band_for_mm(defect_id: str, length_mm: float) -> Optional[str]:
    bands = _physical_bands().get(defect_id)
    if not bands:
        return None
    for band in bands:
        limit = band.get("max_length_mm")
        if limit is None or length_mm <= float(limit):
            return str(band.get("id"))
    return str(bands[-1].get("id"))


def _canonical_class_name(class_name: str) -> str:
    """Normalize a detection class name to its canonical taxonomy name.

    Accepts either taxonomy classes (spine_stress) or rules keys (spine_tick)
    and returns the taxonomy form, so measurement-kind lookup, rules-key
    resolution, and band selection all agree regardless of input vocabulary
    (round-5 review, Major-1).
    """
    name = str(class_name)
    if name in FAMILY_MEASURE_KIND:
        return name
    # Rules-key input: find the taxonomy class that maps to it.
    for taxon, rules_key in RULES_DEFECT_FOR_CLASS.items():
        if rules_key == name:
            return taxon
    return name


def measure_extent(
    class_name: str,
    bbox_xywh: Sequence[float],
    image_w: float,
    image_h: float,
    *,
    cover_height_mm: float = DEFAULT_COVER_HEIGHT_MM,
) -> ExtentMeasure:
    """Measure the family-relevant extent of a confirmed detection."""
    x, y, w, h = (float(v) for v in bbox_xywh[:4])
    w = max(0.0, w)
    h = max(0.0, h)
    image_w = max(1.0, float(image_w))
    image_h = max(1.0, float(image_h))
    mm_per_px = cover_height_mm / image_h

    class_name = _canonical_class_name(class_name)
    kind = FAMILY_MEASURE_KIND.get(str(class_name), "area_fraction")

    if kind == "spine_length":
        # Extent along the spine axis (vertical).
        fraction = min(1.0, h / image_h)
        length_mm = h * mm_per_px
    elif kind in ("edge_length", "corner_length"):
        length_px = math.hypot(w, h) if kind == "corner_length" else max(w, h)
        fraction = min(1.0, length_px / image_h)
        length_mm = length_px * mm_per_px
    else:  # area_fraction
        fraction = min(1.0, (w * h) / (image_w * image_h))
        length_mm = None

    if kind == "area_fraction":
        ordinal = _band_from_thresholds(fraction, AREA_FRACTION_BANDS)
    else:
        ordinal = _band_from_thresholds(fraction, LENGTH_FRACTION_BANDS)

    rules_band = None
    rules_defect_id = RULES_DEFECT_FOR_CLASS.get(str(class_name))
    if rules_defect_id is None and str(class_name) in _full_rules():
        # Input is already a rules key (e.g. spine_tick): resolve identity so
        # mixed-name inputs price consistently with their taxonomy aliases
        # (round-4 review, Minor-3).
        rules_defect_id = str(class_name)
    if rules_defect_id:
        entry = _full_rules().get(rules_defect_id) or {}
        bands = entry.get("severity_bands") or []
        if bands:
            if length_mm is not None and any(
                "max_length_mm" in b for b in bands
            ):
                # Linear family: band by measured physical extent.
                rules_band = _rules_band_for_mm(rules_defect_id, length_mm)
            else:
                # Area/ordinal family: map the geometric ordinal band (1-5)
                # onto the family's severity_bands by position.
                idx = min(max(ordinal - 1, 0), len(bands) - 1)
                rules_band = str(bands[idx].get("id"))

    if length_mm is not None:
        axis = "the spine" if kind == "spine_length" else (
            "the corner diagonal" if kind == "corner_length" else "its long axis"
        )
        prompt_text = (
            f"Measured extent: ~{length_mm:.0f} mm along {axis} "
            f"({fraction * 100:.0f}% of cover height)."
        )
    else:
        prompt_text = (
            f"Measured extent: ~{fraction * 100:.1f}% of the cover area."
        )

    return ExtentMeasure(
        class_name=str(class_name),
        kind=kind,
        fraction=round(fraction, 4),
        length_mm=round(length_mm, 1) if length_mm is not None else None,
        ordinal_band=ordinal,
        rules_band_id=rules_band,
        prompt_text=prompt_text,
    )
