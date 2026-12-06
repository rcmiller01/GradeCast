"""The replica drains pending pages and requires independent protection state."""

import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def sync(monkeypatch, tmp_path):
    path = Path(__file__).resolve().parents[1] / "scripts/sync_capture_archive.py"
    spec = importlib.util.spec_from_file_location("sync_capture_archive_gate", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "BASE_URL", "http://127.0.0.1:5032")
    monkeypatch.setattr(module, "TOKEN", "x" * 32)
    monkeypatch.setattr(module, "REPLICA_DIR_RAW", str(tmp_path))
    return module


def test_sync_drains_more_than_one_pending_page(sync, monkeypatch):
    pending = [{"submission_id": str(i), "state": "audit_ready", "protected_at": None} for i in range(205)]
    seen = []

    def request(path):
        assert "pending_only=true" in path
        return json.dumps({"submissions": pending[:200]}).encode()

    def replicate(item):
        seen.append(item["submission_id"])
        pending.remove(item)

    deletes = []
    monkeypatch.setattr(sync, "request", request)
    monkeypatch.setattr(sync, "sync_submission", replicate)
    monkeypatch.setattr(sync, "apply_deletions", lambda: deletes.append(1))
    assert sync.main() == 0
    assert len(seen) == len(set(seen)) == 205
    assert deletes == [1]                       # deletes are applied once, after the sync


def test_sync_rejects_old_server_instead_of_looping_forever(sync, monkeypatch):
    deletes = []
    monkeypatch.setattr(sync, "request", lambda path: b'{"submissions":[{"state":"protected"}]}')
    monkeypatch.setattr(sync, "apply_deletions", lambda: deletes.append(1))
    with pytest.raises(RuntimeError, match="independent protection state"):
        sync.main()
    assert deletes == [1]                       # a failed sync never holds back a delete
