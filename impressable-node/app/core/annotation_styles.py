"""Annotation styles loader with mtime-based caching and key normalization."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, Optional

# Project root resolution (consistent with fs_layout.py pattern)
PROJECT_ROOT = Path(__file__).resolve().parents[2]
STYLES_PATH = PROJECT_ROOT / "data" / "styles" / "annotation_styles.json"

# Cache: (styles_dict, mtime)
_STYLES_CACHE: Optional[tuple[Dict[str, str], float]] = None


def _normalize_key(key: str) -> str:
    """Normalize a defect type key to lowercase snake_case."""
    import re

    # Strip whitespace, convert to lowercase, replace spaces with underscores, collapse multiple underscores
    normalized = key.strip().lower().replace(" ", "_")
    # Collapse multiple consecutive underscores into single underscore
    normalized = re.sub(r"_+", "_", normalized)
    return normalized


def load_annotation_styles() -> Dict[str, str]:
    """
    Load the defect-type → hex color mapping from annotation_styles.json.

    Uses mtime-based caching to allow live reload without restart.
    All keys are normalized to lowercase snake_case for consistency.

    Returns:
        Dict[str, str]: mapping where keys are defect taxonomy labels and
        values are CSS-ready hex color strings (e.g. "#FF0000").

    Raises:
        FileNotFoundError: if the styles file is missing.
        ValueError: if the JSON is invalid or not a str->str mapping.
    """
    global _STYLES_CACHE

    # Check if file exists
    if not STYLES_PATH.exists():
        raise FileNotFoundError(
            f"Annotation styles file not found at {STYLES_PATH}. "
            f"Ensure data/styles/annotation_styles.json exists in the project root."
        )

    # Get current file mtime
    current_mtime = os.path.getmtime(STYLES_PATH)

    # Check cache validity
    if _STYLES_CACHE is not None:
        cached_styles, cached_mtime = _STYLES_CACHE
        if cached_mtime == current_mtime:
            return cached_styles

    # Read and parse JSON
    try:
        with open(STYLES_PATH, "r", encoding="utf-8") as f:
            raw_styles = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid JSON in annotation styles file: {e}")

    # Validate structure
    if not isinstance(raw_styles, dict):
        raise ValueError(
            f"Annotation styles must be a JSON object, got {type(raw_styles).__name__}"
        )

    # Normalize keys and extract color values
    normalized_styles: Dict[str, str] = {}
    for key, value in raw_styles.items():
        # Skip comment keys (keys starting with underscore)
        if key.startswith("_"):
            continue

        normalized_key = _normalize_key(key)

        # Support both formats:
        # Legacy: {"spine_tick": "#FF6B6B"}
        # New:    {"spine_tick": {"label": "...", "stroke": "#FF6B6B", ...}}
        if isinstance(value, str):
            normalized_styles[normalized_key] = value
        elif isinstance(value, dict) and "stroke" in value:
            normalized_styles[normalized_key] = value["stroke"]
        else:
            raise ValueError(
                f"Invalid style entry for {key!r}: expected hex string or object with 'stroke'"
            )

    # Update cache
    _STYLES_CACHE = (normalized_styles, current_mtime)

    return normalized_styles


def get_color_for_defect(defect_type: str) -> Optional[str]:
    """
    Get the color for a specific defect type.

    Normalizes the input key before lookup for robustness.

    Args:
        defect_type: The defect type identifier (e.g., "spine_tick", "Spine Tick")

    Returns:
        Hex color string if found, None otherwise.
    """
    try:
        styles = load_annotation_styles()
        normalized_key = _normalize_key(defect_type)
        return styles.get(normalized_key)
    except (FileNotFoundError, ValueError):
        # If styles can't be loaded, return None
        return None
