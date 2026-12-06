"""Synthetic metadata only: opt-in C1 service, migration, adversarial and auth checks."""

import hashlib
import importlib.util
import json
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, text, update
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import sessionmaker

from app.api import routes_human_link_truth as routes
from app.core.database import get_db
from app.models.audit import AuditProposalUpsert
from app.models.capture_audit import CaptureAuditCase
from app.models.db_models import (
    AuditProposal, AuditSession, CaptureAsset, CaptureAuditReview, CaptureSubmission,
    PhysicalDefectInstance, PhysicalDefectLinkEvent, PhysicalDefectObservation,
)
from app.models.human_link_truth import CopyRegistration, EnrollmentFreeze, SnapshotCommand, SubmissionBinding, TruthDecision
from app.models.human_link_truth_db import HumanLinkCopy, HumanLinkEvent, HumanLinkSnapshot, now
from app.services import human_link_truth as truth

OWNER = "synthetic-owner"
MIGRATION = Path(__file__).parents[1] / "migrations/versions/023_human_link_truth.py"
SOURCE_MODELS = (CaptureSubmission, CaptureAsset, CaptureAuditReview, AuditSession, AuditProposal,
                 PhysicalDefectInstance, PhysicalDefectObservation, PhysicalDefectLinkEvent)


def initialize(engine):
    for model in SOURCE_MODELS:
        model.__table__.create(engine)
    spec = importlib.util.spec_from_file_location("human_link_migration", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            module.upgrade()
    return module


@pytest.fixture
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'truth.db'}", connect_args={"check_same_thread": False})
    initialize(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    yield factory
    engine.dispose()


def seed_capture(db, name=None, owner=OWNER, *, duplicate=False):
    sid = str(uuid4())
    db.add(CaptureSubmission(id=sid, user_id=owner, client_submission_id=name or sid,
                             dataset_use_allowed=True, retention_state="audited", state="audit_ready",
                             identity_snapshot={"identity": {"title": "Private synthetic title"}}))
    db.flush()
    cases = []
    for slot in sorted(truth.SLOTS):
        asset_id, session_id = str(uuid4()), f"capture:{sid}:{slot}"
        asset = CaptureAsset(id=asset_id, submission_id=sid, user_id=owner, slot=slot,
                             revision=1, client_asset_id=asset_id, object_key=f"private/{asset_id}.jpg",
                             sha256=truth.digest(asset_id), byte_size=100, mime_type="image/jpeg",
                             raw_width=100, raw_height=100, state="current")
        db.add(asset)
        uri = f"capture_asset:{sid}:{asset_id}"
        db.add(AuditSession(audit_session_id=session_id, user_id=owner, submission_id=sid,
                            view=slot, status="complete", submitted_cover_image_uri=uri))
        proposals = [AuditProposalUpsert(proposal_id="p", family="crease_bend", severity_band=2,
                                         bbox=[1, 2, 10, 20], status="accepted", source="manual")]
        if duplicate and slot == "front_flat":
            proposals.append(AuditProposalUpsert(proposal_id="duplicate", family="crease_bend",
                bbox=[2, 2, 10, 20], status="rejected", source="rfdetr",
                rejection_reason="rejected_duplicate", duplicate_resolution="linked",
                canonical_duplicate_audit_session_id=session_id, canonical_duplicate_proposal_id="p"))
        for proposal in proposals:
            data = proposal.model_dump(mode="json")
            db.add(AuditProposal(audit_session_id=session_id, proposal_id=proposal.proposal_id,
                                 user_id=owner, **{field: data.get(field) for field in truth.PROPOSAL_FIELDS}))
        cases.append(CaptureAuditCase(audit_session_id=session_id, submission_id=sid, view=slot,
                                      submitted_cover_image_uri=uri, proposals=proposals))
    db.add(CaptureAuditReview(submission_id=sid, user_id=owner, job_id=str(uuid4()), version=1,
                             state="completed", title="Private synthetic title", last_mutation_id=str(uuid4()),
                             last_mutation_hash="1" * 64, completed_at=now(),
                             snapshot={"cases": [case.model_dump(mode="json", by_alias=True) for case in cases]}))
    db.commit()
    return sid


def register(db, name=None):
    return truth.register_copy(db, OWNER, CopyRegistration(client_event_id=name or str(uuid4()),
        identity_rubric_version="identity-v1", reason="Synthetic owner confirmation",
        confirmation="owner_confirmed_distinct_physical_copy"))


def bound_copy(db, sid):
    registered = register(db)
    result = truth.bind_submission(db, OWNER, registered["physical_copy_id"], SubmissionBinding(
        client_event_id=str(uuid4()), expected_sequence=1, submission_id=sid,
        confirmation="owner_confirmed_same_physical_copy", reason="Synthetic recapture confirmation"))
    db.commit()
    return result["physical_copy_id"]


def receipt_document(db, sid, view):
    return {
        "schema_version": "human_link_acquisition_receipt.v1", "issuer": "synthetic-independent-verifier",
        "user_id": OWNER, "submission_id": sid, "asset_id": view["asset_id"],
        "source_snapshot_sha256": truth.digest(truth.capture_source_snapshot(db, OWNER, sid)),
        "native_sha256": view["native_sha256"], "decoded_pixel_sha256": truth.digest(view["asset_id"] + "pixels"),
        "geometry_kind": "human_structural" if view["slot"] == "centerfold" else "validated_cover_plane",
        "geometry_receipt_sha256": "2" * 64, "geometry_policy_sha256": "3" * 64,
        "acquisition_acceptance_sha256": "4" * 64, "dataset_policy_sha256": "5" * 64,
        "cross_view_exposure_review_sha256": "6" * 64, "prior_cross_view_truth": "none_before_enrollment",
        "acceptance": "independently_verified",
    }


def import_document(db, document, tmp_path, *, pin=None, issuer="synthetic-independent-verifier"):
    path = tmp_path / f"{uuid4()}.json"
    path.write_bytes(truth.canonical(document))
    return truth.import_verified_receipt(db, path=path,
        expected_document_sha256=pin or hashlib.sha256(path.read_bytes()).hexdigest(),
        trusted_issuer=issuer, user_id=OWNER)


def admitted_copy(db, tmp_path, *, receipts=True, duplicate=False):
    sid = seed_capture(db, duplicate=duplicate)
    copy_id = bound_copy(db, sid)
    if receipts:
        for view in truth.capture_source_snapshot(db, OWNER, sid)["views"]:
            import_document(db, receipt_document(db, sid, view), tmp_path)
    result = truth.snapshot_submission(db, OWNER, copy_id, SnapshotCommand(
        client_event_id=str(uuid4()), expected_sequence=2, submission_id=sid))
    db.commit()
    snapshot_id = result["payload"]["snapshot_id"]
    return copy_id, sid, db.get(HumanLinkSnapshot, snapshot_id)


def decision(snapshot, sequence, outcome="link", *, count=2, prior=(), **kwargs):
    accepted = [o for o in snapshot.payload["observations"] if o["evidence_role"] == "accepted"]
    refs = [{"snapshot_id": snapshot.id, "observation_id": o["observation_id"]} for o in accepted[:count]]
    return TruthDecision(client_event_id=str(uuid4()), expected_sequence=sequence,
        outcome=outcome, observations=refs, rubric_version="link-v1", candidate_role="normal",
        reason="Synthetic human decision", prior_event_ids=list(prior), **kwargs)


def enrollment(copies, *, sequence=3):
    return EnrollmentFreeze(client_event_id=str(uuid4()), rubric_version="link-v1",
        protocol_sha256="7" * 64, approval="owner_approved_unscored_enrollment_only",
        members=[{"physical_copy_id": copy_id, "expected_sequence": sequence, "role": role}
                 for copy_id, role in zip(copies, ["development", "validation", "activation_holdout"])])


def test_registration_binding_owner_and_idempotency(factory):
    with factory() as db:
        sid = seed_capture(db)
        command = CopyRegistration(client_event_id="same", identity_rubric_version="v1",
                                  reason="owner proof", confirmation="owner_confirmed_distinct_physical_copy")
        first = truth.register_copy(db, OWNER, command)
        assert truth.register_copy(db, OWNER, command)["idempotent"]
        with pytest.raises(truth.HumanLinkError, match="different content"):
            truth.register_copy(db, OWNER, command.model_copy(update={"reason": "changed"}))
        copy_id = bound_copy(db, sid)
        other = register(db)["physical_copy_id"]
        with pytest.raises(truth.HumanLinkError, match="immutable physical-copy binding"):
            truth.bind_submission(db, OWNER, other, SubmissionBinding(client_event_id="again", expected_sequence=1,
                submission_id=sid, confirmation="owner_confirmed_same_physical_copy", reason="wrong"))
        with pytest.raises(truth.HumanLinkError, match="not found"):
            truth.read_copy(db, "someone-else", copy_id)
        assert truth.read_copy(db, OWNER, copy_id)["sequence"] == 2


def test_missing_receipts_allow_exploratory_truth_but_block_enrollment(factory, tmp_path):
    with factory() as db:
        copy_id, _, snapshot = admitted_copy(db, tmp_path, receipts=False)
        assert len(snapshot.payload["admission_blockers"]) == 5
        result = truth.record_truth(db, OWNER, copy_id, decision(snapshot, 3))
        assert result["payload"]["collection_scope"] == "exploratory_not_enrollment_eligible"
        assert result["payload"]["authenticated_reviewer_id"] == OWNER
        assert result["eligible_for_automatic_link"] is False
        others = [admitted_copy(db, tmp_path)[0] for _ in range(2)]
        with pytest.raises(truth.HumanLinkError, match="precede cross-view truth"):
            truth.freeze_enrollment(db, OWNER, enrollment([copy_id, *others], sequence=4))


def test_freeze_redaction_role_ownership_and_same_session_fences(factory, tmp_path):
    with factory() as db:
        data = [admitted_copy(db, tmp_path) for _ in range(3)]
        copy_ids = [item[0] for item in data]
        body = enrollment(copy_ids)
        result = truth.freeze_enrollment(db, OWNER, body)
        assert truth.freeze_enrollment(db, OWNER, body)["idempotent"]
        exported = json.dumps(result["manifest"])
        for private in [OWNER, "Private synthetic title", "private/", *copy_ids, *(item[1] for item in data)]:
            assert private not in exported
        assert {g["role"] for g in result["manifest"]["groups"]} == {"development", "validation", "activation_holdout"}
        new_sid = seed_capture(db)
        for copy_id, sid, _ in data:
            assert db.get(HumanLinkCopy, copy_id).enrollment_id == result["enrollment_id"]
            with pytest.raises(truth.HumanLinkError, match="immutable"):
                truth.bind_submission(db, OWNER, copy_id, SubmissionBinding(client_event_id=str(uuid4()),
                    expected_sequence=4, submission_id=new_sid,
                    confirmation="owner_confirmed_same_physical_copy", reason="recapture"))
            with pytest.raises(truth.HumanLinkError, match="immutable"):
                truth.snapshot_submission(db, OWNER, copy_id, SnapshotCommand(client_event_id=str(uuid4()),
                    expected_sequence=4, submission_id=sid))
        with pytest.raises(truth.HumanLinkError, match="immutable"):
            truth.freeze_enrollment(db, OWNER, enrollment(list(reversed(copy_ids)), sequence=4))
        changed = body.model_copy(update={"protocol_sha256": "8" * 64})
        with pytest.raises(truth.HumanLinkError, match="different content"):
            truth.freeze_enrollment(db, OWNER, changed)
        recorded = truth.record_truth(db, OWNER, copy_ids[0], decision(data[0][2], 4))
        assert recorded["payload"]["collection_scope"] == "enrolled_blinded_human_truth"


@pytest.mark.parametrize("outcome,count", [("link", 2), ("nonlink", 2), ("explicit_unlink", 2),
    ("merge", 3), ("confirmed_singleton", 1), ("unresolved", 2), ("not_observable", 1), ("needs_review", 2)])
def test_explicit_truth_roles_retry_and_causal_chain(factory, tmp_path, outcome, count):
    with factory() as db:
        copy_id, _, snapshot = admitted_copy(db, tmp_path)
        body = decision(snapshot, 3, outcome, count=count)
        result = truth.record_truth(db, OWNER, copy_id, body)
        assert truth.record_truth(db, OWNER, copy_id, body)["idempotent"]
        assert result["sequence"] == 4
        with pytest.raises(truth.HumanLinkError, match="different content"):
            truth.record_truth(db, OWNER, copy_id, body.model_copy(update={"candidate_role": "decoy"}))
        replay = truth.read_copy(db, OWNER, copy_id)
        assert [row["sequence"] for row in replay["events"]] == [1, 2, 3, 4]
        assert replay["head_sha256"] == result["event_sha256"]


def test_disagreement_adjudication_split_and_unrelated_prior_rejected(factory, tmp_path):
    with factory() as db:
        copy_id, _, snapshot = admitted_copy(db, tmp_path)
        linked = truth.record_truth(db, OWNER, copy_id, decision(snapshot, 3))
        nonlinked = truth.record_truth(db, OWNER, copy_id, decision(snapshot, 4, "nonlink"))
        disagreement_body = decision(snapshot, 5, "disagreement", prior=[linked["event_id"], nonlinked["event_id"]])
        disagree = truth.record_truth(db, OWNER, copy_id, disagreement_body)
        adjudication_body = decision(snapshot, 6, "adjudication", prior=[disagree["event_id"]], resolution="link", state="adjudicated")
        result = truth.record_truth(db, OWNER, copy_id, adjudication_body)
        assert result["payload"]["decision"]["state"] == "adjudicated"
        with pytest.raises(truth.HumanLinkError, match="different observation revisions"):
            truth.record_truth(db, OWNER, copy_id, decision(snapshot, 7, "adjudication", count=3,
                prior=[disagree["event_id"]], resolution="link", state="adjudicated"))
        split = decision(snapshot, 7, "split", partitions=[
            [snapshot.payload["observations"][0]["observation_id"]],
            [snapshot.payload["observations"][1]["observation_id"]],
        ])
        assert truth.record_truth(db, OWNER, copy_id, split)["sequence"] == 8
        for body in (disagreement_body, adjudication_body, split):
            assert truth.record_truth(db, OWNER, copy_id, body)["idempotent"]
            with pytest.raises(truth.HumanLinkError, match="different content"):
                truth.record_truth(db, OWNER, copy_id, body.model_copy(update={"reason": "altered retry"}))
        assert len(truth.read_copy(db, OWNER, copy_id)["events"]) == 8


def test_duplicates_retained_separately_and_never_inferred_negative(factory, tmp_path):
    with factory() as db:
        copy_id, _, snapshot = admitted_copy(db, tmp_path, duplicate=True)
        observation = next(o for o in snapshot.payload["observations"] if o["evidence_role"] == "rejected_duplicate")
        body = TruthDecision(client_event_id="duplicate", expected_sequence=3, outcome="rejected_duplicate",
            observations=[{"snapshot_id": snapshot.id, "observation_id": observation["observation_id"]}],
            candidate_role="decoy", rubric_version="link-v1", reason="duplicate provenance retained")
        result = truth.record_truth(db, OWNER, copy_id, body)
        assert truth.record_truth(db, OWNER, copy_id, body)["idempotent"]
        with pytest.raises(truth.HumanLinkError, match="different content"):
            truth.record_truth(db, OWNER, copy_id, body.model_copy(update={"reason": "altered duplicate claim"}))
        assert result["payload"]["exhaustive_negative_image"] is False
        assert observation["canonical_duplicate_proposal_id"] == "p"
        assert observation["bbox"] == [2, 2, 10, 20]
        with pytest.raises(truth.HumanLinkError, match="rejects are distinct"):
            truth.record_truth(db, OWNER, copy_id, body.model_copy(update={
                "client_event_id": "bad", "expected_sequence": 4, "outcome": "confirmed_singleton"}))


@pytest.mark.parametrize("change", ["native", "asset_revision", "proposal", "consent", "review", "identity"])
def test_snapshot_source_drift_blocks_truth(factory, tmp_path, change):
    with factory() as db:
        copy_id, sid, snapshot = admitted_copy(db, tmp_path)
        if change == "native":
            db.query(CaptureAsset).filter_by(submission_id=sid).first().sha256 = "9" * 64
        elif change == "asset_revision":
            db.query(CaptureAsset).filter_by(submission_id=sid).first().revision = 2
        elif change == "proposal":
            db.query(AuditProposal).first().severity_band = 5
        elif change == "consent":
            db.get(CaptureSubmission, sid).dataset_use_allowed = False
        elif change == "identity":
            db.get(CaptureSubmission, sid).identity_snapshot = {"changed": True}
        else:
            db.get(CaptureAuditReview, sid).version = 2
        db.flush()
        with pytest.raises(truth.HumanLinkError, match="drifted"):
            truth.record_truth(db, OWNER, copy_id, decision(snapshot, 3))


@pytest.mark.parametrize("attack", ["wrong_pin", "wrong_issuer", "extra_score", "native", "stale", "centerfold_homography", "exterior_structural"])
def test_receipt_import_rejects_forgery_and_unsupported_geometry(factory, tmp_path, attack):
    with factory() as db:
        sid = seed_capture(db)
        views = truth.capture_source_snapshot(db, OWNER, sid)["views"]
        view = next(v for v in views if v["slot"] == ("centerfold" if attack == "centerfold_homography" else "front_flat"))
        document = receipt_document(db, sid, view)
        kwargs = {}
        if attack == "wrong_pin": kwargs["pin"] = "f" * 64
        elif attack == "wrong_issuer": kwargs["issuer"] = "untrusted"
        elif attack == "extra_score": document["scorer_score"] = 0.99
        elif attack == "native": document["native_sha256"] = "f" * 64
        elif attack == "stale": document["source_snapshot_sha256"] = "f" * 64
        elif attack == "centerfold_homography": document["geometry_kind"] = "validated_cover_plane"
        else: document["geometry_kind"] = "human_structural"
        with pytest.raises((truth.HumanLinkError, ValidationError)):
            import_document(db, document, tmp_path, **kwargs)


def test_existing_legacy_human_links_block_enrollment(factory, tmp_path):
    with factory() as db:
        data = [admitted_copy(db, tmp_path) for _ in range(3)]
        db.add(PhysicalDefectLinkEvent(event_id="legacy", client_event_id="legacy", user_id=OWNER,
            physical_comic_id=data[0][1], event_type="observation_linked", actor_id=OWNER,
            source_observation_ids=[], before_instance_ids=[], after_instance_ids=[], link_method="human",
            before_state={}, after_state={}, created_at_client=now(), request_payload={}))
        db.flush()
        with pytest.raises(truth.HumanLinkError, match="existing human association"):
            truth.freeze_enrollment(db, OWNER, enrollment([item[0] for item in data]))


@pytest.mark.parametrize("blocker", ["missing_receipts", "dataset_policy"])
def test_owner_approval_cannot_override_missing_acquisition_or_dataset_policy(factory, tmp_path, blocker):
    with factory() as db:
        data = [admitted_copy(db, tmp_path, receipts=blocker != "missing_receipts") for _ in range(3)]
        if blocker == "dataset_policy":
            db.get(CaptureSubmission, data[0][1]).dataset_use_allowed = False
            db.flush()
        with pytest.raises(truth.HumanLinkError, match="enrollment blocked"):
            truth.freeze_enrollment(db, OWNER, enrollment([row[0] for row in data]))


def test_exact_image_reuse_cannot_cross_physical_copy_groups(factory, tmp_path):
    with factory() as db:
        first = admitted_copy(db, tmp_path)
        sid = seed_capture(db)
        first_hash = first[2].payload["source"]["views"][0]["native_sha256"]
        db.query(CaptureAsset).filter_by(submission_id=sid).first().sha256 = first_hash
        db.flush()
        copy_id = bound_copy(db, sid)
        for view in truth.capture_source_snapshot(db, OWNER, sid)["views"]:
            import_document(db, receipt_document(db, sid, view), tmp_path)
        truth.snapshot_submission(db, OWNER, copy_id, SnapshotCommand(client_event_id=str(uuid4()), expected_sequence=2, submission_id=sid))
        db.commit()
        third = admitted_copy(db, tmp_path)
        with pytest.raises(truth.HumanLinkError, match="reused across"):
            truth.freeze_enrollment(db, OWNER, enrollment([first[0], copy_id, third[0]]))


def test_database_triggers_reject_bulk_evidence_mutation(factory):
    with factory() as db:
        registered = register(db)
        db.commit()
        with pytest.raises(DatabaseError, match="append-only"):
            db.execute(update(HumanLinkEvent).values(payload={"forged": True}))
        db.rollback()
        with pytest.raises(DatabaseError, match="append-only"):
            db.execute(text("DELETE FROM human_link_events"))
        db.rollback()
        assert truth.read_copy(db, OWNER, registered["physical_copy_id"])["sequence"] == 1


def test_adjudication_cardinality_and_unexpected_scorer_fields_rejected():
    ref = {"snapshot_id": "1" * 64, "observation_id": "2" * 64}
    base = dict(client_event_id="test", expected_sequence=1, outcome="adjudication", observations=[ref],
                rubric_version="v1", candidate_role="normal", state="adjudicated", reason="test",
                prior_event_ids=["disagreement"], resolution="link")
    with pytest.raises(ValidationError, match="at least two"):
        TruthDecision(**base)
    base.update(resolution="confirmed_singleton", observations=[ref, {**ref, "observation_id": "3" * 64}])
    with pytest.raises(ValidationError, match="one observation"):
        TruthDecision(**base)
    base.update(observations=[ref], scorer_score=0.5)
    with pytest.raises(ValidationError, match="Extra inputs"):
        TruthDecision(**base)


@pytest.mark.parametrize("enabled,strict,header,expected", [
    (False, True, {}, 404), (True, False, {"X-User-Id": OWNER}, 403),
    (True, True, {"X-User-Id": OWNER}, 401), (True, True, {"Authorization": "Bearer "}, 401),
])
def test_route_rejects_dev_identity_and_is_disabled_by_default(factory, monkeypatch, enabled, strict, header, expected):
    monkeypatch.setenv("HUMAN_LINK_TRUTH_ENABLED", str(enabled).lower())
    monkeypatch.setenv("HUMAN_LINK_TRUTH_USER_ALLOWLIST", OWNER)
    monkeypatch.setattr(routes, "auth_strict_enabled", lambda: strict)
    monkeypatch.setattr(routes, "assert_auth_configured_for_profile", lambda: None)
    def never_auth(**kwargs):
        raise AssertionError("unverified header must not reach authentication")
    monkeypatch.setattr(routes, "get_current_user", never_auth)
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_db] = lambda: factory()
    with TestClient(app) as client:
        result = client.get("/research/human-link-truth/copies/no-copy", headers=header)
    assert result.status_code == expected


def test_invalid_bearer_rejected_under_real_strict_verifier(monkeypatch):
    monkeypatch.setenv("HUMAN_LINK_TRUTH_ENABLED", "true")
    monkeypatch.setenv("HUMAN_LINK_TRUTH_USER_ALLOWLIST", "dev_user_123")
    monkeypatch.setenv("BETA_AUTH_STRICT", "true")
    monkeypatch.setenv("AUTH_PROVIDER", "local")
    monkeypatch.setenv("JWT_SECRET_KEY", "synthetic-test-only-secret-32-bytes-long")
    monkeypatch.delenv("COGNITO_USER_POOL_ID", raising=False)
    monkeypatch.delenv("COGNITO_CLIENT_ID", raising=False)
    # Use the actual token verifier, including its strict-mode Cognito fallback.
    from app.services import cognito_service
    monkeypatch.setattr(cognito_service, "_cognito_service", None)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        response = client.get("/research/human-link-truth/copies/no-copy",
                              headers={"Authorization": "Bearer forged-token", "X-User-Id": "dev_user_123"})
    assert response.status_code == 401
