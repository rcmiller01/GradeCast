#!/usr/bin/env python3
"""Hydrate missing publisher/year on one completed premium job from GCD."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import get_db_session
from app.models.db_models import PremiumGradeRecord
from app.services import job_store, s3_client
from app.services.reference_catalog import ReferenceCatalogService


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    job = job_store.get_job(args.job_id)
    if not job:
        raise SystemExit(f"Job not found: {args.job_id}")
    if str(job.get("user_id") or "") != args.user_id:
        raise SystemExit("Job owner does not match --user-id")
    if str(job.get("status_final") or "") != job_store.FinalStatus.FINAL_COMPLETE:
        raise SystemExit("Only FINAL_COMPLETE jobs can be backfilled")

    result = s3_client.load_result(args.user_id, args.job_id)
    identity = dict(result.get("identity") or {})
    title = str(identity.get("series_name") or result.get("comic_title") or "").strip()
    issue = str(identity.get("issue_number") or result.get("issue_number") or "").strip()
    match = ReferenceCatalogService().confirm_identity(
        title=title,
        issue_number=issue,
        publisher=str(identity.get("publisher") or ""),
        year=int(identity.get("year") or 0),
    )
    if not match.confirmed:
        raise SystemExit(f"GCD did not confirm identity: {match.verification_state}")
    existing_issue_id = identity.get("gcd_issue_id")
    if existing_issue_id is not None and int(existing_issue_id) != int(match.gcd_issue_id or 0):
        raise SystemExit(
            f"GCD issue mismatch: result={existing_issue_id} lookup={match.gcd_issue_id}"
        )

    updates: dict[str, object] = {}
    if not identity.get("publisher") and match.gcd_publisher:
        updates["publisher"] = match.gcd_publisher
    if not identity.get("year") and match.gcd_year:
        updates["year"] = int(match.gcd_year)
    identity.update(updates)
    result["identity"] = identity

    canonical_filenames = [
        str(view.get("canonical_filename") or "")
        for view in result.get("views") or []
        if isinstance(view, dict)
    ]
    summary = {
        "job_id": args.job_id,
        "gcd_issue_id": match.gcd_issue_id,
        "publisher": identity.get("publisher"),
        "year": identity.get("year"),
        "updates": updates,
        "canonical_filenames": canonical_filenames,
        "applied": bool(args.apply),
    }

    if args.apply and updates:
        s3_client.save_result(args.user_id, args.job_id, result)
        grade_record_id = str(job.get("grade_record_id") or result.get("grade_record_id") or "")
        if grade_record_id:
            with get_db_session() as db:
                record = (
                    db.query(PremiumGradeRecord)
                    .filter(
                        PremiumGradeRecord.id == grade_record_id,
                        PremiumGradeRecord.user_id == args.user_id,
                    )
                    .one()
                )
                record.grade_result = {**result, "job_id": args.job_id}

    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
