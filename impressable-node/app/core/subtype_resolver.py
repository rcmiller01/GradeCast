"""subtype_resolver.py — map (YOLO class, VLM description) → defect subtype.

The detector emits a coarse YOLO class (e.g., "spine_stress"). The
defect_taxonomy.json defines multiple subtypes per class with different
pressability, severity, and grade-impact ranges. This module resolves
the specific subtype from the free-text VLM/Gemma narration and the
structural-overlay fields, so the grading layer and the user-facing UI
can show the more precise label and apply the correct pressability.

This is a deterministic keyword/string resolver — no ML. The taxonomy
is loaded on first use and cached. Adding a new subtype is a one-line
edit to defect_taxonomy.json plus (optionally) a keyword hint here.

Public API:
    resolve_subtype(yolo_class, vlm_description=None, gemma_description=None,
                    depth_assessment=None, pressing_difficulty=None) -> SubtypeResolution
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Optional

def _default_taxonomy_path(backend_root: Path) -> Path:
    """Prefer the image's immutable resource over its writable data mount.

    Source checkouts keep the canonical taxonomy in ``data``. Docker images
    also package those same bytes under ``app/config``, outside ``/app/data``
    so an empty scratch bind mount cannot hide a required runtime resource.
    Missing or malformed taxonomy data still raises rather than silently
    substituting heuristic subtype/pressability decisions.
    """
    packaged = backend_root / "app" / "config" / "defect_taxonomy.json"
    if packaged.is_file():
        return packaged
    return backend_root / "data" / "defect_taxonomy.json"


_TAXONOMY_PATH = _default_taxonomy_path(Path(__file__).resolve().parents[2])


# Keyword priors for each subtype. The dict's keys are subtype `type` ids
# from defect_taxonomy.json. Values are lowercase substring patterns —
# matched as substrings on the joined+lowercased description text.
#
# Order within a class matters only for tiebreaks (handled by severity).
KEYWORD_PRIORS: dict[str, list[str]] = {
    # spine_stress family
    "crushed_spine": ["crushed", "split", "structural", "broken spine", "severe spine", "bindery tear"],
    "spine_roll": ["spine roll", "rolled", "curved spine", "curving spine"],
    "spine_tick": ["spine tick", "small mark", "tick", "small stress"],
    "stress_lines": ["fine lines", "stress lines"],
    "spine_stress": ["spine stress", "minor stress", "stress mark"],

    # crease_bend family
    "subscription_crease": ["subscription", "horizontal fold", "mailing fold"],
    "corner_crease": ["corner crease", "corner fold", "corner bend"],
    "surface_crease": ["surface crease", "cover crease", "cover fold"],
    "reader_crease": ["reader crease", "reading crease", "handling crease"],
    "indent": ["indent", "depression", "impression"],
    "finger_bends": ["finger bend", "small bend", "thumb bend"],

    # tear_chip family
    "tear": ["tear", "rip", "split"],
    "edge_chip": ["chip", "small piece missing", "edge missing", "nibble", "nibbled"],

    # missing_piece family
    "punch_hole": ["punch hole", "punched", "hole punch"],
    "wormhole": ["wormhole", "worm hole", "insect", "worm"],
    "bindery_chip": ["bindery", "binding chip"],
    "missing_piece": ["missing piece", "piece missing", "absent", "torn off"],

    # stain family
    "water_stain": ["water stain", "water mark", "tidemark"],
    "oil_stain": ["oil", "grease", "greasy"],
    "food_stain": ["food", "beverage", "drink", "coffee", "soda", "ketchup"],
    "mold": ["mold", "mildew", "fungal", "fungus"],
    "smoke_damage": ["smoke", "soot", "smoky"],
    "unknown_stain": ["unknown stain", "unidentified discolor"],

    # surface_wear family
    "scratch": ["scratch", "scratched"],
    "scuff": ["scuff", "abrasion", "abraded"],
    "color_break": ["color break", "color crack"],
    "ink_lift": ["ink lift", "ink separat", "ink peeling"],
    "ink_loss": ["ink loss", "missing ink", "ink gone"],
    "ink_smear": ["ink smear", "smeared ink", "blurred ink"],
    "soiling": ["soil", "dirt", "grime", "dirty"],
    "fingerprints": ["fingerprint", "finger mark", "finger print"],
    "smudge": ["smudge", "smudged"],
    "pebbling": ["pebbl", "bumpy"],
    "canvassing": ["canvas", "fabric texture"],
    "erasure_mark": ["erasure", "eraser mark"],
    "paper_lift": ["paper lift", "paper peeled"],
    "lamination_issue": ["lamination", "coating issue", "delamination"],
    "shadowing": ["shadow", "ghost image", "ghosting"],
    "transfer_mark": ["transfer mark", "image transfer"],
    "gloss_loss": ["gloss loss", "matte", "dulled"],

    # tape family
    "tape_residue": ["tape residue", "adhesive residue", "glue residue"],
    "tape_pull": ["tape pull", "tape removal", "tape tear", "pulled tape"],
    "sticker": ["sticker", "price tag", "label sticker"],
    "tape": ["tape"],  # catch-all (must come last in tape priors)

    # writing_marking family
    "stamp": ["stamp", "stamped"],
    "name_on_cover": ["name on cover", "owner name", "name written"],
    "distribution_ink": ["distribution", "distributor"],
    "writing": ["writing", "pen", "pencil", "scribble", "doodle"],

    # water_damage family
    "cockling": ["cockl", "pucker", "wrinkl"],
    "rippling": ["rippl", "wave"],
    "warping": ["warp", "warped", "bent from water"],

    # foxing family
    "foxing": ["foxing", "fox spot", "age spot"],

    # color_fading family
    "fading": ["fad", "faded", "tan", "sun damage", "browning"],

    # corner_wear family
    "corner_blunting": ["blunt", "rounded corner", "worn corner"],

    # staple_issue family
    "staple_detached": ["detached", "burst", "torn through", "pulled through", "ripped staple"],
    "staple_rust": ["rust", "rusty", "rust stain"],
}


# Explicit overrides driven by the structural-overlay fields. When the
# VLM or geometry pass labels a defect as structural, these mappings take
# precedence over keyword scoring.
DEPTH_OVERRIDE: dict[tuple[str, str], str] = {
    ("spine_stress", "structural"): "crushed_spine",
    ("staple_issue", "structural"): "staple_detached",
}

PRESSING_DIFFICULTY_OVERRIDE: dict[tuple[str, str], str] = {
    ("spine_stress", "impossible"): "crushed_spine",
    ("staple_issue", "impossible"): "staple_detached",
}


@dataclass
class SubtypeResolution:
    """Result of resolving a subtype from a description."""

    yolo_class: str
    subtype: str               # e.g., "spine_tick"
    name: str                  # e.g., "Spine Tick"
    pressable: bool
    severity: int              # 1–5
    grade_impact: tuple[float, float]
    description: str           # the canonical taxonomy description
    confidence: str            # "override" | "high" | "medium" | "fallback"
    matched_keywords: list[str] = field(default_factory=list)


@lru_cache(maxsize=1)
def _load_taxonomy() -> dict[str, list[dict]]:
    """Load the taxonomy and group subtypes by yolo_class."""
    with _TAXONOMY_PATH.open() as f:
        data = json.load(f)
    by_class: dict[str, list[dict]] = {}
    for cat in data.get("categories", []):
        for d in cat.get("defects", []):
            yc = d.get("yolo_class")
            if not yc:
                continue
            by_class.setdefault(yc, []).append(d)
    # Sort each class's subtypes by severity descending so the most
    # severe match wins on equal keyword scores.
    for yc, lst in by_class.items():
        lst.sort(key=lambda d: -int(d.get("severity", 0)))
    return by_class


def _normalize(text: str) -> str:
    """Lowercase + collapse whitespace + strip punctuation noise."""
    s = text.lower()
    s = re.sub(r"[^a-z0-9\s\-]", " ", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def _score_subtype(subtype_id: str, normalized_text: str) -> tuple[int, list[str]]:
    """Count keyword hits for a subtype against the normalized description text."""
    keywords = KEYWORD_PRIORS.get(subtype_id, [])
    matched = [k for k in keywords if k in normalized_text]
    return len(matched), matched


def _to_resolution(d: dict, confidence: str, matched: list[str]) -> SubtypeResolution:
    gi = d.get("grade_impact", {})
    return SubtypeResolution(
        yolo_class=d["yolo_class"],
        subtype=d["type"],
        name=d.get("name", d["type"]),
        pressable=bool(d.get("pressable", False)),
        severity=int(d.get("severity", 3)),
        grade_impact=(float(gi.get("min", 0.0)), float(gi.get("max", 0.0))),
        description=d.get("description", ""),
        confidence=confidence,
        matched_keywords=matched,
    )


def resolve_subtype(
    yolo_class: str,
    vlm_description: Optional[str] = None,
    gemma_description: Optional[str] = None,
    depth_assessment: Optional[str] = None,
    pressing_difficulty: Optional[str] = None,
) -> Optional[SubtypeResolution]:
    """Resolve a defect subtype for the given YOLO class and description text.

    Resolution order:
      1. Structural overrides — `depth_assessment="structural"` or
         `pressing_difficulty="impossible"` win for spine_stress / staple_issue.
      2. Keyword scoring against vlm_description + gemma_description.
      3. Fallback to the lowest-severity subtype (most common / default).

    Returns None if the YOLO class has no subtypes registered.
    """
    by_class = _load_taxonomy()
    subtypes = by_class.get(yolo_class)
    if not subtypes:
        return None

    # 1. Structural overrides
    if depth_assessment:
        key = (yolo_class, depth_assessment.lower().strip())
        if key in DEPTH_OVERRIDE:
            target = DEPTH_OVERRIDE[key]
            for d in subtypes:
                if d["type"] == target:
                    return _to_resolution(d, "override", [f"depth_assessment={depth_assessment}"])
    if pressing_difficulty:
        key = (yolo_class, pressing_difficulty.lower().strip())
        if key in PRESSING_DIFFICULTY_OVERRIDE:
            target = PRESSING_DIFFICULTY_OVERRIDE[key]
            for d in subtypes:
                if d["type"] == target:
                    return _to_resolution(d, "override", [f"pressing_difficulty={pressing_difficulty}"])

    # 2. Keyword scoring
    text = " ".join(filter(None, [vlm_description, gemma_description]))
    text = _normalize(text)
    if text:
        scored: list[tuple[int, list[str], dict]] = []
        for d in subtypes:
            score, matched = _score_subtype(d["type"], text)
            if score > 0:
                scored.append((score, matched, d))
        if scored:
            # Highest score wins; ties broken by severity (subtypes already
            # sorted by severity desc within by_class).
            scored.sort(key=lambda x: (-x[0], -int(x[2].get("severity", 0))))
            best_score, best_matched, best = scored[0]
            confidence = "high" if best_score >= 2 else "medium"
            return _to_resolution(best, confidence, best_matched)

    # 3. Fallback — pick the lowest-severity subtype as the default
    fallback = min(subtypes, key=lambda d: int(d.get("severity", 5)))
    return _to_resolution(fallback, "fallback", [])
