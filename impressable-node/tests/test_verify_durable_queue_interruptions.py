from __future__ import annotations

import importlib.util
import json
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def _load():
    path = Path(__file__).resolve().parents[1] / "scripts" / "verify_durable_queue_interruptions.py"
    spec = importlib.util.spec_from_file_location("durable_interrupt_verifier", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_url_validation_accepts_only_inspected_loopback_targets() -> None:
    verifier = _load()
    verifier.validate_urls(
        "postgresql://postgres@127.0.0.1:32101/cg_durable_interrupt_synthetic",
        "redis://127.0.0.1:32102/0", 32101, 32102,
    )
    with pytest.raises(SystemExit, match="database URL"):
        verifier.validate_urls(
            "postgresql://postgres@127.0.0.1:5432/cg_durable_interrupt_synthetic",
            "redis://127.0.0.1:32102/0", 32101, 32102,
        )
    with pytest.raises(SystemExit, match="Redis URL"):
        verifier.validate_urls(
            "postgresql://postgres@127.0.0.1:32101/cg_durable_interrupt_synthetic",
            "redis://127.0.0.1:32102/0?unsafe=true", 32101, 32102,
        )


def test_child_environment_is_explicit_and_provider_free(tmp_path: Path) -> None:
    verifier = _load()
    env = verifier._child_env(
        database_url="postgresql://postgres@127.0.0.1:32101/cg_durable_interrupt_synthetic",
        redis_url="redis://127.0.0.1:32102/0",
        archive_dir=tmp_path / "archive",
        worker_name="synthetic",
    )
    assert set(env) == verifier.CHILD_ENV_NAMES
    assert env["CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED"] == "true"
    assert env["CAPTURE_STORE_BACKEND"] == "local"
    assert not {key for key in env if "OPENROUTER" in key or "AWS" in key or "S3" in key}


def test_child_target_contract_is_checked_before_application_import(monkeypatch) -> None:
    verifier = _load()
    observed = []

    def inspected(container_id, **kwargs):
        observed.append((container_id, kwargs["name"]))
        return 32101 if kwargs["name"] == verifier.PG_NAME else 32102

    monkeypatch.setattr(verifier, "inspect_owned", inspected)
    args = SimpleNamespace(
        synthetic_confirmation=True,
        owned_pg_container_id="p" * 64,
        owned_redis_container_id="r" * 64,
        database_url="postgresql://postgres@127.0.0.1:32101/cg_durable_interrupt_synthetic",
        redis_url="redis://127.0.0.1:32102/0",
    )
    assert verifier.validate_owned_targets(args) == (32101, 32102)
    assert observed == [("p" * 64, verifier.PG_NAME), ("r" * 64, verifier.REDIS_NAME)]
    args.database_url = "postgresql://postgres@127.0.0.1:5432/cg_durable_interrupt_synthetic"
    with pytest.raises(SystemExit, match="database URL"):
        verifier.validate_owned_targets(args)


def test_children_reject_environment_urls_that_differ_from_inspected_cli_target(monkeypatch) -> None:
    verifier = _load()
    args = SimpleNamespace(
        database_url="postgresql://postgres@127.0.0.1:32101/cg_durable_interrupt_synthetic",
        redis_url="redis://127.0.0.1:32102/0",
    )
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres@127.0.0.1:5432/wrong")
    monkeypatch.setenv("REDIS_URL", args.redis_url)
    with pytest.raises(SystemExit, match="DATABASE_URL"):
        verifier.require_environment_urls(args, worker=True)
    monkeypatch.setenv("DATABASE_URL", args.database_url)
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    with pytest.raises(SystemExit, match="REDIS_URL"):
        verifier.require_environment_urls(args, worker=True)


def test_guards_count_caught_denials_and_restore_runtime_functions() -> None:
    verifier = _load()
    original_lookup = socket.getaddrinfo
    original_run = subprocess.run
    with verifier._synthetic_guards({32101}) as evidence:
        with pytest.raises(RuntimeError, match="DNS resolution denied"):
            socket.getaddrinfo("example.invalid", 443)
        with pytest.raises(RuntimeError, match="subprocess denied"):
            subprocess.run([sys.executable, "-c", "pass"])
    assert evidence.denied_transport_attempts == 1
    assert evidence.denied_subprocess_attempts == 1
    assert socket.getaddrinfo is original_lookup
    assert subprocess.run is original_run


def test_receipts_and_child_exit_are_fail_closed(tmp_path: Path) -> None:
    verifier = _load()
    malformed = tmp_path / "malformed.json"
    malformed.write_text("not-json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="malformed child receipt"):
        verifier._read_receipt(malformed, expected_state="returned")
    valid = tmp_path / "valid.json"
    valid.write_text(json.dumps({"state": "returned", "denied_transport_attempts": 0, "denied_subprocess_attempts": 0}), encoding="utf-8")
    assert verifier._read_receipt(valid, expected_state="returned")["state"] == "returned"

    failing = subprocess.Popen([sys.executable, "-c", "raise SystemExit(3)"], text=True)
    with pytest.raises(RuntimeError, match="exit=3"):
        verifier._require_child_exit(failing, 0, "synthetic nonzero")
    hanging = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], text=True)
    verifier._stop_child(hanging)
    assert hanging.returncode == -9


def test_success_cannot_report_guard_denials() -> None:
    verifier = _load()
    clean = {"denied_transport_attempts": 0, "denied_subprocess_attempts": 0}
    assert verifier._require_zero_guard_denials((clean,)) == (0, 0)
    denied = {"denied_transport_attempts": 1, "denied_subprocess_attempts": 0}
    with pytest.raises(RuntimeError, match="guard denied"):
        verifier._require_zero_guard_denials((denied,))
