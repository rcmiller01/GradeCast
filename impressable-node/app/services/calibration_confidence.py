"""Shared confidence extraction for audit calibration.

The audit export, calibration builder, and runtime auto-accept gate must all
evaluate the same numeric confidence space. Keep the fallback order here so
older audit rows and newer provenance-rich rows are handled consistently.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Optional


CALIBRATION_CONFIDENCE_KEYS: tuple[str, ...] = (
    "detector_confidence",
    "pre_fusion_confidence",
    "post_fusion_confidence",
    "final_confidence",
    "confidence",
)

VLM_CONFIDENCE_KEYS: tuple[str, ...] = (
    "adjusted_confidence",
    "confidence",
)

SYNTHETIC_VLM_CONFIDENCE_MODELS: frozenset[str] = frozenset({
    "no_model_calls",
    "no-model-calls",
    "disabled",
    "none",
})


def optional_unit_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return max(0.0, min(1.0, parsed))


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def has_synthetic_vlm_confidence(mapping: Mapping[str, Any]) -> bool:
    """True when an audit staging row explicitly says no VLM produced its score."""
    vlm = _mapping(mapping.get("vlm"))
    model = str(vlm.get("model") or "").strip().lower()
    return model in SYNTHETIC_VLM_CONFIDENCE_MODELS


def confidence_from_mapping(mapping: Mapping[str, Any]) -> float | None:
    """Return the first calibration confidence in canonical key order."""
    for key in CALIBRATION_CONFIDENCE_KEYS:
        parsed = optional_unit_float(mapping.get(key))
        if parsed is not None:
            return parsed

    vlm = _mapping(mapping.get("vlm"))
    for key in VLM_CONFIDENCE_KEYS:
        parsed = optional_unit_float(vlm.get(key))
        if parsed is not None:
            return parsed
    return None


def confidence_from_audit_state(state: Mapping[str, Any]) -> float | None:
    """Extract confidence from one exported audit candidate state."""
    evidence = _mapping(state.get("evidence"))
    synthetic_vlm = has_synthetic_vlm_confidence(state)
    if synthetic_vlm:
        evidence = {
            key: value
            for key, value in evidence.items()
            if key not in {"final_confidence", "confidence", "vlm"}
        }
    parsed = confidence_from_mapping(evidence)
    if parsed is not None:
        return parsed

    state_for_confidence = state
    if synthetic_vlm:
        state_for_confidence = {
            key: value
            for key, value in state.items()
            if key not in {"final_confidence", "confidence", "vlm"}
        }
    parsed = confidence_from_mapping(state_for_confidence)
    if parsed is not None:
        return parsed

    if synthetic_vlm:
        return None
    vlm = _mapping(state.get("vlm"))
    for key in VLM_CONFIDENCE_KEYS:
        parsed = optional_unit_float(vlm.get(key))
        if parsed is not None:
            return parsed
    return None
