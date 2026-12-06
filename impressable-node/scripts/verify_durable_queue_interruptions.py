#!/usr/bin/env python3
"""Exercise v1 capture holds across a real child/Redis interruption.

This is an explicit synthetic verifier, never a worker or migration rollout
tool.  It accepts only the two named, inspected disposable containers and
uses generated JSON payloads with an in-process fake finalization seam.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlparse
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
PG_NAME = "cg-durable-interrupt-pg-20260902-4f82"
REDIS_NAME = "cg-durable-interrupt-redis-20260902-4f82"
PG_IMAGE = "sha256:cf134a767f474095eeba57e0117be8e568e011a63f33fbf252f14c9b760f8e6f"
REDIS_IMAGE = "sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99"
DATABASE_NAME = "cg_durable_interrupt_synthetic"
V1 = "capture_execution_v1"
CHILD_ENV_NAMES = {
    "PATH", "PYTHONPATH", "HOME", "DATABASE_URL", "REDIS_URL",
    "JOB_QUEUE_MODE", "JOB_QUEUE_REDIS_REQUIRED",
    "CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED",
    "CAPTURE_JOB_RECLAIM_IDLE_MS", "CAPTURE_STORE_BACKEND",
    "CAPTURE_ARCHIVE_DIR", "CAPTURE_MIN_FREE_BYTES", "CAPTURE_WORKER_NAME",
    "PYTHONDONTWRITEBYTECODE",
}
# CPython may add this locale-only variable while starting a scrubbed process.
# It carries no endpoint, credential, or application configuration.
SYSTEM_RUNTIME_ENV_NAMES = {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}


class GuardEvidence:
    def __init__(self) -> None:
        self.denied_transport_attempts = 0
        self.denied_subprocess_attempts = 0

    def receipt_fields(self) -> dict[str, int]:
        return {
            "denied_transport_attempts": self.denied_transport_attempts,
            "denied_subprocess_attempts": self.denied_subprocess_attempts,
        }


def _port(record: dict[str, Any], container_port: str) -> int:
    bindings = record.get("NetworkSettings", {}).get("Ports", {}).get(container_port)
    if not isinstance(bindings, list) or len(bindings) != 1:
        raise SystemExit(f"container does not expose one {container_port} binding")
    binding = bindings[0]
    if binding.get("HostIp") != "127.0.0.1" or not str(binding.get("HostPort", "")).isdigit():
        raise SystemExit("container binding is not a loopback ephemeral port")
    return int(binding["HostPort"])


def inspect_owned(
    container_id: str, *, name: str, image: str, tmpfs: str, tmpfs_value: str, port: str
) -> int:
    if not re.fullmatch(r"[0-9a-f]{64}", container_id):
        raise SystemExit("a full lowercase 64-character owned container ID is required")
    result = subprocess.run(
        ["docker", "inspect", container_id], check=False, capture_output=True, text=True, timeout=5
    )
    if result.returncode:
        raise SystemExit("owned container inspection failed")
    try:
        records = json.loads(result.stdout)
        record = records[0]
    except (IndexError, TypeError, json.JSONDecodeError) as exc:
        raise SystemExit("owned container inspection was not a single Docker record") from exc
    if (
        record.get("Id") != container_id
        or record.get("Name") != f"/{name}"
        or record.get("Image") != image
        or not record.get("State", {}).get("Running")
        or record.get("Mounts") != []
        or record.get("HostConfig", {}).get("Tmpfs", {}).get(tmpfs) != tmpfs_value
    ):
        raise SystemExit("container does not match the approved disposable contract")
    return _port(record, port)


def validate_urls(database_url: str, redis_url: str, pg_port: int, redis_port: int) -> None:
    try:
        database = urlparse(database_url)
        redis = urlparse(redis_url)
        database_port = database.port
        redis_port_from_url = redis.port
    except ValueError as exc:
        raise SystemExit("synthetic target URL has an invalid port") from exc
    if (
        database.scheme not in {"postgres", "postgresql"}
        or database.hostname != "127.0.0.1"
        or database.username != "postgres"
        or database.password is not None
        or database_port != pg_port
        or database.path.lstrip("/") != DATABASE_NAME
        or database.query or database.params or database.fragment
    ):
        raise SystemExit("database URL does not exactly match inspected synthetic PostgreSQL")
    if (
        redis.scheme != "redis" or redis.hostname != "127.0.0.1"
        or redis.username is not None or redis.password is not None
        or redis_port_from_url != redis_port or redis.path not in {"", "/", "/0"}
        or redis.query or redis.params or redis.fragment
    ):
        raise SystemExit("Redis URL does not exactly match inspected synthetic Redis")


def validate_owned_targets(args: argparse.Namespace) -> tuple[int, int]:
    """Bind a standalone child to the same inspected target before app imports."""
    if not args.synthetic_confirmation:
        raise SystemExit("--synthetic-confirmation is required")
    pg_port = inspect_owned(
        args.owned_pg_container_id,
        name=PG_NAME,
        image=PG_IMAGE,
        tmpfs="/var/lib/postgresql/data",
        tmpfs_value="rw,size=512m",
        port="5432/tcp",
    )
    redis_port = inspect_owned(
        args.owned_redis_container_id,
        name=REDIS_NAME,
        image=REDIS_IMAGE,
        tmpfs="/data",
        tmpfs_value="rw,size=128m",
        port="6379/tcp",
    )
    validate_urls(args.database_url, args.redis_url, pg_port, redis_port)
    return pg_port, redis_port


def require_environment_urls(args: argparse.Namespace, *, worker: bool) -> None:
    """The child must use the inspected URLs supplied by its trusted parent."""
    if os.getenv("DATABASE_URL") != args.database_url:
        raise SystemExit("child DATABASE_URL differs from inspected CLI target")
    if worker and os.getenv("REDIS_URL") != args.redis_url:
        raise SystemExit("worker REDIS_URL differs from inspected CLI target")


def _child_env(*, database_url: str, redis_url: str, archive_dir: Path, worker_name: str) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(ROOT),
        "HOME": str(archive_dir.parent / "home"),
        "DATABASE_URL": database_url,
        "REDIS_URL": redis_url,
        "JOB_QUEUE_MODE": "redis",
        "JOB_QUEUE_REDIS_REQUIRED": "true",
        "CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED": "true",
        "CAPTURE_JOB_RECLAIM_IDLE_MS": "0",
        "CAPTURE_STORE_BACKEND": "local",
        "CAPTURE_ARCHIVE_DIR": str(archive_dir),
        "CAPTURE_MIN_FREE_BYTES": "0",
        "CAPTURE_WORKER_NAME": worker_name,
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def _wait_for(path: Path, *, timeout: float = 12.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        time.sleep(0.05)
    raise RuntimeError(f"timed out waiting for child marker {path.name}")


def _read_receipt(path: Path, *, expected_state: str) -> dict[str, Any]:
    if not path.is_file():
        raise RuntimeError(f"missing child receipt {path.name}")
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"malformed child receipt {path.name}") from exc
    if not isinstance(receipt, dict) or receipt.get("state") != expected_state:
        raise RuntimeError(f"unexpected child receipt state in {path.name}")
    for key in ("denied_transport_attempts", "denied_subprocess_attempts"):
        if isinstance(receipt.get(key), bool) or not isinstance(receipt.get(key), int) or receipt[key] < 0:
            raise RuntimeError(f"malformed child guard count in {path.name}")
    return receipt


@contextmanager
def _temporary_environment(**updates: str) -> Iterator[None]:
    original = {key: os.environ.get(key) for key in updates}
    try:
        os.environ.update(updates)
        yield
    finally:
        for key, value in original.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _migration_child(args: argparse.Namespace) -> int:
    if set(os.environ) - {"PATH", "PYTHONPATH", "HOME", "DATABASE_URL", "PYTHONDONTWRITEBYTECODE"} - SYSTEM_RUNTIME_ENV_NAMES:
        raise SystemExit("migration child received a non-allowlisted environment")
    if Path.cwd().joinpath(".env").exists() or not os.getenv("DATABASE_URL"):
        raise SystemExit("migration child requires empty owned cwd and explicit database URL")
    require_environment_urls(args, worker=False)
    pg_port, redis_port = validate_owned_targets(args)
    receipt = Path(args.receipt)
    evidence = GuardEvidence()
    try:
        with _synthetic_guards({pg_port, redis_port}) as evidence:
            sys.path.insert(0, str(ROOT))
            from alembic import command
            from alembic.config import Config

            config = Config(str(ROOT / "alembic.ini"))
            config.set_main_option("script_location", str(ROOT / "migrations"))
            config.set_main_option("prepend_sys_path", str(ROOT))
            command.upgrade(config, "head")
        _write_json(receipt, {"state": "returned", **evidence.receipt_fields()})
        return 0
    except BaseException as exc:
        _write_json(receipt, {"state": "error", "error_class": exc.__class__.__name__, **evidence.receipt_fields()})
        raise


@contextmanager
def _synthetic_guards(ports: set[int]) -> Iterator[GuardEvidence]:
    """Deny non-inspected transport and every subprocess after target binding."""
    evidence = GuardEvidence()
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_create_connection = socket.create_connection
    original_sendto = socket.socket.sendto
    original_getaddrinfo = socket.getaddrinfo
    original_bind = socket.socket.bind
    original_subprocesses = {
        name: getattr(subprocess, name)
        for name in ("Popen", "run", "call", "check_call", "check_output")
    }

    def allowed(address: object) -> bool:
        return (
            isinstance(address, tuple) and len(address) >= 2
            and address[0] == "127.0.0.1" and address[1] in ports
        )

    def require_allowed(address: object) -> None:
        if not allowed(address):
            evidence.denied_transport_attempts += 1
            raise RuntimeError("non-loopback transport denied by synthetic verifier")

    def guarded_connect(sock: socket.socket, address: object) -> object:
        require_allowed(address)
        return original_connect(sock, address)

    def guarded_connect_ex(sock: socket.socket, address: object) -> int:
        require_allowed(address)
        return original_connect_ex(sock, address)

    def guarded_create_connection(address: object, *args: Any, **kwargs: Any) -> socket.socket:
        require_allowed(address)
        return original_create_connection(address, *args, **kwargs)

    def guarded_sendto(sock: socket.socket, data: bytes, address: object) -> int:
        if not allowed(address):
            evidence.denied_transport_attempts += 1
            raise RuntimeError("non-loopback transport denied by synthetic verifier")
        return original_sendto(sock, data, address)

    def guarded_getaddrinfo(host: object, port: object, *args: Any, **kwargs: Any) -> Any:
        if host not in {"127.0.0.1", None}:
            evidence.denied_transport_attempts += 1
            raise RuntimeError("DNS resolution denied by synthetic verifier")
        return original_getaddrinfo(host, port, *args, **kwargs)

    def guarded_bind(sock: socket.socket, address: object) -> object:
        if not allowed(address):
            evidence.denied_transport_attempts += 1
            raise RuntimeError("non-loopback bind denied by synthetic verifier")
        return original_bind(sock, address)

    def denied_subprocess(*_args: Any, **_kwargs: Any) -> Any:
        evidence.denied_subprocess_attempts += 1
        raise RuntimeError("subprocess denied by synthetic verifier")

    socket.socket.connect = guarded_connect  # type: ignore[assignment]
    socket.socket.connect_ex = guarded_connect_ex  # type: ignore[assignment]
    socket.create_connection = guarded_create_connection  # type: ignore[assignment]
    socket.socket.sendto = guarded_sendto  # type: ignore[assignment]
    socket.getaddrinfo = guarded_getaddrinfo  # type: ignore[assignment]
    socket.socket.bind = guarded_bind  # type: ignore[assignment]
    for name in original_subprocesses:
        setattr(subprocess, name, denied_subprocess)
    try:
        yield evidence
    finally:
        socket.socket.connect = original_connect  # type: ignore[assignment]
        socket.socket.connect_ex = original_connect_ex  # type: ignore[assignment]
        socket.create_connection = original_create_connection  # type: ignore[assignment]
        socket.socket.sendto = original_sendto  # type: ignore[assignment]
        socket.getaddrinfo = original_getaddrinfo  # type: ignore[assignment]
        socket.socket.bind = original_bind  # type: ignore[assignment]
        for name, original in original_subprocesses.items():
            setattr(subprocess, name, original)


def _worker_child(args: argparse.Namespace) -> int:
    unexpected = set(os.environ) - CHILD_ENV_NAMES - SYSTEM_RUNTIME_ENV_NAMES
    if unexpected or Path.cwd().joinpath(".env").exists():
        raise SystemExit("worker child environment/cwd is not synthetic-only")
    require_environment_urls(args, worker=True)
    pg_port, redis_port = validate_owned_targets(args)
    if {args.pg_port, args.redis_port} != {pg_port, redis_port}:
        raise SystemExit("worker child ports differ from re-inspected targets")
    marker = Path(args.marker)
    receipt = Path(args.receipt)
    with _synthetic_guards({pg_port, redis_port}) as evidence:
        try:
            sys.path.insert(0, str(ROOT))
            from app.models.premium import PremiumGradeResult
            from app.services.capture_object_store import LocalCaptureObjectStore
            from app.services import job_store
            from app.core.database import init_db
            import importlib.util

            init_db(os.environ["DATABASE_URL"])
            worker_path = ROOT / "scripts" / "capture_gpu_worker.py"
            spec = importlib.util.spec_from_file_location("synthetic_capture_worker", worker_path)
            if spec is None or spec.loader is None:
                raise RuntimeError("could not load synthetic worker module")
            worker = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(worker)
            archive = LocalCaptureObjectStore(args.archive_dir)
            release = Path(args.release)
            counter = Path(args.counter)

            async def fake_finalization(_job_id: str, _user_id: str) -> dict[str, Any]:
                previous = counter.read_text() if counter.exists() else ""
                counter.write_text(previous + "finalization\n", encoding="utf-8")
                return PremiumGradeResult(
                    comic_id="synthetic-comic",
                    current_grade="9.0",
                    potential_grade="9.2",
                    grade_confidence=0.9,
                ).model_dump(mode="json")

            class ClaimBlockStore(LocalCaptureObjectStore):
                def read(self, key: str) -> bytes:
                    _write_json(marker, {"state": "claimed_before_materialization", **evidence.receipt_fields()})
                    deadline = time.monotonic() + 20
                    while not release.exists() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    if not release.exists():
                        raise RuntimeError("synthetic claim block watchdog elapsed")
                    return super().read(key)

            worker.get_capture_object_store = (
                lambda: ClaimBlockStore(args.archive_dir)
                if args.mode == "claim-block"
                else archive
            )
            worker._run_finalization = fake_finalization
            if args.mode == "result-block":
                actual_complete = worker.job_store.complete_capture_job

                def blocked_complete(*call_args: Any, **call_kwargs: Any) -> None:
                    _write_json(marker, {"state": "result_ready_before_transport", **evidence.receipt_fields()})
                    deadline = time.monotonic() + 20
                    while not release.exists() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    if not release.exists():
                        raise RuntimeError("synthetic result block watchdog elapsed")
                    actual_complete(*call_args, **call_kwargs)

                worker.job_store.complete_capture_job = blocked_complete
            item = job_store.read_capture_job(timeout_ms=1, consumer_name=os.environ["CAPTURE_WORKER_NAME"])
            if item is None:
                raise RuntimeError("expected exactly one synthetic capture delivery")
            asyncio.run(worker.process(*item))
            _write_json(receipt, {"state": "returned", **evidence.receipt_fields()})
            return 0
        except BaseException as exc:
            _write_json(receipt, {"state": "error", "error_class": exc.__class__.__name__, **evidence.receipt_fields()})
            raise


def _seed_job(db: Any, store: Any, job_id: str) -> tuple[str, str]:
    from app.models.db_models import CaptureJob, CaptureSubmission
    from app.services import job_store
    from datetime import datetime, timezone

    submission_id = str(uuid4())
    manifest_key = f"synthetic/{job_id}/manifest.json"
    manifest = {
        "job_id": job_id, "submission_id": submission_id, "user_key": "synthetic-user",
        "schema_version": "capture_manifest_v1", "assets": [{"slot": "front_flat", "object_key": "generated.jpg"}],
    }
    encoded = json.dumps(manifest, sort_keys=True).encode()
    handle, staged = store.staging_file()
    with handle:
        handle.write(encoded)
    store.put_immutable(staged, manifest_key, hashlib.sha256(encoded).hexdigest(), len(encoded), "application/json")
    staged.unlink(missing_ok=True)
    db.add(CaptureSubmission(
        id=submission_id, user_id="synthetic-user", client_submission_id=f"synthetic-{job_id}",
        capture_plan="raw_premium_v2", contract_version="capture_v1", state="queued",
        device_metadata={}, dataset_use_allowed=False, retention_state="unreviewed",
    ))
    db.add(CaptureJob(
        id=job_id, submission_id=submission_id, user_id="synthetic-user", job_type="premium_grade",
        state="queued", attempt_count=0, max_attempts=3, manifest_object_key=manifest_key,
        created_at=datetime.now(timezone.utc), dispatch_state="dispatched", execution_protocol=V1,
        execution_state="queued", execution_generation=1, durable_result_state="absent",
    ))
    db.commit()
    receipt = job_store.dispatch_capture_job(job_id, "synthetic-user", manifest_key, execution_protocol=V1, execution_generation=1, submission_id=submission_id)
    if receipt.outcome != "enqueued":
        raise RuntimeError(f"synthetic dispatch failed: {receipt.outcome}")
    return submission_id, manifest_key


def _remove_owned(container_id: str) -> None:
    subprocess.run(["docker", "rm", "-f", container_id], check=False, capture_output=True, text=True, timeout=10)


def _assert_absent(container_id: str) -> None:
    result = subprocess.run(["docker", "inspect", container_id], check=False, capture_output=True, text=True, timeout=5)
    if result.returncode == 0:
        raise RuntimeError("owned disposable container remained after cleanup")


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _stop_child(child: subprocess.Popen[str]) -> None:
    if child.poll() is None:
        child.kill()
    try:
        child.communicate(timeout=10)
    except subprocess.TimeoutExpired as exc:
        child.kill()
        child.communicate(timeout=10)
        raise RuntimeError("child did not exit after forced cleanup") from exc


def _require_child_exit(child: subprocess.Popen[str], expected: int, message: str) -> None:
    try:
        returncode = child.wait(timeout=20)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{message}: timeout") from exc
    _require(returncode == expected, f"{message}: exit={returncode}")


def _target_arguments(args: argparse.Namespace) -> list[str]:
    return [
        "--synthetic-confirmation",
        "--database-url", args.database_url,
        "--redis-url", args.redis_url,
        "--owned-pg-container-id", args.owned_pg_container_id,
        "--owned-redis-container-id", args.owned_redis_container_id,
    ]


def _worker_command(
    args: argparse.Namespace,
    *,
    mode: str,
    marker: Path,
    receipt: Path,
    release: Path,
    counter: Path,
    archive: Path,
    pg_port: int,
    redis_port: int,
) -> list[str]:
    return [
        sys.executable, str(Path(__file__).resolve()), "--worker-child",
        "--mode", mode, "--marker", str(marker), "--receipt", str(receipt),
        "--release", str(release), "--counter", str(counter),
        "--archive-dir", str(archive), "--pg-port", str(pg_port),
        "--redis-port", str(redis_port), *_target_arguments(args),
    ]


def _require_zero_guard_denials(receipts: tuple[dict[str, Any], ...]) -> tuple[int, int]:
    transport = sum(row["denied_transport_attempts"] for row in receipts)
    subprocesses = sum(row["denied_subprocess_attempts"] for row in receipts)
    _require(transport == 0 and subprocesses == 0, "guard denied an attempted transport or subprocess")
    return transport, subprocesses


def verify(args: argparse.Namespace) -> dict[str, Any]:
    pg_port, redis_port = validate_owned_targets(args)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import sqlalchemy as sa
    from sqlalchemy.orm import sessionmaker

    engine: Any | None = None
    children: list[subprocess.Popen[str]] = []
    try:
        engine = sa.create_engine(args.database_url)
        if sa.inspect(engine).get_table_names(schema="public"):
            raise RuntimeError("synthetic database is not empty before migration")
        with tempfile.TemporaryDirectory(prefix="cg-durable-interrupt-") as raw_tmp:
            temp = Path(raw_tmp)
            migration_env = {
                "PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(ROOT),
                "HOME": str(temp / "home"), "DATABASE_URL": args.database_url,
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            migration_receipt = temp / "migration-receipt.json"
            migrated = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--migration-child", "--receipt", str(migration_receipt), *_target_arguments(args)],
                cwd=temp, env=migration_env, check=False, capture_output=True, text=True, timeout=90,
            )
            if migrated.returncode:
                raise RuntimeError(f"migration child failed: {migrated.stderr[-500:]}")
            migration_evidence = _read_receipt(migration_receipt, expected_state="returned")
            from app.models.db_models import CaptureArtifact, CaptureJob, PremiumGradeRecord
            from app.services.capture_object_store import LocalCaptureObjectStore
            from app.services.capture_result_ingester import reconcile_durable_result_ready_jobs
            from app.services import job_store

            archive = temp / "archive"
            store = LocalCaptureObjectStore(archive)
            Session = sessionmaker(bind=engine)
            with _temporary_environment(DATABASE_URL=args.database_url, REDIS_URL=args.redis_url, JOB_QUEUE_MODE="redis", JOB_QUEUE_REDIS_REQUIRED="true", CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED="true"):
                job_store._redis_client = None
                session = Session()
                try:
                    _seed_job(session, store, "11111111-1111-1111-1111-111111111111")
                finally:
                    session.close()
            counter = temp / "finalization-count.txt"
            claim_marker = temp / "claim-marker.json"
            claim_receipt = temp / "claim-receipt.json"
            claim_release = temp / "claim-release"
            child_env = _child_env(database_url=args.database_url, redis_url=args.redis_url, archive_dir=archive, worker_name="synthetic-loss-a")
            claim_child = subprocess.Popen(
                _worker_command(args, mode="claim-block", marker=claim_marker, receipt=claim_receipt, release=claim_release, counter=counter, archive=archive, pg_port=pg_port, redis_port=redis_port),
                cwd=temp, env=child_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            children.append(claim_child)
            try:
                claim_barrier = _wait_for(claim_marker)
                _require(claim_barrier.get("state") == "claimed_before_materialization", "claim child did not reach the post-claim barrier")
                for key in ("denied_transport_attempts", "denied_subprocess_attempts"):
                    _require(isinstance(claim_barrier.get(key), int) and not isinstance(claim_barrier.get(key), bool) and claim_barrier[key] >= 0, "claim barrier lacks guard evidence")
                claim_child.kill()
                _require_child_exit(claim_child, -signal.SIGKILL, "claim child was not killed as requested")
            finally:
                _stop_child(claim_child)
            session = Session()
            held = session.get(CaptureJob, "11111111-1111-1111-1111-111111111111")
            _require(bool(held and held.state == "running" and held.attempt_count == 1 and held.execution_state == "running" and held.durable_result_state == "absent"), "process loss did not leave the single v1 claim held")
            held_identity = (held.execution_generation, held.execution_claim_token, held.durable_result_object_key, held.durable_result_sha256)
            session.close()
            duplicate_marker = temp / "duplicate-marker.json"
            duplicate_receipt = temp / "duplicate-receipt.json"
            duplicate_env = _child_env(database_url=args.database_url, redis_url=args.redis_url, archive_dir=archive, worker_name="synthetic-loss-b")
            duplicate = subprocess.Popen(
                _worker_command(args, mode="duplicate", marker=duplicate_marker, receipt=duplicate_receipt, release=temp / "unused", counter=counter, archive=archive, pg_port=pg_port, redis_port=redis_port),
                cwd=temp, env=duplicate_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            children.append(duplicate)
            try:
                _require_child_exit(duplicate, 0, "duplicate child did not return normally")
            finally:
                _stop_child(duplicate)
            duplicate_evidence = _read_receipt(duplicate_receipt, expected_state="returned")
            _require(not counter.exists(), "duplicate delivery executed fake finalization")
            session = Session()
            held_after_duplicate = session.get(CaptureJob, "11111111-1111-1111-1111-111111111111")
            _require(bool(held_after_duplicate and (held_after_duplicate.execution_generation, held_after_duplicate.execution_claim_token, held_after_duplicate.durable_result_object_key, held_after_duplicate.durable_result_sha256) == held_identity and held_after_duplicate.state == "running" and held_after_duplicate.attempt_count == 1), "duplicate delivery changed held claim identity")
            session.close()
            with _temporary_environment(DATABASE_URL=args.database_url, REDIS_URL=args.redis_url, JOB_QUEUE_MODE="redis", JOB_QUEUE_REDIS_REQUIRED="true", CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED="true"):
                job_store._redis_client = None
                session = Session()
                try:
                    _seed_job(session, store, "22222222-2222-2222-2222-222222222222")
                finally:
                    session.close()
            result_marker = temp / "result-marker.json"
            result_receipt = temp / "result-receipt.json"
            result_release = temp / "result-release"
            result_env = _child_env(database_url=args.database_url, redis_url=args.redis_url, archive_dir=archive, worker_name="synthetic-result")
            result_child = subprocess.Popen(
                _worker_command(args, mode="result-block", marker=result_marker, receipt=result_receipt, release=result_release, counter=counter, archive=archive, pg_port=pg_port, redis_port=redis_port),
                cwd=temp, env=result_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            children.append(result_child)
            try:
                result_barrier = _wait_for(result_marker)
                _require(result_barrier.get("state") == "result_ready_before_transport", "result child did not reach post-ready barrier")
                _remove_owned(args.owned_redis_container_id)
                result_release.touch()
                _require_child_exit(result_child, 0, "post-ready child did not return after Redis loss")
            finally:
                _stop_child(result_child)
            result_evidence = _read_receipt(result_receipt, expected_state="returned")
            for key in ("denied_transport_attempts", "denied_subprocess_attempts"):
                _require(isinstance(result_barrier.get(key), int) and not isinstance(result_barrier.get(key), bool) and result_barrier[key] <= result_evidence[key], "result barrier lacks monotonic guard evidence")
            session = Session()
            ready = session.get(CaptureJob, "22222222-2222-2222-2222-222222222222")
            _require(bool(ready and ready.state == "running" and ready.execution_state == "result_ready" and ready.durable_result_state == "ready" and ready.attempt_count == 1), "Redis loss changed durable result-ready state")
            ready_identity = (ready.durable_result_generation, ready.durable_result_object_key, ready.durable_result_sha256, ready.durable_result_byte_size)
            _require(counter.read_text().splitlines() == ["finalization"], "result path invoked fake finalization more than once")
            reconciled = reconcile_durable_result_ready_jobs(session, store, limit=1)
            session.commit()
            _require(reconciled == 1, "bounded reconciler did not materialize one ready result")
            _require(reconcile_durable_result_ready_jobs(session, store, limit=1) == 0, "bounded reconciler replayed a completed result")
            completed = session.get(CaptureJob, ready.id)
            _require(bool(completed and completed.state == "complete" and completed.execution_state == "complete"), "reconciled v1 job did not complete")
            _require((completed.durable_result_generation, completed.durable_result_object_key, completed.durable_result_sha256, completed.durable_result_byte_size) == ready_identity, "reconciliation changed durable result identity")
            _require(session.query(CaptureArtifact).filter_by(job_id=completed.id, kind="pipeline_result").count() == 1, "result reconciliation duplicated artifact")
            _require(session.query(PremiumGradeRecord).filter_by(submission_id=completed.submission_id).count() == 1, "result reconciliation duplicated grade record")
            session.close()
            denied_transport, denied_subprocess = _require_zero_guard_denials((migration_evidence, claim_barrier, duplicate_evidence, result_evidence))
            return {"schema_version": "durable_queue_interruption_verifier.v2", "process_loss": "held_once", "redis_loss": "result_reconciled_once", "finalization_calls": 1, "denied_transport_attempts": denied_transport, "denied_subprocess_attempts": denied_subprocess}
    finally:
        cleanup_errors: list[str] = []
        for child in children:
            try:
                _stop_child(child)
            except Exception as exc:  # noqa: BLE001 - cleanup must continue
                cleanup_errors.append(f"child cleanup: {exc.__class__.__name__}")
        try:
            if engine is not None:
                engine.dispose()
        except Exception as exc:  # noqa: BLE001 - cleanup must continue
            cleanup_errors.append(f"engine cleanup: {exc.__class__.__name__}")
        for container_id in (args.owned_redis_container_id, args.owned_pg_container_id):
            try:
                _remove_owned(container_id)
            except Exception as exc:  # noqa: BLE001 - cleanup must continue
                cleanup_errors.append(f"container removal: {exc.__class__.__name__}")
            try:
                _assert_absent(container_id)
            except Exception as exc:  # noqa: BLE001 - cleanup must continue
                cleanup_errors.append(f"container absence: {exc.__class__.__name__}")
        if cleanup_errors:
            raise RuntimeError("; ".join(cleanup_errors))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url")
    parser.add_argument("--redis-url")
    parser.add_argument("--owned-pg-container-id")
    parser.add_argument("--owned-redis-container-id")
    parser.add_argument("--synthetic-confirmation", action="store_true")
    parser.add_argument("--migration-child", action="store_true")
    parser.add_argument("--worker-child", action="store_true")
    parser.add_argument("--mode", choices=("claim-block", "duplicate", "result-block"))
    parser.add_argument("--marker")
    parser.add_argument("--receipt")
    parser.add_argument("--release")
    parser.add_argument("--counter")
    parser.add_argument("--archive-dir")
    parser.add_argument("--pg-port", type=int)
    parser.add_argument("--redis-port", type=int)
    args = parser.parse_args()
    target_values = (args.database_url, args.redis_url, args.owned_pg_container_id, args.owned_redis_container_id)
    if args.worker_child and not all((args.mode, args.marker, args.receipt, args.release, args.counter, args.archive_dir, args.pg_port, args.redis_port, *target_values)):
        parser.error("worker child requires mode, paths, and inspected ports")
    if args.migration_child and not all((args.receipt, *target_values)):
        parser.error("migration child requires a receipt and explicit owned targets")
    if not args.worker_child and not all(target_values):
        parser.error("verifier and migration child require explicit URLs and full owned container IDs")
    return args


if __name__ == "__main__":
    parsed = parse_args()
    if parsed.migration_child:
        raise SystemExit(_migration_child(parsed))
    if parsed.worker_child:
        raise SystemExit(_worker_child(parsed))
    print(json.dumps(verify(parsed), sort_keys=True))
