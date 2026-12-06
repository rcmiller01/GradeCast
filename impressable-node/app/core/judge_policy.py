"""Resolver for the versioned premium judge policy file.

The resolver is deliberately inert unless JUDGE_POLICY_FILE is set. Runtime
callers keep env overrides first, then policy values, then their existing
hardcoded defaults.
"""

from __future__ import annotations

import json
import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

import yaml

logger = logging.getLogger(__name__)

JUDGE_POLICY_FILE_ENV = "JUDGE_POLICY_FILE"
POLICY_VERSION_DEFAULT = "judge_policy.disabled"
REPO_ROOT = Path(__file__).resolve().parents[3]


def _env_value(names: Iterable[str]) -> str | None:
    for name in names:
        raw = os.getenv(name)
        if raw is not None and raw.strip() != "":
            return raw.strip()
    return None


def _resolve_path(path_text: str) -> Path:
    path = Path(path_text).expanduser()
    if path.is_absolute():
        return path
    return (REPO_ROOT / path).resolve()


@lru_cache(maxsize=4)
def _load_policy(path_text: str) -> dict[str, Any]:
    path = _resolve_path(path_text)
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        logger.warning("JUDGE_POLICY_FILE not found: %s", path)
        return {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not load JUDGE_POLICY_FILE=%s: %s", path, exc)
        return {}
    if not isinstance(payload, dict):
        logger.warning("JUDGE_POLICY_FILE payload is not an object: %s", path)
        return {}
    return payload


def clear_policy_cache() -> None:
    """Clear cached policy loads for tests and short-lived CLI tools."""

    _load_policy.cache_clear()


def active_policy_path() -> Path | None:
    raw = os.getenv(JUDGE_POLICY_FILE_ENV, "").strip()
    if not raw:
        return None
    return _resolve_path(raw)


def active_policy() -> dict[str, Any]:
    raw = os.getenv(JUDGE_POLICY_FILE_ENV, "").strip()
    if not raw:
        return {}
    return _load_policy(raw)


def policy_version(default: str = POLICY_VERSION_DEFAULT) -> str:
    policy = active_policy()
    value = policy.get("policy_version")
    return str(value).strip() if value else default


def _dig(path: str) -> Any:
    current: Any = active_policy()
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def resolve_text(
    path: str,
    *,
    env_names: Iterable[str] = (),
    default: str = "",
) -> str:
    env = _env_value(env_names)
    if env is not None:
        return env
    value = _dig(path)
    if value is None:
        return default
    text = str(value).strip()
    return text if text else default


def resolve_bool(
    path: str,
    *,
    env_names: Iterable[str] = (),
    default: bool = False,
) -> bool:
    env = _env_value(env_names)
    if env is not None:
        return env.lower() in {"1", "true", "yes", "on"}
    value = _dig(path)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def resolve_float(
    path: str,
    *,
    env_names: Iterable[str] = (),
    default: float = 0.0,
) -> float:
    env = _env_value(env_names)
    value: Any = env if env is not None else _dig(path)
    if value is None or str(value).strip() == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        logger.warning("Invalid judge policy float for %s=%r; using %.2f", path, value, default)
        return default


def resolve_list(
    path: str,
    *,
    env_names: Iterable[str] = (),
    default: Iterable[str] = (),
) -> list[str]:
    env = _env_value(env_names)
    if env is not None:
        return [item.strip() for item in env.split(",") if item.strip()]
    value = _dig(path)
    if value is None:
        return list(default)
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    logger.warning("Invalid judge policy list for %s=%r", path, value)
    return list(default)


def _parse_map_text(raw: str) -> dict[str, str]:
    text = str(raw or "").strip()
    if not text:
        return {}
    if text.startswith("{"):
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            logger.warning("Invalid judge policy/env JSON map: %s", text)
            return {}
        if not isinstance(value, dict):
            return {}
        return {
            str(key).strip(): str(val).strip()
            for key, val in value.items()
            if str(key).strip() and str(val).strip()
        }
    parsed: dict[str, str] = {}
    for part in text.replace(";", ",").split(","):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key and value:
            parsed[key] = value
    return parsed


def resolve_map(
    path: str,
    *,
    env_names: Iterable[str] = (),
    default: dict[str, str] | None = None,
) -> dict[str, str]:
    env = _env_value(env_names)
    if env is not None:
        return _parse_map_text(env)
    value = _dig(path)
    if value is None:
        return dict(default or {})
    if isinstance(value, dict):
        return {
            str(key).strip(): str(val).strip()
            for key, val in value.items()
            if str(key).strip() and str(val).strip()
        }
    if isinstance(value, str):
        return _parse_map_text(value)
    logger.warning("Invalid judge policy map for %s=%r", path, value)
    return dict(default or {})


def judge_confidence_thresholds(env_name: str) -> dict[str, float]:
    env = _env_value([env_name])
    if env is not None:
        raw_map = _parse_map_text(env)
    else:
        value = _dig("judge_confidence.per_class_floors")
        raw_map = value if isinstance(value, dict) else {}
    thresholds: dict[str, float] = {}
    for class_name, value in raw_map.items():
        key = str(class_name).strip()
        if not key:
            continue
        try:
            thresholds[key] = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            logger.warning("Invalid judge confidence floor for %s=%r", key, value)
    return thresholds
