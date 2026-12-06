"""Delete forever removes the whole book: its grades, audit, defect photos and capture records.

DESIGN.md promises a comic is "deleted forever, along with their grades, defect photos and price
history". Until 2026-12-05 only the collections row, its ORM children and the price tables went;
grade records, audit sessions, physical-defect links, the capture submission and its stored photos
stayed. Robert decided on 2026-12-05 that they go too.

Kept on purpose: ``hosted_book_ledger`` (the books an account has used; deleting a comic must not
hand back allowance) and ``problem_reports`` (a report already sent to the operator).
"""

import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Float, Integer, Numeric, select

from app.models import db_models
from app.models.db_models import Collection
from app.services import capture_object_store
from app.services.capture_intake import _opaque_user_key
from app.services.capture_object_store import LocalCaptureObjectStore

UTC = timezone.utc
NOW = datetime(2026, 10, 9, 12, 0, tzinfo=UTC)
USER = "user-1"
OTHER = "user-2"
MODELS = {mapper.local_table.name: mapper.class_ for mapper in db_models.Base.registry.mappers}

# Every table a captured book has rows in, and whether Delete forever removes them.
REMOVED = ("capture_submissions", "capture_jobs", "capture_assets", "capture_artifacts", "capture_audit_reviews",
           "capture_events", "capture_replication_receipts", "capture_result_emails", "premium_grade_records",
           "grade_feedback", "audit_sessions", "audit_proposals", "audit_events", "physical_defect_instances",
           "physical_defect_observations", "physical_defect_link_events")
KEPT = ("hosted_book_ledger", "problem_reports")


@pytest.fixture
def factory(request, monkeypatch):
    """SQLite, or the disposable local PostgreSQL named by WHOLE_BOOK_TEST_DATABASE_URL (a database
    called ``whole_book_test_*``; its public schema is dropped first). PostgreSQL checks the tuple
    IN lists and UUID comparisons the purge relies on."""
    url = os.getenv("WHOLE_BOOK_TEST_DATABASE_URL")
    if not url:
        yield request.getfixturevalue("sqlite_db")
        return
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    from tests.sqlite_db import use_sqlite

    target = make_url(url)
    if target.host not in {"localhost", "127.0.0.1"} or not (target.database or "").startswith("whole_book_test_"):
        raise RuntimeError("refusing any database outside the disposable local whole_book_test_* scope")
    monkeypatch.setattr(Collection.__table__.c.cover_embedding, "type", JSON())   # a plain PostgreSQL has no pgvector
    engine = create_engine(target)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    db_models.Base.metadata.create_all(engine)
    yield use_sqlite(monkeypatch, engine)
    engine.dispose()


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = LocalCaptureObjectStore(tmp_path / "archive")
    monkeypatch.setattr(capture_object_store, "_capture_store", store)
    return store


def _rd():
    from app.services import recently_deleted

    return recently_deleted


# Values the tables' CHECK constraints accept, for required columns the test does not care about.
VALID = {
    "capture_submissions": {"state": "audit_ready", "retention_state": "audited"},
    "capture_jobs": {"max_attempts": 3, "attempt_count": 0, "execution_generation": 0},
    "capture_assets": {"state": "current", "slot": "front_flat"},
    "capture_audit_reviews": {"state": "completed", "version": 1},
    "capture_events": {"sequence": 0},
    "capture_result_emails": {"kind": "ready", "state": "sent"},
    "premium_grade_records": {"status": "draft"},
    "grade_feedback": {"feedback_type": "incorrect_grade"},
    "audit_sessions": {"status": "complete", "sync_state": "synced", "view": "front_flat"},
    "audit_proposals": {"status": "accepted"},
    "audit_events": {"online_state": "online", "sync_status": "synced", "view": "front_flat"},
    "physical_defect_instances": {"link_status": "singleton", "state": "active"},
    "physical_defect_observations": {"membership_state": "assigned", "view": "front_flat",
                                     "source_kind": "automatic"},
    "physical_defect_link_events": {"event_type": "physical_defect_created", "link_method": "system_singleton"},
    "hosted_book_ledger": {"books": 1, "kind": "consume"},
}


def _filler(column):
    """A value for a required column the test does not care about."""
    valid = VALID.get(column.table.name, {})
    if column.key in valid:
        return valid[column.key]
    kind = column.type
    if isinstance(kind, Boolean):
        return False
    if isinstance(kind, (Integer, BigInteger)):
        return 1
    if isinstance(kind, (Float, Numeric)):
        return Decimal("1")
    if isinstance(kind, DateTime):
        return NOW
    if isinstance(kind, JSON):
        return {}
    text = f"{column.name}-{uuid.uuid4().hex[:12]}"
    length = getattr(kind, "length", None)
    return text[-length:] if length else text          # the tail keeps the unique part


def make(db, table, **fields):
    """Add one row with every required column filled; returns its primary key value."""
    model = MODELS[table]
    for column in model.__table__.columns:
        if column.key in fields or column.nullable or column.default is not None or column.server_default is not None:
            continue
        if column.primary_key and column.autoincrement is True and isinstance(column.type, Integer):
            continue
        fields[column.key] = _filler(column)
    row = model(**fields)
    db.add(row)
    db.flush()
    return {"table": table, "pk": [getattr(row, c.key) for c in model.__table__.primary_key.columns]}


def put_file(store, key, data=b"photo"):
    path = store.objects_dir / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return key


def build_book(factory, store, owner, job_state="complete"):
    """A captured comic in the collection with a row in every table a book touches, and its files."""
    sid, job_id, item_id = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    prefix = f"users/{_opaque_user_key(owner)}/submissions/{sid}/"
    files = [put_file(store, prefix + name) for name in ("front_flat.jpg", "back_flat.jpg", "pipeline/result.json")]
    rows = []
    with factory.begin() as db:
        db.add(Collection(id=item_id, user_id=owner, title="Hulk", issue_number="181", tags=[], job_id=job_id,
                          extra_data={"capture_submission_id": sid}))
        db.flush()
        rows.append(make(db, "capture_submissions", id=sid, user_id=owner))
        rows.append(make(db, "capture_jobs", id=job_id, submission_id=sid, user_id=owner, state=job_state,
                         result_object_key=files[2]))
        rows.append(make(db, "capture_assets", submission_id=sid, user_id=owner, object_key=files[0]))
        rows.append(make(db, "capture_artifacts", submission_id=sid, user_id=owner, object_key=files[1]))
        rows.append(make(db, "capture_audit_reviews", submission_id=sid, user_id=owner, job_id=job_id))
        rows.append(make(db, "capture_events", submission_id=sid, user_id=owner))
        rows.append(make(db, "capture_replication_receipts", submission_id=sid, user_id=owner))
        rows.append(make(db, "capture_result_emails", job_id=job_id, submission_id=sid, user_id=owner))
        grade = make(db, "premium_grade_records", user_id=owner, comic_id=sid, submission_id=sid,
                     collection_item_id=item_id)
        rows.append(grade)
        rows.append(make(db, "grade_feedback", grade_record_id=grade["pk"][0], user_id=owner))
        session_key = f"audit-{sid}"
        rows.append(make(db, "audit_sessions", audit_session_id=session_key, user_id=owner, submission_id=sid,
                         collection_item_id=item_id))
        rows.append(make(db, "audit_proposals", audit_session_id=session_key, user_id=owner))
        rows.append(make(db, "audit_events", audit_session_id=session_key, user_id=owner, collection_item_id=item_id))
        defect = f"defect-{sid}"
        rows.append(make(db, "physical_defect_instances", physical_defect_id=defect, user_id=owner,
                         physical_comic_id=sid))
        rows.append(make(db, "physical_defect_observations", physical_defect_id=defect, audit_session_id=session_key,
                         user_id=owner, physical_comic_id=sid, membership_state="assigned"))
        rows.append(make(db, "physical_defect_link_events", user_id=owner, physical_comic_id=sid))
        rows.append(make(db, "hosted_book_ledger", user_id=owner, submission_id=sid))
        rows.append(make(db, "problem_reports", user_id=owner, submission_id=sid))
    assert {row["table"] for row in rows} == set(REMOVED) | set(KEPT)
    return {"item": item_id, "sid": sid, "job": job_id, "rows": rows, "files": files}


def present(factory, store, book):
    """{table: rows still there} and the files still stored, for one book."""
    found = {}
    with factory() as db:
        for row in book["rows"]:
            model = MODELS[row["table"]]
            keys = model.__table__.primary_key.columns
            query = select(model).where(*(column == value for column, value in zip(keys, row["pk"])))
            if db.execute(query.execution_options(include_deleted=True)).first() is not None:
                found[row["table"]] = found.get(row["table"], 0) + 1
        comic = db.execute(select(Collection).where(Collection.id == book["item"])
                           .execution_options(include_deleted=True)).first()
    files = [key for key in book["files"] if store.exists(key)]
    return found, files, comic is not None


WHOLE = ({table: 1 for table in REMOVED + KEPT}, 3, True)


def shape(state):
    found, files, comic = state
    return found, len(files), comic


@pytest.mark.parametrize("action", ["delete_forever", "empty", "expiry"])
def test_delete_forever_removes_the_books_grades_audit_photos_and_capture(factory, store, action):
    gone = build_book(factory, store, USER)
    kept = build_book(factory, store, USER)
    theirs = build_book(factory, store, OTHER)
    rd = _rd()
    rd.soft_delete(USER, [gone["item"]], now=NOW - timedelta(days=30))
    rd.soft_delete(OTHER, [theirs["item"]], now=NOW)
    assert [shape(present(factory, store, b)) for b in (gone, kept, theirs)] == [WHOLE] * 3

    if action == "delete_forever":
        assert rd.purge(USER, [gone["item"], theirs["item"]]) == 1
    elif action == "empty":
        assert rd.empty(USER) == 1
    else:
        assert rd.purge_expired(now=NOW) == 1

    assert shape(present(factory, store, gone)) == ({table: 1 for table in KEPT}, 0, False)
    assert shape(present(factory, store, kept)) == WHOLE
    assert shape(present(factory, store, theirs)) == WHOLE


@pytest.mark.parametrize("state", ["queued", "running"])
def test_a_book_still_being_graded_waits_in_recently_deleted(factory, store, state):
    busy = build_book(factory, store, USER, job_state=state)
    done = build_book(factory, store, USER)
    rd = _rd()
    rd.soft_delete(USER, [busy["item"], done["item"]], now=NOW - timedelta(days=31))

    assert rd.purge_expired(now=NOW) == 1
    assert shape(present(factory, store, busy)) == WHOLE
    assert shape(present(factory, store, done))[2] is False
    assert rd.purge(USER, [busy["item"]]) == 0 and rd.empty(USER) == 0

    with factory.begin() as db:
        db.get(MODELS["capture_jobs"], busy["job"]).state = "complete"
    assert rd.purge(USER, [busy["item"]]) == 1
    assert shape(present(factory, store, busy)) == ({table: 1 for table in KEPT}, 0, False)


def test_comics_without_a_capture_never_touch_the_photo_store(factory, monkeypatch):
    class NoStore:
        def __getattr__(self, name):
            raise AssertionError(f"photo store used: {name}")

    monkeypatch.setattr(capture_object_store, "_capture_store", NoStore())
    typed_in = str(uuid.uuid4())
    with factory.begin() as db:
        db.add(Collection(id=typed_in, user_id=USER, title="Hulk", issue_number="181", tags=[]))
    _rd().soft_delete(USER, [typed_in], now=NOW)
    assert _rd().purge(USER, [typed_in]) == 1


def test_a_capture_another_comic_still_points_at_stays(factory, store):
    gone = build_book(factory, store, USER)
    with factory.begin() as db:
        other_job = make(db, "capture_jobs", submission_id=gone["sid"], user_id=USER, state="complete")
        db.add(Collection(id=str(uuid.uuid4()), user_id=USER, title="Hulk", issue_number="181", tags=[],
                          job_id=other_job["pk"][0]))
    _rd().soft_delete(USER, [gone["item"]], now=NOW)
    assert _rd().purge(USER, [gone["item"]]) == 1

    found, files, comic = present(factory, store, gone)
    assert not comic and len(files) == 3
    assert {"capture_submissions", "capture_assets", "capture_jobs", "physical_defect_instances"} <= set(found)
    # what is tied to the deleted comic itself still goes
    assert not {"premium_grade_records", "audit_sessions", "audit_events"} & set(found)


@pytest.mark.parametrize("kind", ["purge", "empty"])
def test_phone_ops_report_only_the_comics_actually_purged(factory, store, kind):
    from app.services.collection_ops import apply_ops

    busy = build_book(factory, store, USER, job_state="running")
    done = build_book(factory, store, USER)
    _rd().soft_delete(USER, [busy["item"], done["item"]], now=NOW)
    op = {"op_id": f"op-{kind}", "type": kind, **({"ids": [busy["item"], done["item"]]} if kind == "purge" else {})}
    [result] = apply_ops(USER, [op])
    assert result["status"] == "applied" and result["purged"] == [done["item"]]
    assert shape(present(factory, store, busy)) == WHOLE
