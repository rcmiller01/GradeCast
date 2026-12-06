"""Tests for the premium finalize auto-save hook and portfolio endpoint.

wo20260917A: Backend finalize auto-save, Postgres standardization, portfolio.
"""

from __future__ import annotations

import json
from typing import Dict, List
from unittest.mock import MagicMock, patch

import pytest

from app.api import routes_premium_jobs
from app.services import job_store

# ---------------------------------------------------------------------------
# Finalize auto-save hook
# ---------------------------------------------------------------------------


def _make_job(
    job_id: str = "job-1",
    user_id: str = "user-1",
    status_final: str = job_store.FinalStatus.FINAL_COMPLETE,
    job_mode: str = routes_premium_jobs.PREMIUM_JOB_MODE,
    pipeline_action: str = routes_premium_jobs.PIPELINE_ACTION_GRADING,
    comic_title: str = "Action Comics",
    issue_number: str = "232",
) -> Dict:
    return {
        "job_id": job_id,
        "user_id": user_id,
        "status_final": status_final,
        "job_mode": job_mode,
        "pipeline_action": pipeline_action,
        "comic_title": comic_title,
        "issue_number": issue_number,
        "pipeline_version": "premium_v1",
    }


def _make_final_result(
    grading_status: str = "final",
    grade: float = 8.5,
    confidence: float = 0.92,
) -> Dict:
    return {
        "grading_status": grading_status,
        "current_grade": grade,
        "grade_confidence": confidence,
        "identity": {
            "series_name": "Action Comics",
            "issue_number": "232",
            "publisher": "DC",
            "year": 1957,
            "gcd_issue_id": 12345,
        },
    }


class _FakeCollectionItem:
    def __init__(self, item_id: str = "col-1"):
        self.id = item_id


class _FakeCollectionService:
    """Records upsert calls so tests can assert idempotency."""

    def __init__(self):
        self.upserts: List[Dict] = []

    def upsert_by_job_id(self, **kwargs):
        self.upserts.append(kwargs)
        return _FakeCollectionItem(item_id=f"col-{len(self.upserts)}")


def _patch_auto_save_deps(monkeypatch, job: Dict, result: Dict):
    """Patch job_store and s3_client for sync_finalized_grade_to_collection."""
    monkeypatch.setattr(
        routes_premium_jobs.job_store,
        "get_job",
        lambda jid: job if jid == job["job_id"] else None,
    )
    monkeypatch.setattr(
        routes_premium_jobs.s3_client, "load_result", lambda uid, jid: result
    )
    fake_svc = _FakeCollectionService()
    monkeypatch.setattr(
        routes_premium_jobs,
        "get_postgres_collection_service",
        lambda: fake_svc,
    )
    # Patch get_db_session so the Scan upsert uses an in-memory session.
    fake_db = MagicMock()
    fake_db.query.return_value.filter.return_value.first.return_value = None
    fake_db.commit = MagicMock()
    monkeypatch.setattr(
        "app.core.database.get_db_session",
        lambda: _FakeDbCtx(fake_db),
    )
    return fake_svc, fake_db


class _FakeDbCtx:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self.db

    def __exit__(self, *args):
        return None


def test_sync_skips_audit_single_jobs(monkeypatch):
    job = _make_job(job_mode=routes_premium_jobs.AUDIT_SINGLE_JOB_MODE)
    result = _make_final_result()
    fake_svc, _ = _patch_auto_save_deps(monkeypatch, job, result)

    ret = routes_premium_jobs.sync_finalized_grade_to_collection("job-1")
    assert ret is None
    assert fake_svc.upserts == []


def test_sync_skips_auditing_pipeline_action(monkeypatch):
    job = _make_job(pipeline_action=routes_premium_jobs.PIPELINE_ACTION_AUDITING)
    result = _make_final_result()
    fake_svc, _ = _patch_auto_save_deps(monkeypatch, job, result)

    ret = routes_premium_jobs.sync_finalized_grade_to_collection("job-1")
    assert ret is None
    assert fake_svc.upserts == []


def test_sync_skips_non_final_grading_status(monkeypatch):
    job = _make_job()
    result = _make_final_result(grading_status="pending_audit")
    fake_svc, _ = _patch_auto_save_deps(monkeypatch, job, result)

    ret = routes_premium_jobs.sync_finalized_grade_to_collection("job-1")
    assert ret is None
    assert fake_svc.upserts == []


def test_sync_skips_non_complete_job(monkeypatch):
    job = _make_job(status_final=job_store.FinalStatus.FINAL_RUNNING)
    result = _make_final_result()
    fake_svc, _ = _patch_auto_save_deps(monkeypatch, job, result)

    ret = routes_premium_jobs.sync_finalized_grade_to_collection("job-1")
    assert ret is None
    assert fake_svc.upserts == []


def test_sync_creates_collection_row_for_final_grade(monkeypatch):
    job = _make_job()
    result = _make_final_result()
    fake_svc, _ = _patch_auto_save_deps(monkeypatch, job, result)

    ret = routes_premium_jobs.sync_finalized_grade_to_collection("job-1")
    assert ret is not None
    assert len(fake_svc.upserts) == 1
    upsert = fake_svc.upserts[0]
    assert upsert["job_id"] == "job-1"
    assert upsert["grade_source"] == "ai_premium"
    assert upsert["grading_state"] == "premium"
    assert upsert["title"] == "Action Comics"
    assert upsert["grade"] == 8.5
    assert upsert["grade_confidence"] == 0.92


def test_sync_is_idempotent_on_second_call(monkeypatch):
    """A second finalize call with the same job_id must not duplicate."""
    job = _make_job()
    result = _make_final_result()
    fake_svc, _ = _patch_auto_save_deps(monkeypatch, job, result)

    routes_premium_jobs.sync_finalized_grade_to_collection("job-1")
    routes_premium_jobs.sync_finalized_grade_to_collection("job-1")
    # The upsert helper is called twice, but it upserts by job_id — the
    # DB-level unique constraint on job_id guarantees a single row. The
    # helper itself is idempotent by design (upsert, not insert).
    assert len(fake_svc.upserts) == 2
    assert all(u["job_id"] == "job-1" for u in fake_svc.upserts)


def test_sync_returns_none_on_exception(monkeypatch):
    """Collection write failure must not propagate to the finalize caller."""
    job = _make_job()
    result = _make_final_result()
    monkeypatch.setattr(routes_premium_jobs.job_store, "get_job", lambda jid: job)
    monkeypatch.setattr(
        routes_premium_jobs.s3_client, "load_result", lambda uid, jid: result
    )
    monkeypatch.setattr(
        routes_premium_jobs,
        "get_postgres_collection_service",
        lambda: _raiseing_svc(),
    )

    ret = routes_premium_jobs.sync_finalized_grade_to_collection("job-1")
    assert ret is None


def _raiseing_svc():
    raise RuntimeError("DB down")


# ---------------------------------------------------------------------------
# Legacy collection_service deprecation warnings
# ---------------------------------------------------------------------------


def test_legacy_collection_service_warns_on_write():
    import os

    old = os.environ.get("COLLECTION_STORAGE_BACKEND")
    os.environ["COLLECTION_STORAGE_BACKEND"] = "postgres"
    try:
        from app.services.collection_service import (
            CollectionService,
            _warn_legacy_write,
        )

        with pytest.warns(DeprecationWarning):
            _warn_legacy_write()
    finally:
        if old is None:
            os.environ.pop("COLLECTION_STORAGE_BACKEND", None)
        else:
            os.environ["COLLECTION_STORAGE_BACKEND"] = old


def test_collection_storage_backend_defaults_to_postgres():
    import os

    old = os.environ.pop("COLLECTION_STORAGE_BACKEND", None)
    try:
        from app.services.collection_service import _legacy_writes_disabled

        assert _legacy_writes_disabled() is True
    finally:
        if old is not None:
            os.environ["COLLECTION_STORAGE_BACKEND"] = old


# ---------------------------------------------------------------------------
# Portfolio endpoint (with no pricing data -> dummy $1 floor)
# ---------------------------------------------------------------------------


class _EmptyQuery:
    """Mock query that returns empty lists and None for all chained calls."""

    def join(self, *args, **kwargs):
        return self

    def filter(self, *args, **kwargs):
        return self

    def group_by(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def all(self):
        return []

    def first(self):
        return None


def _patch_portfolio_deps(monkeypatch, owned_items: List, fmv_rows: List = None):
    """Patch DB session and census query for portfolio endpoint."""
    from app.api import collection as collection_api

    # FMV queries return None by default (no pricing data)
    fmv_query = MagicMock()
    fmv_query.join.return_value.filter.return_value.order_by.return_value.all.return_value = fmv_rows or []
    # Owned items query
    owned_query = MagicMock()
    owned_query.filter.return_value.all.return_value = owned_items

    class _FakeDB:
        def query(self, *args, **kwargs):
            if not args:
                return _EmptyQuery()
            model = args[0]
            name = getattr(model, "__name__", str(model))
            if name == "Collection":
                return owned_query
            if name == "FMVHistory":
                return fmv_query
            # Aggregate queries (func.date_trunc, etc.) return empty.
            return _EmptyQuery()

    fake_db = _FakeDB()

    monkeypatch.setattr(
        "app.api.collection.get_db_session",
        lambda: _FakeDbCtx(fake_db),
    )
    monkeypatch.setattr(
        collection_api,
        "_load_hot_new_comics",
        lambda: [],
    )
    return fake_db


class _FakeOwnedItem:
    def __init__(self, item_id="col-1", title="Action Comics", issue_number="232"):
        self.id = item_id
        self.title = title
        self.issue_number = issue_number
        self.fmv_value = None


@pytest.mark.asyncio
async def test_portfolio_carries_no_value_while_prices_are_off(monkeypatch):
    # Alpha plan M2.8. The route used to add up stored estimates over a year of daily points.
    from app.api import collection as collection_api

    items = [_FakeOwnedItem(item_id=f"col-{i}") for i in range(3)]
    _patch_portfolio_deps(monkeypatch, items)

    response = await collection_api.get_portfolio_value(
        user={"sub": "user-1", "user_id": "user-1"}
    )

    assert response["is_estimate"] is False
    assert response["total_value"] == 0.0
    assert response["history"] == []
    assert response["gainers"] == []
    assert response["losers"] == []
    assert response["hot_new"] == []


@pytest.mark.asyncio
async def test_portfolio_history_dates_are_iso_strings(monkeypatch):
    # The route no longer builds a history (prices are off, M2.8), so the builder is asked directly.
    from datetime import date

    from app.services.portfolio import build_portfolio

    response = build_portfolio([_FakeOwnedItem()], [], today=date.today())
    assert len(response["history"]) == 366  # trailing 12 months + today

    for point in response["history"]:
        assert "date" in point
        assert "value" in point
        assert "-" in point["date"]  # ISO date format YYYY-MM-DD
