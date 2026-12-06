"""Hosted-book counting and limits (alpha plan M1.3, docs/PLAN_20261110_alpha_and_open_source.md).

Before this, a signed-in account could queue any number of jobs on our model key and nothing was
ever counted. Now, in strict mode, every new capture job is admitted or refused before its manifest
is written:

- an ordinary account's job is marked ``hosted`` and holds one book of its allowance while it runs;
- one book is counted when a job delivers a usable result, once per submission, so a retry or a
  retake of the same book is never charged twice and a failed job costs nothing;
- an account may have two jobs in progress (one running, one queued);
- all ordinary accounts together may start ``HOSTED_DAILY_JOB_CAP`` jobs per UTC day on our key;
- operators are never counted or limited, and development is not metered.

Every number is read from ``capture_jobs`` and ``hosted_book_ledger``, so a restart changes nothing.
Runs on SQLite. The same limits under real concurrent requests are in
``test_hosted_limits_postgres.py``, which needs a disposable PostgreSQL database.
"""
import hashlib
import io
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, UploadFile
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models import db_models
from app.models.capture import CaptureRetakeBeginRequest, CaptureSubmissionCreate
from app.models.db_models import CaptureAsset, CaptureEvent, CaptureJob, CaptureSubmission, HostedBookLedger
from app.models.premium import PremiumGradeResult
from app.services import capture_intake, capture_retake, entitlements, job_store
from app.services.capture_object_store import LocalCaptureObjectStore
from app.services.capture_result_ingester import ingest_capture_failure, ingest_capture_result
from app.services.capture_retry import CaptureRetryRequest, retry_capture_job

CAPTURE_TABLES = ("CaptureSubmission", "CaptureAuditReview", "CaptureAsset", "CaptureJob", "CaptureArtifact",
                  "CaptureEvent", "CaptureReplicationReceipt", "PremiumGradeRecord")
ACCOUNT_TABLES = ("UserAccount", "HostedBookLedger", "ServiceSwitch", "ProviderCredential")


def _jpeg(color):
    output = io.BytesIO()
    Image.new("RGB", (900, 1200), color).save(output, format="JPEG", quality=90)
    return output.getvalue()


PHOTOS = {"front_flat": _jpeg((120, 60, 30)), "back_flat": _jpeg((5, 10, 15))}


def make_engine(url, tables=CAPTURE_TABLES + ACCOUNT_TABLES):
    engine = create_engine(url)
    for name in tables:
        getattr(db_models, name).__table__.create(engine, checkfirst=True)
    return engine


@pytest.fixture
def db(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 'capture.db'}")
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    engine.dispose()


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPTURE_MIN_FREE_BYTES", "0")
    monkeypatch.setattr(job_store, "dispatch_capture_job",
                        lambda *args, **kwargs: job_store.CaptureDispatchReceipt("enqueued", "1-0"))
    return LocalCaptureObjectStore(tmp_path / "archive")


@pytest.fixture
def strict(monkeypatch):
    for key in ("APP_ENV", "ENVIRONMENT", "ENV", "DEALER_USER_IDS", "HOSTED_FIRST_RUN_BOOKS",
                "HOSTED_MAX_IN_FLIGHT_JOBS", "HOSTED_DAILY_JOB_CAP", "CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BETA_AUTH_STRICT", "true")
    monkeypatch.setenv("OPERATOR_USER_IDS", "robert")


async def book(db, store, user, name):
    """One book's photos, uploaded and not yet submitted."""
    created = capture_intake.create_submission(db, user, CaptureSubmissionCreate(client_submission_id=name))
    for slot, data in PHOTOS.items():
        await capture_intake.archive_slot(db, store, user, created.submission_id, slot, f"{name}-{slot}",
                                          UploadFile(filename="capture.jpg", file=io.BytesIO(data)), {}, None)
    return created.submission_id


async def submit(db, store, user, name):
    return capture_intake.complete_submission(db, store, user, await book(db, store, user, name))


def put_result(store, job_id, status="normal"):
    """The worker's result object for a job, written once. Returns (key, sha256)."""
    body = json.dumps(PremiumGradeResult(
        comic_id=f"comic-{job_id}", current_grade="8.5", potential_grade="9.0", grade_confidence=0.9,
        grade_confidence_status=status,
    ).model_dump(mode="json"), sort_keys=True).encode()
    digest, key = hashlib.sha256(body).hexdigest(), f"results/{job_id}.json"
    if store.head(key) is None:
        handle, path = store.staging_file()
        with handle:
            handle.write(body)
        store.put_immutable(path, key, digest, len(body), "application/json")
        path.unlink(missing_ok=True)
    return key, digest


def deliver(db, store, job_id, status="normal"):
    key, digest = put_result(store, job_id, status)
    return ingest_capture_result(db, store, job_id, key, digest, attempt_count=1)


def fail(db, job_id):
    assert ingest_capture_failure(db, {
        "job_id": job_id, "state": "failed", "error_class": "PipelineError", "attempt_count": "1",
        "failed_at": str(time.time()),
        "failure_json": json.dumps({"code": "pipeline_error", "message": "model timed out", "retryable": True}),
    })


def refused(call):
    with pytest.raises(HTTPException) as error:
        call()
    return error.value


def books(db, user):
    return entitlements.hosted_books(db, user)


def ledger(db):
    return [(row.user_id, row.kind, row.books, row.reason) for row in db.query(HostedBookLedger).order_by(HostedBookLedger.id)]


@pytest.mark.asyncio
async def test_an_ordinary_accounts_job_is_hosted_and_nothing_is_counted_until_it_delivers(db, store, strict):
    done = await submit(db, store, "alice", "book-1")
    assert done.state == "queued"
    assert db.query(CaptureJob).one().billing_mode == "hosted"
    assert ledger(db) == [("alice", "grant", 10, "first_run")]
    assert books(db, "alice") == {"granted": 10, "used": 0, "remaining": 10}


@pytest.mark.asyncio
async def test_a_delivered_book_is_counted_once(db, store, strict):
    done = await submit(db, store, "alice", "book-1")
    assert deliver(db, store, done.job_id)
    assert not deliver(db, store, done.job_id)          # the same result arriving again
    assert books(db, "alice") == {"granted": 10, "used": 1, "remaining": 9}
    row = db.query(HostedBookLedger).filter_by(kind="consume").one()
    assert (row.user_id, row.books, row.reason, row.job_id, row.submission_id) == (
        "alice", 1, "delivered", done.job_id, done.submission_id)


@pytest.mark.asyncio
async def test_a_failed_job_costs_nothing_and_its_retry_is_charged_once(db, store, strict):
    first = await submit(db, store, "alice", "book-1")
    fail(db, first.job_id)
    assert books(db, "alice")["used"] == 0
    retried = retry_capture_job(db, store, "alice", first.job_id, CaptureRetryRequest())
    assert retried.job_id != first.job_id
    assert db.query(CaptureJob).filter_by(id=retried.job_id).one().billing_mode == "hosted"
    assert deliver(db, store, retried.job_id)
    assert books(db, "alice") == {"granted": 10, "used": 1, "remaining": 9}
    assert db.query(HostedBookLedger).filter_by(kind="consume").count() == 1


@pytest.mark.asyncio
async def test_a_result_graded_without_the_models_is_not_counted(db, store, strict):
    done = await submit(db, store, "alice", "book-1")
    assert deliver(db, store, done.job_id, status="degraded_no_vlm")
    assert db.query(CaptureJob).one().state == "complete"
    assert books(db, "alice") == {"granted": 10, "used": 0, "remaining": 10}


@pytest.mark.asyncio
async def test_a_submit_is_refused_when_the_included_books_are_used(db, store, strict, monkeypatch):
    monkeypatch.setenv("HOSTED_FIRST_RUN_BOOKS", "2")
    for name in ("book-1", "book-2"):
        assert deliver(db, store, (await submit(db, store, "alice", name)).job_id)
    third = await book(db, store, "alice", "book-3")
    error = refused(lambda: capture_intake.complete_submission(db, store, "alice", third))
    assert error.status_code == 402
    assert error.detail["code"] == "hosted_books_used_up"
    assert error.detail["hosted_books"] == {"granted": 2, "used": 2, "remaining": 0}
    db.rollback()
    assert db.query(CaptureJob).count() == 2            # no job, and the photos stay a draft
    assert db.query(CaptureSubmission).filter_by(id=third).one().state != "queued"
    manifests = [path for path in store.objects_dir.rglob("manifest.json") if third in path.as_posix()]
    assert manifests == []                              # refused before anything is written
    assert len(list(store.objects_dir.rglob("manifest.json"))) == 2


@pytest.mark.asyncio
async def test_a_book_in_progress_holds_its_allowance(db, store, strict, monkeypatch):
    monkeypatch.setenv("HOSTED_FIRST_RUN_BOOKS", "1")
    first = await submit(db, store, "alice", "book-1")
    second = await book(db, store, "alice", "book-2")
    error = refused(lambda: capture_intake.complete_submission(db, store, "alice", second))
    assert (error.status_code, error.detail["code"]) == (429, "hosted_books_in_progress")
    db.rollback()
    fail(db, first.job_id)                              # a failed job gives the book back
    assert capture_intake.complete_submission(db, store, "alice", second).state == "queued"


@pytest.mark.asyncio
async def test_one_running_and_one_queued_job_per_account(db, store, strict):
    first = await submit(db, store, "alice", "book-1")
    await submit(db, store, "alice", "book-2")
    db.query(CaptureJob).filter_by(id=first.job_id).update({"state": "running"})
    db.commit()
    third = await book(db, store, "alice", "book-3")
    error = refused(lambda: capture_intake.complete_submission(db, store, "alice", third))
    assert (error.status_code, error.detail["code"]) == (429, "job_limit_reached")
    assert error.detail["jobs_in_progress"] == 2
    db.rollback()
    # Another account is not affected, and a repeat of an accepted submit is answered, not refused.
    assert (await submit(db, store, "bob", "book-1")).state == "queued"
    assert capture_intake.complete_submission(db, store, "alice", first.submission_id).job_id == first.job_id
    db.query(CaptureJob).filter_by(id=first.job_id).update({"state": "queued"})
    db.commit()
    assert deliver(db, store, first.job_id)
    assert capture_intake.complete_submission(db, store, "alice", third).state == "queued"


@pytest.mark.asyncio
async def test_the_daily_cap_is_shared_by_ordinary_accounts_and_resets_at_utc_midnight(db, store, strict, monkeypatch):
    monkeypatch.setenv("HOSTED_DAILY_JOB_CAP", "2")
    await submit(db, store, "alice", "book-1")
    await submit(db, store, "bob", "book-1")
    waiting = await book(db, store, "carol", "book-1")
    error = refused(lambda: capture_intake.complete_submission(db, store, "carol", waiting))
    assert (error.status_code, error.detail["code"]) == (429, "hosted_daily_cap_reached")
    assert 0 < int(error.headers["Retry-After"]) <= 86_400
    db.rollback()
    owner = await submit(db, store, "robert", "book-1")  # the owner's own books are outside the cap
    assert db.query(CaptureJob).filter_by(id=owner.job_id).one().billing_mode == "operator"
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    db.query(CaptureJob).filter(CaptureJob.billing_mode == "hosted").update({"created_at": yesterday})
    db.commit()
    assert capture_intake.complete_submission(db, store, "carol", waiting).state == "queued"


def test_the_defaults_are_the_alpha_numbers(strict):
    from app.services import hosted_limits

    assert entitlements.first_run_books() == 10         # books per new account
    assert hosted_limits.max_jobs_in_progress() == 2    # one running and one queued
    assert hosted_limits.daily_job_cap() == 10          # Robert, 10 Nov 2026


@pytest.mark.asyncio
async def test_a_cap_of_zero_stops_hosted_grading_for_ordinary_accounts_only(db, store, strict, monkeypatch):
    monkeypatch.setenv("HOSTED_DAILY_JOB_CAP", "0")
    waiting = await book(db, store, "alice", "book-1")
    error = refused(lambda: capture_intake.complete_submission(db, store, "alice", waiting))
    assert error.detail["code"] == "hosted_daily_cap_reached"
    db.rollback()
    assert (await submit(db, store, "robert", "book-1")).state == "queued"


@pytest.mark.asyncio
async def test_operators_are_never_counted_or_limited(db, store, strict):
    jobs = [await submit(db, store, "robert", f"book-{n}") for n in range(4)]   # past the two-job limit
    assert {job.billing_mode for job in db.query(CaptureJob)} == {"operator"}
    assert deliver(db, store, jobs[0].job_id)
    assert db.query(HostedBookLedger).count() == 0
    assert db.query(db_models.UserAccount).count() == 0


@pytest.mark.asyncio
async def test_limits_are_read_from_the_database_so_a_restart_changes_nothing(db, store, strict, monkeypatch):
    monkeypatch.setenv("HOSTED_FIRST_RUN_BOOKS", "1")
    assert deliver(db, store, (await submit(db, store, "alice", "book-1")).job_id)
    await submit(db, store, "bob", "book-1")
    waiting = await book(db, store, "alice", "book-2")
    url = str(db.get_bind().url)
    db.close()
    db.get_bind().dispose()

    restarted = create_engine(url)                      # a new process sees the same state
    with sessionmaker(bind=restarted)() as fresh:
        assert books(fresh, "alice") == {"granted": 1, "used": 1, "remaining": 0}
        error = refused(lambda: capture_intake.complete_submission(fresh, store, "alice", waiting))
        assert error.detail["code"] == "hosted_books_used_up"
        fresh.rollback()
        assert fresh.query(CaptureJob).filter_by(user_id="bob", state="queued").one().billing_mode == "hosted"
    restarted.dispose()


@pytest.mark.asyncio
async def test_a_retry_is_refused_while_the_allowance_is_held_by_another_book(db, store, strict, monkeypatch):
    monkeypatch.setenv("HOSTED_FIRST_RUN_BOOKS", "1")
    first = await submit(db, store, "alice", "book-1")
    fail(db, first.job_id)
    await submit(db, store, "alice", "book-2")           # takes the one book
    error = refused(lambda: retry_capture_job(db, store, "alice", first.job_id, CaptureRetryRequest()))
    assert (error.status_code, error.detail["code"]) == (429, "hosted_books_in_progress")
    db.rollback()
    assert db.query(CaptureJob).filter_by(submission_id=first.submission_id).count() == 1


@pytest.mark.asyncio
async def test_a_retake_is_admitted_like_any_job_and_the_book_is_charged_once(db, store, strict, monkeypatch):
    first = await submit(db, store, "alice", "book-1")
    front = db.query(CaptureAsset).filter_by(slot="front_flat", state="current").one()
    parent = db.query(CaptureJob).filter_by(id=first.job_id).one()
    parent.state = "failed"
    parent.error_message = json.dumps({
        "code": "input_quality", "message": "front flat: blur", "retryable": False, "can_acknowledge": False,
        "issues": [{"slot": "front_flat", "sha256": front.sha256, "quality_gate": {
            "overall_score": 1, "passed": False, "verdict": "block", "allowed": False,
            "checked_at": "2026-09-07T00:00:00Z", "policy_version": "gate-v-test",
            "issues": [{"issue": "blur", "severity": "severe", "score": 1}]}}],
    })
    db.query(CaptureSubmission).filter_by(id=first.submission_id).one().state = "failed"
    db.commit()
    blurred = SimpleNamespace(slot="front_flat", sha256=front.sha256, quality_gate=SimpleNamespace(
        verdict="block", policy_version="gate-v-test", failing_checks=[SimpleNamespace(issue="blur")]))
    monkeypatch.setattr(capture_retake, "get_upload_quality_gate", lambda: SimpleNamespace(policy_version="gate-v-test"))
    monkeypatch.setattr(capture_retake, "inspect_capture_quality", lambda *_: {})
    monkeypatch.setattr(capture_retake, "_current_issues", lambda *_: [blurred])
    plan = capture_retake.begin_plan(db, store, "alice", first.submission_id,
                                     CaptureRetakeBeginRequest(source_job_id=first.job_id))
    await capture_intake.archive_slot(db, store, "alice", first.submission_id, "front_flat", "front-retake",
                                      UploadFile(filename="capture.jpg", file=io.BytesIO(_jpeg((0, 200, 0)))),
                                      {}, None, plan.plan_id)
    monkeypatch.setattr(capture_retake, "_current_issues", lambda *_: [])

    monkeypatch.setenv("HOSTED_DAILY_JOB_CAP", "1")      # today's one job was the failed parent
    error = refused(lambda: capture_retake.complete_plan(
        db, store, "alice", first.submission_id, plan.plan_id, plan.plan_hash, {}))
    assert error.detail["code"] == "hosted_daily_cap_reached"
    db.rollback()
    assert db.query(CaptureJob).count() == 1
    assert db.query(CaptureEvent).filter_by(event_type=capture_retake.COMPLETED_EVENT).count() == 0

    monkeypatch.setenv("HOSTED_DAILY_JOB_CAP", "5")
    child = capture_retake.complete_plan(db, store, "alice", first.submission_id, plan.plan_id, plan.plan_hash, {})
    assert db.query(CaptureJob).filter_by(id=child.job_id).one().billing_mode == "hosted"
    assert deliver(db, store, child.job_id)
    assert books(db, "alice") == {"granted": 10, "used": 1, "remaining": 9}


@pytest.mark.asyncio
async def test_development_is_not_metered(tmp_path, store, monkeypatch):
    for key in ("BETA_AUTH_STRICT", "ENVIRONMENT", "ENV", "OPERATOR_USER_IDS", "DEALER_USER_IDS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("HOSTED_DAILY_JOB_CAP", "0")
    engine = make_engine(f"sqlite:///{tmp_path / 'dev.db'}", tables=CAPTURE_TABLES)   # no account tables at all
    with sessionmaker(bind=engine)() as session:
        jobs = [await submit(session, store, "dev-user", f"book-{n}") for n in range(3)]
        assert {job.billing_mode for job in session.query(CaptureJob)} == {None}
        assert deliver(session, store, jobs[0].job_id)
    engine.dispose()
