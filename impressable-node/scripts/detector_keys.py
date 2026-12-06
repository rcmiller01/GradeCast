#!/usr/bin/env python
"""Subscription keys for the detection service (alpha plan M3, item 3.4; decision D7).

Run it where the detection service runs, with its DETECTOR_KEYS_FILE:

    python scripts/detector_keys.py issue --label "Sam" [--monthly-images 300]   a new key, shown once
    python scripts/detector_keys.py list                                          keys, their allowances, on or off
    python scripts/detector_keys.py revoke KEY_ID                                 switch a key off at once
    python scripts/detector_keys.py limit KEY_ID 300|none                         change a key's monthly allowance

Only a key's SHA-256 is stored; a lost key cannot be shown again, only replaced. The service reads the
file on every call, so a change takes effect at once.
"""
import argparse
import os
import sys


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    issue = commands.add_parser("issue")
    issue.add_argument("--label", required=True)
    issue.add_argument("--monthly-images", type=int, default=None)
    commands.add_parser("list")
    commands.add_parser("revoke").add_argument("key_id")
    limit = commands.add_parser("limit")
    limit.add_argument("key_id")
    limit.add_argument("monthly_images")
    args = parser.parse_args(argv)

    from app.services.detector_service import KeyStore

    path = os.getenv("DETECTOR_KEYS_FILE", "").strip()
    if not path:
        raise SystemExit("DETECTOR_KEYS_FILE is required")
    keys = KeyStore(path)
    if args.command == "issue":
        key = keys.issue(args.label, args.monthly_images)
        allowance = args.monthly_images if args.monthly_images is not None else "no limit"
        print(f"key       {key}\nfor       {args.label}\nallowance {allowance} photos a month\n"
              "This key is shown once. Give it to its owner; it goes in their PREMIUM_REMOTE_DETECTOR_KEY.")
    elif args.command == "list":
        for item in keys.list():
            allowance = item.get("monthly_images")
            print(f"{item['id']}  {'on ' if item.get('enabled') else 'OFF'}  "
                  f"{(str(allowance) if allowance is not None else 'no limit'):>9}  {item.get('created', '')}  {item.get('label', '')}")
    elif args.command == "revoke":
        if not keys.revoke(args.key_id):
            raise SystemExit("no single key with that id")
        print("revoked")
    elif args.command == "limit":
        value = None if args.monthly_images.lower() == "none" else int(args.monthly_images)
        if not keys.set_limit(args.key_id, value):
            raise SystemExit("no single key with that id")
        print(f"allowance now {value if value is not None else 'no limit'}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.exit(main())
