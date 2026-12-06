#!/usr/bin/env python3
"""Verify the full capture migration chain on one disposable pgvector database.

This is deliberately a verification utility, not an operational migration
command.  It accepts only the loopback database and synthetic name created by
the accompanying isolated-container procedure.  The capture exercise uses
generated JPEG bytes and replaces the post-commit dispatch seam, so it cannot
contact Redis, object storage, providers, or production data.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi import UploadFile
from PIL import Image
from sqlalchemy.orm import sessionmaker


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_DATABASE = "cg_chain_synthetic"
EXPECTED_REVISION = "019_capture_durable_execution"
EXPECTED_CONTAINER_NAME = "cg-pgvector-chain-20260902-a91e6c"
EXPECTED_IMAGE = (
    "sha256:cf134a767f474095eeba57e0117be8e568e011a63f33fbf252f14c9b760f8e6f"
)
V1_CAPTURE_JOB_COLUMNS = {
    "execution_protocol",
    "execution_state",
    "execution_generation",
    "execution_claim_token",
    "execution_worker_id",
    "execution_claimed_at",
    "execution_lease_expires_at",
    "durable_result_state",
    "durable_result_generation",
    "durable_result_object_key",
    "durable_result_sha256",
    "durable_result_byte_size",
    "durable_result_schema_version",
    "durable_result_recorded_at",
    "terminal_failure_generation",
    "terminal_failure_at",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database-url",
        required=True,
        help="Explicit synthetic PostgreSQL URL; environment defaults are refused.",
    )
    parser.add_argument(
        "--synthetic-confirmation",
        action="store_true",
        help="Acknowledge that this empty disposable database will be migrated.",
    )
    parser.add_argument(
        "--owned-container-id",
        required=True,
        help="Full 64-character ID of the one disposable pgvector container.",
    )
    return parser.parse_args()


def inspect_owned_container(container_id: str) -> int:
    """Read and validate the exact disposable Docker target before any DB I/O."""
    if not re.fullmatch(r"[0-9a-f]{64}", container_id):
        raise SystemExit("a full lowercase 64-character owned container ID is required")
    result = subprocess.run(
        ["docker", "inspect", container_id],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )
    if result.returncode != 0:
        raise SystemExit("owned container inspection failed")
    try:
        records = json.loads(result.stdout)
        record = records[0]
    except (IndexError, TypeError, json.JSONDecodeError) as error:
        raise SystemExit("owned container inspection was not a single Docker record") from error
    if (
        record.get("Id") != container_id
        or record.get("Name") != f"/{EXPECTED_CONTAINER_NAME}"
        or record.get("Image") != EXPECTED_IMAGE
        or not record.get("State", {}).get("Running")
        or record.get("Mounts") != []
        or record.get("HostConfig", {}).get("Tmpfs", {}).get("/var/lib/postgresql/data")
        != "rw,size=512m"
    ):
        raise SystemExit("container does not match the approved disposable pgvector contract")
    bindings = record.get("NetworkSettings", {}).get("Ports", {}).get("5432/tcp")
    if not isinstance(bindings, list) or len(bindings) != 1:
        raise SystemExit("container does not expose exactly one PostgreSQL binding")
    binding = bindings[0]
    if binding.get("HostIp") != "127.0.0.1" or not str(binding.get("HostPort", "")).isdigit():
        raise SystemExit("container PostgreSQL binding is not a loopback ephemeral port")
    return int(binding["HostPort"])


def validate_synthetic_url(database_url: str, confirmed: bool, expected_port: int) -> None:
    """Reject URLs that differ from the inspected disposable container mapping."""
    parsed = urlparse(database_url)
    if not confirmed:
        raise SystemExit("--synthetic-confirmation is required")
    if parsed.scheme not in {"postgresql", "postgres"}:
        raise SystemExit("only a PostgreSQL URL is accepted")
    try:
        port = parsed.port
    except ValueError as error:
        raise SystemExit("database URL has an invalid port") from error
    if (
        parsed.hostname != "127.0.0.1"
        or parsed.username != "postgres"
        or parsed.password is not None
        or port != expected_port
        or parsed.query
        or parsed.params
        or parsed.fragment
    ):
        raise SystemExit("database URL does not exactly match the inspected disposable mapping")
    if parsed.path.lstrip("/") != EXPECTED_DATABASE:
        raise SystemExit(f"only database {EXPECTED_DATABASE!r} is accepted")


@contextmanager
def temporary_environment(**updates: str | None):
    original = {key: os.environ.get(key) for key in updates}
    try:
        for key, value in updates.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for key, value in original.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def make_upload(color: tuple[int, int, int]) -> UploadFile:
    payload = io.BytesIO()
    # Match the intake service's accepted synthetic-test dimensions.
    Image.new("RGB", (900, 1200), color).save(payload, format="JPEG", quality=80)
    return UploadFile(filename="synthetic.jpg", file=io.BytesIO(payload.getvalue()))


def run_full_migration(database_url: str) -> None:
    """Run Alembic only while its environment authority has this exact URL."""
    # migrations/env.py intentionally treats the environment as the
    # authority.  Keep the override process-local and assert it before
    # invoking Alembic so this utility cannot silently use that module's
    # development fallback URL.
    with temporary_environment(DATABASE_URL=database_url):
        if os.environ.get("DATABASE_URL") != database_url:
            raise AssertionError("Alembic target URL was not installed")
        config = Config(str(ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(ROOT / "migrations"))
        config.set_main_option("sqlalchemy.url", database_url)
        command.upgrade(config, "head")


async def exercise_default_off_capture(session: sa.orm.Session) -> dict[str, object]:
    """Exercise real intake writes while preventing its external dispatch seam."""
    from app.models.capture import CaptureSubmissionCreate
    from app.models.db_models import CaptureJob
    from app.services import capture_intake
    from app.services.capture_execution import protocol_for_new_capture_job
    from app.services.capture_object_store import LocalCaptureObjectStore

    with temporary_environment(
        CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED=None,
        CAPTURE_MIN_FREE_BYTES="0",
    ):
        assert protocol_for_new_capture_job() == ("legacy_v0", "legacy", 0, "absent")
        with tempfile.TemporaryDirectory(prefix="cg-pgvector-chain-") as directory:
            store = LocalCaptureObjectStore(Path(directory) / "object-store")
            with patch.object(capture_intake, "_dispatch_committed_capture_job", return_value=None):
                created = capture_intake.create_submission(
                    session,
                    "synthetic-user",
                    CaptureSubmissionCreate(client_submission_id="pgvector-chain-fixture"),
                )
                await capture_intake.archive_slot(
                    session,
                    store,
                    "synthetic-user",
                    created.submission_id,
                    "front_flat",
                    "synthetic-front",
                    make_upload((20, 40, 60)),
                    {},
                    None,
                )
                await capture_intake.archive_slot(
                    session,
                    store,
                    "synthetic-user",
                    created.submission_id,
                    "back_flat",
                    "synthetic-back",
                    make_upload((60, 40, 20)),
                    {},
                    None,
                )
                completed = capture_intake.complete_submission(
                    session, store, "synthetic-user", created.submission_id
                )
                job = session.get(CaptureJob, completed.job_id)
                assert job is not None
                assert (job.execution_protocol, job.execution_state) == ("legacy_v0", "legacy")
                assert (job.execution_generation, job.durable_result_state) == (0, "absent")
                manifest = store.read(job.manifest_object_key)
                assert hashlib.sha256(manifest).hexdigest() == completed.manifest_sha256
                return {
                    "job_id": job.id,
                    "submission_state": completed.state,
                    "execution_protocol": job.execution_protocol,
                    "execution_state": job.execution_state,
                    "execution_generation": job.execution_generation,
                    "durable_result_state": job.durable_result_state,
                }


def main() -> None:
    args = parse_args()
    inspected_port = inspect_owned_container(args.owned_container_id)
    validate_synthetic_url(
        args.database_url,
        args.synthetic_confirmation,
        expected_port=inspected_port,
    )
    engine = sa.create_engine(args.database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            public_tables = [
                row[0]
                for row in connection.execute(
                    sa.text(
                        "SELECT tablename FROM pg_tables "
                        "WHERE schemaname = 'public' ORDER BY tablename"
                    )
                ).all()
            ]
            if public_tables:
                raise SystemExit(
                    "refusing a non-empty database; public tables found: "
                    + ", ".join(public_tables)
                )

        run_full_migration(args.database_url)

        with engine.connect() as connection:
            revision = connection.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one()
            extension = connection.execute(
                sa.text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            ).scalar_one()
        if revision != EXPECTED_REVISION:
            raise AssertionError(f"expected {EXPECTED_REVISION}, got {revision}")
        columns = {column["name"] for column in sa.inspect(engine).get_columns("capture_jobs")}
        missing = sorted(V1_CAPTURE_JOB_COLUMNS - columns)
        if missing:
            raise AssertionError(f"capture_jobs missing v1 columns: {missing}")
        indexes = {index["name"] for index in sa.inspect(engine).get_indexes("capture_jobs")}
        if "ix_capture_jobs_execution_claim" not in indexes:
            raise AssertionError("capture_jobs lacks ix_capture_jobs_execution_claim")

        session = sessionmaker(bind=engine)()
        try:
            capture_evidence = asyncio.run(exercise_default_off_capture(session))
        finally:
            session.close()
        print(
            json.dumps(
                {
                    "alembic_revision": revision,
                    "pgvector_extension_version": extension,
                    "capture_job_column_count": len(columns),
                    "v1_claim_index_present": True,
                    "default_off_capture": capture_evidence,
                },
                sort_keys=True,
            )
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
