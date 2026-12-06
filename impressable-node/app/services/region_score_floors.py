"""Per-family score floors for staged-triage regions.

Robert's call, 2026-10-10: keep 0.98 of each family's found boxes, no cross-family merge. The floors
are fitted to the production detectors (``scripts/data/relabel/early_judge/region_policies.py``,
confirmed with ``confirm_from_grids.py``) and live in ``app/config/region_score_floors.json`` as
named sets with their provenance.

``PREMIUM_REGION_SCORE_FLOORS=<set name>`` turns a set on. A region is held when its best RF-DETR
score is below the floor of its canonical family; a family the set does not name falls back to the
global ``PREMIUM_MIN_REGION_SCORE``. Unset keeps today's behaviour exactly. An unknown or unreadable
set logs a warning and leaves the floors off, so a typo can never make production stricter.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional

from app.services.defect_class_relationships import normalize_class_name

logger = logging.getLogger(__name__)

ENV = "PREMIUM_REGION_SCORE_FLOORS"
POLICY = "region_score_floor.v2"
CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "region_score_floors.json"
# Detection-truth fold (CLAUDE.md, confirmed 2026-07-20): the floors are fitted per canonical family.
FLOOR_FAMILY_FOLD: Mapping[str, str] = {
    "spine_stress": "spine_issue",
    "spine_split": "spine_issue",
    "staple_detached": "staple_issue",
}


def floor_family(class_name: Any) -> str:
    """Canonical family a region's floor is looked up under."""
    name = normalize_class_name(class_name)
    return FLOOR_FAMILY_FOLD.get(name, name)


@dataclass(frozen=True)
class FloorSet:
    name: str
    floors: Dict[str, float]
    config_sha256: str

    def floor_for(self, class_name: Any, default: Optional[float]) -> Optional[float]:
        """The family's floor, or ``default`` (the global floor) for a family the set does not name."""
        return self.floors.get(floor_family(class_name), default)

    def variant(self) -> str:
        """Receipt tag; part of ``harness_pipeline._cover_geometry_variant``."""
        return "floors_" + re.sub(r"[^a-z0-9]", "", self.name.lower())

    def receipt(self, decisions: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
        """Per-view receipt block: the set, its config hash, the table and what it held."""
        held = Counter(
            str(row["floor_family"])
            for row in decisions
            if row.get("action") == "hold"
            and row.get("reason") == "below_region_score_floor"
            and row.get("floor_family")
        )
        return {
            "set": self.name, "policy": POLICY, "config_sha256": self.config_sha256,
            "floors": dict(self.floors), "held_by_family": dict(sorted(held.items())),
        }


def parse_score_floor(value: Any) -> float:
    """Parse a configured detector confidence threshold in the inclusive range [0, 1]."""
    if isinstance(value, bool):
        raise ValueError("score floor must be numeric, got a boolean")
    floor = float(value)
    if not 0.0 <= floor <= 1.0:
        raise ValueError(f"score floor must be between 0 and 1, got {floor!r}")
    return floor


def active_floor_set(config_path: Path = CONFIG_PATH) -> Optional[FloorSet]:
    """The set ``PREMIUM_REGION_SCORE_FLOORS`` names, or ``None`` when the floors are off."""
    name = os.getenv(ENV, "").strip()
    if not name:
        return None
    try:
        raw = config_path.read_bytes()
        entry = json.loads(raw)["sets"][name]
        floors = {str(family): parse_score_floor(value) for family, value in entry["floors"].items()}
    except (OSError, KeyError, TypeError, ValueError, OverflowError, AttributeError) as exc:
        logger.warning("%s=%r is not a usable floor set (%s: %s); per-family floors off",
                       ENV, name, type(exc).__name__, exc)
        return None
    if not floors:
        logger.warning("%s=%r has no usable floors; per-family floors off", ENV, name)
        return None
    return FloorSet(name, floors, hashlib.sha256(raw).hexdigest())
