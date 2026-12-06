"""Job-scoped OpenRouter usage collection for premium pipeline runs."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections import defaultdict
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class OpenRouterUsageRun:
    job_id: str
    user_id: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    attempts_started: int = 0
    max_attempts: int = 120
    attempt_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # The account's own provider key, for a job that runs on it (alpha plan M2.10). It is used for the
    # job's calls and is in nothing this run records: not a row, not the snapshot, not its repr.
    api_key: str | None = field(default=None, repr=False)
    # Why the provider refused that key ("invalid", "no_credit", "limit_reached"), once it has.
    # From then on no call of this job is attempted, and the worker ends the job as a pause.
    key_problem: str | None = None

    def record(self, row: dict[str, Any]) -> None:
        self.rows.append({**row, "job_id": self.job_id, "user_id": self.user_id})

    def snapshot(self) -> dict[str, Any]:
        model_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in self.rows:
            model_rows[str(row.get("model") or "unknown")].append(row)

        successful = [row for row in self.rows if row.get("status") == "success"]
        costs = [float(row["cost"]) for row in successful if row.get("cost") is not None]
        # What an upstream provider charged through the gateway, for an account that has put its own
        # upstream key into the gateway: there the gateway's own "cost" is only its fee.
        upstream = [float(row["upstream_cost"]) for row in successful if row.get("upstream_cost") is not None]
        latencies = sorted(float(row.get("latency_ms") or 0.0) for row in self.rows)

        def model_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
            model_successes = [row for row in rows if row.get("status") == "success"]
            model_costs = [
                float(row["cost"])
                for row in model_successes
                if row.get("cost") is not None
            ]
            return {
                "calls": len(rows),
                "attempts": sum(int(row.get("attempts") or 1) for row in rows),
                "failures": sum(row.get("status") != "success" for row in rows),
                "cost_usd": round(sum(model_costs), 8),
                "cost_reported_calls": len(model_costs),
                "provider_cost_usd": round(sum(
                    float(row["upstream_cost"]) for row in model_successes if row.get("upstream_cost") is not None), 8),
                "providers": sorted({str(row["serving_provider"]) for row in model_successes if row.get("serving_provider")}),
            }

        p95_index = max(0, min(len(latencies) - 1, int(len(latencies) * 0.95)))
        row_attempts = sum(int(row.get("attempts") or 1) for row in self.rows)
        observed_attempts = max(self.attempts_started, row_attempts)
        return {
            "schema_version": "openrouter_job_usage.v1",
            "job_id": self.job_id,
            "calls": len(self.rows),
            "attempts": observed_attempts,
            "max_attempts": self.max_attempts,
            "budget_exhausted": observed_attempts >= self.max_attempts,
            "retries": sum(max(0, int(row.get("attempts") or 1) - 1) for row in self.rows),
            "failures": len(self.rows) - len(successful),
            "cost_usd": round(sum(costs), 8),
            "cost_reported_calls": len(costs),
            "cost_telemetry_complete": len(costs) == len(successful),
            "provider_cost_usd": round(sum(upstream), 8),
            "key_source": "own" if self.api_key else "service",
            "key_problem": self.key_problem,
            "prompt_tokens": int(sum(float(row.get("prompt_tokens") or 0) for row in successful)),
            "completion_tokens": int(
                sum(float(row.get("completion_tokens") or 0) for row in successful)
            ),
            "retry_sleep_ms": round(
                sum(float(row.get("retry_sleep_ms") or 0.0) for row in self.rows),
                1,
            ),
            "latency_ms_total": round(sum(latencies), 1),
            "latency_ms_p95": round(latencies[p95_index], 1) if latencies else 0.0,
            "models": {
                model: model_summary(rows)
                for model, rows in sorted(model_rows.items())
            },
        }


_CURRENT_OPENROUTER_USAGE: ContextVar[OpenRouterUsageRun | None] = ContextVar(
    "current_openrouter_usage",
    default=None,
)


class OpenRouterJobBudgetExceeded(RuntimeError):
    """Raised before an HTTP attempt would exceed the per-job hard stop."""


class OpenRouterKeyProblem(OpenRouterJobBudgetExceeded):
    """The provider refused the job's own key (alpha plan M2.10). ``kind`` says why.

    A subclass of the per-job hard stop on purpose: the pipeline's callers swallow provider errors
    and carry on without that model, and the hard stop is the one error they let through.
    """

    def __init__(self, kind: str):
        super().__init__(f"the job's own model key cannot be used ({kind})")
        self.kind = kind


def job_api_key(default: str | None) -> str | None:
    """The key a model call should use: the job's own key when the job has one, else ``default``."""
    run = _CURRENT_OPENROUTER_USAGE.get()
    return run.api_key if run is not None and run.api_key else default


def key_failure_kind(status_code: int, body: Any) -> str | None:
    """Why the provider refused a key, from its answer; None when the refusal is not about the key.

    401 is a key it does not accept. 402 is no credit, except the passing shortage it reports while
    other requests settle (``in_flight_budget_exhausted``), which is waited out. 403 is the key's or
    the account's spending limit only when the answer names a limit; other 403s are about the request.
    (OpenRouter's documented errors, read 11 Nov 2026.)
    """
    error = body.get("error") if isinstance(body, dict) else None
    metadata = error.get("metadata") if isinstance(error, dict) and isinstance(error.get("metadata"), dict) else {}
    if status_code == 401:
        return "invalid"
    if status_code == 402:
        return None if metadata.get("reason") == "in_flight_budget_exhausted" else "no_credit"
    if status_code == 403 and str(metadata.get("limit_source") or "").startswith("openrouter_"):
        return "limit_reached"
    return None


def note_key_problem(kind: str) -> bool:
    """Record that the job's own key was refused. False when the job is not on its own key."""
    run = _CURRENT_OPENROUTER_USAGE.get()
    if run is None or not run.api_key:
        return False
    run.key_problem = run.key_problem or kind
    return True


def _max_attempts_per_job() -> int:
    raw = os.getenv("PREMIUM_MAX_OPENROUTER_ATTEMPTS_PER_JOB", "120").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return 120


def begin_openrouter_usage(job_id: str, user_id: str) -> tuple[Token, OpenRouterUsageRun]:
    run = OpenRouterUsageRun(
        job_id=job_id,
        user_id=user_id,
        max_attempts=_max_attempts_per_job(),
    )
    return _CURRENT_OPENROUTER_USAGE.set(run), run


def ensure_openrouter_usage(
    job_id: str,
    user_id: str,
) -> tuple[Token | None, OpenRouterUsageRun]:
    """Return the active job usage run, creating one only when missing.

    Intake and ``run_pipeline`` must share one context. Starting a nested
    run would drop attempts already reserved by the outer wrapper.
    """
    existing = _CURRENT_OPENROUTER_USAGE.get()
    if existing is not None:
        return None, existing
    token, run = begin_openrouter_usage(job_id, user_id)
    return token, run


def end_openrouter_usage(token: Token) -> None:
    _CURRENT_OPENROUTER_USAGE.reset(token)


def record_openrouter_usage(row: dict[str, Any]) -> dict[str, Any]:
    run = _CURRENT_OPENROUTER_USAGE.get()
    if run is not None:
        enriched = {**row, "job_id": run.job_id, "user_id": run.user_id}
        run.rows.append(enriched)
        return enriched
    return row


def _numeric_usage_value(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def write_openrouter_usage_row(
    *,
    model: str,
    response_payload: dict[str, Any],
    latency_ms: float,
    attempts: int = 1,
    retry_sleep_ms: float = 0.0,
    error: str | None = None,
    request_metadata: dict[str, Any] | None = None,
) -> None:
    usage = response_payload.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    row: dict[str, Any] = {
        "schema_version": "openrouter_usage.v1",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "model": model,
        "response_model": response_payload.get("model"),
        "serving_provider": response_payload.get("provider"),
        "response_id": response_payload.get("id"),
        "latency_ms": round(latency_ms, 1),
        "attempts": max(1, int(attempts)),
        "retry_sleep_ms": round(max(0.0, retry_sleep_ms), 1),
        # Some network exceptions (notably httpx.ConnectError) stringify to an
        # empty string. ``None`` means success; an empty-but-present error is
        # still a failed provider attempt.
        "status": "failure" if error is not None else "success",
        "error": error,
        "prompt_tokens": _numeric_usage_value(usage.get("prompt_tokens")),
        "completion_tokens": _numeric_usage_value(usage.get("completion_tokens")),
        "total_tokens": _numeric_usage_value(usage.get("total_tokens")),
        "cost": _numeric_usage_value(usage.get("cost")),
        "upstream_cost": _numeric_usage_value(
            (usage.get("cost_details") or {}).get("upstream_inference_cost")
            if isinstance(usage.get("cost_details"), dict) else None),
        "usage": usage,
        "request": dict(request_metadata or {}),
    }
    row = record_openrouter_usage(row)
    raw_path = os.environ.get("PREMIUM_OPENROUTER_USAGE_JSONL", "").strip()
    if not raw_path:
        return
    path = Path(raw_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")


async def reserve_openrouter_attempt() -> None:
    run = _CURRENT_OPENROUTER_USAGE.get()
    if run is None:
        return
    if run.key_problem:
        raise OpenRouterKeyProblem(run.key_problem)     # the key was refused: no further call is made
    async with run.attempt_lock:
        if run.attempts_started >= run.max_attempts:
            raise OpenRouterJobBudgetExceeded(
                f"OpenRouter per-job hard stop reached for {run.job_id}: "
                f"{run.attempts_started}/{run.max_attempts} attempts"
            )
        run.attempts_started += 1
