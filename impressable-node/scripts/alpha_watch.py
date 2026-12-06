#!/usr/bin/env python
"""Run the watch (alpha plan M1.8): check the service and alert the owner's phone when something is wrong.

    python scripts/alpha_watch.py --once              one check, print what was found
    python scripts/alpha_watch.py --loop [--every 300]  check every 300 seconds, for ever

It needs the API's environment (DATABASE_URL, REDIS_URL) and, to send anything, NTFY_TOPIC.
What it checks and the settings are in app/services/alpha_watch.py.
"""
import argparse
import os
import sys
import time


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--loop", action="store_true")
    parser.add_argument("--every", type=int, default=300, help="seconds between checks with --loop")
    args = parser.parse_args(argv)

    from app.core import database
    from app.services import alpha_watch

    if database._SessionLocal is None:
        if not os.getenv("DATABASE_URL"):
            raise SystemExit("DATABASE_URL is required")
        database.init_db(os.environ["DATABASE_URL"])
    if not os.getenv("NTFY_TOPIC"):
        print("NTFY_TOPIC is not set: findings are recorded and printed, but no alert is sent.", flush=True)
    while True:
        try:
            found = alpha_watch.run_once(database._SessionLocal)
            print("checked: " + ("nothing needs attention" if not found else "; ".join(f.title for f in found)), flush=True)
        except Exception as exc:      # a failed check must not end the loop; the next one may work
            print(f"check failed: {type(exc).__name__}", flush=True)
            if args.once:
                return 1
        if args.once:
            return 0
        time.sleep(max(30, args.every))


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.exit(main())
