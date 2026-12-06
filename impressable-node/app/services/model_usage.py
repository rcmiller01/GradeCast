"""What a job's model calls cost, and which models and providers ran (alpha plan M2.10).

The worker records every provider call and puts a summary in the result
(``telemetry_snapshot.openrouter_usage``, ``app/harness/usage_context.py``). When the result arrives
the ingester keeps a short form of it on the job (``capture_jobs.model_usage``), so the owner can see
what each book cost without the result file being read again.

A money figure is shown only for a job that ran on its owner's own key. A job on GradeCast's key cost
its owner nothing, and what it cost us is not theirs to see.

Whose key a job ran on is what the worker says (``key_source``), not only how the job was admitted.
A worker older than this release ignores the manifest's marker and grades on the service key; such a
job is reported as GradeCast's, and an error names it so the operator can see the worker is behind.

``cost_usd`` adds what the provider gateway charged (``cost_usd``) and what an upstream provider
charged through it (``provider_cost_usd``), which is where the money goes for an account that has put
its own upstream key into the gateway.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping, Optional

logger = logging.getLogger(__name__)

YOU, GRADECAST = "you", "gradecast"


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def summarize(telemetry: Optional[Mapping[str, Any]], billing_mode: Optional[str],
              job_id: Optional[str] = None) -> Optional[dict]:
    """The short form kept on the job, or None when the result carries no usage at all."""
    usage = telemetry.get("openrouter_usage") if isinstance(telemetry, Mapping) else None
    if not isinstance(usage, Mapping):
        return None
    models = []
    for name, row in (usage.get("models") or {}).items():
        if not isinstance(row, Mapping):
            continue
        entry = {"model": str(name), "providers": [str(p) for p in (row.get("providers") or [])],
                 "calls": int(_number(row.get("calls")))}
        models.append((entry, _number(row.get("cost_usd")) + _number(row.get("provider_cost_usd"))))
    models.sort(key=lambda pair: (-pair[0]["calls"], pair[0]["model"]))
    admitted_on_own = billing_mode == "own_key"
    own = admitted_on_own and usage.get("key_source") == "own"
    if admitted_on_own and not own:
        logger.error("capture job %s was admitted on its owner's model key but the worker ran it on the service key; "
                     "the GPU worker is older than the own-key release", job_id or "?")
    summary: dict = {"paid_by": YOU if own else GRADECAST}
    if own:
        summary["cost_usd"] = round(_number(usage.get("cost_usd")) + _number(usage.get("provider_cost_usd")), 4)
        summary["cost_complete"] = bool(usage.get("cost_telemetry_complete"))
    summary["calls"] = int(_number(usage.get("calls")))
    summary["models"] = [{**entry, "cost_usd": round(cost, 4)} if own else entry for entry, cost in models]
    return summary
