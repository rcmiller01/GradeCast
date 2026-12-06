#!/usr/bin/env python3
"""Backfill audit-queue identity without rerunning grading or detectors."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, func
from sqlalchemy.orm import Session

from app.models.db_models import User
from app.services.capture_identity_backfill import backfill_capture_identities
from app.services.capture_object_store import get_capture_object_store


async def run(args) -> dict:
    engine = create_engine(os.environ["DATABASE_URL"])
    try:
        with Session(engine) as db:
            user = db.query(User).filter(func.lower(User.email) == args.owner_email.lower()).one()
            return await backfill_capture_identities(
                db,
                get_capture_object_store(),
                user_id=user.sub,
                apply=args.apply,
                run_ocr=args.run_ocr,
                limit=args.limit,
                submission_id=args.submission_id,
            )
    finally:
        engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-email", required=True)
    parser.add_argument("--submission-id")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--run-ocr", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(asyncio.run(run(args)), indent=2, sort_keys=True))
        return 0
    except (KeyError, ValueError):
        print("Identity backfill configuration or scope is invalid.", file=sys.stderr)
        return 1
    except Exception:
        print("Identity backfill failed; inspect private service logs.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
