#!/usr/bin/env python
"""How long testers take to finish an audit (alpha plan M2.2).

Run it where the API runs, with the API's environment (DATABASE_URL):

    python scripts/audit_times.py                 every completed audit
    python scripts/audit_times.py --user <id>     one account's audits

The time is what each tester's browser counted while they were at work on the audit: gaps of more
than half a minute between two touches count as half a minute. Audits finished before that count
existed carry no time.
"""
import argparse
import os

EDITORS = {"guided": "guided audit", "full": "full editor"}


def spell(seconds: int) -> str:
    return f"{seconds // 60} min {seconds % 60} s"


def render(summary: dict) -> str:
    lines = [f"Completed audits: {summary['completed']}, of which {summary['timed']} carry a time."]
    if not summary["timed"]:
        return "\n".join([*lines, "No completed audit carries a time yet."])
    lines.append(f"Median time: {spell(summary['median_seconds'])}. Nine in ten took {spell(summary['p90_seconds'])} or less.")
    for editor, entry in summary["by_editor"].items():
        lines.append(f"  {EDITORS.get(editor, editor)}: {entry['timed']} timed, median {spell(entry['median_seconds'])}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--user", default=None, help="only this account's audits")
    args = parser.parse_args(argv)

    from app.core import database
    from app.services.capture_audit_queue import audit_time_summary

    if database._SessionLocal is None:
        if not os.getenv("DATABASE_URL"):
            raise SystemExit("DATABASE_URL is required")
        database.init_db(os.environ["DATABASE_URL"])
    with database.get_db_session() as db:
        print(render(audit_time_summary(db, user_id=args.user)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
