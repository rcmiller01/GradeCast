#!/usr/bin/env python
"""The stop switch on the command line (alpha plan M1.8).

Run it where the API runs, with the API's environment (DATABASE_URL):

    python scripts/intake.py status                    is grading open for testers?
    python scripts/intake.py pause --reason "why"      stop new grading jobs for testers, now
    python scripts/intake.py resume                    open it again

It stops ordinary accounts only; operator accounts keep working. Photos already uploaded stay saved.
The same switch is at GET /admin/intake and POST /admin/intake/pause and /resume.
"""
import argparse
import os
import sys


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    commands.add_parser("pause").add_argument("--reason", default=None)
    commands.add_parser("resume")
    args = parser.parse_args(argv)

    from app.core import database
    from app.services import intake_switch

    if database._SessionLocal is None:
        if not os.getenv("DATABASE_URL"):
            raise SystemExit("DATABASE_URL is required")
        database.init_db(os.environ["DATABASE_URL"])
    with database.get_db_session() as db:
        if args.command != "status":
            intake_switch.set_paused(db, args.command == "pause", getattr(args, "reason", None), "operator-cli")
            db.commit()
        state = intake_switch.status(db)
    if state["paused"]:
        print(f"PAUSED for testers since {state['changed_at']}" + (f": {state['reason']}" if state["reason"] else ""))
    else:
        print("open: testers can start grading jobs")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.exit(main())
