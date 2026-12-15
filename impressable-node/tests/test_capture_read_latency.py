"""A slow read must not hold other GradeCast requests on the server loop."""

import asyncio
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, inspect

from app.api import routes_capture, routes_capture_audit
from app.models.db_models import CaptureAsset, CaptureAuditReview, PremiumGradeRecord
from app.services import capture_audit_queue as queue
from tests.test_capture_audit_queue import db, seed, store  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("page", ["queue", "review", "photo"])
async def test_health_responds_during_capture_read(page, db, store, monkeypatch):
    sub, _ = seed(db)
    asset = db.query(CaptureAsset).filter_by(submission_id=sub.id, slot="front_flat").one()
    path = {"queue": "audit-queue", "review": f"{sub.id}/review",
            "photo": f"{sub.id}/assets/{asset.id}"}[page]
    app = FastAPI()
    app.include_router(routes_capture.router)
    app.dependency_overrides[routes_capture.get_db] = lambda: db
    app.dependency_overrides[routes_capture.get_current_user] = lambda: {"user_id": "owner"}
    monkeypatch.setattr(routes_capture.limiter, "enabled", False)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    outcomes = []

    def slow_read(*args, **kwargs):
        loop.call_soon_threadsafe(started.set)
        # Only a watchdog. The assertion is about ordering, not elapsed time.
        outcomes.append(release.wait(timeout=2))
        return original(*args, **kwargs)

    if page == "queue":
        original = queue.list_queue
        monkeypatch.setattr(queue, "list_queue", slow_read)
    else:
        original = store.read
        for dependency in (routes_capture.capture_store, routes_capture_audit.get_capture_object_store):
            app.dependency_overrides[dependency] = lambda: SimpleNamespace(read=slow_read)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        pending = asyncio.create_task(client.get("/capture-submissions/" + path))
        try:
            await asyncio.wait_for(started.wait(), 5)
            assert (await client.get("/health")).status_code == 200
        finally:
            release.set()
            response = await pending
    assert response.status_code == 200
    assert outcomes and all(outcomes), "The read blocked the request loop until the watchdog fired"


def test_initial_review_reads_the_result_once(db, store):
    sub, job = seed(db)
    keys = []

    def read(key):
        keys.append(key)
        return store.read(key)

    response = queue.read_review(db, SimpleNamespace(read=read), "owner", sub.id)
    assert response["cases"] and "cover_outlines" in response
    assert keys == [job.result_object_key]


def test_queue_does_not_load_full_saved_reviews_or_grade_reports(db):
    sub, job = seed(db)
    db.add(CaptureAuditReview(
        submission_id=sub.id, user_id="owner", job_id=job.id, version=3, state="completed",
        title="Example", last_mutation_id=str(uuid4()), last_mutation_hash="0" * 64,
        snapshot={"reviewed": 14, "total": 18, "history": "x" * 50000},
    ))
    db.add(PremiumGradeRecord(
        user_id="owner", comic_id=sub.id, submission_id=sub.id, status="confirmed",
        current_grade=5, grade_result={"current_grade": "4.5", "details": "x" * 50000},
        model_versions={}, policy_version="test", telemetry_snapshot={"trace": "x" * 50000},
    ))
    db.commit()
    db.expunge_all()
    loaded = []

    @event.listens_for(db, "loaded_as_persistent")
    def remember_payloads(session, row):
        if isinstance(row, (CaptureAuditReview, PremiumGradeRecord)):
            loaded.append(row)

    item, = queue.list_queue(db, "owner", "completed", None, 50)["items"]
    assert (item["version"], item["reviewed"], item["total"], item["grade"]) == (3, 14, 18, "4.5")
    for row in loaded:
        fields = {"snapshot"} if isinstance(row, CaptureAuditReview) else {"grade_result", "telemetry_snapshot"}
        assert fields <= inspect(row).unloaded, "Queue hydrated an entire review or grade"


def test_queue_counters_never_follow_a_replaced_job(db):
    sub, _ = seed(db)
    db.add(CaptureAuditReview(
        submission_id=sub.id, user_id="owner", job_id=str(uuid4()), version=7, state="completed",
        title="Old review", last_mutation_id=str(uuid4()), last_mutation_hash="0" * 64,
        snapshot={"reviewed": 33, "total": 45},
    ))
    db.commit()
    item, = queue.list_queue(db, "owner", "all", None, 50)["items"]
    assert item["state"] == "ready" and item["title"] != "Old review"
    assert (item["version"], item["reviewed"], item["total"], item["grade"]) == (0, 0, 0, None)
