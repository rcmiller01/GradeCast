#!/usr/bin/env python3
"""Apply a validated identity-only backfill; never touches grades or images."""

import argparse
import json
import os
import sys
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, func
from sqlalchemy.orm import Session

from app.models.db_models import CaptureSubmission, User
from app.models.premium import (
    ComicIssueIdentity,
    CoverIdentityEvidence,
    IdentityMatchVerdict,
    MetadataFieldEdit,
)


def validate_snapshot(value: dict) -> dict:
    if value.get("schema_version") != "capture_identity_v1" or value.get("status") != "identified":
        raise ValueError("identity snapshot must be an identified v1 projection")
    identity = ComicIssueIdentity.model_validate(value.get("identity"))
    if not identity.series_name or not identity.issue_number:
        raise ValueError("identity snapshot requires series and issue")
    if identity.verification_state == "gcd_confirmed" and identity.gcd_issue_id is None:
        raise ValueError("GCD-confirmed identity requires a GCD issue id")
    evidence = value.get("cover_identity_evidence")
    if evidence is not None:
        CoverIdentityEvidence.model_validate(evidence)
    verdict = value.get("identity_match_verdict")
    if verdict is not None:
        IdentityMatchVerdict.model_validate(verdict)
    for item in value.get("metadata_edits") or []:
        MetadataFieldEdit.model_validate(item)
    return value


def apply_snapshots(db: Session, *, user_id: str, payload: dict, apply: bool) -> dict:
    if payload.get("schema_version") != "capture_identity_backfill_v1":
        raise ValueError("unrecognized backfill payload")
    rows = payload.get("rows")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise ValueError("backfill payload must contain 1 to 100 rows")
    ids = [str(UUID(str(row.get("submission_id")))) for row in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate submission id")
    validated = {sid: validate_snapshot(row["identity_snapshot"]) for sid, row in zip(ids, rows)}
    submissions = db.query(CaptureSubmission).filter(
        CaptureSubmission.user_id == user_id,
        CaptureSubmission.id.in_(ids),
    ).with_for_update().all()
    if {item.id for item in submissions} != set(ids):
        raise ValueError("backfill contains a missing or foreign submission")

    changed = skipped = 0
    for submission in submissions:
        snapshot = validated[submission.id]
        current = dict(submission.identity_snapshot or {})
        if current.get("status") == "identified":
            if current.get("identity") != snapshot.get("identity"):
                raise ValueError("refusing to replace an existing identified snapshot")
            skipped += 1
            continue
        submission.identity_snapshot = snapshot
        changed += 1
    if apply:
        db.commit()
    else:
        db.rollback()
    return {
        "rows": len(rows),
        "changed": changed,
        "skipped_identical": skipped,
        "applied": apply,
        "detector_runs": 0,
        "grade_runs": 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-email", required=True)
    parser.add_argument("--input", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        payload = json.loads(Path(args.input).read_text())
        engine = create_engine(os.environ["DATABASE_URL"])
        try:
            with Session(engine) as db:
                user = db.query(User).filter(func.lower(User.email) == args.owner_email.lower()).one()
                result = apply_snapshots(db, user_id=user.sub, payload=payload, apply=args.apply)
        finally:
            engine.dispose()
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except Exception:
        print("Identity snapshot apply failed; no partial commit was made.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
