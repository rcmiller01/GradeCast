"""Synthetic reversible-retirement evidence and admission/visibility checks."""

import copy
import hashlib
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models.db_models import (
    AuditEvent, AuditProposal, AuditSession, CaptureArtifact, CaptureAsset,
    CaptureAuditReview, CaptureEvent, CaptureJob, CaptureReplicationReceipt,
    CaptureSubmission, PremiumGradeRecord,
)
from app.services import capture_retirement as retirement
from app.services import capture_audit_queue as queue
from app.services.capture_audit_promotion import CaptureAuditPromotionError, promote_completed_capture_review, promote_saved_capture_reviews
from scripts.export_audit_training_candidates import build_export


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'retirement.sqlite'}")
    for model in (CaptureSubmission, CaptureJob, CaptureAsset, CaptureAuditReview, CaptureArtifact,
                  CaptureEvent, CaptureReplicationReceipt, AuditSession, AuditProposal, AuditEvent,
                  PremiumGradeRecord):      # the queue listing names a completed audit's locked grade (alpha M2.6)
        model.__table__.create(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture
def objects():
    return {}


def seed(db, objects, *, owner="owner", client=None):
    sid, jid = str(uuid4()), str(uuid4())
    now = datetime(2026, 9, 1, tzinfo=timezone.utc)
    sub = CaptureSubmission(id=sid, user_id=owner, client_submission_id=client or "scan_"+sid,
        capture_plan="five_view_acquisition_v1", state="audit_ready", retention_state="audited", dataset_use_allowed=False)
    db.add(sub)
    manifest, result = f"{sid}/manifest", f"{sid}/result"
    objects[manifest], objects[result] = b'{"synthetic":"manifest"}', b'{"synthetic":"result"}'
    db.add(CaptureJob(id=jid, submission_id=sid, user_id=owner, state="complete", manifest_object_key=manifest,
        result_object_key=result, result_sha256=hashlib.sha256(objects[result]).hexdigest(), created_at=now))
    cases = []
    for slot in sorted(retirement.SLOTS):
        aid, session_id = str(uuid4()), f"capture:{sid}:{slot}"
        key = f"{sid}/{slot}"
        objects[key] = ("original immutable " + slot).encode()
        db.add(CaptureAsset(id=aid, submission_id=sid, user_id=owner, slot=slot, revision=1,
            client_asset_id=aid, object_key=key, sha256=hashlib.sha256(objects[key]).hexdigest(),
            byte_size=len(objects[key]), mime_type="image/jpeg", raw_width=1200, raw_height=1600))
        db.add(AuditSession(audit_session_id=session_id, user_id=owner, submission_id=sid,
            view=slot, status="complete", title="Synthetic", issue="1"))
        db.add(AuditProposal(audit_session_id=session_id, user_id=owner, proposal_id="p1", family="spine_stress",
            status="accepted", severity_band=1, bbox=[1, 2, 3, 4]))
        db.add(AuditEvent(audit_session_id=session_id, user_id=owner, event_id=str(uuid4()), client_event_id=str(uuid4()),
            view=slot, proposal_id="p1", event_type="proposal_accepted", created_at_client=now, reviewer_id=owner,
            online_state="online", source_models={}, display={}, request_payload={}))
        cases.append({"id": session_id, "view": slot, "proposals": []})
    db.add(CaptureAuditReview(submission_id=sid, user_id=owner, job_id=jid, version=12, state="completed",
        snapshot={"cases": cases, "reviewed": 5, "total": 5}, last_mutation_id=str(uuid4()),
        last_mutation_hash="a"*64, completed_at=now))
    db.commit()
    return sid


def prepare(db, objects, ids, **kw):
    backups = {}
    packet = retirement.prepare_retirement(db, SimpleNamespace(read=objects.__getitem__), owner="owner",
        submission_ids=ids, operation_id=str(uuid4()), backup_object=lambda sha, raw: backups.setdefault(sha, raw), **kw)
    return packet, backups


def apply(db, packet, action="retire"):
    result = retirement.apply_retirement(db, packet, action=action, expected_packet_sha256=retirement.digest(packet))
    db.commit()
    return result


def test_roundtrip_retains_bytes_reviews_and_provenance_but_filters_active_and_training(db, objects):
    old = seed(db, objects)
    recent = seed(db, objects, client="scan_af168353-da72-4029-af5f-e1fa59af01a1")
    packet, backups = prepare(db, objects, [old], excluded_client_ids=["scan_af168353-da72-4029-af5f-e1fa59af01a1"])
    original_objects = dict(objects)
    assert len(backups) >= 5
    for entry in packet["entries"]:
        for obj in entry["objects"]:
            assert backups[obj["sha256"]] == objects[obj["object_key"]]
    before = build_export(db, exported_at="2026-09-12", user_id="owner")
    assert before["candidate_count"] == 10
    assert apply(db, packet)["changed"] == 1
    active = queue.list_queue(db, "owner", "completed", None, 100)
    assert [row["submission_id"] for row in active["items"]] == [recent]
    assert active["counts"] == {"completed": 1}
    retired = queue.list_queue(db, "owner", "retired", None, 100)
    assert [row["submission_id"] for row in retired["items"]] == [old]
    assert queue.list_queue(db, "foreign", "retired", None, 100)["items"] == []
    saved = queue.read_review(db, None, "owner", old)
    assert saved["retention_state"] == "excluded" and saved["version"] == 12
    assert objects == original_objects
    assert build_export(db, exported_at="2026-09-12", user_id="owner")["candidate_count"] == 5
    with pytest.raises(HTTPException, match="read-only"):
        queue.save_review(db, None, "owner", old, None)
    with pytest.raises(CaptureAuditPromotionError, match="Excluded"):
        promote_completed_capture_review(db, submission=db.get(CaptureSubmission, old), cases=[], completed_at=datetime.now(timezone.utc))
    assert apply(db, packet)["idempotent"] == 1
    assert apply(db, packet, "restore")["changed"] == 1
    assert apply(db, packet, "restore")["idempotent"] == 1
    assert len(queue.list_queue(db, "owner", "completed", None, 100)["items"]) == 2
    assert build_export(db, exported_at="2026-09-12", user_id="owner")["candidate_count"] == 10
    assert objects == original_objects
    assert db.get(CaptureAuditReview, old).version == 12
    assert db.query(AuditEvent).count() == 10
    assert db.query(CaptureAsset).count() == 10
    assert db.query(CaptureArtifact).filter_by(submission_id=old, kind=retirement.KIND).count() == 2
    with pytest.raises(retirement.RetirementError, match="was restored"):
        apply(db, packet)


def test_stale_preimage_rejects_whole_batch_before_any_mutation(db, objects):
    ids = [seed(db, objects), seed(db, objects)]
    packet, _ = prepare(db, objects, ids)
    changed = db.get(CaptureAuditReview, ids[-1])
    changed.version += 1
    db.commit()
    with pytest.raises(retirement.RetirementError, match="preimage changed"):
        apply(db, packet)
    assert all(db.get(CaptureSubmission, sid).retention_state == "audited" for sid in ids)
    assert db.query(CaptureArtifact).count() == 0


def test_restore_refuses_to_erase_later_legitimate_review_edits(db, objects):
    sid = seed(db, objects)
    packet, _ = prepare(db, objects, [sid])
    apply(db, packet)
    review = db.get(CaptureAuditReview, sid)
    review.title = "Later independently corrected title"
    db.commit()
    with pytest.raises(retirement.RetirementError, match="refusing to overwrite"):
        apply(db, packet, "restore")
    assert db.get(CaptureAuditReview, sid).title == "Later independently corrected title"
    assert db.get(CaptureSubmission, sid).retention_state == "excluded"


def test_rejects_foreign_explicitly_excluded_new_and_uncompleted_scopes(db, objects):
    foreign = seed(db, objects, owner="foreign")
    with pytest.raises(retirement.RetirementError, match="requested owner"):
        prepare(db, objects, [foreign])
    recent = seed(db, objects, client="scan_abd620c2-6ebc-4fd4-8f70-c6d5057fea0c")
    with pytest.raises(retirement.RetirementError, match="excluded recent"):
        prepare(db, objects, [recent], excluded_client_ids=["scan_abd620c2-6ebc-4fd4-8f70-c6d5057fea0c"])
    db.get(CaptureAuditReview, recent).state = "in_review"
    db.commit()
    with pytest.raises(retirement.RetirementError, match="completed human"):
        prepare(db, objects, [recent])


def test_hash_failure_prevents_backup_admission_and_protected_records_fail(db, objects):
    sid = seed(db, objects)
    asset = db.query(CaptureAsset).filter_by(submission_id=sid).first()
    objects[asset.object_key] = b"corrupted"
    with pytest.raises(retirement.RetirementError, match="immutable metadata"):
        prepare(db, objects, [sid])
    db.get(CaptureSubmission, sid).protected_at = datetime.now(timezone.utc)
    db.commit()
    with pytest.raises(retirement.RetirementError, match="unprotected"):
        prepare(db, objects, [sid])


def test_packet_and_append_only_receipt_integrity_fail_closed(db, objects):
    sid = seed(db, objects)
    packet, _ = prepare(db, objects, [sid])
    with pytest.raises(retirement.RetirementError, match="digest mismatch"):
        retirement.apply_retirement(db, packet, action="retire", expected_packet_sha256="0"*64)
    apply(db, packet)
    artifact = db.query(CaptureArtifact).filter_by(submission_id=sid).one()
    artifact.inline_payload = {**artifact.inline_payload, "reason": "unexpected"}
    db.commit()
    with pytest.raises(retirement.RetirementError, match="corruption"):
        apply(db, packet, "restore")


def test_bulk_promotion_skips_excluded_instead_of_reactivating(db, objects):
    sid = seed(db, objects)
    packet, _ = prepare(db, objects, [sid])
    apply(db, packet)
    result = promote_saved_capture_reviews(db, apply=True, submission_id=sid)
    assert result["reviews"] == 0
    assert db.get(CaptureSubmission, sid).retention_state == "excluded"


def test_replica_protection_and_receipt_survive_retire_and_restore(db, objects):
    sid = seed(db, objects)
    protected = datetime(2026, 9, 2, tzinfo=timezone.utc)
    db.get(CaptureSubmission, sid).protected_at = protected
    receipt = CaptureReplicationReceipt(id=str(uuid4()), user_id="owner", submission_id=sid, replica_id="verified-private-mac",
        manifest_sha256="a"*64, object_count=7, total_bytes=1234, verified_at=protected)
    db.add(receipt)
    db.commit()
    packet, _ = prepare(db, objects, [sid])
    expected_receipt = copy.deepcopy(packet["entries"][0]["snapshot"]["capture_replication_receipts"])
    for action in ("retire", "restore"):
        apply(db, packet, action)
        snap = retirement._snapshot(db, "owner", sid)
        assert snap["capture_submissions"][0]["protected_at"] == protected.isoformat()
        assert snap["capture_replication_receipts"] == expected_receipt


def test_bound_human_truth_copy_requires_separate_lifecycle(db, objects):
    from app.models.human_link_truth_db import HumanLinkBinding, HumanLinkCopy
    HumanLinkCopy.__table__.create(db.get_bind())
    HumanLinkBinding.__table__.create(db.get_bind())
    sid = seed(db, objects)
    copy_id = str(uuid4())
    db.add(HumanLinkCopy(id=copy_id, user_id="owner", head_sha256="a"*64))
    db.add(HumanLinkBinding(submission_id=sid, user_id="owner", physical_copy_id=copy_id, identity_snapshot_sha256="b"*64))
    db.commit()
    with pytest.raises(retirement.RetirementError, match="human-truth binding"):
        prepare(db, objects, [sid])


def test_retake_link_requires_owner_identity_judgment_and_preserves_restore(db, objects):
    old, new, foreign = seed(db, objects), seed(db, objects), seed(db, objects, owner="foreign")
    packet, _ = prepare(db, objects, [old])
    apply(db, packet)
    args = dict(expected_packet_sha256=retirement.digest(packet), retired_submission_id=old,
                replacement_submission_id=new, owner_confirmed_same_physical_copy=True)
    with pytest.raises(retirement.RetirementError, match="copy confirmation"):
        retirement.link_retake(db, packet, **{**args, "owner_confirmed_same_physical_copy": False})
    with pytest.raises(retirement.RetirementError, match="requested owner"):
        retirement.link_retake(db, packet, **{**args, "replacement_submission_id": foreign})
    linked = retirement.link_retake(db, packet, **args)
    db.commit()
    assert linked["changed"] == 1
    assert retirement.link_retake(db, packet, **args)["changed"] == 0
    receipt = db.get(CaptureArtifact, linked["artifact_id"])
    assert receipt.inline_payload["grants_training_or_evaluation_admission"] is False
    assert receipt.inline_payload["retakes_are_previously_exposed_copies"] is True
    assert apply(db, packet, "restore")["changed"] == 1
    assert db.get(CaptureArtifact, linked["artifact_id"]).inline_payload["replacement_submission_id"] == new


def test_training_exclusion_survives_normalized_session_status_drift(db, objects):
    sid = seed(db, objects)
    packet, _ = prepare(db, objects, [sid])
    apply(db, packet)
    for session in db.query(AuditSession).filter_by(submission_id=sid):
        session.status = "complete"
    db.commit()
    assert build_export(db, exported_at="2026-09-12", user_id="owner")["candidate_count"] == 0
