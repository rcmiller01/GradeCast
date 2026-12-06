"""
Configuration loader for grading thresholds.
Allows dynamic tuning of model sensitivity without code changes.
"""

import json
import logging
from pathlib import Path
from typing import Dict

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
THRESHOLDS_PATH = PROJECT_ROOT / "app" / "config" / "model_thresholds.json"

_CACHED_THRESHOLDS: Dict[str, float] = {}


def load_thresholds() -> Dict[str, float]:
    """Load defect confidence thresholds from JSON config."""
    global _CACHED_THRESHOLDS
    if _CACHED_THRESHOLDS:
        return _CACHED_THRESHOLDS

    if not THRESHOLDS_PATH.exists():
        logger.warning(
            f"Thresholds config not found at {THRESHOLDS_PATH}. Using defaults."
        )
        return {}

    try:
        data = json.loads(THRESHOLDS_PATH.read_text(encoding="utf-8"))
        _CACHED_THRESHOLDS = {k: float(v) for k, v in data.items()}
        return _CACHED_THRESHOLDS
    except Exception as e:
        logger.error(f"Failed to load thresholds: {e}")
        return {}


def get_threshold(defect_type: str, default: float = 0.5) -> float:
    """Get threshold for a specific defect type."""
    thresholds = load_thresholds()
    return thresholds.get(defect_type, default)
