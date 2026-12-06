"""Opt-in human truth ledger. Callers own transactions; no scorer or graph writes.

Receipt import is deliberately service-only. A trusted operator must pin the
document digest independently; the HTTP API has no receipt creation endpoint.
"""

import hashlib
import json
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text, update
from sqlalchemy.orm import Session

from app.models.capture_audit import CaptureAuditCase
from app.models.db_models import (
    AuditProposal, AuditSession, CaptureAsset, CaptureAuditReview, CaptureSubmission,
    PhysicalDefectLinkEvent, PhysicalDefectObservation,
)
from app.models.human_link_truth import (
    CopyRegistration, EnrollmentFreeze, SnapshotCommand, SubmissionBinding,
    TruthDecision, VerifiedAcquisitionReceipt,
)
from app.models.human_link_truth_db import (
    HumanLinkBinding, HumanLinkCopy, HumanLinkEnrollment, HumanLinkEvent,
    HumanLinkReceipt, HumanLinkSnapshot, now,
)

ZERO = "0" * 64
SLOTS = {"front_flat", "back_flat", "front_angled", "back_angled", "centerfold"}


class HumanLinkError(ValueError):
    def __init__(self, message, status_code=409):
        super().__init__(message)
        self.status_code = status_code


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def _owned_copy(db, user_id, copy_id):
    row = db.get(HumanLinkCopy, copy_id)
    if row is None or row.user_id != user_id:
        raise HumanLinkError("physical copy not found", 404)
    return row


def _owned_submission(db, user_id, submission_id):
    row = db.query(CaptureSubmission).filter_by(id=submission_id).with_for_update().first()
    if row is None or row.user_id != user_id:
        raise HumanLinkError("capture submission not found", 404)
    if row.state == "protected" or row.protected_at is not None:
        raise HumanLinkError("protected submissions are outside human-link collection")
    return row


def _request(kind, copy_id, body):
    return digest({"kind": kind, "copy_id": copy_id, "body": body.model_dump(mode="json")})


def _retry(db, user_id, client_id, request_hash):
    event = db.query(HumanLinkEvent).filter_by(user_id=user_id, client_event_id=client_id).first()
    if event and event.request_sha256 != request_hash:
        raise HumanLinkError("client_event_id already used with different content")
    return event


def _result(event, idempotent=False):
    return {
        "event_id": event.id, "physical_copy_id": event.physical_copy_id,
        "sequence": event.sequence, "event_sha256": event.event_sha256,
        "payload": event.payload, "idempotent": idempotent,
        "eligible_for_automatic_link": False, "calibration_executed": False,
    }


def _append(db, copy, *, expected, client_id, request_hash, kind, payload):
    previous = copy.head_sha256
    sequence = expected + 1
    event_id = str(uuid4())
    envelope = {
        "id": event_id, "physical_copy_id": copy.id, "user_id": copy.user_id,
        "sequence": sequence, "event_type": kind, "request_sha256": request_hash,
        "previous_sha256": previous, "payload": payload,
    }
    event_hash = digest(envelope)
    changed = db.execute(update(HumanLinkCopy).where(
        HumanLinkCopy.id == copy.id, HumanLinkCopy.user_id == copy.user_id,
        HumanLinkCopy.sequence == expected, HumanLinkCopy.head_sha256 == previous,
    ).values(sequence=sequence, head_sha256=event_hash), execution_options={"synchronize_session": False}).rowcount
    if changed != 1:
        raise HumanLinkError("physical copy changed; reload its causal sequence")
    event = HumanLinkEvent(
        **envelope, client_event_id=client_id, event_sha256=event_hash,
    )
    db.add(event)
    db.flush()
    db.refresh(copy)
    return event


def register_copy(db: Session, user_id: str, body: CopyRegistration):
    request_hash = _request("register", None, body)
    prior = _retry(db, user_id, body.client_event_id, request_hash)
    if prior:
        return _result(prior, True)
    copy = HumanLinkCopy(id=str(uuid4()), user_id=user_id, sequence=0, head_sha256=ZERO)
    db.add(copy)
    db.flush()
    event = _append(db, copy, expected=0, client_id=body.client_event_id,
                    request_hash=request_hash, kind="copy_registered",
                    payload={**body.model_dump(), "authenticated_reviewer_id": user_id})
    return _result(event)


def bind_submission(db, user_id, copy_id, body: SubmissionBinding):
    request_hash = _request("bind", copy_id, body)
    prior = _retry(db, user_id, body.client_event_id, request_hash)
    if prior:
        return _result(prior, True)
    copy = _owned_copy(db, user_id, copy_id)
    if copy.enrollment_id:
        raise HumanLinkError("enrolled whole-copy membership is immutable")
    submission = _owned_submission(db, user_id, body.submission_id)
    if db.get(HumanLinkBinding, body.submission_id):
        raise HumanLinkError("submission already has an immutable physical-copy binding")
    source_hash = digest(submission.identity_snapshot or {})
    event = _append(db, copy, expected=body.expected_sequence, client_id=body.client_event_id,
                    request_hash=request_hash, kind="submission_bound",
                    payload={**body.model_dump(), "identity_snapshot_sha256": source_hash,
                             "authenticated_reviewer_id": user_id})
    db.add(HumanLinkBinding(submission_id=submission.id, physical_copy_id=copy_id,
                           user_id=user_id, identity_snapshot_sha256=source_hash))
    db.flush()
    return _result(event)


PROPOSAL_FIELDS = (
    "family", "severity_band", "bbox", "polygon", "status", "source", "rejection_reason",
    "duplicate_resolution", "canonical_duplicate_audit_session_id", "canonical_duplicate_proposal_id",
)


def capture_source_snapshot(db, user_id, submission_id):
    """Read only persisted metadata; never read images, synthesize hashes or geometry."""
    submission = _owned_submission(db, user_id, submission_id)
    review = db.query(CaptureAuditReview).filter_by(submission_id=submission_id).with_for_update().first()
    if not review or review.user_id != user_id or review.state != "completed" or not review.completed_at:
        raise HumanLinkError("completed capture review is required")
    cases = [CaptureAuditCase.model_validate(value) for value in review.snapshot.get("cases", [])]
    if len(cases) != 5 or {case.view.value for case in cases} != SLOTS:
        raise HumanLinkError("exactly five completed view slots are required")
    assets = db.query(CaptureAsset).filter_by(submission_id=submission_id, user_id=user_id, state="current").with_for_update().all()
    if len(assets) != 5 or {asset.slot for asset in assets} != SLOTS:
        raise HumanLinkError("exactly five current asset revisions are required")
    by_slot = {asset.slot: asset for asset in assets}
    views = []
    for case in sorted(cases, key=lambda item: item.view.value):
        asset = by_slot[case.view.value]
        uri = f"capture_asset:{submission_id}:{asset.id}"
        if case.submission_id != submission_id or case.submitted_cover_image_uri != uri:
            raise HumanLinkError("completed review does not bind the current asset revision")
        session = db.query(AuditSession).filter_by(audit_session_id=case.audit_session_id, user_id=user_id).with_for_update().first()
        if (not session or session.submission_id != submission_id or session.view != asset.slot
                or session.status != "complete" or session.submitted_cover_image_uri != uri):
            raise HumanLinkError("promoted audit session is not bound to the completed source")
        stored = db.query(AuditProposal).filter_by(audit_session_id=case.audit_session_id, user_id=user_id).with_for_update().all()
        if {p.proposal_id for p in stored} != {p.proposal_id for p in case.proposals}:
            raise HumanLinkError("promoted proposal universe drifted from completed review")
        by_id = {proposal.proposal_id: proposal for proposal in stored}
        proposals = []
        for proposal in sorted(case.proposals, key=lambda item: item.proposal_id):
            data = proposal.model_dump(mode="json", by_alias=False)
            normalized = {name: data.get(name) for name in PROPOSAL_FIELDS}
            persisted = {name: getattr(by_id[proposal.proposal_id], name) for name in PROPOSAL_FIELDS}
            if canonical(normalized) != canonical(persisted):
                raise HumanLinkError("promoted proposal revision drifted from completed review")
            if normalized["status"] not in {"accepted", "rejected"}:
                raise HumanLinkError("unfinished view-local proposal decisions remain")
            proposals.append({"proposal_id": proposal.proposal_id, **normalized,
                              "training_excluded": proposal.training_excluded})
        views.append({
            "asset_id": asset.id, "asset_revision": asset.revision, "slot": asset.slot,
            "native_sha256": asset.sha256, "raw_width": asset.raw_width,
            "raw_height": asset.raw_height, "audit_session_id": case.audit_session_id,
            "proposals": proposals,
        })
    proposal_lookup = {(v["audit_session_id"], p["proposal_id"]): p for v in views for p in v["proposals"]}
    for view in views:
        for proposal in view["proposals"]:
            if proposal["rejection_reason"] == "rejected_duplicate":
                canonical_proposal = proposal_lookup.get((proposal["canonical_duplicate_audit_session_id"],
                                                          proposal["canonical_duplicate_proposal_id"]))
                if proposal["duplicate_resolution"] != "linked" or not canonical_proposal or canonical_proposal["status"] != "accepted":
                    raise HumanLinkError("rejected duplicate lacks an accepted canonical source revision")
    return {
        "submission_id": submission_id, "review_version": review.version,
        "review_snapshot_sha256": digest(review.snapshot),
        "identity_snapshot_sha256": digest(submission.identity_snapshot or {}),
        "dataset_use_allowed": bool(submission.dataset_use_allowed),
        "retention_state": submission.retention_state, "views": views,
    }


def import_verified_receipt(db, *, path: Path, expected_document_sha256: str, trusted_issuer: str, user_id: str):
    """Trusted administrative integration only; pin digest out of band, never from HTTP.

    This validates transport/content/source binding, not the external issuer's
    scientific acceptance claim. No production issuer is configured by this code.
    """
    if len(expected_document_sha256) != 64 or not trusted_issuer:
        raise HumanLinkError("independently pinned digest and trusted issuer are required")
    document = path.read_bytes()
    if hashlib.sha256(document).hexdigest() != expected_document_sha256:
        raise HumanLinkError("receipt document digest does not match trusted pin")
    receipt = VerifiedAcquisitionReceipt.model_validate_json(document)
    if receipt.issuer != trusted_issuer or receipt.user_id != user_id:
        raise HumanLinkError("receipt issuer/owner does not match trusted import context")
    source = capture_source_snapshot(db, user_id, receipt.submission_id)
    if digest(source) != receipt.source_snapshot_sha256:
        raise HumanLinkError("receipt source revision is stale")
    asset = next((view for view in source["views"] if view["asset_id"] == receipt.asset_id), None)
    if not asset or asset["native_sha256"] != receipt.native_sha256:
        raise HumanLinkError("receipt native asset binding mismatch")
    if asset["slot"] == "centerfold":
        if receipt.geometry_kind not in {"human_structural", "not_applicable_centerfold"}:
            raise HumanLinkError("centerfold cannot use a cover-plane homography")
    elif receipt.geometry_kind != "validated_cover_plane":
        raise HumanLinkError("exterior views require independently validated cover-plane geometry")
    payload = receipt.model_dump(mode="json")
    receipt_id = digest(payload)
    existing = db.get(HumanLinkReceipt, receipt_id)
    if not existing:
        db.add(HumanLinkReceipt(id=receipt_id, user_id=user_id, asset_id=receipt.asset_id,
                               source_sha256=receipt.source_snapshot_sha256,
                               document_sha256=expected_document_sha256, payload=payload))
        db.flush()
    return receipt_id


def _snapshot_payload(db, user_id, copy_id, submission_id):
    binding = db.get(HumanLinkBinding, submission_id)
    if not binding or binding.physical_copy_id != copy_id or binding.user_id != user_id:
        raise HumanLinkError("submission is not bound to this physical copy")
    source = capture_source_snapshot(db, user_id, submission_id)
    if source["identity_snapshot_sha256"] != binding.identity_snapshot_sha256:
        raise HumanLinkError("bound submission identity drifted")
    source_hash = digest(source)
    missing, observations, receipt_ids = [], [], {}
    if not source["dataset_use_allowed"]:
        missing.append("dataset_use_not_allowed")
    if source["retention_state"] == "excluded":
        missing.append("retention_excluded")
    for view in source["views"]:
        receipts = db.query(HumanLinkReceipt).filter_by(user_id=user_id, asset_id=view["asset_id"], source_sha256=source_hash).all()
        if len(receipts) != 1:
            missing.append(f"trusted_acquisition_pixel_geometry_receipt:{view['slot']}")
        else:
            receipt = receipts[0]
            if digest(receipt.payload) != receipt.id:
                raise HumanLinkError("persisted receipt integrity failure")
            receipt_ids[view["asset_id"]] = receipt.id
        for proposal in view["proposals"]:
            if proposal["training_excluded"]:
                continue
            role = "accepted" if proposal["status"] == "accepted" else (
                "rejected_duplicate" if proposal["rejection_reason"] == "rejected_duplicate" else "ordinary_rejected"
            )
            record = {"source_snapshot_sha256": source_hash, "asset_id": view["asset_id"],
                      "asset_revision": view["asset_revision"], "slot": view["slot"],
                      "audit_session_id": view["audit_session_id"], **proposal,
                      "evidence_role": role,
                      "source_kind": "human_added" if proposal["source"] in {"human", "manual", "human_added"} else "automatic"}
            observations.append({"observation_id": digest(record), **record})
    return {"physical_copy_id": copy_id, "source": source, "source_snapshot_sha256": source_hash,
            "receipt_ids": receipt_ids, "observations": observations,
            "admission_blockers": sorted(missing), "eligible_for_automatic_link": False}


def snapshot_submission(db, user_id, copy_id, body: SnapshotCommand):
    request_hash = _request("snapshot", copy_id, body)
    prior = _retry(db, user_id, body.client_event_id, request_hash)
    if prior:
        return _result(prior, True)
    copy = _owned_copy(db, user_id, copy_id)
    if copy.enrollment_id:
        raise HumanLinkError("enrolled snapshot universe is immutable")
    payload = _snapshot_payload(db, user_id, copy_id, body.submission_id)
    snapshot_id = digest(payload)
    event = _append(db, copy, expected=body.expected_sequence, client_id=body.client_event_id,
                    request_hash=request_hash, kind="source_snapshotted",
                    payload={"snapshot_id": snapshot_id, "admission_blockers": payload["admission_blockers"]})
    if not db.get(HumanLinkSnapshot, snapshot_id):
        db.add(HumanLinkSnapshot(id=snapshot_id, physical_copy_id=copy_id, user_id=user_id,
                                submission_id=body.submission_id, payload=payload))
    db.flush()
    return _result(event)


def read_copy(db, user_id, copy_id):
    copy = _owned_copy(db, user_id, copy_id)
    events = db.query(HumanLinkEvent).filter_by(physical_copy_id=copy_id, user_id=user_id).order_by(HumanLinkEvent.sequence).all()
    previous = ZERO
    for sequence, event in enumerate(events, 1):
        envelope = {name: getattr(event, name) for name in (
            "id", "physical_copy_id", "user_id", "sequence", "event_type", "request_sha256", "previous_sha256", "payload",
        )}
        if event.sequence != sequence or event.previous_sha256 != previous or digest(envelope) != event.event_sha256:
            raise HumanLinkError("causal event-chain integrity failure")
        previous = event.event_sha256
    if len(events) != copy.sequence or previous != copy.head_sha256:
        raise HumanLinkError("copy head does not match causal event chain")
    snapshots = db.query(HumanLinkSnapshot).filter_by(physical_copy_id=copy_id, user_id=user_id).all()
    if any(digest(snapshot.payload) != snapshot.id for snapshot in snapshots):
        raise HumanLinkError("immutable snapshot integrity failure")
    return {"physical_copy_id": copy_id, "sequence": copy.sequence, "head_sha256": copy.head_sha256,
            "enrollment_id": copy.enrollment_id, "enrollment_role": copy.enrollment_role,
            "events": [_result(event) for event in events],
            "snapshots": [{"snapshot_id": row.id, **row.payload} for row in snapshots],
            "eligible_for_automatic_link": False, "calibration_executed": False}


def record_truth(db, user_id, copy_id, body: TruthDecision):
    request_hash = _request("truth", copy_id, body)
    prior = _retry(db, user_id, body.client_event_id, request_hash)
    if prior:
        return _result(prior, True)
    copy = _owned_copy(db, user_id, copy_id)
    observations = []
    for reference in body.observations:
        snapshot = db.get(HumanLinkSnapshot, reference.snapshot_id)
        if not snapshot or snapshot.user_id != user_id or snapshot.physical_copy_id != copy_id:
            raise HumanLinkError("observation snapshot does not belong to this copy")
        if digest(snapshot.payload) != snapshot.id:
            raise HumanLinkError("immutable snapshot integrity failure")
        if digest(_snapshot_payload(db, user_id, copy_id, snapshot.submission_id)) != snapshot.id:
            raise HumanLinkError("observation source or receipt revision drifted")
        observation = next((r for r in snapshot.payload["observations"] if r["observation_id"] == reference.observation_id), None)
        if not observation:
            raise HumanLinkError("observation revision not found")
        observations.append(observation)
    if len({(o["audit_session_id"], o["proposal_id"]) for o in observations}) != len(observations):
        raise HumanLinkError("one decision cannot mix revisions of the same proposal")
    if body.outcome == "rejected_duplicate":
        observation = observations[0]
        if observation["evidence_role"] != "rejected_duplicate" or observation["duplicate_resolution"] != "linked":
            raise HumanLinkError("duplicate truth requires preserved canonical-linked rejection")
    elif any(o["evidence_role"] != "accepted" for o in observations):
        raise HumanLinkError("association truth requires accepted observations; rejects are distinct evidence")
    refs = sorted((ref.snapshot_id, ref.observation_id) for ref in body.observations)
    prior_events = []
    for event_id in body.prior_event_ids:
        event = db.get(HumanLinkEvent, event_id)
        if not event or event.user_id != user_id or event.physical_copy_id != copy_id or event.event_type != "human_truth":
            raise HumanLinkError("prior decision must belong to the same copy")
        old_refs = sorted((r["snapshot_id"], r["observation_id"]) for r in event.payload["decision"]["observations"])
        if refs != old_refs:
            raise HumanLinkError("prior decision concerns different observation revisions")
        prior_events.append(event)
    if body.outcome == "disagreement" and len({event.payload["decision"]["outcome"] for event in prior_events}) < 2:
        raise HumanLinkError("disagreement must retain distinct prior outcomes")
    if body.outcome == "adjudication" and not any(event.payload["decision"]["outcome"] == "disagreement" for event in prior_events):
        raise HumanLinkError("adjudication requires a retained disagreement")
    scope = "exploratory_not_enrollment_eligible"
    if copy.enrollment_id:
        enrollment = db.get(HumanLinkEnrollment, copy.enrollment_id)
        if body.rubric_version != enrollment.manifest["rubric_version"]:
            raise HumanLinkError("decision rubric differs from frozen enrollment")
        member = next(item for item in enrollment.private_members if item["physical_copy_id"] == copy_id)
        if any(ref.snapshot_id not in member["snapshot_ids"] for ref in body.observations):
            raise HumanLinkError("observation is outside the frozen enrollment universe")
        scope = "enrolled_blinded_human_truth"
    event = _append(db, copy, expected=body.expected_sequence, client_id=body.client_event_id,
                    request_hash=request_hash, kind="human_truth", payload={
                        "decision": body.model_dump(mode="json"), "authenticated_reviewer_id": user_id,
                        "decided_at_server": now().isoformat(), "collection_scope": scope,
                        "eligible_for_automatic_link": False, "exhaustive_negative_image": False,
                    })
    return _result(event)


def freeze_enrollment(db, user_id, body: EnrollmentFreeze):
    request_hash = _request("enrollment", None, body)
    if db.get_bind().dialect.name == "postgresql":
        # Enrollment uniqueness includes evidence reused across distinct copies.
        # Serialize that owner-wide decision before checking retries or scanning
        # existing enrollments; per-copy CAS alone cannot protect disjoint copies.
        lock_key = int.from_bytes(hashlib.sha256(("human-link-enrollment:" + user_id).encode()).digest()[:8],
                                  "big", signed=True)
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})
    existing = db.query(HumanLinkEnrollment).filter_by(user_id=user_id, client_event_id=body.client_event_id).first()
    if existing:
        if existing.request_sha256 != request_hash:
            raise HumanLinkError("enrollment command already used with different content")
        return {"enrollment_id": existing.id, "manifest": existing.manifest, "idempotent": True}
    members = []
    copies = []
    image_owners = {}
    def retain_image_ownership(payload, copy_id):
        keys = [("native", view["native_sha256"]) for view in payload["source"]["views"]]
        for receipt_id in payload["receipt_ids"].values():
            receipt = db.get(HumanLinkReceipt, receipt_id)
            if not receipt or digest(receipt.payload) != receipt.id:
                raise HumanLinkError("persisted receipt integrity failure")
            keys.append(("pixels", receipt.payload["decoded_pixel_sha256"]))
        for key in keys:
            prior_owner = image_owners.setdefault(key, copy_id)
            if prior_owner != copy_id:
                raise HumanLinkError("native/pixel evidence is reused across physical-copy groups")
    for enrolled_copy in db.query(HumanLinkCopy).filter(
        HumanLinkCopy.user_id == user_id, HumanLinkCopy.enrollment_id.is_not(None),
    ).all():
        enrolled = db.get(HumanLinkEnrollment, enrolled_copy.enrollment_id)
        frozen_member = next(m for m in enrolled.private_members if m["physical_copy_id"] == enrolled_copy.id)
        for snapshot_id in frozen_member["snapshot_ids"]:
            stored = db.get(HumanLinkSnapshot, snapshot_id)
            if not stored or digest(stored.payload) != stored.id:
                raise HumanLinkError("enrolled snapshot integrity failure")
            retain_image_ownership(stored.payload, enrolled_copy.id)
    for member in sorted(body.members, key=lambda row: row.physical_copy_id):
        copy = _owned_copy(db, user_id, member.physical_copy_id)
        if copy.enrollment_id:
            raise HumanLinkError("physical-copy split/enrollment ownership is immutable")
        if db.query(HumanLinkEvent).filter_by(physical_copy_id=copy.id, event_type="human_truth").first():
            raise HumanLinkError("enrollment must precede cross-view truth outcomes")
        bindings = db.query(HumanLinkBinding).filter_by(physical_copy_id=copy.id, user_id=user_id).all()
        if not bindings:
            raise HumanLinkError("physical copy has no admitted submissions")
        snapshot_ids = []
        for binding in bindings:
            session_ids = [row.audit_session_id for row in db.query(AuditSession).filter_by(
                submission_id=binding.submission_id, user_id=user_id,
            ).all()]
            legacy_observations = db.query(PhysicalDefectObservation).filter(
                PhysicalDefectObservation.user_id == user_id,
                PhysicalDefectObservation.audit_session_id.in_(session_ids),
            ).all()
            legacy_groups = {binding.submission_id, *(row.physical_comic_id for row in legacy_observations)}
            if db.query(PhysicalDefectLinkEvent).filter(
                PhysicalDefectLinkEvent.user_id == user_id,
                PhysicalDefectLinkEvent.physical_comic_id.in_(legacy_groups),
                PhysicalDefectLinkEvent.link_method == "human",
            ).first():
                raise HumanLinkError("existing human association history predates enrollment")
            payload = _snapshot_payload(db, user_id, copy.id, binding.submission_id)
            if payload["admission_blockers"]:
                raise HumanLinkError("enrollment blocked: " + ", ".join(payload["admission_blockers"]))
            retain_image_ownership(payload, copy.id)
            snapshot_id = digest(payload)
            if not db.get(HumanLinkSnapshot, snapshot_id):
                raise HumanLinkError("freeze an immutable current source snapshot before enrollment")
            snapshot_ids.append(snapshot_id)
        members.append({"physical_copy_id": copy.id, "role": member.role,
                        "snapshot_ids": sorted(snapshot_ids), "expected_sequence": member.expected_sequence})
        copies.append(copy)
    # Salted tokens prevent publishing private copy/submission/reviewer identities.
    salt = str(uuid4())
    manifest = {
        "schema_version": "human_link_unscored_enrollment.v1", "rubric_version": body.rubric_version,
        "protocol_sha256": body.protocol_sha256, "suggestions_only": True,
        "calibration_executed": False, "eligible_for_automatic_link": False,
        "groups": [{"copy_token": digest({"salt": salt, "copy": m["physical_copy_id"]}),
                    "role": m["role"], "snapshot_count": len(m["snapshot_ids"]),
                    "snapshot_set_sha256": digest(m["snapshot_ids"])} for m in members],
    }
    enrollment_id = digest(manifest)
    # Each CAS holds its database row lock through the caller's transaction.
    # Sorting copy IDs provides consistent multi-copy lock order.
    for copy, member in zip(copies, members):
        _append(db, copy, expected=member["expected_sequence"],
                client_id=digest({"enrollment_command": body.client_event_id, "copy": copy.id}),
                request_hash=request_hash, kind="enrollment_frozen",
                payload={"enrollment_id": enrollment_id, "role": member["role"],
                         "snapshot_ids": member["snapshot_ids"], "approval": body.approval,
                         "authenticated_reviewer_id": user_id})
        db.execute(update(HumanLinkCopy).where(HumanLinkCopy.id == copy.id).values(
            enrollment_id=enrollment_id, enrollment_role=member["role"]),
            execution_options={"synchronize_session": False})
        db.refresh(copy)
    db.add(HumanLinkEnrollment(id=enrollment_id, user_id=user_id, client_event_id=body.client_event_id,
                              request_sha256=request_hash, manifest=manifest, private_members=members))
    db.flush()
    return {"enrollment_id": enrollment_id, "manifest": manifest, "idempotent": False}
