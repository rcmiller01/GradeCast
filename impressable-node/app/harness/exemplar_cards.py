"""Contrastive exemplar card library for the family judge lanes.

Loads pre-rendered exemplar card images (real defect ROI beside a
visually similar printed-art impostor, with cue text) from a JSONL
manifest and serves them per defect family so the combined-primary
judge pass can attach them as extra reference images.

The library is disabled unless PREMIUM_JUDGE_EXEMPLAR_CARDS_MANIFEST
points at a manifest file, so the locked runtime profile is unchanged
by default.

Manifest rows are parsed tolerantly. Recognized fields per JSON line:
- card image path: ``card_path`` | ``card_png`` | ``path`` | ``card``
  (relative paths resolve against the manifest's directory)
- family: ``target_family`` | ``family`` | ``truth_class`` | ``class_name``
- optional cue text: ``cue_text`` | ``cue`` | ``impostor_note`` | ``note``
- optional id: ``card_id`` | ``pair_id`` | ``record_id``
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from PIL import Image

logger = logging.getLogger(__name__)

ENV_MANIFEST = "PREMIUM_JUDGE_EXEMPLAR_CARDS_MANIFEST"
ENV_PER_FAMILY = "PREMIUM_JUDGE_EXEMPLAR_CARDS_PER_FAMILY"
DEFAULT_PER_FAMILY = 1

_PATH_KEYS = ("card_path", "card_png", "path", "card")
_FAMILY_KEYS = ("target_family", "family", "truth_class", "class_name")
_CUE_KEYS = ("cue_text", "cue", "impostor_note", "note")
_ID_KEYS = ("card_id", "pair_id", "record_id")

# Legacy/source class ids folded to the canonical family key used at
# retrieval time. Mirrors the normalization applied elsewhere in the
# harness (see CLASS_CORRECTION_ALIASES in lanes.py / agents.py).
_FAMILY_ALIASES = {
    "spine_split": "spine_issue",
    "spine_stress": "spine_issue",
    "staple_detached": "staple_issue",
    "staple_missing": "staple_issue",
    "staple_rust": "staple_issue",
}


def _normalize_family(value: str) -> str:
    key = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    return _FAMILY_ALIASES.get(key, key)


def _first_str(row: Dict[str, object], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


@dataclass
class ExemplarCard:
    card_id: str
    family: str
    path: Path
    cue_text: str = ""
    _image: Optional[Image.Image] = field(default=None, repr=False)

    def load_image(self) -> Optional[Image.Image]:
        if self._image is not None:
            return self._image
        try:
            with Image.open(self.path) as img:
                self._image = img.convert("RGB")
        except Exception as exc:
            logger.warning("Exemplar card %s failed to load from %s: %s", self.card_id, self.path, exc)
            return None
        return self._image


class ExemplarCardLibrary:
    """Deterministic per-family exemplar card lookup.

    Cards keep manifest order; ``cards_for`` returns at most
    ``per_family`` cards for the candidate's normalized family.
    """

    def __init__(self, cards: List[ExemplarCard], per_family: int = DEFAULT_PER_FAMILY) -> None:
        self.per_family = max(0, int(per_family))
        self._by_family: Dict[str, List[ExemplarCard]] = {}
        for card in cards:
            self._by_family.setdefault(card.family, []).append(card)

    @property
    def enabled(self) -> bool:
        return self.per_family > 0 and bool(self._by_family)

    def family_counts(self) -> Dict[str, int]:
        return {family: len(cards) for family, cards in sorted(self._by_family.items())}

    def cards_for(self, class_name: str) -> List[ExemplarCard]:
        if not self.enabled:
            return []
        family = _normalize_family(class_name)
        return list(self._by_family.get(family, ())[: self.per_family])

    @classmethod
    def from_manifest(
        cls,
        manifest_path: Path,
        *,
        per_family: int = DEFAULT_PER_FAMILY,
    ) -> "ExemplarCardLibrary":
        cards: List[ExemplarCard] = []
        base_dir = manifest_path.parent
        try:
            lines = manifest_path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            logger.warning("Exemplar card manifest unreadable at %s: %s", manifest_path, exc)
            return cls([], per_family=per_family)
        for line_no, line in enumerate(lines, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                logger.warning("Exemplar card manifest line %d is not JSON: %s", line_no, exc)
                continue
            if not isinstance(row, dict):
                continue
            raw_path = _first_str(row, _PATH_KEYS)
            family = _normalize_family(_first_str(row, _FAMILY_KEYS))
            if not raw_path or not family:
                logger.warning(
                    "Exemplar card manifest line %d missing card path or family; skipping",
                    line_no,
                )
                continue
            path = Path(raw_path)
            if not path.is_absolute():
                path = base_dir / path
            if not path.exists():
                logger.warning("Exemplar card image missing at %s (line %d); skipping", path, line_no)
                continue
            card_id = _first_str(row, _ID_KEYS) or f"{family}_{line_no}"
            cards.append(
                ExemplarCard(
                    card_id=card_id,
                    family=family,
                    path=path,
                    cue_text=_first_str(row, _CUE_KEYS),
                )
            )
        return cls(cards, per_family=per_family)

    @classmethod
    def from_env(cls) -> "ExemplarCardLibrary":
        manifest = os.environ.get(ENV_MANIFEST, "").strip()
        if not manifest:
            return cls([], per_family=0)
        try:
            per_family = int(os.environ.get(ENV_PER_FAMILY, str(DEFAULT_PER_FAMILY)))
        except ValueError:
            per_family = DEFAULT_PER_FAMILY
        library = cls.from_manifest(Path(manifest), per_family=per_family)
        if library.enabled:
            logger.info(
                "Judge exemplar cards enabled: %s (per_family=%d)",
                library.family_counts(),
                per_family,
            )
        else:
            logger.warning("Judge exemplar cards manifest %s produced no usable cards", manifest)
        return library


def exemplar_prompt_text(cards: List[ExemplarCard], first_image_index: int) -> str:
    """Prompt block describing attached exemplar card images.

    ``first_image_index`` is the 1-based index of the first card image in
    the attached image list (cards follow the context and zoom sheets).
    """
    if not cards:
        return ""
    lines = [
        "Reference exemplar cards are attached after the reviewer sheets. "
        "Each card shows a REAL confirmed defect of this family on the left "
        "(context and zoom) and a visually similar PRINTED-ART IMPOSTOR that "
        "is NOT damage on the right, with cue text. Calibrate your existence "
        "decision against them: confirm real physical damage even when it is "
        "as subtle as the real example; reject lookalikes that match the "
        "impostor side."
    ]
    for offset, card in enumerate(cards):
        cue = f" Cue: {card.cue_text}" if card.cue_text else ""
        lines.append(
            f"- Image {first_image_index + offset} is exemplar card "
            f"{card.card_id} for family {card.family}.{cue}"
        )
    return "\n".join(lines)
