"""The served grade scale: each rung of the grading ladder with its full label and a short code.

The ladder (which grades exist, and their full names) is read from ``grading_rules.json`` through
``score_bands()``, so there is exactly one ladder. Only the short codes (GM, NM/M, VF-, ...) live in
``grade_scale_short_codes.json``. The clients print the short code beside every grade and must not
compile a table of their own (mobile/CLAUDE.md: never hardcode what the server serves).
"""

import json
import os
from typing import Any, Dict, List

from app.core.condition_grading import score_bands

_SHORT_CODES_PATH = os.path.join(
    os.path.dirname(__file__), "..", "config", "grade_scale_short_codes.json"
)
SCALE_VERSION = 1
MAX_SHORT_LENGTH = 6


class GradeScaleValidationError(ValueError):
    """The short-code file does not match the grading ladder."""


def _load_short_codes() -> Dict[str, str]:
    with open(_SHORT_CODES_PATH, encoding="utf-8") as handle:
        return dict(json.load(handle)["short"])


def validate_grade_scale() -> None:
    """Raise if the short codes do not cover exactly the ladder, repeat, or are too long for a pill."""
    codes = _load_short_codes()
    rungs = {band.grade for band in score_bands()}
    missing, extra = rungs - set(codes), set(codes) - rungs
    if missing or extra:
        raise GradeScaleValidationError(
            f"grade_scale_short_codes.json out of step with grading_rules.json: missing={sorted(missing)} extra={sorted(extra)}"
        )
    values = list(codes.values())
    if len(set(values)) != len(values):
        raise GradeScaleValidationError("grade_scale_short_codes.json: short codes must be unique")
    too_long = [v for v in values if not 1 <= len(v) <= MAX_SHORT_LENGTH]
    if too_long:
        raise GradeScaleValidationError(f"grade_scale_short_codes.json: codes must be 1-{MAX_SHORT_LENGTH} characters: {too_long}")


def validate_boot_grade_scale() -> None:
    """Fail the process at start-up, not the first request (same pattern as slot plans)."""
    validate_grade_scale()


def grade_scale() -> Dict[str, Any]:
    """Rungs highest first: ``{grade, grade_str, label, short}``."""
    validate_grade_scale()
    codes = _load_short_codes()
    rungs: List[Dict[str, Any]] = [
        {"grade": float(band.grade), "grade_str": band.grade, "label": band.label, "short": codes[band.grade]}
        for band in score_bands()
    ]
    rungs.sort(key=lambda rung: -rung["grade"])
    return {"version": SCALE_VERSION, "rungs": rungs}
