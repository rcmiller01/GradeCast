"""Default-off guard tests for the long-running result ingester script."""

import importlib.util
from contextlib import contextmanager
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "capture_result_ingester.py"
SPEC = importlib.util.spec_from_file_location("capture_result_ingester_script_test", SCRIPT)
assert SPEC and SPEC.loader
ingester_script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ingester_script)


def test_result_ready_reconciliation_is_inert_while_durable_protocol_is_disabled(monkeypatch):
    monkeypatch.setattr(ingester_script, "durable_execution_enabled", lambda: False)
    monkeypatch.setattr(
        ingester_script,
        "get_db_session",
        lambda: (_ for _ in ()).throw(AssertionError("database must remain untouched")),
    )
    ingester_script.reconcile_durable_result_ready()


def test_result_ready_reconciliation_reuses_one_process_owned_cursor(monkeypatch):
    @contextmanager
    def fake_session():
        yield object()

    observed = []
    monkeypatch.setattr(ingester_script, "durable_execution_enabled", lambda: True)
    monkeypatch.setattr(ingester_script, "get_db_session", fake_session)
    monkeypatch.setattr(ingester_script, "get_capture_object_store", lambda: object())
    monkeypatch.setattr(
        ingester_script,
        "reconcile_durable_result_ready_jobs",
        lambda _db, _store, *, cursor: observed.append(cursor) or 0,
    )

    ingester_script.reconcile_durable_result_ready()
    ingester_script.reconcile_durable_result_ready()

    assert observed == [
        ingester_script.durable_result_reconcile_cursor,
        ingester_script.durable_result_reconcile_cursor,
    ]
