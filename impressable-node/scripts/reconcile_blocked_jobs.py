"""Admin CLI: reconcile blocked premium jobs into the collection store.

wo20260917A item 3 (blocked-state reconciliation).

The PWA marks locally-queued premium jobs as "Blocked" when finalize never
reached a terminal backend state. This script walks recent jobs in the job
store and reconciles each one:

- If a final result exists and is grade-eligible (``grading_status == 'final'``),
  the job is treated as finalized: status is stamped FINAL_COMPLETE and the
  idempotent collection auto-save runs (``sync_finalized_grade_to_collection``).
- Failed jobs without a usable result are retained for inspection. Active jobs
  and audit-only jobs are never reconciled or retired by this script.

Usage (from impressable-node/):
    python scripts/reconcile_blocked_jobs.py            # apply
    python scripts/reconcile_blocked_jobs.py --dry-run  # report only
    python scripts/reconcile_blocked_jobs.py --limit 200
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.api.routes_premium_jobs import (  # noqa: E402
    _is_grade_eligible_final_result,
    sync_finalized_grade_to_collection,
)
from app.services import job_store, s3_client  # noqa: E402


def _is_blocked(job: dict) -> bool:
    """Only failed jobs are candidates; pending/running work is still live."""
    return (str(job.get("retired", "")).lower() not in {"1", "true"}
            and job.get("status_final") == job_store.FinalStatus.FINAL_FAILED
            and job.get("job_mode") != "audit_single"
            and job.get("pipeline_action") != "auditing")


def _load_final_result(job: dict):
    return s3_client.load_result(job.get("user_id") or "anonymous", job["job_id"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=200, help="max jobs to scan")
    parser.add_argument("--dry-run", action="store_true", help="report without writing")
    args = parser.parse_args()

    jobs = job_store.list_recent_jobs(limit=args.limit)
    report = {
        "scanned": len(jobs),
        "resynced": 0,
        "retired": 0,
        "skipped": 0,
        "actions": [],
    }

    for job in jobs:
        job_id = job.get("job_id")
        if not job_id or not _is_blocked(job):
            report["skipped"] += 1
            continue

        try:
            result = _load_final_result(job)
        except Exception:
            report["skipped"] += 1
            report["actions"].append({"job_id": job_id, "action": "storage_unavailable"})
            continue
        if result is not None and _is_grade_eligible_final_result(result):
            # Re-run finalize completion then the idempotent collection sync.
            if job.get("status_final") != job_store.FinalStatus.FINAL_COMPLETE:
                if not args.dry_run:
                    job_store.update_job(
                        job_id,
                        status_final=job_store.FinalStatus.FINAL_COMPLETE,
                    )
            item_id = (
                None if args.dry_run else sync_finalized_grade_to_collection(job_id)
            )
            if item_id is None and not args.dry_run:
                # Keep it retryable if the collection database is unavailable.
                job_store.update_job(job_id, status_final=job_store.FinalStatus.FINAL_FAILED)
                report["skipped"] += 1
                report["actions"].append({"job_id": job_id, "action": "sync_failed"})
                continue
            report["resynced"] += 1
            report["actions"].append(
                {
                    "job_id": job_id,
                    "action": "resynced",
                    "collection_item_id": item_id,
                }
            )
        else:
            # Missing results may reflect an unavailable store. Preserve the
            # failed job for inspection; this CLI cannot prove safe retirement.
            report["skipped"] += 1
            report["actions"].append({"job_id": job_id, "action": "no_final_grade"})

    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
