"""Fail-closed, judge-conditioned pre-accept policy for live audit imports."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence


logger = logging.getLogger(__name__)

LIVE_PREACCEPT_SCHEMA = "premium_live_preaccept_calibration.v1"
LIVE_PREACCEPT_ENV = "PREMIUM_LIVE_PREACCEPT_CALIBRATION_PATH"
DEFAULT_LIVE_PREACCEPT_PATH = (
    Path(__file__).resolve().parents[1]
    / "config"
    / "premium_live_preaccept_calibration.json"
)
POSITIVE_JUDGE_VERDICTS = frozenset(
    {"accept", "accepted", "confirm", "confirmed", "keep", "positive"}
)


@dataclass(frozen=True)
class LivePreacceptPolicyLoad:
    config: dict[str, Any]
    path: Path
    error: str | None = None


@dataclass(frozen=True)
class LivePreacceptEvaluation:
    pre_accept: bool
    reason: str
    policy_version: str | None


def live_preaccept_path(
    override: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Resolve explicit, environment, then shipped calibration paths."""
    if override:
        return Path(override)
    selected = os.environ if environ is None else environ
    env_path = str(selected.get(LIVE_PREACCEPT_ENV) or "").strip()
    return Path(env_path) if env_path else DEFAULT_LIVE_PREACCEPT_PATH


def _disabled_policy() -> dict[str, Any]:
    return {
        "schema_version": LIVE_PREACCEPT_SCHEMA,
        "policy": {"enabled": False},
        "families": {},
    }


def load_live_preaccept_calibration(
    override: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> LivePreacceptPolicyLoad:
    """Load a policy artifact, disabling all pre-accepts on any error."""
    path = live_preaccept_path(override, environ=environ)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError) as exc:
        logger.warning("Live pre-accept calibration is unavailable at %s: %s", path, exc)
        return LivePreacceptPolicyLoad(_disabled_policy(), path, type(exc).__name__)
    if not isinstance(payload, dict):
        return LivePreacceptPolicyLoad(_disabled_policy(), path, "invalid_root")
    if payload.get("schema_version") != LIVE_PREACCEPT_SCHEMA:
        return LivePreacceptPolicyLoad(_disabled_policy(), path, "schema_mismatch")
    policy = payload.get("policy")
    families = payload.get("families")
    if not isinstance(policy, dict) or not isinstance(families, dict):
        return LivePreacceptPolicyLoad(_disabled_policy(), path, "invalid_shape")
    return LivePreacceptPolicyLoad(payload, path)


def normalized_judge_verdict(value: object) -> str:
    return str(value or "").strip().casefold()


def judge_concurs(
    *,
    verdict: object,
    review_reasons: Sequence[object] | None,
    disallowed_review_reason_prefixes: Sequence[object] | None = None,
) -> tuple[bool, str]:
    """Require a positive judge and reject configured warning-reason prefixes."""
    if normalized_judge_verdict(verdict) not in POSITIVE_JUDGE_VERDICTS:
        return False, "judge_verdict_not_positive"
    reasons = [str(value or "").strip().casefold() for value in review_reasons or []]
    reasons = [value for value in reasons if value]
    blocked_prefixes = [
        str(value or "").strip().casefold()
        for value in disallowed_review_reason_prefixes or []
        if str(value or "").strip()
    ]
    if any(reason.startswith(prefix) for reason in reasons for prefix in blocked_prefixes):
        return False, "judge_rejection_predictive_review_reason"
    return True, "judge_concurred"


def evaluate_live_preaccept(
    calibration: Mapping[str, Any],
    *,
    family: str,
    verdict: object,
    review_reasons: Sequence[object] | None,
) -> LivePreacceptEvaluation:
    """Evaluate global, family, sample, Wilson, and judge-slice gates."""
    version = str(calibration.get("policy_version") or "").strip() or None
    if calibration.get("schema_version") != LIVE_PREACCEPT_SCHEMA:
        return LivePreacceptEvaluation(False, "live_preaccept_schema_mismatch", version)
    policy = calibration.get("policy")
    if not isinstance(policy, Mapping) or policy.get("enabled") is not True:
        return LivePreacceptEvaluation(False, "live_preaccept_policy_disabled", version)
    families = calibration.get("families")
    selected = families.get(family) if isinstance(families, Mapping) else None
    if not isinstance(selected, Mapping) or selected.get("pre_accept") is not True:
        return LivePreacceptEvaluation(False, "live_preaccept_family_not_qualified", version)

    minimum_samples = int(policy.get("minimum_samples") or 50)
    minimum_wilson = float(policy.get("minimum_wilson_lower_95") or 0.90)
    if int(selected.get("judge_conditioned_samples") or 0) < minimum_samples:
        return LivePreacceptEvaluation(False, "live_preaccept_insufficient_samples", version)
    if float(selected.get("judge_conditioned_wilson_lower_95") or 0.0) < minimum_wilson:
        return LivePreacceptEvaluation(False, "live_preaccept_wilson_below_target", version)

    disallowed = selected.get("disallowed_review_reason_prefixes")
    if not isinstance(disallowed, list):
        disallowed = policy.get("disallowed_review_reason_prefixes") or []
    concurs, reason = judge_concurs(
        verdict=verdict,
        review_reasons=review_reasons,
        disallowed_review_reason_prefixes=disallowed,
    )
    if not concurs:
        return LivePreacceptEvaluation(False, f"live_preaccept_{reason}", version)
    if policy.get("require_no_review_reasons") is True and any(
        str(value or "").strip() for value in review_reasons or []
    ):
        return LivePreacceptEvaluation(False, "live_preaccept_judge_review_reason_present", version)
    return LivePreacceptEvaluation(True, "live_preaccept_judge_conditioned_gate_met", version)
