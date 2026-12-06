#!/usr/bin/env python
"""First-run setup for a self-hosted GradeCast (alpha plan M3, item 3.6).

The `setup` service in docker-compose.yml runs this once on every `docker compose up`, before the API
and the ingester start:

1. it brings the database to the newest schema (`alembic upgrade head`);
2. it makes the photo store's bucket (CAPTURE_S3_BUCKET) when the bucket is missing.

Both are safe to repeat. Any failure ends it with a non-zero exit status, and the compose file starts the
API only after this finished without one, so the API never runs on a half-made database. (The API's own
start-up migration only prints a failure and carries on.)

Exit status: 0 done, 1 a step failed, 2 a setting is missing.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Callable

REQUIRED = ("DATABASE_URL", "CAPTURE_S3_BUCKET")


def migrate(database_url: str) -> None:
    from alembic import command
    from alembic.config import Config

    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "head")


def store_client():
    from app.services import s3_client

    client = s3_client._get_s3_client()
    if client is None:
        raise RuntimeError("the photo store cannot be reached: check S3_ENDPOINT_URL and the store keys")
    return client


def ensure_bucket(client, bucket: str) -> str:
    """'present' or 'created'. Only a "not found" answer makes a bucket: a refusal (wrong keys) or any
    other error is raised, since making a bucket would hide it."""
    from app.services.capture_object_store import _says_not_found

    try:
        client.head_bucket(Bucket=bucket)
        return "present"
    except Exception as exc:  # botocore's ClientError, read through the store's own helper
        if not _says_not_found(exc):
            raise
    client.create_bucket(Bucket=bucket)
    return "created"


def ensure_bucket_when_store_answers(client, bucket: str, *, wait: Callable[[float], None] = time.sleep,
                                     tries: int = 30, pause: float = 2.0) -> str:
    """Compose starts setup once the store's container runs, which can be before the store answers:
    try again on a connection error, for about a minute."""
    from botocore.exceptions import ConnectionError as StoreConnectionError

    for attempt in range(1, tries + 1):
        try:
            return ensure_bucket(client, bucket)
        except StoreConnectionError:
            if attempt == tries:
                raise RuntimeError(f"the photo store did not answer after {tries} tries: check S3_ENDPOINT_URL "
                                   "and that the store service is running")
            wait(pause)
    raise AssertionError("unreachable")


def main(argv=None, *, client=None, migrate: Callable[[str], None] = migrate,
         wait: Callable[[float], None] = time.sleep) -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    missing = [name for name in REQUIRED if not os.getenv(name)]
    if missing:
        print(f"setup: missing settings: {', '.join(missing)}", file=sys.stderr)
        return 2
    try:
        migrate(os.environ["DATABASE_URL"])
        print("setup: the database is at the newest schema")
        bucket = os.environ["CAPTURE_S3_BUCKET"]
        state = ensure_bucket_when_store_answers(client if client is not None else store_client(), bucket, wait=wait)
        print(f"setup: the photo store's bucket {bucket} is {state}")
    except Exception as exc:
        print(f"setup failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
