"""Run only against an explicitly supplied disposable local PostgreSQL database."""

from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import sessionmaker

from app.models.human_link_truth import SnapshotCommand, SubmissionBinding
from app.models.human_link_truth_db import HumanLinkBinding, HumanLinkCopy, HumanLinkEvent
from app.models.db_models import CaptureAsset
from app.services import human_link_truth as truth
from tests.test_human_link_truth import (
    OWNER, admitted_copy, enrollment, import_document, initialize, receipt_document, register, seed_capture,
)


@pytest.fixture(scope="module")
def pg():
    value = os.getenv("HUMAN_LINK_TEST_DATABASE_URL")
    if not value:
        pytest.skip("requires explicitly provisioned disposable local test database")
    url = make_url(value)
    if url.host not in {"localhost", "127.0.0.1"} or url.port != 5434 or not url.database.startswith("human_link_test_"):
        pytest.fail("refusing any database outside disposable local human_link_test_* scope")
    engine = create_engine(url)
    if inspect(engine).get_table_names():
        pytest.fail("disposable test database must start empty")
    module = initialize(engine)
    yield engine, module
    engine.dispose()


def test_postgres_migration_up_down_up(pg):
    engine, migration = pg
    assert "human_link_events" in inspect(engine).get_table_names()
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
    assert not any(name.startswith("human_link_") for name in inspect(engine).get_table_names())
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
    assert "human_link_events" in inspect(engine).get_table_names()


def test_postgres_compare_and_swap_has_one_winner(pg, monkeypatch):
    engine, _ = pg
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    with factory() as db:
        sids = [seed_capture(db), seed_capture(db)]
        copy_id = register(db)["physical_copy_id"]
        db.commit()
    original_append = truth._append
    barrier = Barrier(2, timeout=10)
    def synchronized_append(*args, **kwargs):
        barrier.wait()
        return original_append(*args, **kwargs)
    monkeypatch.setattr(truth, "_append", synchronized_append)
    def bind(sid):
        with factory() as db:
            try:
                result = truth.bind_submission(db, OWNER, copy_id, SubmissionBinding(
                    client_event_id=str(uuid4()), expected_sequence=1, submission_id=sid,
                    confirmation="owner_confirmed_same_physical_copy", reason="concurrent synthetic binding"))
                db.commit()
                return result["sequence"]
            except truth.HumanLinkError:
                db.rollback()
                return "conflict"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(bind, sids))
    assert sorted(map(str, results)) == ["2", "conflict"]
    with factory() as db:
        assert db.query(HumanLinkBinding).filter_by(physical_copy_id=copy_id).count() == 1
        assert db.query(HumanLinkEvent).filter_by(physical_copy_id=copy_id).count() == 2
        assert truth.read_copy(db, OWNER, copy_id)["sequence"] == 2


def test_postgres_every_immutable_table_rejects_bulk_update_and_delete(pg, tmp_path):
    engine, migration = pg
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    with factory() as db:
        data = [admitted_copy(db, tmp_path) for _ in range(3)]
        truth.freeze_enrollment(db, OWNER, enrollment([item[0] for item in data]))
        db.commit()
        for table in migration.IMMUTABLE:
            assert db.execute(text(f"SELECT count(*) FROM {table}")).scalar() > 0
            for statement in (f"UPDATE {table} SET user_id = user_id", f"DELETE FROM {table}"):
                with pytest.raises(DatabaseError, match="append-only"):
                    db.execute(text(statement))
                db.rollback()
        for statement in (
            "UPDATE human_link_copies SET user_id = 'forged-owner'",
            "UPDATE human_link_copies SET enrollment_id = NULL WHERE enrollment_id IS NOT NULL",
            "UPDATE human_link_copies SET enrollment_role = 'validation' WHERE enrollment_role = 'development'",
        ):
            with pytest.raises(DatabaseError, match="immutable"):
                db.execute(text(statement))
            db.rollback()
        assert truth.read_copy(db, OWNER, data[0][0])["sequence"] == 4


def test_postgres_concurrent_enrollments_cannot_reuse_same_evidence(pg, tmp_path):
    engine, _ = pg
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    with factory() as db:
        data = [admitted_copy(db, tmp_path) for _ in range(6)]
        shared_native_hash = data[0][2].payload["source"]["views"][0]["native_sha256"]
        copy_id, sid, _ = data[3]
        db.query(CaptureAsset).filter_by(submission_id=sid).first().sha256 = shared_native_hash
        db.flush()
        for view in truth.capture_source_snapshot(db, OWNER, sid)["views"]:
            import_document(db, receipt_document(db, sid, view), tmp_path)
        truth.snapshot_submission(db, OWNER, copy_id, SnapshotCommand(
            client_event_id=str(uuid4()), expected_sequence=3, submission_id=sid))
        bodies = [enrollment([row[0] for row in data[:3]]), enrollment([row[0] for row in data[3:]])]
        bodies[1].members[0].expected_sequence = 4
        db.commit()
    barrier = Barrier(2, timeout=10)
    def enroll(body):
        with factory() as db:
            barrier.wait()
            try:
                result = truth.freeze_enrollment(db, OWNER, body)
                db.commit()
                assert truth.freeze_enrollment(db, OWNER, body)["idempotent"]
                return "accepted"
            except truth.HumanLinkError as exc:
                db.rollback()
                assert "reused across" in str(exc)
                return "conflict"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(enroll, bodies))
    assert sorted(results) == ["accepted", "conflict"]
    with factory() as db:
        assert db.query(HumanLinkCopy).filter(
            HumanLinkCopy.id.in_([row[0] for row in data]), HumanLinkCopy.enrollment_id.is_not(None),
        ).count() == 3
