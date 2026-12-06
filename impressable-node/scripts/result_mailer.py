#!/usr/bin/env python
"""Send the "your comic is ready" emails (alpha plan M2.3).

    python scripts/result_mailer.py --loop [--every 20]   look for finished books every 20 seconds, for ever
    python scripts/result_mailer.py --once                one pass, print what was done
    python scripts/result_mailer.py --status              what became of the last week's emails; sends nothing

It needs the API's environment: DATABASE_URL, the mail settings (EMAIL_BACKEND and its credentials,
EMAIL_FROM_ADDRESS) and APP_BASE_URL. With RESULT_EMAIL_ENABLED not "true" it sends nothing and says
so. Switched on without what it needs, it says what is missing and exits with 2, so a container
keeps restarting until that is fixed. What it sends and when is in app/services/result_email.py.
What this script prints carries counts, never an email address. When the mail service refuses a
message, the mail code's own error line can name the recipient; that stays in this container's log.
"""
import argparse
import os
import sys
import time


def render(status: dict) -> str:
    if not status["enabled"]:
        head = "Result emails are off (RESULT_EMAIL_ENABLED is not true)."
    elif status["problem"]:
        head = f"Result emails are switched on but cannot work: {status['problem']}."
    else:
        head = "Result emails are on."
    lines = [head, f"Last {status['days']} days:"]
    if not status["rows"]:
        lines.append("  none")
    for row in status["rows"]:
        why = f"  ({row['reason']})" if row["reason"] else ""
        lines.append(f"  {row['kind']:<7}{row['state']:<9}{row['count']:>5}{why}")
    lines.append(f"Finished books still without an email after 15 minutes: {status['overdue']}")
    lines.append(f"Given up after three tries in the last 24 hours: {status['gave_up_24h']}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--loop", action="store_true")
    mode.add_argument("--status", action="store_true")
    parser.add_argument("--every", type=int, default=20, help="seconds between passes with --loop")
    args = parser.parse_args(argv)

    from app.core import database
    from app.services import result_email

    if database._SessionLocal is None:
        if not os.getenv("DATABASE_URL"):
            raise SystemExit("DATABASE_URL is required")
        database.init_db(os.environ["DATABASE_URL"])
    if args.status:
        with database._SessionLocal() as db:
            print(render(result_email.status(db)), flush=True)
        return 0
    if not result_email.enabled():
        print("Result emails are off (RESULT_EMAIL_ENABLED is not true). Nothing is sent.", flush=True)
        if args.once:
            return 0
        while True:                 # stay up and quiet: off is the owner's choice, not a fault
            time.sleep(3600)
    problem = result_email.config_problem()
    if problem:
        print(f"Result emails are switched on but cannot work: {problem}.", flush=True)
        return 2
    print("Result emails are on.", flush=True)
    while True:
        try:
            counts = result_email.run_once(database._SessionLocal)
            if args.once or any(counts.values()):
                print(f"sent {counts['sent']}, failed {counts['failed']}, skipped {counts['skipped']}", flush=True)
        except Exception as exc:      # a failed pass must not end the loop; the next one may work
            print(f"pass failed: {type(exc).__name__}", flush=True)
            if args.once:
                return 1
        if args.once:
            return 0
        time.sleep(max(5, args.every))


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.exit(main())
