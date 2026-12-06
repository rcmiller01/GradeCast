"""Hosted-book limits under real concurrent requests (alpha plan M1.3).

SQLite cannot show that two requests arriving at once are both counted, so these run only against
an explicitly supplied, disposable, local PostgreSQL database:

    HOSTED_LIMITS_TEST_DATABASE_URL=postgresql://USER@127.0.0.1:PORT/hosted_limits_test_1

The database must be local, be named ``hosted_limits_test_*`` and start empty. Without the setting
every test here is skipped. ``test_hosted_limits.py`` covers the rules themselves on SQLite.
Forgejo runs this module and the PriceCharting overlap test in separate databases in one
temporary cluster. To reproduce on Debian/Ubuntu, run from impressable-node with the project's
Python environment active: ``pg_virtualenv bash ../scripts/ci/postgres-races.sh``.
"""
import asyncio
import importlib.util
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import HTTPException
from sqlalchemy import Column, MetaData, Table, create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.models import db_models
from app.models.db_models import CaptureJob, HostedBookLedger, UserAccount
from app.services import capture_intake, entitlements, job_store
from app.services.capture_object_store import LocalCaptureObjectStore
from tests.test_hosted_limits import ACCOUNT_TABLES, CAPTURE_TABLES, book, deliver, put_result

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations" / "versions"


def _migration(name):
    spec = importlib.util.spec_from_file_location(name, MIGRATIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _apply(engine, step):
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            step()


def _create_capture_tables(engine):
    """The capture tables as the models define them. A table they only point at (``collections``,
    which needs pgvector) becomes a one-column stand-in, so a plain PostgreSQL is enough."""
    wanted = [getattr(db_models, name).__table__ for name in CAPTURE_TABLES]
    stand_ins = MetaData()
    for table in wanted:
        for key in table.foreign_keys:
            target = key.column.table
            if target not in wanted and target.name not in stand_ins.tables:
                Table(target.name, stand_ins, Column(key.column.name, key.column.type, primary_key=True))
    stand_ins.create_all(engine)
    db_models.Base.metadata.create_all(engine, tables=wanted)


@pytest.fixture(scope="module")
def engine():
    value = os.getenv("HOSTED_LIMITS_TEST_DATABASE_URL")
    if not value:
        pytest.skip("requires an explicitly provisioned disposable local test database")
    url = make_url(value)
    if url.host not in {"localhost", "127.0.0.1"} or not (url.database or "").startswith("hosted_limits_test_"):
        pytest.fail("refusing any database outside the disposable local hosted_limits_test_* scope")
    engine = create_engine(url, pool_size=20, max_overflow=0)
    if inspect(engine).get_table_names():
        pytest.fail("the disposable test database must start empty")
    # The capture tables as the models define them, then the two account migrations as written, so
    # migrations 028 and 029 are exercised on PostgreSQL itself.
    _create_capture_tables(engine)
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE capture_jobs DROP COLUMN IF EXISTS billing_mode"))
    _apply(engine, _migration("028_hosted_book_ledger").upgrade)
    _apply(engine, _migration("029_hosted_limits").upgrade)
    # Migrations above own these two tables. Create the other admission dependencies
    # from the same inventory the per-test cleanup uses.
    for name in ACCOUNT_TABLES:
        if name not in {"UserAccount", "HostedBookLedger"}:
            getattr(db_models, name).__table__.create(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def pg(engine, tmp_path, monkeypatch):
    with engine.begin() as connection:
        for name in reversed(CAPTURE_TABLES + ACCOUNT_TABLES):
            connection.execute(text(f"TRUNCATE TABLE {getattr(db_models, name).__tablename__} CASCADE"))
    for key in ("APP_ENV", "ENVIRONMENT", "ENV", "DEALER_USER_IDS", "HOSTED_FIRST_RUN_BOOKS",
                "HOSTED_MAX_IN_FLIGHT_JOBS", "HOSTED_DAILY_JOB_CAP", "CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BETA_AUTH_STRICT", "true")
    monkeypatch.setenv("OPERATOR_USER_IDS", "robert")
    monkeypatch.setenv("CAPTURE_MIN_FREE_BYTES", "0")
    monkeypatch.setattr(job_store, "dispatch_capture_job",
                        lambda *args, **kwargs: job_store.CaptureDispatchReceipt("enqueued", "1-0"))
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    return factory, LocalCaptureObjectStore(tmp_path / "archive")


def prepare(factory, store, books_by_user, prefix="book"):
    """Upload every book's photos first, one at a time, and return [(user, submission_id)]."""
    ready = []
    with factory() as db:
        for user, count in books_by_user.items():
            for index in range(count):
                ready.append((user, asyncio.run(book(db, store, user, f"{prefix}-{index}"))))
    return ready


def together(factory, calls):
    """Run every call at the same moment, each in its own session. Returns results or refusal codes."""
    barrier = Barrier(len(calls))

    def run(call):
        with factory() as db:
            barrier.wait(timeout=30)
            try:
                return call(db)
            except HTTPException as refusal:
                db.rollback()
                return refusal.detail["code"]

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(run, calls))


def submit_all(factory, store, ready):
    return together(factory, [
        (lambda db, user=user, sid=sid: capture_intake.complete_submission(db, store, user, sid).job_id)
        for user, sid in ready])


def test_migrations_028_and_029_run_on_postgres_and_029_goes_down_and_up(engine):
    columns = lambda table: {column["name"] for column in inspect(engine).get_columns(table)}
    indexes = lambda: {index["name"] for index in inspect(engine).get_indexes("hosted_book_ledger")}
    assert "billing_mode" in columns("capture_jobs") and "submission_id" in columns("hosted_book_ledger")
    assert {"uq_hosted_book_first_run", "uq_hosted_book_consume_job", "uq_hosted_book_consume_submission"} <= indexes()
    step = _migration("029_hosted_limits")
    _apply(engine, step.downgrade)
    assert "billing_mode" not in columns("capture_jobs") and "submission_id" not in columns("hosted_book_ledger")
    assert "uq_hosted_book_consume_submission" not in indexes()
    _apply(engine, step.upgrade)
    assert "billing_mode" in columns("capture_jobs") and "submission_id" in columns("hosted_book_ledger")


def test_many_accounts_at_once_cannot_pass_the_daily_cap(pg, monkeypatch):
    factory, store = pg
    monkeypatch.setenv("HOSTED_DAILY_JOB_CAP", "3")
    outcomes = submit_all(factory, store, prepare(factory, store, {f"user-{n}": 1 for n in range(10)}))
    assert sorted(o for o in outcomes if o == "hosted_daily_cap_reached") == ["hosted_daily_cap_reached"] * 7
    with factory() as db:
        assert db.query(CaptureJob).filter_by(billing_mode="hosted").count() == 3


def test_one_account_sending_many_books_at_once_gets_two_jobs(pg):
    factory, store = pg
    outcomes = submit_all(factory, store, prepare(factory, store, {"alice": 8}))
    assert outcomes.count("job_limit_reached") == 6
    with factory() as db:
        assert db.query(CaptureJob).filter_by(user_id="alice").count() == 2


def test_one_account_cannot_overdraw_its_last_book_at_once(pg, monkeypatch):
    factory, store = pg
    monkeypatch.setenv("HOSTED_FIRST_RUN_BOOKS", "1")
    ready = prepare(factory, store, {"alice": 6})
    with factory() as db:                                # the account exists, so nothing but the
        entitlements.ensure_account(db, "alice")         # admission lock makes the requests take turns
        db.commit()
    monkeypatch.setenv("HOSTED_MAX_IN_FLIGHT_JOBS", "6")
    outcomes = submit_all(factory, store, ready)
    assert outcomes.count("hosted_books_in_progress") == 5
    with factory() as db:
        assert db.query(CaptureJob).filter_by(user_id="alice", billing_mode="hosted").count() == 1


def test_two_accounts_at_once_do_not_share_an_allowance_or_a_job_limit(pg):
    factory, store = pg
    outcomes = submit_all(factory, store, prepare(factory, store, {"alice": 2, "bob": 2}))
    assert not [o for o in outcomes if o in {"job_limit_reached", "hosted_books_in_progress", "hosted_books_used_up"}]
    with factory() as db:
        assert db.query(CaptureJob).filter_by(billing_mode="hosted").count() == 4
        for user in ("alice", "bob"):
            assert entitlements.hosted_books(db, user) == {"granted": 10, "used": 0, "remaining": 10}


def test_an_account_seen_for_the_first_time_by_many_requests_gets_one_row_and_one_grant(pg):
    factory, _ = pg

    def first_sight(db):
        entitlements.ensure_account(db, "newcomer", "newcomer@example.com")
        db.commit()
        return "ok"

    assert together(factory, [first_sight] * 12) == ["ok"] * 12
    with factory() as db:
        assert db.query(UserAccount).filter_by(user_id="newcomer").count() == 1
        assert db.query(HostedBookLedger).filter_by(user_id="newcomer", reason="first_run").count() == 1


def test_the_same_result_arriving_twice_at_once_is_counted_once(pg):
    factory, store = pg
    (user, sid), = prepare(factory, store, {"alice": 1})
    with factory() as db:
        job_id = capture_intake.complete_submission(db, store, user, sid).job_id
    put_result(store, job_id)                            # the result object exists before the race
    deliver_once = lambda session: deliver(session, store, job_id)
    outcomes = together(factory, [deliver_once] * 6)
    assert outcomes.count(True) == 1 and outcomes.count(False) == 5
    with factory() as db:
        assert db.query(HostedBookLedger).filter_by(kind="consume").count() == 1
        assert entitlements.hosted_books(db, "alice") == {"granted": 10, "used": 1, "remaining": 9}


# Verification finding F9 (docs/verification/README.md): the same book submitted twice at once.

@pytest.mark.parametrize("who", ["ordinary", "operator", "development"])
def test_the_same_book_submitted_many_times_at_once_gets_one_job(pg, monkeypatch, who):
    """Four /complete calls for one submission, arriving together, must end as one job and one
    manifest, with every caller told the same job id. Before the fix each call created its own job,
    so one book ran paid inference more than once."""
    factory, store = pg
    if who == "development":
        monkeypatch.delenv("BETA_AUTH_STRICT")
        monkeypatch.setenv("APP_ENV", "development")
    for round_ in range(6):
        user = "robert" if who == "operator" else f"{who}-{round_}"
        (_, sid), = prepare(factory, store, {user: 1}, prefix=f"round-{round_}")
        answers = together(factory, [
            (lambda db, u=user, s=sid: capture_intake.complete_submission(db, store, u, s).job_id)] * 4)
        with factory() as db:
            jobs = [job.id for job in db.query(CaptureJob).filter_by(submission_id=sid)]
        manifests = [path for path in store.objects_dir.rglob("manifest.json") if sid in path.as_posix()]
        assert (len(jobs), len(set(answers)), len(manifests)) == (1, 1, 1), (who, round_, answers)
        assert answers[0] == jobs[0]
