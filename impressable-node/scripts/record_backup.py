#!/usr/bin/env python
"""The nightly backup reports one run, so the watch can tell the owner when backups stop working
(alpha plan M1.8). Called by deploy/home/backup-offsite.ps1 through the API container:

    python scripts/record_backup.py --ok --offsite --size-bytes 123456 --free-gb 512.5 --detail "20261110-0300"
    python scripts/record_backup.py --failed --detail "upload failed"

It needs DATABASE_URL. It records what it is told and nothing else.
"""
import argparse
import os
import sys


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    result = parser.add_mutually_exclusive_group(required=True)
    result.add_argument("--ok", action="store_true")
    result.add_argument("--failed", action="store_true")
    parser.add_argument("--offsite", action="store_true", help="an encrypted copy reached the off-site destination")
    parser.add_argument("--size-bytes", type=int, default=None)
    parser.add_argument("--free-gb", type=float, default=None)
    parser.add_argument("--detail", default=None)
    args = parser.parse_args(argv)

    from app.core import database
    from app.services import alpha_watch

    if database._SessionLocal is None:
        if not os.getenv("DATABASE_URL"):
            raise SystemExit("DATABASE_URL is required")
        database.init_db(os.environ["DATABASE_URL"])
    with database.get_db_session() as db:
        alpha_watch.record_backup(db, args.ok, offsite=args.offsite and args.ok, size_bytes=args.size_bytes,
                                  free_gb=args.free_gb, detail=args.detail)
        db.commit()
    print("recorded: backup " + ("ok" + (", off-site" if args.offsite else ", local only") if args.ok else "FAILED"))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.exit(main())
