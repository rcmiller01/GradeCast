"""Guide string catalog loader - capture gate copy served from config.

wo20260822G. Gate copy is data, not code: the capture ADR (Decision 5) and
PRD Q17 forbid compiling guidance into the native apps, so every slot's
guide_text_key resolves here against app/config/guide_strings.json. Keys are
the i18n contract; English-only in v1, translations are an additive change to
the same file shape.

Missing keys must never break slot-plan serving: get_guide_string returns
None and logs a warning, letting routes fall back to the key name as title.
"""

import json
import logging
import os
import threading
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_GUIDE_STRINGS_PATH = os.path.join(
    os.path.dirname(__file__), "..", "config", "guide_strings.json"
)

_cache: Optional[Dict[str, Any]] = None
_lock = threading.Lock()


class GuideStringValidationError(ValueError):
    """Raised when guide_strings.json fails schema validation."""


def _load() -> Dict[str, Any]:
    with open(_GUIDE_STRINGS_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def validate_guide_strings(catalog: Dict[str, Any]) -> None:
    """Validate the catalog document. Raises GuideStringValidationError.

    Schema-only on purpose: editorial character limits (title <= 4 words,
    body <= 140 chars, tip <= 80) are enforced by tests against the committed
    JSON, not at load time.
    """
    if not isinstance(catalog, dict):
        raise GuideStringValidationError("guide_strings: catalog must be an object")
    version = catalog.get("catalog_version")
    if not version or not isinstance(version, str):
        raise GuideStringValidationError(
            "guide_strings: 'catalog_version' must be a non-empty string"
        )
    strings = catalog.get("strings")
    if not isinstance(strings, dict) or not strings:
        raise GuideStringValidationError(
            "guide_strings: 'strings' must be a non-empty object"
        )
    for key, entry in strings.items():
        if not isinstance(entry, dict):
            raise GuideStringValidationError(
                f"guide_strings: '{key}' must be an object"
            )
        title = entry.get("title")
        body = entry.get("body")
        if not title or not isinstance(title, str):
            raise GuideStringValidationError(
                f"guide_strings: '{key}' missing non-empty string title"
            )
        if not body or not isinstance(body, str):
            raise GuideStringValidationError(
                f"guide_strings: '{key}' missing non-empty string body"
            )
        tip = entry.get("tip")
        if tip is not None and (not isinstance(tip, str) or not tip.strip()):
            raise GuideStringValidationError(
                f"guide_strings: '{key}' tip must be a non-empty string when present"
            )


def _get() -> Dict[str, Any]:
    global _cache
    with _lock:
        if _cache is None:
            _cache = _load()
            validate_guide_strings(_cache)
        return _cache


def reload_guide_strings() -> None:
    """Clear the cache so tests/config edits are observed."""
    global _cache
    with _lock:
        _cache = None


def validate_boot_guide_strings() -> None:
    """wo20260822G re-audit fix: eager load+validate for boot callers.

    main.py startup_event calls this; a broken catalog fails the process.
    Request paths use the queryable-safe reload plus lazy _get fallback.
    """
    global _cache
    with _lock:
        _cache = _load()
        validate_guide_strings(_cache)


def get_guide_string(key: str) -> Optional[Dict[str, Any]]:
    """Return the {title, body, tip?} entry for `key`, or None when absent.

    A missing key must NOT break slot-plan serving (the route falls back to
    the key name as title with an empty body), so absence is logged as a
    warning rather than raised.
    """
    try:
        catalog = _get()
    except Exception as exc:  # unreadable/invalid catalog degrades gracefully
        logger.warning(
            "guide_strings: catalog unavailable (%s); cannot resolve key %r",
            exc,
            key,
        )
        return None
    entry = (catalog.get("strings") or {}).get(key)
    if entry is None:
        logger.warning("guide_strings: missing guide string for key %r", key)
        return None
    return entry


def list_guide_strings() -> Dict[str, Any]:
    """The whole catalog document (catalog_version + strings)."""
    return _get()


def check_plan_coverage(referenced: set) -> None:
    """Cross-check plan-referenced guide_text_key values against the catalog.

    wo20260822G: a guide_text_key referenced by slot_plans.json but missing
    from the catalog raises GuideStringValidationError (startup error via
    slot_plans.validate_slot_plans). The inverse - a catalog entry no plan
    references - is only a WARNING, so strings may ship before the slots
    that use them.

    Sparse/unreadable catalogs (test fixtures) degrade to the route-level
    warning path instead of cascading errors into slot plans (audit fix).
    """
    referenced = {k for k in (referenced or set()) if k}
    try:
        strings = _get().get("strings") or {}
    except Exception:
        return  # unreadable catalog: route fallback warns per-key
    missing = sorted(k for k in referenced if k not in strings)
    if missing:
        raise GuideStringValidationError(
            "slot_plans reference guide_text_key values missing from "
            f"guide_strings.json: {', '.join(missing)}"
        )
    orphans = sorted(k for k in strings if k not in referenced)
    if orphans:
        logger.warning(
            "guide_strings: catalog entries never referenced by any slot "
            "plan: %s",
            ", ".join(orphans),
        )
