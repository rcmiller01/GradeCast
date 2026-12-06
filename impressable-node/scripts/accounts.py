#!/usr/bin/env python
"""The operator's tools for other people's accounts (alpha plan M1.5), on the command line.

Run it where the API runs, with the API's environment (DATABASE_URL, APP_BASE_URL):

    python scripts/accounts.py invite --label "Sam" [--days 14]   issue one sign-up code (shown once)
    python scripts/accounts.py invites                            list codes and who used them
    python scripts/accounts.py revoke INVITE_ID                   cancel an unused code
    python scripts/accounts.py list                               list accounts
    python scripts/accounts.py disable EMAIL                      switch an account off; its tokens stop at once
    python scripts/accounts.py enable EMAIL                       switch it back on
    python scripts/accounts.py link verify|reset EMAIL            print a fresh confirm or reset link to pass on by hand
    python scripts/accounts.py first-user EMAIL                   a new self-hosted copy's owner account (asks for
                                                                  the password; --password-stdin reads one line)

The same actions exist as operator-only API routes under /admin. Nothing here deletes an account:
a person deletes their own, with their password.
"""
import argparse
import getpass
import os
import sys


def _sub_for(db, email: str) -> str:
    from app.models.db_models import User

    user = db.query(User).filter(User.email == email).first()
    if user is None:
        raise SystemExit(f"no account with the email {email}")
    return user.sub


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    password = getpass.getpass("Password (8 characters or more): ")
    if getpass.getpass("The same password again: ") != password:
        raise SystemExit("The two passwords are not the same. Nothing was made.")
    return password


def _first_user(database, accounts, args) -> int:
    """A new self-hosted copy's owner account (alpha plan M3, 3.6). Prints the id, never the password."""
    password = _read_password(args.password_stdin)
    with database.get_db_session() as db:
        try:
            user = accounts.create_first_user(db, args.email, password)
            db.commit()
        except Exception as exc:
            db.rollback()
            detail = getattr(exc, "detail", None)
            raise SystemExit(detail.get("message") if isinstance(detail, dict) else str(detail or exc))
        sub, email = user.sub, user.email
    print(f"account  {email}\nid       {sub}\n\n"
          "You can sign in now. To let this account issue invite codes from the web app, add this line to\n"
          ".env and run `docker compose up -d` again:\n\n"
          f"OPERATOR_USER_IDS={sub}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    invite = commands.add_parser("invite")
    invite.add_argument("--label", default=None)
    invite.add_argument("--days", type=int, default=None)
    commands.add_parser("invites")
    commands.add_parser("revoke").add_argument("invite_id")
    commands.add_parser("list")
    commands.add_parser("disable").add_argument("email")
    commands.add_parser("enable").add_argument("email")
    link = commands.add_parser("link")
    link.add_argument("kind", choices=("verify", "reset"))
    link.add_argument("email")
    first = commands.add_parser("first-user")
    first.add_argument("email")
    first.add_argument("--password-stdin", action="store_true", help="read the password from one line of input")
    args = parser.parse_args(argv)

    from app.core import database
    from app.services import accounts

    if database._SessionLocal is None:
        if not os.getenv("DATABASE_URL"):
            raise SystemExit("DATABASE_URL is required")
        database.init_db(os.environ["DATABASE_URL"])

    if args.command == "first-user":
        return _first_user(database, accounts, args)

    with database.get_db_session() as db:
        if args.command == "invite":
            row, code = accounts.create_invite(db, "operator-cli", args.label, args.days or accounts.INVITE_DEFAULT_DAYS)
            db.commit()
            print(f"code     {code}\nfor      {row.label or '-'}\nexpires  {row.expires_at:%Y-%m-%d}\n"
                  "This code is shown once and works once.")
        elif args.command == "invites":
            for item in accounts.list_invites(db):
                print(f"{item['id']}  {item['state']:8}  {item['label'] or '-':24}  {item['used_by_email'] or ''}")
        elif args.command == "revoke":
            if not accounts.revoke_invite(db, args.invite_id):
                raise SystemExit("no invite with that id")
            db.commit()
            print("revoked")
        elif args.command == "list":
            for item in accounts.list_accounts(db):
                flags = ("on" if item["enabled"] else "OFF") + (" operator" if item["operator"] else "")
                print(f"{item['email']:40}  {item['status']:12}  {flags:12}  {item['sub']}")
        elif args.command in ("disable", "enable"):
            sub = _sub_for(db, args.email)
    if args.command in ("disable", "enable"):
        try:
            accounts.set_enabled(sub, args.command == "enable")
        except Exception as exc:          # an operator account, for one
            raise SystemExit(str(getattr(exc, "detail", exc)))
        print(f"{args.email} is now {'on' if args.command == 'enable' else 'off'}")
    elif args.command == "link":
        try:
            print(accounts.fresh_link(args.email, args.kind))
        except Exception as exc:
            raise SystemExit(str(getattr(exc, "detail", exc)))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.exit(main())
