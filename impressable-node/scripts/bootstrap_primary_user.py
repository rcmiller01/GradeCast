#!/usr/bin/env python
"""Interactively create or confirm the closed-beta primary account."""

from __future__ import annotations

import argparse
import getpass
import os
import re
import sys
from pathlib import Path
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.database import get_db_session, init_db  # noqa: E402
from app.models.db_models import User  # noqa: E402
from app.services.local_auth_service import hash_password  # noqa: E402


def _password() -> str:
    first = getpass.getpass("Primary account password: ")
    second = getpass.getpass("Confirm password: ")
    if first != second:
        raise SystemExit("Passwords do not match")
    if (
        len(first) < 12
        or not re.search(r"[a-z]", first)
        or not re.search(r"[A-Z]", first)
        or not re.search(r"[0-9]", first)
        or not re.search(r"[^A-Za-z0-9]", first)
    ):
        raise SystemExit(
            "Password must be at least 12 characters with upper, lower, number, and symbol"
        )
    return first


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--email", required=True)
    parser.add_argument("--username", default="primary")
    args = parser.parse_args()

    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise SystemExit("DATABASE_URL is required")
    init_db(database_url)
    password_hash = hash_password(_password())

    with get_db_session() as db:
        user = db.query(User).filter(User.email == args.email.lower()).first()
        if user is None:
            user = User(
                id=str(uuid4()),
                sub=str(uuid4()),
                email=args.email.lower(),
                username=args.username,
                password_hash=password_hash,
                email_verified=True,
                enabled=True,
                account_status="CONFIRMED",
                token_version=0,
            )
            db.add(user)
            action = "created"
        else:
            user.password_hash = password_hash
            user.email_verified = True
            user.enabled = True
            user.account_status = "CONFIRMED"
            user.token_version = int(user.token_version or 0) + 1
            action = "updated"
        db.flush()
        print(f"Primary account {action}: sub={user.sub}")


if __name__ == "__main__":
    main()
