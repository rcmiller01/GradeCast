"""No-database regression checks for the isolated pgvector verifier."""

import importlib.util
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_pgvector_chain.py"
SPEC = importlib.util.spec_from_file_location("verify_pgvector_chain_test", SCRIPT)
assert SPEC and SPEC.loader
verifier = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verifier)


def test_synthetic_capture_upload_satisfies_the_intake_dimension_floor():
    upload = verifier.make_upload((20, 40, 60))
    with Image.open(io.BytesIO(upload.file.read())) as image:
        assert image.size == (900, 1200)


def test_full_migration_binds_alembic_environment_to_explicit_synthetic_url(monkeypatch):
    synthetic_url = "postgresql://postgres@127.0.0.1:32770/cg_chain_synthetic"
    monkeypatch.delenv("DATABASE_URL", raising=False)
    observed = {}

    def fake_upgrade(config, revision):
        observed["environment_url"] = os.environ.get("DATABASE_URL")
        observed["config_url"] = config.get_main_option("sqlalchemy.url")
        observed["revision"] = revision

    monkeypatch.setattr(verifier.command, "upgrade", fake_upgrade)
    verifier.run_full_migration(synthetic_url)

    assert observed == {
        "environment_url": synthetic_url,
        "config_url": synthetic_url,
        "revision": "head",
    }
    assert "DATABASE_URL" not in os.environ


def test_full_migration_restores_a_stale_environment_after_failure(monkeypatch):
    synthetic_url = "postgresql://postgres@127.0.0.1:32770/cg_chain_synthetic"
    monkeypatch.setenv("DATABASE_URL", "postgresql://stale.invalid:5432/other")
    observed = []

    def failed_upgrade(_config, _revision):
        observed.append(os.environ.get("DATABASE_URL"))
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(verifier.command, "upgrade", failed_upgrade)
    with pytest.raises(RuntimeError, match="synthetic failure"):
        verifier.run_full_migration(synthetic_url)
    assert observed == [synthetic_url]
    assert os.environ["DATABASE_URL"] == "postgresql://stale.invalid:5432/other"


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://postgres@localhost:32770/cg_chain_synthetic",
        "postgresql://postgres@127.0.0.1:32770/other_database",
        "sqlite:///cg_chain_synthetic.db",
    ],
)
def test_verifier_rejects_non_synthetic_or_non_loopback_urls(url):
    with pytest.raises(SystemExit):
        verifier.validate_synthetic_url(url, confirmed=True, expected_port=32770)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://postgres@127.0.0.1:32771/cg_chain_synthetic",
        "postgresql://postgres@127.0.0.1/cg_chain_synthetic",
        "postgresql://postgres@127.0.0.1:32770/cg_chain_synthetic?sslmode=require",
    ],
)
def test_verifier_rejects_uninspected_port_or_url_options_before_database_io(monkeypatch, url):
    monkeypatch.setattr(
        verifier,
        "parse_args",
        lambda: SimpleNamespace(
            database_url=url,
            synthetic_confirmation=True,
            owned_container_id="a" * 64,
        ),
    )
    monkeypatch.setattr(verifier, "inspect_owned_container", lambda _id: 32770)
    monkeypatch.setattr(
        verifier.sa,
        "create_engine",
        lambda *_args, **_kwargs: pytest.fail("database engine must not be created"),
    )
    monkeypatch.setattr(
        verifier.command,
        "upgrade",
        lambda *_args, **_kwargs: pytest.fail("Alembic must not be called"),
    )
    with pytest.raises(SystemExit):
        verifier.main()


def test_mismatched_owned_container_is_rejected_before_database_io(monkeypatch):
    record = {
        "Id": "b" * 64,
        "Name": f"/{verifier.EXPECTED_CONTAINER_NAME}",
        "Image": verifier.EXPECTED_IMAGE,
        "State": {"Running": True},
        "Mounts": [],
        "HostConfig": {"Tmpfs": {"/var/lib/postgresql/data": "rw,size=512m"}},
        "NetworkSettings": {"Ports": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "32770"}]}},
    }
    monkeypatch.setattr(
        verifier.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout=json.dumps([record])),
    )
    monkeypatch.setattr(
        verifier.sa,
        "create_engine",
        lambda *_args, **_kwargs: pytest.fail("database engine must not be created"),
    )
    with pytest.raises(SystemExit):
        verifier.inspect_owned_container("a" * 64)
