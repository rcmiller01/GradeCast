"""Synthetic-only account queue, durable review and completion regression tests."""

import copy
import json
from datetime import datetime, timedelta
from uuid import uuid4
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, inspect, JSON
from sqlalchemy.orm import sessionmaker

from app.api import routes_capture_audit
from app.models.capture_audit import CaptureAuditSave
from app.models.audit import AuditEventCreate, AuditProposalUpsert, AuditStatus, PageColor
from app.models.db_models import (
    AuditEvent,
    AuditProposal,
    AuditSession,
    CaptureEvent,
    CaptureAsset,
    CaptureAuditReview,
    CaptureJob,
    CaptureSubmission,
    Collection,
    PremiumGradeRecord,
)
from app.models.premium import ComicIssueIdentity, DefectEvidence, PremiumGradeResult, ViewEvidence
from app.services import capture_audit_queue as queue
from app.services.capture_audit_promotion import promote_saved_capture_reviews
from app.services.capture_identity_projection import identity_snapshot_from_result


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'queue.sqlite'}")
    monkeypatch.setattr(Collection.__table__.c.tags, 'type', JSON())
    monkeypatch.setattr(Collection.__table__.c.cover_embedding, 'type', JSON())
    for model in (
        CaptureSubmission,
        CaptureJob,
        CaptureAsset,
        CaptureAuditReview,
        AuditSession,
        AuditProposal,
        AuditEvent,
        Collection,
        PremiumGradeRecord,      # the listing names a completed audit's locked grade (alpha M2.6)
        CaptureEvent,            # and whether its owner locked it in (14 Nov 2026)
    ):
        model.__table__.create(engine)
    with sessionmaker(bind=engine)() as session:
        yield session


@pytest.fixture
def store():
    result = PremiumGradeResult(comic_id="Synthetic comic", current_grade="8.5", potential_grade="9.0", grade_confidence=.9)
    return SimpleNamespace(read=lambda _: result.model_dump_json().encode())


def seed(db, state="complete", owner="owner", index=0):
    sid = str(uuid4())
    submission = CaptureSubmission(id=sid, user_id=owner, client_submission_id=f"test-{index}", state="audit_ready" if state == "complete" else "draft",
        created_at=datetime(2026, 8, 28) + timedelta(seconds=index))
    db.add(submission)
    job = None
    if state:
        job = CaptureJob(id=str(uuid4()), user_id=owner, submission_id=sid, state=state,
            manifest_object_key=f"{sid}/manifest", result_object_key=f"{sid}/result", created_at=submission.created_at)
        db.add(job)
    for slot in ("front_flat", "back_flat", "front_angled", "back_angled", "centerfold"):
        db.add(CaptureAsset(id=str(uuid4()), submission_id=sid, user_id=owner, slot=slot, revision=1,
            client_asset_id=f"{sid}-{slot}", object_key=f"{sid}/{slot}", sha256="0" * 64,
            byte_size=1, mime_type="image/jpeg", raw_width=900, raw_height=1200))
    db.commit()
    return submission, job


def mutation(review, **changes):
    return CaptureAuditSave.model_validate({
        "version": review["version"], "job_id": review["job_id"], "mutation_id": str(uuid4()),
        "cases": review["cases"], "selected_case_id": review["cases"][-1]["id"], **changes,
    })


def test_queue_owner_states_counts_and_stable_pagination_over_100(db, store):
    expected = []
    for i in range(107):
        sub, _ = seed(db, index=i)
        expected.append(sub.id)
    seed(db, "running", index=200)
    seed(db, "failed", index=201)
    seed(db, None, index=202)
    seed(db, owner="foreign", index=203)
    page = queue.list_queue(db, "owner", "ready", None, 50)
    assert page["counts"] == {"ready": 107, "processing": 1, "needs_attention": 1, "uploading": 1}
    ids = [r["submission_id"] for r in page["items"]]
    while page["next_cursor"]:
        page = queue.list_queue(db, "owner", "ready", page["next_cursor"], 50)
        ids += [r["submission_id"] for r in page["items"]]
    assert ids == expected
    assert queue.list_queue(db, "foreign", "all", None, 50)["counts"] == {"ready": 1}
    with pytest.raises(HTTPException) as err:
        queue.read_review(db, store, "foreign", expected[0])
    assert err.value.status_code == 404
    with pytest.raises(HTTPException):
        queue.list_queue(db, "owner", "all", "bad", 50)


def test_result_identity_names_queue_and_populates_review_before_human_save(db):
    sub, _ = seed(db)
    identified = PremiumGradeResult(
        comic_id="capture-session-id",
        current_grade="8.5",
        potential_grade="9.0",
        grade_confidence=.9,
        identity=ComicIssueIdentity(
            series_name="Action Comics",
            issue_number="118",
            publisher="DC",
            source="cover_ocr",
        ),
    )
    sub.identity_snapshot = identity_snapshot_from_result(identified)
    db.commit()
    # Simulate an older immutable result: the backfill read model supplies identity.
    store = SimpleNamespace(read=lambda _: PremiumGradeResult(
        comic_id="capture-session-id",
        current_grade="8.5",
        potential_grade="9.0",
        grade_confidence=.9,
    ).model_dump_json().encode())

    item = queue.list_queue(db, "owner", "ready", None, 50)["items"][0]
    assert item["title"] == "Action Comics #118"
    review = queue.read_review(db, store, "owner", sub.id)
    assert review["cases"][0]["title"] == "Action Comics"
    assert review["cases"][0]["issue"] == "118"
    assert review["cases"][0]["metadata"]["seriesTitle"] == "Action Comics"
    saved = queue.save_review(db, store, "owner", sub.id, mutation(review))
    assert saved["version"] == 1
    assert queue.list_queue(db, "owner", "in_review", None, 50)["items"][0]["title"] == "Action Comics #118"

    # A pre-fix review snapshot is projected at read time without rewriting
    # its human decisions or requiring the immutable result to change.
    record = db.query(CaptureAuditReview).one()
    record.title = "bulk:legacy-job-id"
    legacy_snapshot = copy.deepcopy(record.snapshot)
    legacy_snapshot["cases"][0]["title"] = "bulk:legacy-job-id"
    legacy_snapshot["cases"][0]["issue"] = "-"
    legacy_snapshot["cases"][0]["metadata"] = None
    record.snapshot = legacy_snapshot
    db.commit()
    db.expire_all()
    assert queue.list_queue(db, "owner", "in_review", None, 50)["items"][0]["title"] == "Action Comics #118"
    resumed = queue.read_review(db, store, "owner", sub.id)
    assert resumed["cases"][0]["title"] == "Action Comics"
    assert resumed["cases"][0]["issue"] == "118"
    assert resumed["cases"][0]["metadata"]["publisher"] == "DC"


def test_five_view_resume_completion_idempotency_and_conflicts(db, store):
    sub, _ = seed(db)
    initial = queue.read_review(db, store, "owner", sub.id)
    assert len(initial["cases"]) == 5 and initial["version"] == 0
    assert db.query(CaptureAuditReview).count() == 0  # GET is read-only.
    body = mutation(initial)
    body.cases[0].title = "Edited comic"
    body.cases[0].page_color = PageColor.WHITE
    first = queue.save_review(db, store, "owner", sub.id, body)
    # Digest is calculated before normalization; a lost response replays the original wire body.
    repeated = queue.save_review(db, store, "owner", sub.id, mutation(initial, mutation_id=str(body.mutation_id), cases=[{**c, "title": "Edited comic", "pageColor": "white"} if i == 0 else c for i, c in enumerate(initial["cases"])]))
    assert repeated["version"] == first["version"] == 1
    db.expire_all()
    resumed = queue.read_review(db, store, "owner", sub.id)
    assert resumed["cases"][0]["title"] == "Edited comic"
    assert resumed["selected_case_id"] == initial["cases"][-1]["id"]
    assert queue.list_queue(db, "owner", "in_review", None, 50)["items"][0]["submission_id"] == sub.id
    with pytest.raises(HTTPException) as err:
        queue.save_review(db, store, "owner", sub.id, mutation(initial))
    assert err.value.status_code == 409
    complete = mutation(resumed, state="completed")
    wire = complete.model_dump_json()
    saved = queue.save_review(db, store, "owner", sub.id, complete)
    assert saved["state"] == "completed"
    assert queue.save_review(db, store, "owner", sub.id, CaptureAuditSave.model_validate_json(wire))["version"] == 2
    assert queue.list_queue(db, "owner", "waiting", None, 50)["items"] == []
    assert len(queue.list_queue(db, "owner", "completed", None, 50)["items"]) == 1
    assert sub.state == "audit_ready" and sub.retention_state == "audited"
    assert db.query(AuditSession).filter_by(submission_id=sub.id, status="complete").count() == 5
    assert db.query(AuditProposal).count() == 0
    assert db.query(AuditEvent).count() == 0
    item = db.query(Collection).one()
    assert item.user_id == 'owner' and item.state == 'owned'
    assert item.extra_data['capture_submission_id'] == sub.id
    assert item.title == 'Edited comic'
    with pytest.raises(HTTPException):
        queue.save_review(db, store, "owner", sub.id, mutation(saved))


def test_completed_review_backfill_is_dry_run_safe_and_idempotent(db, store):
    sub, job = seed(db)
    initial = queue.read_review(db, store, "owner", sub.id)
    completed_at = datetime(2026, 8, 31, 20, 0)
    db.add(CaptureAuditReview(
        submission_id=sub.id,
        user_id="owner",
        job_id=job.id,
        version=1,
        state="completed",
        title="Synthetic comic",
        snapshot={
            "cases": initial["cases"],
            "selected_case_id": initial["cases"][0]["id"],
            "review_everything": False,
            "reviewed": 0,
            "total": 0,
        },
        last_mutation_id=str(uuid4()),
        last_mutation_hash="0" * 64,
        updated_at=completed_at,
        completed_at=completed_at,
    ))
    db.commit()

    preview = promote_saved_capture_reviews(db, apply=False)
    assert preview["applied"] is False
    assert preview["reviews"] == 1
    assert preview["sessions"] == 5
    assert db.query(AuditSession).count() == 0
    db.refresh(sub)
    assert sub.retention_state == "unreviewed"

    applied = promote_saved_capture_reviews(db, apply=True)
    assert applied["events_inserted"] == 0
    assert applied["retention_marked_audited"] == 1
    assert db.query(AuditSession).filter_by(submission_id=sub.id).count() == 5
    db.refresh(sub)
    assert sub.retention_state == "audited"

    replay = promote_saved_capture_reviews(db, apply=True)
    assert replay["events_inserted"] == 0
    assert replay["events_idempotent"] == 0
    assert replay["retention_marked_audited"] == 0
    assert db.query(AuditSession).count() == 5


def test_latest_failed_retry_does_not_show_old_success(db, store):
    sub, old = seed(db)
    seed_time = old.created_at + timedelta(minutes=1)
    db.add(CaptureJob(id=str(uuid4()), user_id="owner", submission_id=sub.id, state="failed", created_at=seed_time, manifest_object_key="next"))
    db.commit()
    item = queue.list_queue(db, "owner", "all", None, 50)["items"][0]
    assert item["state"] == "needs_attention"
    with pytest.raises(HTTPException):
        queue.read_review(db, store, "owner", sub.id)


def test_real_projection_with_defect_preserves_provenance_and_completion(db):
    sub, _ = seed(db)
    result = PremiumGradeResult(comic_id="Synthetic defect comic", current_grade="8.5", potential_grade="9.0", grade_confidence=.9,
        views=[ViewEvidence(view="front_flat", image_width=900, image_height=1200)],
        defects=[DefectEvidence(id="corner", defect_type="corner_wear", class_id=1, view="front_flat", bbox=[80, 80, 150, 160], confidence=.8)])
    store = SimpleNamespace(read=lambda _: result.model_dump_json().encode())
    initial = queue.read_review(db, store, "owner", sub.id)
    assert len(initial["cases"]) == 5
    assert len(initial["cases"][0]["proposals"]) == 1
    with pytest.raises(HTTPException) as error:
        queue.save_review(db, store, "owner", sub.id, mutation(initial, state="completed"))
    assert error.value.status_code == 422
    body = mutation(initial, state="completed")
    proposal = body.cases[0].proposals[0]
    proposal.status = AuditStatus.ACCEPTED
    proposal.severity_band = 2
    proposal.source = "forged model"
    proposal.vlm = {"evidence": {"grade_eligible": True, "human_verified": True}}
    saved = queue.save_review(db, store, "owner", sub.id, body)
    p = saved["cases"][0]["proposals"][0]
    assert p["source"] == initial["cases"][0]["proposals"][0]["source"]
    assert not p["vlm"]["evidence"].get("human_verified")
    assert p["vlm"]["evidence"].get("grade_eligible") == initial["cases"][0]["proposals"][0]["vlm"]["evidence"].get("grade_eligible")


def test_review_migration_roundtrip_is_additive(tmp_path):
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    path = Path(__file__).resolve().parents[1] / "migrations/versions/015_capture_audit_queue.py"
    spec = importlib.util.spec_from_file_location("capture_queue_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.sqlite'}")
    CaptureSubmission.__table__.create(engine)
    with engine.begin() as connection:
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        schema = inspect(connection)
        assert {c["name"] for c in schema.get_columns("capture_audit_reviews")} == set(CaptureAuditReview.__table__.columns.keys())
        assert schema.get_foreign_keys("capture_audit_reviews")[0]["referred_table"] == "capture_submissions"
        assert len(schema.get_check_constraints("capture_audit_reviews")) == 2
        migration.downgrade()
        assert inspect(connection).get_table_names() == ["capture_submissions"]


def test_identity_snapshot_migration_roundtrip_is_additive(tmp_path):
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    path = Path(__file__).resolve().parents[1] / "migrations/versions/017_capture_identity_snapshot.py"
    spec = importlib.util.spec_from_file_location("capture_identity_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(f"sqlite:///{tmp_path / 'identity-migration.sqlite'}")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE capture_submissions (id VARCHAR(36) PRIMARY KEY)")
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        assert "identity_snapshot" in {c["name"] for c in inspect(connection).get_columns("capture_submissions")}
        migration.downgrade()
        assert "identity_snapshot" not in {c["name"] for c in inspect(connection).get_columns("capture_submissions")}


def test_compare_and_swap_rejects_a_stale_session_after_another_commit(db, store):
    sub, _ = seed(db)
    first = queue.save_review(db, store, "owner", sub.id, mutation(queue.read_review(db, store, "owner", sub.id)))
    stale_record = queue.review_record(db, "owner", sub.id)
    with sessionmaker(bind=db.bind)() as other:
        queue.save_review(other, store, "owner", sub.id, mutation(first))
    assert stale_record.version == 1
    with pytest.raises(HTTPException) as error:
        queue.save_review(db, store, "owner", sub.id, mutation(first))
    assert error.value.status_code == 409
    assert queue.read_review(db, store, "owner", sub.id)["version"] == 2


@pytest.mark.parametrize("spot,review_all,human,allowed", [(False, False, False, True), (True, False, False, False),
    (False, True, False, False), (True, False, True, True), (False, True, True, True)])
def test_server_enforces_model_spot_checks_and_review_everything(db, store, monkeypatch, spot, review_all, human, allowed):
    sub, _ = seed(db)
    initial = queue.read_review(db, store, "owner", sub.id)
    baseline = [queue.CaptureAuditCase.model_validate(c) for c in initial["cases"]]
    baseline[0].proposals = [AuditProposalUpsert(id="auto", family="corner_wear", bbox=[1, 2, 30, 40], status="accepted", severityBand=2,
        vlm={"evidence": {"audit_auto_resolved": True, "qa_sample": spot, "grade_eligible": False}})]
    monkeypatch.setattr(queue, "initial_cases", lambda *args: copy.deepcopy(baseline))
    initial["cases"] = [c.model_dump(mode="json", by_alias=True) for c in baseline]
    body = mutation(initial, state="completed", review_everything=review_all)
    if human:
        body.cases[0].audit_log.append(AuditEventCreate(event_id="human-1", client_event_id="human-1", audit_session_id=baseline[0].audit_session_id,
            view="front_flat", proposal_id="auto", event_type="proposal_accepted", created_at_client=datetime.now(), reviewer_id="untrusted-client-id",
            online_state="online", source_models=baseline[0].source_models, display={"action": "Accept", "details": "Synthetic test"}))
    if allowed:
        saved = queue.save_review(db, store, "owner", sub.id, body)
        assert saved["state"] == "completed"
        if human:
            assert saved["cases"][0]["auditLog"][0]["reviewer_id"] == "owner"
            event = db.query(AuditEvent).one()
            assert event.user_id == "owner"
            assert event.audit_session_id == baseline[0].audit_session_id
            assert event.event_type == "proposal_accepted"
            assert event.sync_status == "synced"
            assert db.query(AuditProposal).filter_by(
                audit_session_id=baseline[0].audit_session_id,
                proposal_id="auto",
                status="accepted",
            ).count() == 1
    else:
        with pytest.raises(HTTPException) as error:
            queue.save_review(db, store, "owner", sub.id, body)
        assert error.value.status_code == 422


def test_rejection_reason_and_custom_note_gates_survive_resume(db, store, monkeypatch):
    sub, _ = seed(db)
    initial = queue.read_review(db, store, "owner", sub.id)
    baseline = [queue.CaptureAuditCase.model_validate(c) for c in initial["cases"]]
    baseline[0].proposals = [AuditProposalUpsert(id="finding", family="corner_wear", bbox=[1, 2, 30, 40], status="pending")]
    monkeypatch.setattr(queue, "initial_cases", lambda *args: copy.deepcopy(baseline))
    initial["cases"] = [c.model_dump(mode="json", by_alias=True) for c in baseline]
    body = mutation(initial, state="completed")
    p = body.cases[0].proposals[0]
    p.status = AuditStatus.REJECTED
    with pytest.raises(HTTPException):
        queue.save_review(db, store, "owner", sub.id, body)
    p.rejection_reason = 'other'
    with pytest.raises(HTTPException):
        queue.save_review(db, store, "owner", sub.id, body)
    p.rejection_reason = 'artwork'
    body.state = 'in_review'
    saved = queue.save_review(db, store, "owner", sub.id, body)
    assert saved['cases'][0]['proposals'][0]['rejectionReason'] == 'artwork'
    body = mutation(saved, state="completed")
    p = body.cases[0].proposals[0]
    p.family = 'custom'
    p.status = AuditStatus.ACCEPTED
    p.rejection_reason = None
    with pytest.raises(HTTPException):
        queue.save_review(db, store, "owner", sub.id, body)
    p.reviewer_note = 'Unknown surface defect for investigation'
    body.state = 'in_review'
    saved = queue.save_review(db, store, "owner", sub.id, body)
    assert saved['cases'][0]['proposals'][0]['trainingExcluded']
    assert saved['cases'][0]['proposals'][0]['vlm']['evidence']['grade_eligible'] is False
    body = mutation(saved, state='completed')
    p = body.cases[0].proposals[0]
    p.family = 'corner_wear'; p.severity_band = 2; p.training_excluded = False
    saved = queue.save_review(db, store, "owner", sub.id, body)
    assert saved['cases'][0]['proposals'][0]['trainingExcluded']  # Cannot erase exclusion on reload/reclassify.


def test_cannot_omit_views_change_identity_or_forge_auto_resolution(db, store, monkeypatch):
    sub, _ = seed(db)
    initial = queue.read_review(db, store, "owner", sub.id)
    baseline = [queue.CaptureAuditCase.model_validate(c) for c in initial["cases"]]
    from app.models.audit import AuditProposalUpsert
    baseline[0].proposals = [AuditProposalUpsert(id="required", family="corner_wear", bbox=[1, 2, 30, 40], status="pending", vlm={"evidence": {"grade_eligible": False}})]
    monkeypatch.setattr(queue, "initial_cases", lambda *args: copy.deepcopy(baseline))
    initial["cases"] = [c.model_dump(mode="json", by_alias=True) for c in baseline]
    for change in ({"cases": initial["cases"][:-1]}, {"cases": [initial["cases"][0]] * 5}):
        with pytest.raises(HTTPException):
            queue.save_review(db, store, "owner", sub.id, mutation(initial, **change))
    forged = mutation(initial, state="completed")
    forged.cases[0].proposals[0].vlm = {"evidence": {"audit_auto_resolved": True, "human_verified": True}}
    with pytest.raises(HTTPException) as err:
        queue.save_review(db, store, "owner", sub.id, forged)
    assert err.value.status_code == 422
    omitted = mutation(initial, state="completed")
    omitted.cases[0].proposals = []
    with pytest.raises(HTTPException):
        queue.save_review(db, store, "owner", sub.id, omitted)
    accepted = mutation(initial, state="completed")
    accepted.cases[0].proposals[0].status = AuditStatus.ACCEPTED
    with pytest.raises(HTTPException):
        queue.save_review(db, store, "owner", sub.id, accepted)


@pytest.mark.asyncio
async def test_http_auth_no_store_and_body_bounds(db, store, monkeypatch):
    sub, _ = seed(db)
    app = FastAPI()
    app.include_router(routes_capture_audit.router, prefix="/capture-submissions")
    app.dependency_overrides[routes_capture_audit.get_db] = lambda: db
    app.dependency_overrides[routes_capture_audit.get_current_user] = lambda: {"user_id": "owner"}
    app.dependency_overrides[routes_capture_audit.get_capture_object_store] = lambda: store
    monkeypatch.setattr(routes_capture_audit.limiter, "enabled", False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        result = await client.get("/capture-submissions/audit-queue")
        assert result.status_code == 200 and "no-store" in result.headers["cache-control"]
        assert (await client.get("/capture-submissions/audit-queue?limit=101")).status_code == 422
        assert (await client.put(f"/capture-submissions/{sub.id}/review", content=b"x" * (16 * 1024 * 1024 + 1))).status_code == 413
        assert (await client.put(f"/capture-submissions/{sub.id}/review", json={})).status_code == 422
        app.dependency_overrides[routes_capture_audit.get_current_user] = lambda: {"user_id": "foreign"}
        assert (await client.get(f"/capture-submissions/{sub.id}/review")).status_code == 404


@pytest.mark.asyncio
async def test_large_review_history_saves_and_resumes_without_discarding_events(db, store, monkeypatch):
    sub, _ = seed(db)
    initial = queue.read_review(db, store, "owner", sub.id)
    body = mutation(initial)
    case = body.cases[0]
    for index in range(650):
        case.audit_log.append(AuditEventCreate(
            event_id=f"edit-{index}", client_event_id=f"edit-{index}",
            audit_session_id=case.audit_session_id, view=case.view,
            event_type="proposal_accepted", created_at_client=datetime.now(),
            reviewer_id="owner", online_state="online", source_models=case.source_models,
            display={"action": "Accept", "details": "Synthetic retained evidence " * 260},
        ))
    wire = body.model_dump_json(by_alias=True).encode()
    assert 4 * 1024 * 1024 < len(wire) < 16 * 1024 * 1024
    app = FastAPI()
    app.include_router(routes_capture_audit.router, prefix="/capture-submissions")
    app.dependency_overrides[routes_capture_audit.get_db] = lambda: db
    app.dependency_overrides[routes_capture_audit.get_current_user] = lambda: {"user_id": "owner"}
    app.dependency_overrides[routes_capture_audit.get_capture_object_store] = lambda: store
    monkeypatch.setattr(routes_capture_audit.limiter, "enabled", False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        saved = await client.put(f"/capture-submissions/{sub.id}/review", content=wire)
        assert saved.status_code == 200
        # A lost-response replay must not duplicate any edits or advance version.
        replay = await client.put(f"/capture-submissions/{sub.id}/review", content=wire)
        assert replay.status_code == 200 and replay.json()["version"] == 1
        resumed = (await client.get(f"/capture-submissions/{sub.id}/review")).json()
    assert resumed["cases"][0]["auditLog"] == saved.json()["cases"][0]["auditLog"]
    assert len(resumed["cases"][0]["auditLog"]) == 650
    assert resumed["cases"][0]["auditLog"][-1]["display"]["details"] == case.audit_log[-1].display.details


@pytest.mark.asyncio
async def test_thumbnails_are_small_owner_scoped_and_leave_original_unchanged(db, monkeypatch):
    import io
    from PIL import Image
    sub, _ = seed(db)
    asset = db.query(CaptureAsset).filter_by(submission_id=sub.id, slot="front_flat").one()
    original = io.BytesIO()
    Image.new("RGB", (1200, 1600), "navy").save(original, format="JPEG")
    original_bytes = original.getvalue()
    reads = []
    def read(key):
        reads.append(key)
        return original_bytes
    app = FastAPI()
    app.include_router(routes_capture_audit.router, prefix="/capture-submissions")
    app.dependency_overrides[routes_capture_audit.get_db] = lambda: db
    app.dependency_overrides[routes_capture_audit.get_current_user] = lambda: {"user_id": "owner"}
    app.dependency_overrides[routes_capture_audit.get_capture_object_store] = lambda: SimpleNamespace(read=read)
    monkeypatch.setattr(routes_capture_audit.limiter, "enabled", False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        url = f"/capture-submissions/{sub.id}/assets/{asset.id}/thumbnail"
        response = await client.get(url)
        assert response.status_code == 200 and response.headers["content-type"] == "image/jpeg"
        assert "no-store" in response.headers["cache-control"]
        with Image.open(io.BytesIO(response.content)) as preview:
            assert preview.size == (192, 256)
        assert original.getvalue() == original_bytes
        assert len(response.content) < len(original_bytes)
        app.dependency_overrides[routes_capture_audit.get_current_user] = lambda: {"user_id": "foreign"}
        assert (await client.get(url)).status_code == 404
        assert len(reads) == 1


@pytest.mark.asyncio
async def test_production_router_exposes_owner_queue_before_submission_catchall(db, monkeypatch):
    from app.main import app
    from app.api import routes_capture
    sub, _ = seed(db)
    seed(db, owner="foreign", index=1)
    overrides = dict(app.dependency_overrides)
    app.dependency_overrides[routes_capture.get_db] = lambda: db
    app.dependency_overrides[routes_capture.get_current_user] = lambda: {"user_id": "owner"}
    monkeypatch.setattr(routes_capture.limiter, "enabled", False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            result = await client.get("/capture-submissions/audit-queue?state=waiting")
            assert result.status_code == 200
            assert [item["submission_id"] for item in result.json()["items"]] == [sub.id]
            assert result.json()["counts"] == {"ready": 1}
        paths = app.openapi()["paths"]
        assert {"get", "put"} <= paths["/capture-submissions/{submission_id}/review"].keys()
        assert "get" in paths["/capture-submissions/{submission_id}/assets/{asset_id}/thumbnail"]
        assert "get" in paths["/capture-submissions/jobs/{job_id}"]
        assert "post" in paths["/capture-submissions/jobs/{job_id}/retry"]
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(overrides)


@pytest.mark.parametrize("canonical", ["accepted", "pending", "self", "other_view", "missing"])
def test_duplicate_review_requires_canonical_and_promotes_linkage(db, store, monkeypatch, canonical):
    from app.models.audit import AuditRejectionReason, DuplicateResolution
    sub, _ = seed(db)
    initial = queue.read_review(db, store, "owner", sub.id)
    baseline = [queue.CaptureAuditCase.model_validate(c) for c in initial["cases"]]
    baseline[0].proposals = [
        AuditProposalUpsert(id="canonical", family="corner_wear", bbox=[1, 2, 30, 40], status="pending"),
        AuditProposalUpsert(id="duplicate", family="corner_wear", bbox=[1, 2, 30, 40], status="pending"),
    ]
    monkeypatch.setattr(queue, "initial_cases", lambda *args: copy.deepcopy(baseline))
    initial["cases"] = [c.model_dump(mode="json", by_alias=True) for c in baseline]
    body = mutation(initial, state="completed")
    accepted, duplicate = body.cases[0].proposals
    accepted.status = AuditStatus.PENDING if canonical == "pending" else AuditStatus.ACCEPTED
    accepted.severity_band = 2
    duplicate.status = AuditStatus.REJECTED
    duplicate.rejection_reason = AuditRejectionReason.REJECTED_DUPLICATE
    duplicate.duplicate_resolution = DuplicateResolution.LINKED
    duplicate.canonical_duplicate_audit_session_id = body.cases[1].audit_session_id if canonical == "other_view" else body.cases[0].audit_session_id
    duplicate.canonical_duplicate_proposal_id = {"self": "duplicate", "missing": "absent"}.get(canonical, "canonical")
    if canonical != "accepted":
        with pytest.raises(HTTPException) as exc:
            queue.save_review(db, store, "owner", sub.id, body)
        assert exc.value.status_code == 422
        assert db.query(CaptureAuditReview).count() == 0
        return
    saved = queue.save_review(db, store, "owner", sub.id, body)
    assert saved["state"] == "completed"
    row = db.query(AuditProposal).filter_by(proposal_id="duplicate").one()
    assert row.rejection_reason == "rejected_duplicate"
    assert row.duplicate_resolution == "linked"
    assert row.canonical_duplicate_audit_session_id == body.cases[0].audit_session_id
    assert row.canonical_duplicate_proposal_id == "canonical"


def test_freeform_outline_survives_save_reopen_and_promotion(db, store):
    polygon = [[100, 100], [400, 200], [300, 400], [200, 250], [100, 400]]
    sub, _ = seed(db)
    initial = queue.read_review(db, store, "owner", sub.id)
    body = mutation(initial)
    body.cases[0].proposals.append(AuditProposalUpsert(
        id="manual-outline", family="crease_bend", originalFamily="crease_bend",
        bbox=[0, 0, 1, 1], polygon=polygon, originalPolygon=polygon,
        status="accepted", severityBand=2, source="manual",
    ))
    body.cases[0].audit_log.append(AuditEventCreate(
        event_id="synthetic-outline-add", client_event_id="synthetic-outline-add",
        reviewer_id="owner", online_state="online", display={"action": "Draw outline", "details": "Synthetic outline"},
        audit_session_id=body.cases[0].audit_session_id, proposal_id="manual-outline",
        view=body.cases[0].view, event_type="box_added", created_at_client=datetime.now(),
        source_models=body.cases[0].source_models, before={"proposal_exists": False},
        after={"polygon": polygon, "family": "crease_bend", "status": "accepted", "severity_band": 2},
    ))
    saved = queue.save_review(db, store, "owner", sub.id, body)
    db.expire_all()
    reopened = queue.read_review(db, store, "owner", sub.id)
    p = reopened["cases"][0]["proposals"][0]
    assert p["polygon"] == p["originalPolygon"] == polygon
    assert p["bbox"] == [100, 100, 400, 400]
    assert p["family"] == "crease_bend" and p["severityBand"] == 2
    legacy = copy.deepcopy(saved)
    legacy["cases"][0]["proposals"][0].pop("polygon")
    with pytest.raises(HTTPException, match="contains outlines"):
        queue.save_review(db, store, "owner", sub.id, mutation(legacy))
    queue.save_review(db, store, "owner", sub.id, mutation(saved, state="completed"))
    db.expire_all()
    record = db.query(AuditProposal).filter_by(proposal_id="manual-outline").one()
    assert record.polygon == record.original_polygon == polygon
    assert record.bbox == [100, 100, 400, 400]

@pytest.mark.parametrize('value', [None, 0.0, 42.50])
def test_completed_audit_collection_carries_no_value_and_idempotent_backfill(db, store, value):
    # Prices are off for the alpha (M2.8): whatever value the worker's result carries, the comic is filed with none.
    # This test used to pin the opposite, the worker's estimate copied onto the row.
    from app.services.capture_collection import sync_completed_capture_collection
    from app.services.postgres_collection_adapter import PostgresCollectionService
    from app.services.portfolio import build_portfolio
    from datetime import date
    result = json.loads(store.read('fixture'))
    result['grading_status'] = 'pending_audit'
    result['pressing'] = {'estimated_current_value': value, 'pricing_source': 'live'}
    store.read = lambda _: json.dumps(result).encode()
    sub, job = seed(db)
    initial = queue.read_review(db, store, 'owner', sub.id)
    saved = queue.save_review(db, store, 'owner', sub.id, mutation(initial, state='completed'))
    item = db.query(Collection).one()
    assert item.job_id == job.id and item.grade is None  # Review completion does not certify a pending grade.
    assert item.fmv_value is None
    assert PostgresCollectionService()._db_to_model(item).to_dict()['fmv_value'] is None
    assert build_portfolio([item], [], today=date.today())['total_value'] == 0
    item.notes = 'Preserve my notes'
    db.commit()
    repeated = sync_completed_capture_collection(db, store, submission_id=sub.id, user_id='owner')
    db.commit()
    assert repeated.id == item.id and repeated.notes == 'Preserve my notes'
    assert db.query(Collection).count() == 1
    assert queue.read_review(db, store, 'owner', sub.id)['version'] == saved['version']


def test_failed_collection_write_rolls_back_review_completion(db, store, monkeypatch):
    sub, _ = seed(db)
    initial = queue.read_review(db, store, 'owner', sub.id)
    def fail(*args, **kwargs):
        raise ValueError('Collection unavailable')
    monkeypatch.setattr(queue, 'sync_completed_capture_collection', fail)
    with pytest.raises(HTTPException):
        queue.save_review(db, store, 'owner', sub.id, mutation(initial, state='completed'))
    assert db.query(CaptureAuditReview).count() == 0
    assert db.query(AuditSession).count() == 0
    assert db.query(Collection).count() == 0


def test_review_carries_each_views_cover_outline_for_the_ruler(db):
    """Robert, 13 Nov 2026: a ruler in the audit. Its scale comes from the cover outline grading found in each photo,
    sent beside the cases on every read (fresh or resumed) and never stored in the review."""
    from app.models.premium import CoverFootprintEvidence
    polygon = [[180.0, 120.0], [1620.0, 120.0], [1620.0, 2280.0], [180.0, 2280.0]]
    result = PremiumGradeResult(comic_id="Synthetic comic", current_grade="8.5", potential_grade="9.0", grade_confidence=.9,
        views=[ViewEvidence(view="front_flat", image_width=1800, image_height=2400, cover_footprint=CoverFootprintEvidence(
                   state="resolved", source="image_quadrilateral", polygon_xy=polygon, image_width=1800, image_height=2400)),
               ViewEvidence(view="back_flat", image_width=1800, image_height=2400, cover_footprint=CoverFootprintEvidence(
                   state="unavailable", source="none", polygon_xy=[], image_width=1800, image_height=2400)),
               # An angled photo is squeezed by perspective (live outlines read 6.4-6.7 in wide against ~7): no ruler.
               ViewEvidence(view="front_angled", image_width=1800, image_height=2400, cover_footprint=CoverFootprintEvidence(
                   state="resolved", source="image_quadrilateral", polygon_xy=polygon, image_width=1800, image_height=2400))])
    store = SimpleNamespace(read=lambda _: result.model_dump_json().encode())
    sub, _ = seed(db)
    review = queue.read_review(db, store, "owner", sub.id)
    key = f"capture:{sub.id}:front_flat"
    assert set(review["cover_outlines"]) == {key}       # the back has no outline and the angled view is skewed
    assert review["cover_outlines"][key] == [[100.0, 50.0], [900.0, 50.0], [900.0, 950.0], [100.0, 950.0]]
    assert key in {c["id"] for c in review["cases"]}
    queue.save_review(db, store, "owner", sub.id, mutation(review))
    db.expire_all()
    resumed = queue.read_review(db, store, "owner", sub.id)
    assert resumed["cover_outlines"] == review["cover_outlines"]
    assert "cover_outlines" not in db.query(CaptureAuditReview).one().snapshot


def test_review_still_opens_when_the_result_cannot_be_read_for_outlines(db, store):
    sub, _ = seed(db)
    review = queue.read_review(db, store, "owner", sub.id)
    queue.save_review(db, store, "owner", sub.id, mutation(review))
    db.expire_all()
    broken = SimpleNamespace(read=lambda _: (_ for _ in ()).throw(OSError("store down")))
    resumed = queue.read_review(db, broken, "owner", sub.id)
    assert resumed["cover_outlines"] == {}


def test_duplicate_linked_to_a_box_that_is_itself_a_duplicate_blocks_completion(db, store, monkeypatch):
    """Rule 4 of docs/PLAN_20261114_same_photo_box_merging.md (ASM #70, 14 Nov): a "same as" must end at a
    kept box. A tear linked to a spine box that was later marked the same as a third box is not finished."""
    from app.models.audit import AuditRejectionReason, DuplicateResolution
    sub, _ = seed(db)
    initial = queue.read_review(db, store, "owner", sub.id)
    baseline = [queue.CaptureAuditCase.model_validate(c) for c in initial["cases"]]
    baseline[0].proposals = [
        AuditProposalUpsert(id="run", family="spine_issue", bbox=[10, 10, 40, 600], status="pending"),
        AuditProposalUpsert(id="tick", family="spine_issue", bbox=[15, 100, 20, 30], status="pending"),
        AuditProposalUpsert(id="tear", family="tear_chip", bbox=[15, 140, 20, 20], status="pending"),
    ]
    monkeypatch.setattr(queue, "initial_cases", lambda *args: copy.deepcopy(baseline))
    initial["cases"] = [c.model_dump(mode="json", by_alias=True) for c in baseline]
    body = mutation(initial, state="completed")
    run, tick, tear = body.cases[0].proposals
    run.status, run.severity_band = AuditStatus.ACCEPTED, 2
    for duplicate, target in ((tick, "run"), (tear, "tick")):
        duplicate.status = AuditStatus.REJECTED
        duplicate.rejection_reason = AuditRejectionReason.REJECTED_DUPLICATE
        duplicate.duplicate_resolution = DuplicateResolution.LINKED
        duplicate.canonical_duplicate_audit_session_id = body.cases[0].audit_session_id
        duplicate.canonical_duplicate_proposal_id = target
    with pytest.raises(HTTPException) as exc:
        queue.save_review(db, store, "owner", sub.id, body)
    assert exc.value.status_code == 422
    assert db.query(CaptureAuditReview).count() == 0
