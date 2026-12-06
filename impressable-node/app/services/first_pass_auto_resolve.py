"""Versioned first-pass audit auto-resolution policy loading and gating."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from app.services.premium_live_preaccept import judge_concurs


logger = logging.getLogger(__name__)

FIRST_PASS_CALIBRATION_SCHEMA = "premium_audit_first_pass_calibration.v1"
FIRST_PASS_GENERATION_MISMATCH = "first_pass_generation_mismatch"
FIRST_PASS_GENERATION_UNSTAMPED = "first_pass_generation_unstamped"
GENERATION_MATCH_MODE_INTERIM = "prompt_harness_interim"
GENERATION_MATCH_MODE_STRICT = "strict"
FIRST_PASS_CALIBRATION_ENV = "PREMIUM_FIRST_PASS_CALIBRATION_PATH"
DEFAULT_FIRST_PASS_CALIBRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "config"
    / "premium_audit_first_pass_calibration.json"
)
GENERATION_CONTRACT_FIELDS = (
    "model_id",
    "prompt_policy_version",
    "harness_version",
)


@dataclass(frozen=True)
class FirstPassPolicyLoad:
    config: dict[str, Any]
    path: Path
    error: str | None = None


@dataclass(frozen=True)
class GenerationContractEvaluation:
    matches: bool
    reason: str
    mode: str


def first_pass_calibration_path(
    override: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Resolve CLI override, then environment override, then the shipped config."""
    if override:
        return Path(override)
    selected_environ = os.environ if environ is None else environ
    env_path = str(selected_environ.get(FIRST_PASS_CALIBRATION_ENV) or "").strip()
    return Path(env_path) if env_path else DEFAULT_FIRST_PASS_CALIBRATION_PATH


def load_first_pass_calibration(
    override: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> FirstPassPolicyLoad:
    """Load the first-pass policy fail-closed when the artifact cannot be read."""
    path = first_pass_calibration_path(override, environ=environ)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError) as exc:
        logger.warning("First-pass calibration is unavailable at %s: %s", path, exc)
        return FirstPassPolicyLoad(
            config={
                "schema_version": FIRST_PASS_CALIBRATION_SCHEMA,
                "policy": {"enabled": False},
                "families": {},
            },
            path=path,
            error=type(exc).__name__,
        )
    if not isinstance(payload, dict):
        return FirstPassPolicyLoad(
            config={
                "schema_version": FIRST_PASS_CALIBRATION_SCHEMA,
                "policy": {"enabled": False},
                "families": {},
            },
            path=path,
            error="invalid_root",
        )
    return FirstPassPolicyLoad(config=payload, path=path)


def generation_contract_matches(
    calibration: Mapping[str, Any],
    actual_generation: Mapping[str, Any] | None,
) -> bool:
    """Return whether the configured strict or interim generation contract matches."""
    return evaluate_generation_contract(calibration, actual_generation).matches


def evaluate_generation_contract(
    calibration: Mapping[str, Any],
    actual_generation: Mapping[str, Any] | None,
) -> GenerationContractEvaluation:
    """Evaluate the generation pin and preserve a reason suitable for audit evidence."""
    policy = calibration.get("policy")
    mode = (
        str(policy.get("generation_match_mode") or GENERATION_MATCH_MODE_STRICT).strip()
        if isinstance(policy, Mapping)
        else GENERATION_MATCH_MODE_STRICT
    )
    expected = calibration.get("first_pass_generation")
    if not isinstance(expected, Mapping) or not isinstance(actual_generation, Mapping):
        reason = (
            FIRST_PASS_GENERATION_UNSTAMPED
            if mode == GENERATION_MATCH_MODE_INTERIM
            else FIRST_PASS_GENERATION_MISMATCH
        )
        return GenerationContractEvaluation(False, reason, mode)

    if mode == GENERATION_MATCH_MODE_INTERIM:
        model_id = str(actual_generation.get("model_id") or "").strip()
        if not model_id or model_id.casefold() == "unrecorded":
            return GenerationContractEvaluation(
                False,
                FIRST_PASS_GENERATION_UNSTAMPED,
                mode,
            )
        matches = all(
            bool(str(expected.get(field) or "").strip())
            and str(expected.get(field) or "").strip()
            == str(actual_generation.get(field) or "").strip()
            for field in ("prompt_policy_version", "harness_version")
        )
        return GenerationContractEvaluation(
            matches,
            "first_pass_generation_matched" if matches else FIRST_PASS_GENERATION_MISMATCH,
            mode,
        )

    matches = all(
        bool(str(expected.get(field) or "").strip())
        and str(expected.get(field) or "").strip()
        == str(actual_generation.get(field) or "").strip()
        for field in GENERATION_CONTRACT_FIELDS
    )
    return GenerationContractEvaluation(
        matches,
        "first_pass_generation_matched" if matches else FIRST_PASS_GENERATION_MISMATCH,
        mode,
    )


def qa_sample_rate_for_policy(calibration: Mapping[str, Any]) -> float:
    """Select the configured QA rate for the active generation match mode."""
    policy = calibration.get("policy")
    if not isinstance(policy, Mapping):
        return 0.0
    mode = str(policy.get("generation_match_mode") or GENERATION_MATCH_MODE_STRICT).strip()
    mode_field = (
        "qa_sample_rate_interim"
        if mode == GENERATION_MATCH_MODE_INTERIM
        else "qa_sample_rate_strict"
    )
    raw_rate = policy.get(mode_field)
    if raw_rate is None:
        raw_rate = policy.get("qa_sample_rate")
    try:
        return max(0.0, min(1.0, float(raw_rate or 0.0)))
    except (TypeError, ValueError):
        return 0.0


def family_action_is_enabled(
    calibration: Mapping[str, Any],
    *,
    family: str,
    status: str,
) -> tuple[bool, str]:
    """Apply schema, global, hard-family, and action gates in one place."""
    if calibration.get("schema_version") != FIRST_PASS_CALIBRATION_SCHEMA:
        return False, "first_pass_schema_mismatch"
    policy = calibration.get("policy")
    if not isinstance(policy, Mapping) or policy.get("enabled") is not True:
        return False, "first_pass_policy_disabled"
    family_name = str(family or "").strip()
    family_policy = calibration.get("families")
    if not isinstance(family_policy, Mapping):
        return False, "first_pass_family_not_configured"
    selected = family_policy.get(family_name)
    if not isinstance(selected, Mapping):
        return False, "first_pass_family_not_configured"
    excluded = {
        str(value).strip()
        for value in policy.get("excluded_families") or []
        if str(value).strip()
    }
    if selected.get("hard_gated") is True or family_name in excluded:
        return False, "first_pass_family_hard_gated"
    action_key = "auto_resolve_accept" if status == "accepted" else "auto_resolve_reject"
    if selected.get(action_key) is not True:
        return False, "first_pass_action_not_enabled"
    return True, "first_pass_action_enabled"


def first_pass_judge_concurs(
    calibration: Mapping[str, Any],
    judge_evidence: Mapping[str, Any] | None,
) -> tuple[bool, str]:
    """Apply the additive judge conjunction; old artifacts preserve behavior."""
    policy = calibration.get("policy")
    if not isinstance(policy, Mapping) or policy.get("require_judge_concurrence") is not True:
        return True, "first_pass_judge_concurrence_not_required"
    if not isinstance(judge_evidence, Mapping):
        return False, "first_pass_judge_nonconcurrence"
    prefixes = policy.get("rejection_predictive_review_reason_prefixes")
    if not isinstance(prefixes, list):
        prefixes = []
    concurs, _reason = judge_concurs(
        verdict=judge_evidence.get("verdict"),
        review_reasons=judge_evidence.get("review_reasons") or [],
        disallowed_review_reason_prefixes=prefixes,
    )
    return (
        (True, "first_pass_judge_concurred")
        if concurs
        else (False, "first_pass_judge_nonconcurrence")
    )
