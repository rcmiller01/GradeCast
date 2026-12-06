"""Canonical defect taxonomy — single source of truth.

Phase 0.5.3. Replaces three drifting class-vocabularies that the active
detection stack carried until this commit:

  - `defect_normalization.py` (14-class canonical names + a normalize map)
  - `detection_fusion.py:410-430` (a 16-class hardcoded `_class_name_to_id`
    dict and a 16-class adjacency map with `spine_split` and
    `staple_detached` as first-class IDs)
  - `vision_backends.py:246, 438` (self-describes as "8-class VLM taxonomy"
    with a hardcoded 8-class severity map)

This module is the canonical 14-class compatibility taxonomy. The premium
expanded taxonomy uses `spine_issue` for class id 9 and normalizes legacy
`spine_split` rows to `spine_issue` before expanded-class training/eval. Only
when data is forced through this older 14-class compatibility surface do
`spine_issue` / `spine_split` fold down to `spine_stress`.

Legacy aliases for the 14-class fold (`spine_split` → `spine_stress`,
`staple_detached` → `staple_issue`) are documented and explicit;
`from_legacy()` is **narrowly scoped** to those documented cases. It is NOT a
synonym resolver or fuzzy matcher; unknown inputs raise.

For the quick-grade tier (`vision_backends.py`), the 8 classes the YOLO
backend emits are exposed as `Taxonomy.QUICK_GRADE_SUBSET` — an explicit
subset of the canonical 14. Consumers route unknown classes through
`from_legacy()` and treat absence as "not detected by quick-grade",
not "absent in the comic."

Consumed by:
  - `detection_fusion.py` (class-name ↔ ID lookup, adjacency map)
  - `premium_pipeline.py` (specialist class-name → class-id shim)
  - `vision_backends.py` (subset semantics + severity defaults)
  - Future eval-framework code

Not consumed by (out of scope for 0.5.3):
  - `migrate_labels_*.py` historical scripts
  - `bootstrap_*` legacy training scripts
  - Anything in `runs/` or `data/` (those are data, not active paths)
"""
from __future__ import annotations

from typing import Dict, FrozenSet, List, Optional, Tuple, Union

from app.core.type_guards import is_strict_int


# ─── Canonical taxonomy ─────────────────────────────────────────────────────
#
# The 14 active classes, in canonical order. Index in this tuple is the
# canonical class_id used everywhere in the active pipeline (training
# label files, runtime detection, fusion, grading).

CANONICAL_CLASSES: Tuple[str, ...] = (
    "spine_stress",       # 0
    "corner_wear",        # 1
    "crease_bend",        # 2
    "tear_chip",          # 3
    "stain",              # 4
    "foxing",             # 5
    "surface_wear",       # 6
    "writing_marking",    # 7
    "tape",               # 8
    "detached_cover",     # 9
    "missing_piece",      # 10
    "water_damage",       # 11
    "color_fading",       # 12
    "staple_issue",       # 13
)


# ─── Quick-grade subset ──────────────────────────────────────────────────────
#
# The quick-grade YOLO backend (vision_backends.py) was trained on 8 of
# the 14 canonical classes — the first 8 in canonical order. Quick-grade
# emits only this subset; classes 8–13 (tape, detached_cover, missing_piece,
# water_damage, color_fading, staple_issue) are not produced by quick-grade
# detections. Downstream code routing a quick-grade response should treat
# missing classes as "not detected by quick-grade", not "absent in the
# comic" — those classes still appear via premium tier or human entry.

QUICK_GRADE_SUBSET: Tuple[str, ...] = CANONICAL_CLASSES[:8]


# ─── Legacy aliases ─────────────────────────────────────────────────────────
#
# NARROW BY DESIGN: this map handles only documented class folds
# from the May-8 taxonomy reorganization (see dev/v5_results.md and
# memory/project_class_taxonomy.md). It is NOT a general-purpose synonym
# resolver. Adding new entries here requires explicit justification.

LEGACY_ALIASES: Dict[str, str] = {
    # spine_split was the structural-spine class in the pre-fold 16-class
    # taxonomy. Current premium expanded paths normalize it to spine_issue;
    # this compatibility taxonomy folds both names into spine_stress.
    "spine_split": "spine_stress",
    "spine_issue": "spine_stress",

    # staple_detached was the structural-staple class; folded into
    # staple_issue on 2026-05-08. The subtype is preserved in
    # defect_taxonomy.json as a non-pressable severity-4 subtype of
    # staple_issue; the canonical class is staple_issue.
    "staple_detached": "staple_issue",
}


# ─── Legacy 16-class IDs (pre-fold) ─────────────────────────────────────────
#
# The pre-2026-05-08 16-class taxonomy used the following ID ordering.
# Detection fusion code still encodes this table; it is kept here as the
# authoritative legacy-to-canonical migration source. Translating a legacy
# ID to canonical: look up the name, then run it through `from_legacy()`.

_LEGACY_16_CLASS_NAMES: Tuple[str, ...] = (
    "spine_stress",       # 0
    "corner_wear",        # 1
    "crease_bend",        # 2
    "tear_chip",          # 3
    "stain",              # 4
    "foxing",             # 5
    "surface_wear",       # 6
    "writing_marking",    # 7
    "tape",               # 8
    "spine_split",        # 9  → folded to spine_stress
    "staple_detached",    # 10 → folded to staple_issue
    "detached_cover",     # 11
    "missing_piece",      # 12
    "water_damage",       # 13
    "color_fading",       # 14
    "staple_issue",       # 15
)


# ─── Public API ─────────────────────────────────────────────────────────────


class TaxonomyError(KeyError):
    """Raised when an unknown class name or ID is passed through the
    taxonomy. Inherits from `KeyError` so callers can catch the standard
    exception type if they don't care about the specific subtype."""


class Taxonomy:
    """Canonical defect taxonomy for the active detection stack.

    All methods are classmethods — the taxonomy is module-level data and
    has no per-instance state.
    """

    # Re-exposed at the class level for callers that prefer `Taxonomy.X`.
    CANONICAL_CLASSES = CANONICAL_CLASSES
    QUICK_GRADE_SUBSET = QUICK_GRADE_SUBSET
    LEGACY_ALIASES = LEGACY_ALIASES

    # ------------------------------------------------------------- lookups
    @classmethod
    def id_for(cls, name: str) -> int:
        """Return the canonical class_id for a canonical class name.

        Raises `TaxonomyError` for unknown names. Use `from_legacy()`
        first to resolve documented aliases.
        """
        try:
            return cls.CANONICAL_CLASSES.index(name)
        except ValueError as e:
            raise TaxonomyError(
                f"Unknown canonical class name: {name!r}. "
                f"Known: {list(cls.CANONICAL_CLASSES)}. "
                f"Run through Taxonomy.from_legacy() if {name!r} is a documented alias."
            ) from e

    @classmethod
    def name_for(cls, class_id: int) -> str:
        """Return the canonical class name for a canonical class_id."""
        if not 0 <= class_id < len(cls.CANONICAL_CLASSES):
            raise TaxonomyError(
                f"Canonical class_id {class_id} out of range "
                f"[0, {len(cls.CANONICAL_CLASSES)})"
            )
        return cls.CANONICAL_CLASSES[class_id]

    @classmethod
    def is_canonical(cls, name: str) -> bool:
        """True if `name` is one of the 14 canonical class names."""
        return name in cls.CANONICAL_CLASSES

    @classmethod
    def in_quick_grade_subset(cls, name: str) -> bool:
        """True if `name` is one of the 8 classes the quick-grade backend
        emits."""
        return name in cls.QUICK_GRADE_SUBSET

    # ------------------------------------------------------------- legacy
    @classmethod
    def from_legacy(cls, name_or_id: Union[str, int]) -> str:
        """Resolve a documented legacy name or legacy 16-class ID to a
        canonical class name.

        **Narrow scope.** This method handles ONLY:
          - Documented folds: `spine_split` / `spine_issue` → `spine_stress`,
            `staple_detached` → `staple_issue`.
          - The legacy 16-class numeric IDs (pre-fold).

        Inputs that are already canonical pass through unchanged.
        Unknown inputs raise `TaxonomyError`.

        It is NOT a synonym resolver, NOT a fuzzy matcher, NOT a
        normalizer for free-text VLM output. For VLM-output normalization
        see `app/core/defect_normalization.py` (a different, broader map
        that is intentionally separate from this canonical taxonomy
        because it accepts richer input).
        """
        if is_strict_int(name_or_id):
            return cls._legacy_id_to_name(name_or_id)
        if not isinstance(name_or_id, str):
            raise TaxonomyError(
                f"from_legacy expects str or int, got {type(name_or_id).__name__}"
            )
        # Already canonical → passthrough
        if name_or_id in cls.CANONICAL_CLASSES:
            return name_or_id
        # Documented alias?
        if name_or_id in cls.LEGACY_ALIASES:
            return cls.LEGACY_ALIASES[name_or_id]
        # Unknown.
        raise TaxonomyError(
            f"Unknown class name {name_or_id!r}; not in canonical taxonomy or "
            f"documented legacy aliases. If this is VLM-output normalization, "
            f"use app/core/defect_normalization.py instead."
        )

    @classmethod
    def _legacy_id_to_name(cls, legacy_id: int) -> str:
        """Translate a legacy 16-class ID to a canonical class name."""
        if not 0 <= legacy_id < len(_LEGACY_16_CLASS_NAMES):
            raise TaxonomyError(
                f"Legacy class_id {legacy_id} out of range "
                f"[0, {len(_LEGACY_16_CLASS_NAMES)}) — expected a 16-class ID."
            )
        raw_name = _LEGACY_16_CLASS_NAMES[legacy_id]
        # Apply documented aliases (spine_split → spine_stress, etc.)
        return cls.LEGACY_ALIASES.get(raw_name, raw_name)

    @classmethod
    def legacy_id_to_canonical_id(cls, legacy_id: int) -> int:
        """Convenience: legacy 16-class ID → canonical 14-class ID."""
        return cls.id_for(cls._legacy_id_to_name(legacy_id))

    # ------------------------------------------------------------- utility
    @classmethod
    def all_canonical_ids(cls) -> List[int]:
        """All canonical class IDs as a list. Useful for iteration."""
        return list(range(len(cls.CANONICAL_CLASSES)))

    @classmethod
    def quick_grade_ids(cls) -> List[int]:
        """Canonical IDs for the classes the quick-grade backend emits."""
        return [cls.id_for(n) for n in cls.QUICK_GRADE_SUBSET]
