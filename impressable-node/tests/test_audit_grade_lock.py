from contextlib import contextmanager
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.auth import get_current_user
from app.core import database
from app.core.database import get_db
from app.core.premium_read_model import project_premium_payload
from app.main import app
from app.models.db_models import AuditEvent, AuditProposal, AuditSession, PremiumGradeRecord
from app.models.premium import (
    DefectEvidence,
    PremiumGradeResult,
    SeverityLevel,
    ViewEvidence,
    ViewSlot,
)
from app.services import job_store, premium_vlm_worker


@pytest.fixture()
def audit_grade_lock_client(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'audit_grade_lock.db'}",
        connect_args={"check_same_thread": False},
    )
    for table in [
        AuditSession.__table__,
        AuditProposal.__table__,
        AuditEvent.__table__,
        PremiumGradeRecord.__table__,
    ]:
        table.create(engine)

    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def override_user():
        return {"sub": "unit-user", "user_id": "unit-user"}

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    client = TestClient(app)
    try:
        yield client, SessionLocal
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)
        engine.dispose()


def _source_result() -> PremiumGradeResult:
    front = DefectEvidence(
        id="front-corner",
        defect_type="corner_wear",
        class_id=1,
        view=ViewSlot.FRONT_FLAT,
        bbox=[100.0, 120.0, 80.0, 90.0],
        confidence=0.61,
        severity=SeverityLevel.MINOR,
        grade_eligible=False,
        needs_human_review=True,
        consensus_count=1,
        consensus_sources=["rfdetr"],
    )
    back = DefectEvidence(
        id="back-crease",
        defect_type="crease_bend",
        class_id=2,
        view=ViewSlot.BACK_FLAT,
        bbox=[180.0, 220.0, 100.0, 120.0],
        confidence=0.73,
        severity=SeverityLevel.MODERATE,
        grade_eligible=False,
        needs_human_review=True,
        consensus_count=1,
        consensus_sources=["rfdetr"],
    )
    return PremiumGradeResult(
        comic_id="raw-lock-test",
        current_grade="10.0",
        potential_grade="10.0",
        grade_confidence=0.61,
        views=[
            ViewEvidence(
                view=ViewSlot.FRONT_FLAT,
                image_width=1000,
                image_height=1500,
                defects=[front],
            ),
            ViewEvidence(
                view=ViewSlot.BACK_FLAT,
                image_width=1000,
                image_height=1500,
                defects=[back],
            ),
        ],
        defects=[front, back],
        grading_status="pending_audit",
        model_versions={"pipeline": "test"},
        policy_version="test-policy",
    )


def _seed_source(db, *, front_status="accepted", back_status="rejected"):
    result = _source_result()
    source = PremiumGradeRecord(
        user_id="unit-user",
        comic_id=result.comic_id,
        status="draft",
        grade_result=result.model_dump(mode="json"),
        current_grade=Decimal("10.0"),
        potential_grade=Decimal("10.0"),
        grade_confidence=Decimal("0.61"),
        model_versions={"pipeline": "test"},
        policy_version="test-policy",
        version=1,
    )
    front_session = AuditSession(
        audit_session_id="raw-lock-test:front_flat",
        user_id="unit-user",
        view="front_flat",
        status="active",
        sync_state="synced",
    )
    back_session = AuditSession(
        audit_session_id="raw-lock-test:back_flat",
        user_id="unit-user",
        view="back_flat",
        status="active",
        sync_state="synced",
    )
    front = AuditProposal(
        audit_session_id=front_session.audit_session_id,
        user_id="unit-user",
        proposal_id="front-corner",
        family="corner_wear",
        original_family="corner_wear",
        severity_band=5,
        original_severity_band=2,
        bbox=[100.0, 120.0, 180.0, 210.0],
        original_bbox=[100.0, 120.0, 180.0, 210.0],
        status=front_status,
        color_break=False,
        vlm={"confidence": 0.61},
    )
    back = AuditProposal(
        audit_session_id=back_session.audit_session_id,
        user_id="unit-user",
        proposal_id="back-crease",
        family="crease_bend",
        original_family="crease_bend",
        severity_band=3,
        original_severity_band=3,
        bbox=[180.0, 220.0, 280.0, 340.0],
        original_bbox=[180.0, 220.0, 280.0, 340.0],
        status=back_status,
        color_break=False,
        vlm={"confidence": 0.73},
    )
    db.add_all([source, front_session, back_session, front, back])
    db.commit()
    return source


def test_pending_audit_hides_numeric_grade_and_presses_roi():
    payload = project_premium_payload(_source_result())

    report = payload["grade_report"]
    assert report["grading_status"] == "pending_audit"
    assert report["audit_lock_required"] is True
    assert report["current_grade"] is None
    assert report["potential_grade"] is None
    assert report["pressing_recommendation"] is None


def test_grade_lock_recalculates_from_human_severity_and_versions_record(
    audit_grade_lock_client,
    monkeypatch,
):
    client, SessionLocal = audit_grade_lock_client

    async def no_roi_enrichment(**_kwargs):
        return None

    monkeypatch.setattr(
        "app.services.audit_grade_lock.harness_pipeline._enrich_pressing_with_roi",
        no_roi_enrichment,
    )
    with SessionLocal() as db:
        source = _seed_source(db)
        source_id = source.id

    response = client.post(
        "/audit/grade-lock",
        json={
            "source_grade_record_id": source_id,
            "audit_session_ids": [
                "raw-lock-test:front_flat",
                "raw-lock-test:back_flat",
            ],
        },
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["status"] == "draft"
    assert payload["grading_status"] == "confirmed_after_audit"
    assert payload["locked_defect_count"] == 1
    assert payload["grade_report"]["audit_locked"] is True
    assert payload["grade_report"]["current_grade"] is not None
    assert payload["grade_report"]["current_grade"] == payload["current_grade"]
    assert payload["grade_report"]["potential_grade"] == payload["potential_grade"]
    assert payload["grade_report"]["grade_range"] is None
    assert payload["grade_confidence"] is None

    with SessionLocal() as db:
        source = db.query(PremiumGradeRecord).filter_by(id=source_id).one()
        revision = db.query(PremiumGradeRecord).filter_by(id=payload["grade_record_id"]).one()
        sessions = db.query(AuditSession).order_by(AuditSession.view).all()

        assert source.status == "superseded"
        assert revision.previous_version_id == source_id
        assert revision.version == 2
        assert revision.grade_result["grading_status"] == "confirmed_after_audit"
        assert revision.grade_result["audit_lock"]["locked_defect_ids"] == ["front-corner"]
        assert revision.grade_result["defect_count"] == 1
        assert revision.grade_result["defects"][0]["severity"] == "severe"
        assert revision.grade_result["defects"][0]["human_confirmed"] is True
        assert [session.status for session in sessions] == ["complete", "complete"]


def test_grade_lock_grades_unverified_auto_resolved_accept_like_human_accept(
    audit_grade_lock_client,
    monkeypatch,
):
    client, SessionLocal = audit_grade_lock_client

    async def no_roi_enrichment(**_kwargs):
        return None

    monkeypatch.setattr(
        "app.services.audit_grade_lock.harness_pipeline._enrich_pressing_with_roi",
        no_roi_enrichment,
    )
    with SessionLocal() as db:
        source = _seed_source(db)
        source_id = source.id
        front = db.query(AuditProposal).filter_by(proposal_id="front-corner").one()
        front.vlm = {
            "confidence": 0.61,
            "evidence": {
                "audit_auto_resolved": True,
                "audit_auto_accept": True,
                "auto_resolve_decision": "accepted",
                "human_verified": False,
            },
        }
        db.commit()

    response = client.post(
        "/audit/grade-lock",
        json={
            "source_grade_record_id": source_id,
            "audit_session_ids": [
                "raw-lock-test:front_flat",
                "raw-lock-test:back_flat",
            ],
        },
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["locked_defect_count"] == 1
    with SessionLocal() as db:
        revision = db.query(PremiumGradeRecord).filter_by(id=payload["grade_record_id"]).one()
        assert revision.grade_result["defects"][0]["defect_type"] == "corner_wear"
        assert revision.grade_result["defects"][0]["severity"] == "severe"


def test_grade_lock_rejects_unresolved_proposals(audit_grade_lock_client, monkeypatch):
    client, SessionLocal = audit_grade_lock_client

    async def no_roi_enrichment(**_kwargs):
        return None

    monkeypatch.setattr(
        "app.services.audit_grade_lock.harness_pipeline._enrich_pressing_with_roi",
        no_roi_enrichment,
    )
    with SessionLocal() as db:
        source = _seed_source(db, front_status="needs_review")
        source_id = source.id

    response = client.post(
        "/audit/grade-lock",
        json={
            "source_grade_record_id": source_id,
            "audit_session_ids": [
                "raw-lock-test:front_flat",
                "raw-lock-test:back_flat",
            ],
        },
    )

    assert response.status_code == 409
    assert "Resolve every pending proposal" in response.json()["detail"]
    with SessionLocal() as db:
        assert db.query(PremiumGradeRecord).count() == 1
        assert db.query(PremiumGradeRecord).filter_by(id=source_id).one().status == "draft"


def test_provisional_grade_cannot_be_confirmed(audit_grade_lock_client):
    client, SessionLocal = audit_grade_lock_client
    with SessionLocal() as db:
        source = _seed_source(db)
        source_id = source.id

    response = client.post(f"/premium-grading/grades/{source_id}/confirm")

    assert response.status_code == 409
    assert "provisional grade" in response.json()["detail"]


def test_full_book_worker_persists_a_provisional_record_for_audit_lock(
    audit_grade_lock_client,
    monkeypatch,
):
    _, SessionLocal = audit_grade_lock_client
    job_id = "full-book-lock-source"
    user_id = "unit-user"

    @contextmanager
    def test_db_session():
        db = SessionLocal()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    monkeypatch.setattr(database, "get_db_session", test_db_session)
    job_store._mem_store.clear()
    job_store.create_job(job_id, user_id=user_id)
    payload = {
        "comic_id": f"bulk:{job_id}",
        "current_grade": "10.0",
        "potential_grade": "10.0",
        "grade_confidence": 0.8,
        "pipeline_action": "grading",
        "grading_status": "pending_audit",
        "model_versions": {"pipeline": "test"},
        "policy_version": "test-policy",
    }

    record_id = premium_vlm_worker._persist_provisional_grade_record(
        job_id=job_id,
        user_id=user_id,
        result=payload,
    )

    assert record_id is not None
    with SessionLocal() as db:
        record = db.query(PremiumGradeRecord).filter_by(id=record_id).one()
        assert record.status == "draft"
        assert record.grade_result["grading_status"] == "pending_audit"
        assert record.grade_result["job_id"] == job_id
