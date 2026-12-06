import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.auth import get_current_user
from app.core.database import get_db
from app.main import app
from app.models.audit import AuditEventCreate, AuditImportRequest, AuditProposalUpsert, PageColor
from app.models.db_models import (
    AuditEvent,
    AuditProposal,
    AuditSession,
    CaptureSubmission,
)
from app.models.premium import (
    DefectEvidence,
    PremiumGradeResult,
    PressingAnalysis,
    SeverityLevel,
    ViewEvidence,
    ViewSlot,
)
from app.services.audit_import import (
    _is_deterministic_qa_sample,
    build_audit_sessions_from_grading_result,
)
from scripts.export_audit_training_candidates import build_export


@pytest.fixture()
def audit_import_client(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'audit_import.db'}",
        connect_args={"check_same_thread": False},
    )
    for table in [
        CaptureSubmission.__table__,
        AuditSession.__table__,
        AuditProposal.__table__,
        AuditEvent.__table__,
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


def test_audit_event_contract_accepts_pwa_payload():
    payload = {
        "event_id": "event-1",
        "client_event_id": "client-event-1",
        "audit_session_id": "session-1",
        "collection_item_id": None,
        "gcd_issue_id": 123,
        "rl_group_id": "rl-job-1-00001",
        "rl_group_index": 1,
        "rl_group_size": 100,
        "view": "front_flat",
        "proposal_id": "proposal-1",
        "event_type": "proposal_accepted",
        "created_at_client": "2026-06-04T14:30:01.000Z",
        "created_at_server": None,
        "reviewer_id": "reviewer-1",
        "online_state": "offline",
        "source_models": {
            "detector": "dino_focus_zone",
            "dino": "facebook/dinov3-vits16-pretrain-lvd1689m",
            "vlm": "gemini-3.1-flash-image-preview",
            "policy_version": "dino-vlm-cover-audit-v1",
            "pipeline": "dino_vlm_human_audit",
        },
        "before": {
            "bbox": [10, 20, 80, 120],
            "family": "surface_wear",
            "status": "pending",
            "proposal_exists": True,
        },
        "after": {
            "bbox": [10, 20, 80, 120],
            "family": "surface_wear",
            "status": "accepted",
            "proposal_exists": True,
        },
        "page_color": "unknown",
        "display": {
            "action": "Proposal Accepted",
            "details": "Surface Wear set to Accepted",
        },
        "sync_status": "queued",
    }

    event = AuditEventCreate(**payload)

    assert event.client_event_id == "client-event-1"
    assert event.client_sequence is None
    assert event.after.status == "accepted"
    assert event.source_models.policy_version == "dino-vlm-cover-audit-v1"
    assert event.rl_group_id == "rl-job-1-00001"


def test_audit_event_contract_accepts_severity_changes_and_unset():
    event = AuditEventCreate(
        event_id="event-severity",
        client_event_id="client-event-severity",
        audit_session_id="session-1",
        collection_item_id=None,
        gcd_issue_id=123,
        view="front_flat",
        proposal_id="proposal-1",
        event_type="severity_changed",
        created_at_client="2026-07-06T14:30:01.000Z",
        reviewer_id="reviewer-1",
        online_state="online",
        source_models={
            "detector": "dino_focus_zone",
            "dino": "none",
            "vlm": "qwen",
            "policy_version": "dino-vlm-cover-audit-v1",
        },
        before={"severity_band": 3, "proposal_exists": True},
        after={"severity_band": None, "proposal_exists": True},
        page_color="unknown",
        display={"action": "Severity Changed", "details": "moderate (3) to Unset"},
    )

    assert event.event_type == "severity_changed"
    assert event.before.severity_band == 3
    assert event.after.severity_band is None


def test_rejected_duplicate_contract_requires_a_complete_link_when_linked():
    unresolved = AuditProposalUpsert(
        id="duplicate-1",
        family="crease_bend",
        bbox=[10, 20, 80, 120],
        status="rejected",
        rejectionReason="rejected_duplicate",
        duplicateResolution="needs_canonical",
    )
    assert unresolved.duplicate_resolution == "needs_canonical"

    with pytest.raises(ValueError, match="requires a canonical"):
        AuditProposalUpsert(
            id="duplicate-1",
            family="crease_bend",
            bbox=[10, 20, 80, 120],
            status="rejected",
            rejectionReason="rejected_duplicate",
            duplicateResolution="linked",
        )

    with pytest.raises(ValueError, match="only valid for rejected_duplicate"):
        AuditProposalUpsert(
            id="ordinary-negative",
            family="crease_bend",
            bbox=[10, 20, 80, 120],
            status="rejected",
            rejectionReason="artwork",
            duplicateResolution="linked",
            canonicalDuplicateAuditSessionId="session-1",
            canonicalDuplicateProposalId="canonical-1",
        )

    with pytest.raises(ValueError, match="only valid for rejected proposals"):
        AuditProposalUpsert(
            id="accepted-duplicate",
            family="crease_bend",
            bbox=[10, 20, 80, 120],
            status="accepted",
            rejectionReason="rejected_duplicate",
            duplicateResolution="needs_canonical",
        )


def test_rejected_duplicate_persists_canonical_provenance_and_exports_distinct_truth(
    audit_import_client,
):
    client, SessionLocal = audit_import_client
    session_id = "duplicate-session:front_flat"
    payload = {
        "id": session_id,
        "title": "Duplicate Test",
        "issue": "1",
        "view": "front_flat",
        "imageUrl": "/covers/duplicate-test-front.jpg",
        "updatedAt": "2026-09-04T14:00:00.000Z",
        "proposals": [
            {
                "id": "canonical-1",
                "family": "crease_bend",
                "originalFamily": "crease_bend",
                "bbox": [10, 20, 80, 120],
                "originalBbox": [10, 20, 80, 120],
                "status": "accepted",
                "source": "rfdetr",
                "vlm": {"confidence": 0.91, "evidence": {"detector_confidence": 0.87}},
            },
            {
                "id": "duplicate-1",
                "family": "crease_bend",
                "originalFamily": "crease_bend",
                "bbox": [12, 22, 82, 122],
                "originalBbox": [12, 22, 82, 122],
                "status": "rejected",
                "source": "yolo_sahi",
                "vlm": {"confidence": 0.82, "evidence": {"detector_confidence": 0.79}},
                "rejectionReason": "rejected_duplicate",
                "duplicateResolution": "linked",
                "canonicalDuplicateAuditSessionId": session_id,
                "canonicalDuplicateProposalId": "canonical-1",
            },
        ],
    }

    response = client.post("/audit/sessions", json=payload)
    assert response.status_code == 200, response.text

    with SessionLocal() as db:
        stored = db.query(AuditProposal).filter_by(proposal_id="duplicate-1").one()
        export = build_export(
            db,
            exported_at="2026-09-04T14:01:00+00:00",
            user_id="unit-user",
        )

    assert stored.rejection_reason == "rejected_duplicate"
    assert stored.canonical_duplicate_proposal_id == "canonical-1"
    duplicate = next(
        candidate for candidate in export["candidates"]
        if candidate["proposal_id"] == "duplicate-1"
    )
    assert duplicate["training_targets"] == ["rejected_duplicate"]
    assert "rejected_negative" not in duplicate["training_targets"]
    assert duplicate["final"]["bbox"] == [12, 22, 82, 122]
    assert duplicate["final"]["confidence"] == 0.79
    assert duplicate["final"]["canonical_duplicate_audit_session_id"] == session_id
    assert duplicate["final"]["canonical_duplicate_proposal_id"] == "canonical-1"


def test_rejected_duplicate_session_rejects_missing_or_nonaccepted_canonical(
    audit_import_client,
):
    client, _ = audit_import_client
    session_id = "invalid-duplicate-session:front_flat"
    response = client.post(
        "/audit/sessions",
        json={
            "id": session_id,
            "view": "front_flat",
            "updatedAt": "2026-09-04T14:00:00.000Z",
            "proposals": [{
                "id": "duplicate-1",
                "family": "crease_bend",
                "bbox": [12, 22, 82, 122],
                "status": "rejected",
                "rejectionReason": "rejected_duplicate",
                "duplicateResolution": "linked",
                "canonicalDuplicateAuditSessionId": session_id,
                "canonicalDuplicateProposalId": "missing-canonical",
            }],
        },
    )
    assert response.status_code == 409
    assert "must exist and be accepted" in response.json()["detail"]


def test_stale_session_upsert_cannot_undo_newer_audit_event(audit_import_client):
    client, SessionLocal = audit_import_client
    accepted = {
        "event_id": "event-accepted",
        "client_event_id": "client-accepted",
        "audit_session_id": "stale-session:front_flat",
        "collection_item_id": None,
        "gcd_issue_id": None,
        "view": "front_flat",
        "proposal_id": "manual-defect",
        "event_type": "proposal_accepted",
        "created_at_client": "2026-07-15T00:11:14.266Z",
        "reviewer_id": "reviewer-1",
        "online_state": "online",
        "source_models": {
            "detector": "dino_vlm",
            "dino": "none",
            "vlm": "qwen",
            "policy_version": "audit-v1",
        },
        "before": {
            "bbox": [814, 26, 909, 56],
            "family": "tear_chip",
            "severity_band": 3,
            "status": "needs_review",
            "proposal_exists": True,
        },
        "after": {
            "bbox": [814, 26, 909, 56],
            "family": "tear_chip",
            "severity_band": 3,
            "status": "accepted",
            "proposal_exists": True,
        },
        "page_color": "unknown",
        "display": {"action": "Proposal Accepted", "details": "accepted"},
    }
    assert client.post("/audit/events", json=accepted).status_code == 200

    stale_snapshot = {
        "id": "stale-session:front_flat",
        "view": "front_flat",
        "updatedAt": "2026-07-15T00:11:13.511Z",
        "proposals": [{
            "id": "manual-defect",
            "family": "tear_chip",
            "severityBand": 3,
            "bbox": [814, 26, 909, 56],
            "status": "needs_review",
            "source": "dino_vlm",
            "updatedAt": "2026-07-15T00:11:13.511Z",
        }],
    }
    assert client.post("/audit/sessions", json=stale_snapshot).status_code == 200

    with SessionLocal() as db:
        proposal = db.query(AuditProposal).filter_by(proposal_id="manual-defect").one()
        export = build_export(db, exported_at="2026-07-15T00:12:00+00:00", user_id="unit-user")

    assert proposal.status == "accepted"
    assert export["candidates"][0]["final"]["status"] == "accepted"
    assert "accepted_positive" in export["candidates"][0]["training_targets"]


@pytest.mark.parametrize("arrival_order", [(1, 2), (2, 1)])
def test_equal_client_timestamps_use_client_sequence_end_to_end(
    audit_import_client,
    arrival_order,
):
    client, SessionLocal = audit_import_client
    session_id = f"equal-time-{arrival_order[0]}-{arrival_order[1]}:front_flat"
    created_at = "2026-07-17T12:00:00.123Z"

    def event(sequence: int, status: str, page_color: str) -> dict:
        return {
            "event_id": f"event-{session_id}-{sequence}",
            "client_event_id": f"client-{session_id}-{sequence}",
            "client_sequence": sequence,
            "audit_session_id": session_id,
            "view": "front_flat",
            "proposal_id": "proposal-1",
            "event_type": f"proposal_{status}",
            "created_at_client": created_at,
            "reviewer_id": "reviewer-1",
            "online_state": "offline",
            "source_models": {
                "detector": "dino_vlm",
                "dino": "none",
                "vlm": "qwen",
                "policy_version": "audit-v1",
            },
            "before": {
                "bbox": [10, 20, 80, 120],
                "family": "surface_wear",
                "status": "pending",
                "proposal_exists": True,
            },
            "after": {
                "bbox": [10, 20, 80, 120],
                "family": "surface_wear",
                "status": status,
                "proposal_exists": True,
            },
            "page_color": page_color,
            "display": {"action": status, "details": status},
        }

    events = {
        1: event(1, "rejected", "white"),
        2: event(2, "accepted", "cream"),
    }
    for sequence in arrival_order:
        assert client.post("/audit/events", json=events[sequence]).status_code == 200

    with SessionLocal() as db:
        proposal = db.query(AuditProposal).filter_by(
            audit_session_id=session_id,
            proposal_id="proposal-1",
        ).one()
        session = db.query(AuditSession).filter_by(audit_session_id=session_id).one()
        export = build_export(
            db,
            exported_at="2026-07-17T12:01:00+00:00",
            user_id="unit-user",
        )

    assert proposal.status == "accepted"
    assert session.page_color == "cream"
    assert export["candidates"][0]["final"]["status"] == "accepted"
    assert [row["client_sequence"] for row in export["candidates"][0]["events"]] == [1, 2]


def test_canonical_and_legacy_grading_routes_are_registered():
    paths = {route.path for route in app.routes if hasattr(route, "path")}

    assert "/grading-pipeline/upload" in paths
    assert "/grading-pipeline/grade" in paths
    assert "/premium-grading/upload" in paths
    assert "/premium-grading/grade" in paths
    assert "/audit/events" in paths
    assert "/audit/import/grading-result" in paths


def test_grading_result_import_projects_cover_audit_sessions():
    defect = DefectEvidence(
        id="defect-1",
        defect_type="surface_wear",
        class_id=6,
        view=ViewSlot.FRONT_FLAT,
        bbox=[10.0, 20.0, 80.0, 120.0],
        confidence=0.91,
        severity=SeverityLevel.MINOR,
        color_break=False,
        consensus_sources=["dino", "vlm"],
        consensus_count=2,
        consensus_group_id="front_flat:surface_wear:group1",
        proposal_sources=["rfdetr:surface_wear_v7", "qwen:235b"],
        proposal_source_count=2,
        fused_group_size=2,
        detection_source="dino_vlm",
        detector_confidence=0.74,
        pre_fusion_confidence=0.69,
        post_fusion_confidence=0.84,
        vlm_adjusted_confidence=0.91,
        vlm_confidence_adjustment=0.07,
        vlm_description="Light surface rub near the lower right.",
    )
    result = PremiumGradeResult(
        comic_id="comic-1",
        current_grade="8.5",
        potential_grade="9.0",
        grade_confidence=0.9,
        page_quality="off-white",
        views=[
            ViewEvidence(
                view=ViewSlot.FRONT_FLAT,
                image_width=1000,
                image_height=1400,
                native_image_width=2000,
                native_image_height=2800,
                working_image_width=1000,
                working_image_height=1400,
                used_native_image=True,
                resolution_mode="native",
                defects=[defect],
            )
        ],
        defects=[defect],
        pressing=PressingAnalysis(),
        model_version="grading-v1",
        job_mode="audit_single",
        pipeline_action="auditing",
        grade_scope="audit_only",
        grading_status="not_requested",
    )
    request = AuditImportRequest(
        grade_result=result.model_dump(mode="json"),
        import_id="job-1",
        rl_group_size=100,
        submitted_cover_image_uris={"front_flat": "/covers/front.jpg"},
        clean_reference_image_uris={"front_flat": "/covers/clean-front.jpg"},
    )

    sessions = build_audit_sessions_from_grading_result(request)

    assert len(sessions) == 1
    assert sessions[0].audit_session_id == "job-1:front_flat"
    assert sessions[0].view == "front_flat"
    assert sessions[0].image_url == "/covers/front.jpg"
    assert sessions[0].clean_reference_image_uri == "/covers/clean-front.jpg"
    assert sessions[0].native_image_width == 2000
    assert sessions[0].native_image_height == 2800
    assert sessions[0].working_image_width == 1000
    assert sessions[0].working_image_height == 1400
    assert sessions[0].used_native_image is True
    assert sessions[0].resolution_mode == "native"
    assert sessions[0].page_color == "off_white"
    assert sessions[0].source_models.pipeline_action == "auditing"
    assert sessions[0].source_models.detector_resolution_mode == "native"
    assert sessions[0].source_models.audit_import_run_id == "job-1"
    assert sessions[0].rl_group_id == "rl-job-1-00001"
    assert sessions[0].rl_group_index == 1
    assert sessions[0].rl_group_size == 100
    assert sessions[0].proposals[0].proposal_id == "defect-1"
    assert sessions[0].proposals[0].severity_band == 2
    assert sessions[0].proposals[0].original_severity_band == 2
    assert sessions[0].proposals[0].bbox == [10, 14, 90, 100]
    assert sessions[0].proposals[0].original_bbox == [10, 14, 90, 100]
    assert sessions[0].proposals[0].status == "pending"
    assert sessions[0].proposals[0].consensus_group_id == "front_flat:surface_wear:group1"
    assert sessions[0].proposals[0].proposal_sources == [
        "rfdetr:surface_wear_v7",
        "qwen:235b",
    ]
    assert sessions[0].proposals[0].proposal_source_count == 2
    assert sessions[0].proposals[0].fused_group_size == 2
    assert sessions[0].proposals[0].dino is None
    assert sessions[0].proposals[0].vlm["evidence"]["detector_confidence"] == 0.74
    assert sessions[0].proposals[0].vlm["evidence"]["pre_fusion_confidence"] == 0.69
    assert sessions[0].proposals[0].vlm["evidence"]["post_fusion_confidence"] == 0.84
    assert sessions[0].proposals[0].vlm["evidence"]["audit_import_run_id"] == "job-1"
    assert sessions[0].proposals[0].vlm["evidence"]["resolution_mode"] == "native"
    assert sessions[0].proposals[0].vlm["evidence"]["detector_used_native_image"] is True
    assert sessions[0].proposals[0].vlm["evidence"]["proposal_sources"] == [
        "rfdetr:surface_wear_v7",
        "qwen:235b",
    ]
    assert sessions[0].proposals[0].vlm["evidence"]["vlm"] == {
        "confidence_adjustment": 0.07,
        "adjusted_confidence": 0.91,
    }
    assert "Light surface rub" in sessions[0].proposals[0].vlm_notes


def test_grading_result_import_opens_uncalibrated_grade_eligible_and_preserves_review():
    accepted = DefectEvidence(
        id="accepted-defect",
        defect_type="spine_stress",
        class_id=0,
        view=ViewSlot.FRONT_FLAT,
        bbox=[10.0, 20.0, 80.0, 120.0],
        confidence=0.91,
        severity=SeverityLevel.MINOR,
        color_break=False,
        grade_eligible=True,
    )
    review = DefectEvidence(
        id="review-defect",
        defect_type="corner_wear",
        class_id=1,
        view=ViewSlot.FRONT_FLAT,
        bbox=[110.0, 120.0, 60.0, 70.0],
        confidence=0.52,
        severity=SeverityLevel.MODERATE,
        color_break=True,
        grade_eligible=False,
        needs_human_review=True,
        human_review_reason_codes=["needs_human_review"],
    )
    result = PremiumGradeResult(
        comic_id="status-comic",
        current_grade="8.5",
        potential_grade="9.0",
        views=[
            ViewEvidence(
                view=ViewSlot.FRONT_FLAT,
                image_width=1000,
                image_height=1400,
                defects=[accepted, review],
            )
        ],
        defects=[accepted, review],
    )
    request = AuditImportRequest(
        grade_result=result.model_dump(mode="json"),
        import_id="status-job",
        submitted_cover_image_uris={"front_flat": "/covers/front.jpg"},
    )

    sessions = build_audit_sessions_from_grading_result(request)

    proposals = {proposal.proposal_id: proposal for proposal in sessions[0].proposals}
    assert proposals["accepted-defect"].status == "pending"
    assert proposals["accepted-defect"].original_status == "pending"
    assert proposals["accepted-defect"].vlm["evidence"]["grade_eligible"] is True
    assert proposals["accepted-defect"].vlm["evidence"]["needs_human_review"] is False
    assert proposals["review-defect"].status == "needs_review"
    assert proposals["review-defect"].original_status == "needs_review"
    assert proposals["review-defect"].vlm["evidence"]["grade_eligible"] is False
    assert proposals["review-defect"].vlm["evidence"]["needs_human_review"] is True
    assert proposals["review-defect"].vlm["evidence"]["human_review_reason_codes"] == [
        "needs_human_review"
    ]


def test_detector_auto_accept_import_preserves_provenance_but_live_gate_opens_it(monkeypatch):
    monkeypatch.setenv("PREMIUM_AUTO_ACCEPT_QA_SAMPLE_RATE", "1.0")
    defect = DefectEvidence(
        id="auto-accepted-defect",
        defect_type="spine_stress",
        class_id=0,
        view=ViewSlot.FRONT_FLAT,
        bbox=[10.0, 20.0, 80.0, 120.0],
        confidence=0.91,
        severity=SeverityLevel.MINOR,
        grade_eligible=True,
        audit_auto_accept=True,
        auto_accept_policy_version="unit-v3",
        auto_accept_reason="wilson_precision_floor_met",
        auto_accept_accept_rate=0.97,
        auto_accept_labeled_samples=100,
        auto_accept_min_confidence=0.8,
        auto_accept_severity_gate_passed=True,
    )
    result = PremiumGradeResult(
        comic_id="auto-comic",
        current_grade="9.0",
        potential_grade="9.2",
        views=[ViewEvidence(
            view=ViewSlot.FRONT_FLAT,
            image_width=1000,
            image_height=1400,
            defects=[defect],
        )],
        defects=[defect],
    )
    request = AuditImportRequest(
        grade_result=result.model_dump(mode="json"),
        import_id="auto-job",
        submitted_cover_image_uris={"front_flat": "/covers/front.jpg"},
    )

    proposal = build_audit_sessions_from_grading_result(request)[0].proposals[0]
    evidence = proposal.vlm["evidence"]

    assert proposal.status == "pending"
    assert evidence["audit_auto_accept"] is True
    assert evidence["auto_accept_policy_version"] == "unit-v3"
    assert evidence["auto_accept_reason"] == "wilson_precision_floor_met"
    assert evidence["auto_accept_min_confidence"] == 0.8
    assert evidence["auto_accept_accept_rate"] == 0.97
    assert evidence["auto_accept_labeled_samples"] == 100
    assert evidence["qa_sample"] is True


def test_auto_accept_import_demotes_missing_severity_and_failed_gate():
    missing_severity = DefectEvidence(
        id="missing-severity",
        defect_type="spine_stress",
        class_id=0,
        view=ViewSlot.FRONT_FLAT,
        bbox=[10.0, 20.0, 80.0, 120.0],
        confidence=0.91,
        grade_eligible=True,
        audit_auto_accept=True,
        auto_accept_severity_gate_passed=True,
    )
    failed_gate = DefectEvidence(
        id="failed-gate",
        defect_type="tear_chip",
        class_id=3,
        view=ViewSlot.FRONT_FLAT,
        bbox=[110.0, 120.0, 60.0, 70.0],
        confidence=0.91,
        severity=SeverityLevel.MINOR,
        grade_eligible=True,
        audit_auto_accept=True,
        auto_accept_severity_gate_passed=False,
    )
    result = PremiumGradeResult(
        comic_id="demotion-comic",
        current_grade="9.0",
        potential_grade="9.2",
        views=[ViewEvidence(
            view=ViewSlot.FRONT_FLAT,
            image_width=1000,
            image_height=1400,
            defects=[missing_severity, failed_gate],
        )],
        defects=[missing_severity, failed_gate],
    )
    request = AuditImportRequest(
        grade_result=result.model_dump(mode="json", exclude_unset=True),
        import_id="demotion-job",
        submitted_cover_image_uris={"front_flat": "/covers/front.jpg"},
    )

    proposals = {
        proposal.proposal_id: proposal
        for proposal in build_audit_sessions_from_grading_result(request)[0].proposals
    }

    assert proposals["missing-severity"].status == "needs_review"
    assert "auto_accept_missing_severity" in proposals["missing-severity"].vlm_review_reasons
    assert "auto_accept_missing_severity" in proposals["missing-severity"].vlm["evidence"]["human_review_reason_codes"]
    assert proposals["failed-gate"].status == "needs_review"
    assert "auto_accept_severity_gate_failed" in proposals["failed-gate"].vlm_review_reasons


def test_auto_accept_qa_sample_is_deterministic_and_rate_bounded():
    ids = [f"proposal-{index}" for index in range(1000)]
    first = [_is_deterministic_qa_sample(proposal_id, 0.10) for proposal_id in ids]
    second = [_is_deterministic_qa_sample(proposal_id, 0.10) for proposal_id in ids]

    assert first == second
    assert 70 <= sum(first) <= 130
    assert _is_deterministic_qa_sample("anything", 0.0) is False
    assert _is_deterministic_qa_sample("anything", 1.0) is True


def test_grading_result_import_preserves_judge_notes_without_legacy_description():
    defect = DefectEvidence(
        id="judged-defect-1",
        defect_type="corner_wear",
        class_id=1,
        view=ViewSlot.FRONT_FLAT,
        bbox=[10.0, 20.0, 80.0, 120.0],
        confidence=0.66,
        severity=SeverityLevel.MINOR,
        color_break=False,
        consensus_sources=["rfdetr:corner_wear", "vlm_judge"],
        consensus_count=2,
        vlm_judge_attempted=True,
        vlm_verdict="uncertain",
        vlm_visual_evidence="frayed paper fibers are visible at the corner",
        vlm_review_reasons=["box should focus on the single corner chip"],
        vlm_box_fit="loose",
        vlm_box_edit_reason="box includes surrounding intact margin",
    )
    result = PremiumGradeResult(
        comic_id="judge-notes-comic",
        current_grade="8.5",
        potential_grade="9.0",
        views=[
            ViewEvidence(
                view=ViewSlot.FRONT_FLAT,
                image_width=1000,
                image_height=1400,
                defects=[defect],
            )
        ],
        defects=[defect],
    )
    request = AuditImportRequest(
        grade_result=result.model_dump(mode="json"),
        import_id="judge-notes-job",
        submitted_cover_image_uris={"front_flat": "/covers/front.jpg"},
    )

    sessions = build_audit_sessions_from_grading_result(request)

    proposal = sessions[0].proposals[0]
    assert proposal.vlm["parsed"] is True
    assert "frayed paper fibers" in proposal.vlm_notes
    assert "box should focus" not in proposal.vlm_notes
    assert "box includes surrounding intact margin" in proposal.vlm_notes
    assert proposal.vlm_review_reasons == ["box should focus on the single corner chip"]
    assert proposal.original_vlm_review_reasons == [
        "box should focus on the single corner chip"
    ]
    assert proposal.vlm["evidence"]["vlm"]["judge_attempted"] is True
    assert proposal.vlm["evidence"]["vlm"]["verdict"] == "uncertain"
    assert proposal.vlm["evidence"]["vlm"]["visual_evidence"] == (
        "frayed paper fibers are visible at the corner"
    )
    assert proposal.vlm["evidence"]["vlm"]["review_reasons"] == [
        "box should focus on the single corner chip"
    ]


def test_audit_import_event_export_keeps_vlm_and_reviewer_notes_split(audit_import_client):
    client, SessionLocal = audit_import_client
    defect = DefectEvidence(
        id="split-defect-1",
        defect_type="surface_wear",
        class_id=6,
        view=ViewSlot.FRONT_FLAT,
        bbox=[10.0, 20.0, 80.0, 120.0],
        confidence=0.66,
        severity=SeverityLevel.MINOR,
        color_break=False,
        grade_eligible=False,
        needs_human_review=True,
        vlm_judge_attempted=True,
        vlm_description="Judge saw light gloss scuffing.",
        vlm_verdict="uncertain",
        vlm_review_reasons=["vlm_required_missing"],
    )
    result = PremiumGradeResult(
        comic_id="split-note-comic",
        current_grade="8.5",
        potential_grade="9.0",
        views=[
            ViewEvidence(
                view=ViewSlot.FRONT_FLAT,
                image_width=1000,
                image_height=1400,
                defects=[defect],
            )
        ],
        defects=[defect],
        model_version="grading-v1",
    )
    request = AuditImportRequest(
        grade_result=result.model_dump(mode="json"),
        import_id="split-note-job",
        title="Split Note Book",
        issue="1",
        submitted_cover_image_uris={"front_flat": "/covers/front.jpg"},
    )

    import_response = client.post(
        "/audit/import/grading-result",
        json=request.model_dump(mode="json"),
    )

    assert import_response.status_code == 200
    proposal_payload = import_response.json()["sessions"][0]["proposals"][0]
    assert proposal_payload["vlmNotes"] == (
        "Judge saw light gloss scuffing.\nVLM verdict: uncertain"
    )
    assert proposal_payload["vlmReviewReasons"] == ["vlm_required_missing"]

    event_payload = {
        "event_id": "event-split-note",
        "client_event_id": "client-event-split-note",
        "audit_session_id": "split-note-job:front_flat",
        "collection_item_id": None,
        "gcd_issue_id": None,
        "view": "front_flat",
        "proposal_id": "split-defect-1",
        "event_type": "qa_note_edited",
        "created_at_client": "2026-07-08T15:00:00.000Z",
        "reviewer_id": "auditor-1",
        "online_state": "online",
        "source_models": {
            "detector": "detector",
            "dino": "none",
            "vlm": "qwen",
            "policy_version": "grading-v1",
        },
        "before": {
            "bbox": proposal_payload["bbox"],
            "family": "surface_wear",
            "status": "needs_review",
            "vlm_notes": proposal_payload["vlmNotes"],
            "vlm_review_reasons": ["vlm_required_missing"],
            "reviewer_note": "",
            "proposal_exists": True,
        },
        "after": {
            "bbox": proposal_payload["bbox"],
            "family": "surface_wear",
            "status": "needs_review",
            "vlm_notes": proposal_payload["vlmNotes"],
            "vlm_review_reasons": ["vlm_required_missing"],
            "reviewer_note": "Human reviewer note only.",
            "proposal_exists": True,
        },
        "page_color": "unknown",
        "display": {
            "action": "QA Note Edited",
            "details": "Human reviewer note only.",
        },
    }

    event_response = client.post("/audit/events", json=event_payload)

    assert event_response.status_code == 200
    with SessionLocal() as db:
        export = build_export(
            db,
            exported_at="2026-07-08T15:01:00+00:00",
            user_id="unit-user",
        )

    assert export["candidate_count"] == 1
    candidate = export["candidates"][0]
    assert candidate["training_targets"] == [
        "explanation_feedback",
        "review_deferred",
    ]
    assert candidate["original"]["vlm_notes"] == proposal_payload["vlmNotes"]
    assert candidate["original"]["reviewer_note"] == ""
    assert candidate["original"]["vlm_review_reasons"] == ["vlm_required_missing"]
    assert candidate["final"]["vlm_notes"] == proposal_payload["vlmNotes"]
    assert candidate["final"]["reviewer_note"] == "Human reviewer note only."
    assert candidate["final"]["vlm_review_reasons"] == ["vlm_required_missing"]
    assert "vlm_required_missing" not in candidate["final"]["vlm_notes"]


def test_grading_result_import_rejects_missing_view_dimensions():
    defect = DefectEvidence(
        id="bad-dims-defect",
        defect_type="surface_wear",
        class_id=6,
        view=ViewSlot.FRONT_FLAT,
        bbox=[10.0, 20.0, 80.0, 120.0],
        confidence=0.91,
        severity=SeverityLevel.MINOR,
        color_break=False,
    )
    result = PremiumGradeResult(
        comic_id="bad-dims-comic",
        current_grade="8.5",
        potential_grade="9.0",
        views=[
            ViewEvidence(
                view=ViewSlot.FRONT_FLAT,
                image_width=0,
                image_height=0,
                defects=[defect],
            )
        ],
        defects=[defect],
    )
    request = AuditImportRequest(
        grade_result=result.model_dump(mode="json"),
        import_id="bad-dims-job",
        submitted_cover_image_uris={"front_flat": "/covers/front.jpg"},
    )

    with pytest.raises(ValueError, match="missing image dimensions"):
        build_audit_sessions_from_grading_result(request)


def test_grading_result_import_projects_native_detector_bboxes_to_virtual_canvas():
    defect = DefectEvidence(
        id="native-defect-1",
        defect_type="spine_stress",
        class_id=0,
        view=ViewSlot.FRONT_FLAT,
        bbox=[160.0, 240.0, 160.0, 240.0],
        confidence=0.82,
        severity=SeverityLevel.MINOR,
        color_break=False,
        consensus_sources=["detector"],
        consensus_count=1,
        detection_source="rfdetr",
    )
    result = PremiumGradeResult(
        comic_id="native-comic-1",
        current_grade="9.0",
        potential_grade="9.2",
        views=[
            ViewEvidence(
                view=ViewSlot.FRONT_FLAT,
                image_width=1600,
                image_height=2400,
                native_image_width=1600,
                native_image_height=2400,
                working_image_width=800,
                working_image_height=1200,
                used_native_image=True,
                defects=[defect],
            )
        ],
        defects=[defect],
    )
    request = AuditImportRequest(
        grade_result=result.model_dump(mode="json"),
        import_id="native-job-1",
        submitted_cover_image_uris={"front_flat": "/covers/front-native-normalized.jpg"},
    )

    sessions = build_audit_sessions_from_grading_result(request)

    assert sessions[0].used_native_image is True
    assert sessions[0].native_image_width == 1600
    assert sessions[0].working_image_width == 800
    assert sessions[0].proposals[0].bbox == [100, 100, 200, 200]
    assert sessions[0].proposals[0].original_bbox == [100, 100, 200, 200]
    assert sessions[0].proposals[0].dino is None


def test_grading_result_import_preserves_real_dino_metadata():
    defect = DefectEvidence(
        id="dino-defect-1",
        defect_type="corner_wear",
        class_id=1,
        view=ViewSlot.FRONT_FLAT,
        bbox=[100.0, 200.0, 80.0, 120.0],
        confidence=0.35,
        severity=SeverityLevel.MINOR,
        color_break=False,
        consensus_sources=["dino_reference_delta", "vlm"],
        consensus_count=2,
        detection_source="dino_reference_delta",
        dino_anomaly_rank=3,
        dino_anomaly_score=0.108,
        dino_anomaly_percentile=97.5,
        dino_component_pad=0.02,
        dino_model_id="facebook/dinov3-vits16-pretrain-lvd1689m",
        dino_proposal_mode="patch_component",
        dino_tile_count=4,
        dino_tile_indices=[100001, 100002, 100003, 100004],
    )
    result = PremiumGradeResult(
        comic_id="dino-comic-1",
        current_grade="9.0",
        potential_grade="9.2",
        views=[
            ViewEvidence(
                view=ViewSlot.FRONT_FLAT,
                image_width=1000,
                image_height=1500,
                defects=[defect],
            )
        ],
        defects=[defect],
    )
    request = AuditImportRequest(
        grade_result=result.model_dump(mode="json"),
        import_id="dino-job-1",
        submitted_cover_image_uris={"front_flat": "/covers/front.jpg"},
    )

    sessions = build_audit_sessions_from_grading_result(request)

    proposal = sessions[0].proposals[0]
    assert proposal.source == "dino_reference_delta"
    assert proposal.dino == {
        "rank": 3,
        "score": 0.108,
        "percentile": 97.5,
        "componentPad": 0.02,
        "model": "facebook/dinov3-vits16-pretrain-lvd1689m",
        "proposalMode": "patch_component",
        "tileCount": 4,
        "tileIndices": [100001, 100002, 100003, 100004],
    }
    assert proposal.vlm["evidence"]["dino"] == proposal.dino


def test_drifted_duplicate_event_acks_idempotent_instead_of_conflict():
    """Same event UUID with drifted content must ack (first write wins), not 409.

    Regression for the 2026-07-08 sync-queue trap: events that synced once but
    whose client snapshots were mutated afterwards (severity set post-accept)
    retried forever against a 409 duplicate_payload_mismatch.
    """
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from app.api.routes_audit import _handle_existing_event
    from app.models.db_models import AuditEvent

    record = AuditEvent(
        id="server-event-1",
        event_id="event-1",
        client_event_id="client-event-1",
        audit_session_id="session-1",
        event_type="proposal_accepted",
        created_at_server=datetime(2026, 7, 7, tzinfo=timezone.utc),
        conflict_state="none",
        request_payload={
            "event_id": "event-1",
            "client_event_id": "client-event-1",
            "audit_session_id": "session-1",
            "proposal_id": "proposal-1",
            "event_type": "proposal_accepted",
            "created_at_client": "2026-07-06T23:39:39.333000Z",
            "before": {"family": "tear_chip", "status": "needs_review"},
            "after": {"family": "tear_chip", "status": "accepted"},
            "page_color": "unknown",
        },
    )
    drifted_payload = {
        **record.request_payload,
        # client mutated its stored snapshot after the original sync
        "before": {"family": "tear_chip", "status": "needs_review", "severity_band": 1},
        "after": {"family": "tear_chip", "status": "accepted", "severity_band": 1},
    }
    db = SimpleNamespace(commit=lambda: None)

    response = _handle_existing_event(db, record, drifted_payload)

    assert response.idempotent is True
    assert response.sync_status.value == "synced"
    assert response.server_event_id == "server-event-1"
    assert record.conflict_state == "duplicate_payload_mismatch"


def test_identical_duplicate_event_acks_without_conflict_flag():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from app.api.routes_audit import _handle_existing_event
    from app.models.db_models import AuditEvent

    payload = {
        "event_id": "event-2",
        "client_event_id": "client-event-2",
        "audit_session_id": "session-1",
        "proposal_id": "proposal-2",
        "event_type": "proposal_rejected",
        "created_at_client": "2026-07-06T23:40:00.000000Z",
        "before": {"family": "stain", "status": "pending"},
        "after": {"family": "stain", "status": "rejected"},
        "page_color": "unknown",
    }
    record = AuditEvent(
        id="server-event-2",
        event_id="event-2",
        client_event_id="client-event-2",
        audit_session_id="session-1",
        event_type="proposal_rejected",
        created_at_server=datetime(2026, 7, 7, tzinfo=timezone.utc),
        conflict_state="none",
        request_payload=dict(payload),
    )
    db = SimpleNamespace(commit=lambda: None)

    response = _handle_existing_event(db, record, dict(payload))

    assert response.idempotent is True
    assert record.conflict_state == "none"


def test_audit_session_upsert_persists_metadata_and_edit_ledger_and_reads_back(
    audit_import_client,
):
    """WO-2026-07-17-A: the audit contract carries comic metadata + a
    human-edit ledger, and both round-trip through the existing audit sync
    (POST /audit/sessions) instead of being dropped."""
    client, SessionLocal = audit_import_client
    session_id = "metadata-session:front_flat"
    payload = {
        "id": session_id,
        "view": "front_flat",
        "title": "Action Comics",
        "issue": "1",
        "metadata": {
            "seriesTitle": "Action Comics",
            "issueNumber": "1",
            "publisher": "DC Comics",
            "year": 1938,
            "labelGrade": "9.8",
            "certNo": "1234567890",
            "pageQuality": "white",
            "identitySource": "label_ocr",
            "identityMatchVerdict": "same_issue",
        },
        "metadataEdits": [
            {
                "field": "identity.series_name",
                "original_value": "Actoin Comics",
                "original_source": "cover_ocr",
                "new_value": "Action Comics",
                "edited_by": "auditor-1",
                "edited_at": "2026-07-17T12:00:00+00:00",
            }
        ],
    }

    response = client.post("/audit/sessions", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["metadata"]["seriesTitle"] == "Action Comics"
    assert body["metadata"]["issueNumber"] == "1"
    assert body["metadata"]["certNo"] == "1234567890"
    assert body["metadata"]["labelGrade"] == "9.8"
    assert body["metadata"]["identityMatchVerdict"] == "same_issue"
    assert body["metadata_edits"][0]["field"] == "identity.series_name"
    assert body["metadata_edits"][0]["original_value"] == "Actoin Comics"
    assert body["metadata_edits"][0]["new_value"] == "Action Comics"
    assert body["metadata_edits"][0]["edited_by"] == "auditor-1"

    with SessionLocal() as db:
        session = db.query(AuditSession).filter_by(audit_session_id=session_id).one()

    assert session.comic_metadata["series_title"] == "Action Comics"
    assert session.comic_metadata["cert_no"] == "1234567890"
    assert session.comic_metadata["identity_source"] == "label_ocr"
    assert session.metadata_edits[0]["field"] == "identity.series_name"
    assert session.metadata_edits[0]["new_value"] == "Action Comics"


def test_audit_session_upsert_without_metadata_leaves_it_null(audit_import_client):
    """Flag-off / no metadata supplied: fields must be null/empty, not error,
    and the rest of the session upsert stays unaffected."""
    client, SessionLocal = audit_import_client
    session_id = "no-metadata-session:front_flat"
    payload = {
        "id": session_id,
        "view": "front_flat",
        "title": "Some Comic",
        "issue": "1",
    }

    response = client.post("/audit/sessions", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["metadata"] is None
    assert body["metadata_edits"] == []

    with SessionLocal() as db:
        session = db.query(AuditSession).filter_by(audit_session_id=session_id).one()

    assert session.comic_metadata is None
    assert session.metadata_edits is None


def test_audit_session_submission_link_is_owner_scoped_and_immutable(
    audit_import_client,
):
    client, SessionLocal = audit_import_client
    with SessionLocal() as db:
        db.add_all(
            [
                CaptureSubmission(
                    id="owned-submission",
                    user_id="unit-user",
                    client_submission_id="owned-client-id",
                ),
                CaptureSubmission(
                    id="foreign-submission",
                    user_id="another-user",
                    client_submission_id="foreign-client-id",
                ),
            ]
        )
        db.commit()

    payload = {
        "id": "capture-audit:front_flat",
        "submission_id": "foreign-submission",
        "view": "front_flat",
        "title": "Captured Comic",
    }
    assert client.post("/audit/sessions", json=payload).status_code == 404

    payload["submission_id"] = "owned-submission"
    assert client.post("/audit/sessions", json=payload).status_code == 200

    payload["submission_id"] = None
    assert client.post("/audit/sessions", json=payload).status_code == 200
    with SessionLocal() as db:
        session = db.query(AuditSession).filter_by(
            audit_session_id="capture-audit:front_flat"
        ).one()
        assert session.submission_id == "owned-submission"


def _metadata_field_edited_event(
    *,
    event_id: str,
    session_id: str,
    metadata_field: str,
    new_value: str,
    before: dict | None = None,
) -> dict:
    return {
        "event_id": event_id,
        "client_event_id": f"client-{event_id}",
        "audit_session_id": session_id,
        "view": "front_flat",
        "proposal_id": None,
        "event_type": "metadata_field_edited",
        "created_at_client": "2026-07-17T12:05:00.000Z",
        "reviewer_id": "reviewer-1",
        "online_state": "online",
        "source_models": {
            "detector": "dino_focus_zone",
            "dino": "none",
            "vlm": "gemini-3.1-flash-image-preview",
            "policy_version": "dino-vlm-cover-audit-v1",
        },
        "before": before,
        "after": {
            "metadata_field": metadata_field,
            "metadata_value": new_value,
            "metadata_source": "human",
        },
        "page_color": "unknown",
        "display": {
            "action": "Metadata Field Edited",
            "details": f"{metadata_field} set to {new_value}",
        },
    }


def test_metadata_field_edited_event_applies_edit_to_session_and_ledger(audit_import_client):
    """WO-2026-07-17-C: a metadata_field_edited event materializes onto the
    session row's comic_metadata + metadata_edits, mirroring how
    _apply_event_to_proposal materializes proposal events."""
    client, SessionLocal = audit_import_client
    session_id = "metadata-edit-session:front_flat"
    client.post(
        "/audit/sessions",
        json={
            "id": session_id,
            "view": "front_flat",
            "title": "Action Comics",
            "issue": "1",
            "metadata": {
                "seriesTitle": "Actoin Comics",
                "identitySource": "label_ocr",
            },
        },
    )

    event = _metadata_field_edited_event(
        event_id="event-metadata-1",
        session_id=session_id,
        metadata_field="series_title",
        new_value="Action Comics",
        before={
            "metadata_field": "series_title",
            "metadata_value": "Actoin Comics",
            "metadata_source": "label_ocr",
        },
    )
    response = client.post("/audit/events", json=event)
    assert response.status_code == 200
    assert response.json()["idempotent"] is False

    with SessionLocal() as db:
        session = db.query(AuditSession).filter_by(audit_session_id=session_id).one()

    assert session.comic_metadata["series_title"] == "Action Comics"
    assert session.comic_metadata["identity_source"] == "human"
    assert len(session.metadata_edits) == 1
    assert session.metadata_edits[0]["field"] == "series_title"
    assert session.metadata_edits[0]["original_value"] == "Actoin Comics"
    assert session.metadata_edits[0]["original_source"] == "label_ocr"
    assert session.metadata_edits[0]["new_value"] == "Action Comics"
    assert session.metadata_edits[0]["edited_by"] == "human_qa"


def test_metadata_field_edited_event_materializes_new_session_when_none_existed(
    audit_import_client,
):
    """Unknown-session behavior matches every other first-touch event type
    (e.g. proposal_imported_from_model): the session row is created on the
    fly rather than requiring a prior /audit/sessions upsert."""
    client, SessionLocal = audit_import_client
    session_id = "fresh-metadata-session:front_flat"

    event = _metadata_field_edited_event(
        event_id="event-metadata-fresh",
        session_id=session_id,
        metadata_field="series_title",
        new_value="Action Comics",
    )
    response = client.post("/audit/events", json=event)
    assert response.status_code == 200

    with SessionLocal() as db:
        session = db.query(AuditSession).filter_by(audit_session_id=session_id).one()

    assert session.comic_metadata["series_title"] == "Action Comics"
    assert session.comic_metadata["identity_source"] == "human"
    assert session.metadata_edits[0]["original_value"] is None
    assert session.metadata_edits[0]["original_source"] is None
    assert session.metadata_edits[0]["new_value"] == "Action Comics"


def test_metadata_field_edited_event_replay_is_idempotent_and_does_not_duplicate_ledger(
    audit_import_client,
):
    """Idempotent replay matches existing event conventions: the same
    client_event_id acks idempotent=True and never reprocesses, so the
    append-only ledger is not duplicated."""
    client, SessionLocal = audit_import_client
    session_id = "idempotent-metadata-session:front_flat"
    event = _metadata_field_edited_event(
        event_id="event-metadata-idempotent",
        session_id=session_id,
        metadata_field="series_title",
        new_value="Action Comics",
    )

    first = client.post("/audit/events", json=event)
    assert first.status_code == 200
    assert first.json()["idempotent"] is False

    second = client.post("/audit/events", json=event)
    assert second.status_code == 200
    assert second.json()["idempotent"] is True

    with SessionLocal() as db:
        session = db.query(AuditSession).filter_by(audit_session_id=session_id).one()
        events = (
            db.query(AuditEvent)
            .filter_by(audit_session_id=session_id)
            .all()
        )

    assert len(session.metadata_edits) == 1
    assert len(events) == 1


def test_metadata_field_edited_event_appends_second_edit_without_overwriting_ledger(
    audit_import_client,
):
    """The ledger is append-only (MetadataFieldEdit's own contract): a second
    edit of the same field adds a new entry and does not erase the first."""
    client, SessionLocal = audit_import_client
    session_id = "second-edit-metadata-session:front_flat"

    first_event = _metadata_field_edited_event(
        event_id="event-metadata-second-1",
        session_id=session_id,
        metadata_field="series_title",
        new_value="Action Comics",
    )
    assert client.post("/audit/events", json=first_event).status_code == 200

    second_event = _metadata_field_edited_event(
        event_id="event-metadata-second-2",
        session_id=session_id,
        metadata_field="series_title",
        new_value="Action Comics Vol 1",
        before={
            "metadata_field": "series_title",
            "metadata_value": "Action Comics",
            "metadata_source": "human",
        },
    )
    assert client.post("/audit/events", json=second_event).status_code == 200

    with SessionLocal() as db:
        session = db.query(AuditSession).filter_by(audit_session_id=session_id).one()

    assert session.comic_metadata["series_title"] == "Action Comics Vol 1"
    assert len(session.metadata_edits) == 2
    assert session.metadata_edits[0]["new_value"] == "Action Comics"
    assert session.metadata_edits[1]["original_value"] == "Action Comics"
    assert session.metadata_edits[1]["new_value"] == "Action Comics Vol 1"


def test_grading_result_import_populates_metadata_from_identity_and_slab_metadata():
    """WO-2026-07-17-A parity: the manual JSON import path
    (POST /audit/import/grading-result) must populate the same metadata block
    a bulk-import job status response would surface, from
    result.identity + result.slab_metadata."""
    from app.models.premium import (
        ComicIssueIdentity,
        IdentityMatchVerdict,
        IdentitySource,
        SlabMetadata,
    )

    result = PremiumGradeResult(
        comic_id="metadata-parity-comic",
        current_grade="8.5",
        potential_grade="9.0",
        identity=ComicIssueIdentity(
            series_name="Fantastic Four",
            issue_number="1",
            publisher="Marvel Comics",
            year=1961,
            source=IdentitySource.LABEL_OCR,
        ),
        slab_metadata=SlabMetadata(
            is_slabbed=True,
            cert_no="1122334455",
            label_grade="9.4",
            label_page_quality="WHITE Pages",
        ),
        identity_match_verdict=IdentityMatchVerdict(verdict="same_issue", confidence=0.95),
        views=[
            ViewEvidence(
                view=ViewSlot.FRONT_FLAT,
                image_width=1000,
                image_height=1400,
                defects=[],
            )
        ],
        defects=[],
    )
    request = AuditImportRequest(
        grade_result=result.model_dump(mode="json"),
        import_id="metadata-parity-job",
        submitted_cover_image_uris={"front_flat": "/covers/front.jpg"},
    )

    sessions = build_audit_sessions_from_grading_result(request)

    metadata = sessions[0].metadata
    assert metadata is not None
    assert metadata.series_title == "Fantastic Four"
    assert metadata.issue_number == "1"
    assert metadata.publisher == "Marvel Comics"
    assert metadata.year == 1961
    assert metadata.label_grade == "9.4"
    assert metadata.cert_no == "1122334455"
    assert metadata.page_quality == "WHITE Pages"
    assert metadata.identity_source == "label_ocr"
    assert metadata.identity_match_verdict == "same_issue"
    assert sessions[0].metadata_edits == []
    assert sessions[0].page_color == PageColor.WHITE


def test_grading_result_import_metadata_none_when_identity_and_slab_absent():
    """Flag-off / stages never ran: metadata stays None rather than an
    empty-but-present block."""
    result = PremiumGradeResult(
        comic_id="metadata-absent-comic",
        current_grade="8.5",
        potential_grade="9.0",
        views=[
            ViewEvidence(
                view=ViewSlot.FRONT_FLAT,
                image_width=1000,
                image_height=1400,
                defects=[],
            )
        ],
        defects=[],
    )
    request = AuditImportRequest(
        grade_result=result.model_dump(mode="json"),
        import_id="metadata-absent-job",
        submitted_cover_image_uris={"front_flat": "/covers/front.jpg"},
    )

    sessions = build_audit_sessions_from_grading_result(request)

    assert sessions[0].metadata is None
    assert sessions[0].metadata_edits == []


def test_grading_result_import_projects_all_five_mobile_capture_views():
    slots = [
        ViewSlot.FRONT_FLAT,
        ViewSlot.BACK_FLAT,
        ViewSlot.FRONT_ANGLED,
        ViewSlot.BACK_ANGLED,
        ViewSlot.CENTERFOLD,
    ]
    result = PremiumGradeResult(
        comic_id="five-view-comic",
        current_grade="8.5",
        potential_grade="9.0",
        views=[
            ViewEvidence(view=slot, image_width=1200, image_height=1800)
            for slot in slots
        ],
    )
    submitted = {slot.value: f"/captures/{slot.value}.jpg" for slot in slots}
    sessions = build_audit_sessions_from_grading_result(
        AuditImportRequest(
            grade_result=result.model_dump(mode="json"),
            import_id="five-view-job",
            submitted_cover_image_uris=submitted,
        )
    )

    assert [session.view.value for session in sessions] == [
        slot.value for slot in slots
    ]
    assert [session.image_url for session in sessions] == [
        submitted[slot.value] for slot in slots
    ]


def _audit_defect(defect_id, **fields):
    base = dict(
        id=defect_id, defect_type="tear_chip", class_id=0, view=ViewSlot.FRONT_FLAT,
        bbox=[10.0, 20.0, 80.0, 120.0], confidence=0.5, severity=SeverityLevel.MINOR,
        color_break=False,
    )
    base.update(fields)
    return DefectEvidence(**base)


def _audit_proposal_ids(defects, monkeypatch, **env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    result = PremiumGradeResult(
        comic_id="judge-filter-comic", current_grade="5.0", potential_grade="5.0",
        views=[ViewEvidence(view=ViewSlot.FRONT_FLAT, image_width=1000, image_height=1400, defects=defects)],
        defects=defects,
    )
    request = AuditImportRequest(
        grade_result=result.model_dump(mode="json"), import_id="judge-filter-job",
        submitted_cover_image_uris={"front_flat": "/covers/front.jpg"},
    )
    return {p.proposal_id for s in build_audit_sessions_from_grading_result(request) for p in s.proposals}


def test_audit_hides_judge_rejected_and_uncorrected_rebox_boxes(monkeypatch):
    # Owner rule 2026-10-11 after Spider-Man #144: the audit page drew 45 judge-rejected
    # boxes and 99 rebox/reclass boxes with no correction; neither is shown any more.
    defects = [
        _audit_defect("graded", grade_eligible=True, vlm_verdict="confirm", consensus_count=2),
        _audit_defect("rejected", grade_eligible=False, vlm_verdict="reject", vlm_rejected=True),
        _audit_defect("rebox-bare", grade_eligible=False, vlm_verdict="review_rebox_reclass"),
        _audit_defect("rebox-with-class", grade_eligible=False, vlm_verdict="review_rebox_reclass",
                      vlm_corrected_class="crease_bend"),
        _audit_defect("rebox-with-box", grade_eligible=False, vlm_verdict="review_rebox_reclass",
                      vlm_corrected_bbox_xywh=[12.0, 22.0, 40.0, 60.0]),
        _audit_defect("flagged-for-human", grade_eligible=False, vlm_verdict="reject",
                      vlm_rejected=True, needs_human_review=True),
    ]
    assert _audit_proposal_ids(defects, monkeypatch) == {
        "graded", "rebox-with-class", "rebox-with-box", "flagged-for-human",
    }
    shown_all = _audit_proposal_ids(
        defects, monkeypatch,
        PREMIUM_AUDIT_HIDE_JUDGE_REJECTED="false", PREMIUM_AUDIT_HIDE_UNCORRECTED_REBOX="false",
    )
    assert shown_all == {d.id for d in defects}
