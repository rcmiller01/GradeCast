"""Reversible, operator-scoped retirement of completed capture reviews.

Originals and review evidence are never changed or removed. A prepared packet
contains complete source rows and verified object backups; each mutation keeps
an append-only artifact with the exact fields needed for guarded restoration.
Callers own the transaction and must roll back on any error.
"""

import copy
import hashlib
import json
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import inspect, text

from app.models.db_models import (
    AuditEvent, AuditProposal, AuditSession, CaptureArtifact, CaptureAsset,
    CaptureAuditReview, CaptureEvent, CaptureJob, CaptureReplicationReceipt,
    CaptureSubmission,
)

SCHEMA = "capture_retirement_v1"
KIND = "capture_review_retirement"
SLOTS = {"front_flat", "front_angled", "back_flat", "back_angled", "centerfold"}


class RetirementError(ValueError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def _value(value):
    if isinstance(value, datetime):
        # SQLite drops offsets; PostgreSQL columns are timezone-aware UTC.
        return value.replace(tzinfo=timezone.utc).isoformat() if value.tzinfo is None else value.astimezone(timezone.utc).isoformat()
    if isinstance(value, dict):
        return {k: _value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_value(v) for v in value]
    return value


def _row(row):
    return {column.name: _value(getattr(row, column.name)) for column in row.__table__.columns}


def _rows(db, model, owner, sid, lock=False):
    query = db.query(model).filter_by(user_id=owner, submission_id=sid)
    if lock:
        query = query.with_for_update()
    return sorted((_row(row) for row in query.all()), key=canonical)


def _snapshot(db, owner, sid, lock=False):
    query = db.query(CaptureSubmission).filter_by(id=sid, user_id=owner)
    sub = (query.with_for_update() if lock else query).one_or_none()
    if sub is None:
        raise RetirementError("Submission not found for requested owner")
    result = {"capture_submissions": [_row(sub)]}
    for model in (CaptureAsset, CaptureJob, CaptureAuditReview, CaptureArtifact, CaptureEvent, CaptureReplicationReceipt, AuditSession):
        rows = _rows(db, model, owner, sid, lock)
        if model is CaptureArtifact:
            rows = [row for row in rows if row["kind"] != KIND]
        result[model.__tablename__] = rows
    session_ids = [row["audit_session_id"] for row in result["audit_sessions"]]
    for model in (AuditProposal, AuditEvent):
        query = db.query(model).filter(model.user_id == owner, model.audit_session_id.in_(session_ids))
        if lock:
            query = query.with_for_update()
        result[model.__tablename__] = sorted((_row(row) for row in query.all()), key=canonical)
    return result


def _evidence(snapshot):
    result = copy.deepcopy(snapshot)
    for row in result["capture_submissions"]:
        for key in ("retention_state", "dataset_use_allowed", "updated_at"):
            row.pop(key, None)
    for row in result["audit_sessions"]:
        for key in ("status", "updated_at"):
            row.pop(key, None)
    return digest(result)


def _fields(snapshot):
    sub = snapshot["capture_submissions"][0]
    return {"retention_state": sub["retention_state"], "dataset_use_allowed": sub["dataset_use_allowed"],
            "session_statuses": {s["audit_session_id"]: s["status"] for s in snapshot["audit_sessions"]}}


def _require_unenrolled(db, owner, ids):
    # This command intentionally cannot retire previously enrolled copies.
    # Old deployments predate these tables; do not create them here.
    names = set(inspect(db.connection()).get_table_names())
    if "human_link_bindings" in names:
        for sid in ids:
            found = db.execute(text("SELECT count(*) FROM human_link_bindings WHERE submission_id=:sid"), {"sid": sid}).scalar_one()
            if found:
                raise RetirementError("Submission has human-truth binding; resolve its copy/enrollment lifecycle separately")


def _validate_completed(snapshot):
    sub = snapshot["capture_submissions"][0]
    reviews, jobs = snapshot["capture_audit_reviews"], snapshot["capture_jobs"]
    current = [a for a in snapshot["capture_assets"] if a["state"] == "current"]
    if sub["state"] != "audit_ready" or sub["retention_state"] != "audited" or sub["dataset_use_allowed"]:
        raise RetirementError("Only unadmitted, audited captures can be retired")
    # Replica protection is orthogonal to audit_ready and remains untouched.
    # A protected marker without its receipt is not safe to reinterpret.
    if sub["protected_at"] and not snapshot["capture_replication_receipts"]:
        raise RetirementError("Only unprotected or receipt-backed replicated captures can be retired")
    if len(reviews) != 1 or reviews[0]["state"] != "completed":
        raise RetirementError("A completed human review is required")
    latest = max(jobs, key=lambda row: (row["created_at"], row["id"]), default=None)
    if latest is None or latest["id"] != reviews[0]["job_id"] or latest["state"] != "complete":
        raise RetirementError("Latest job must match completed review")
    if len(current) != 5 or {a["slot"] for a in current} != SLOTS:
        raise RetirementError("Exactly five current view assets are required")
    cases = reviews[0]["snapshot"].get("cases", [])
    sessions = snapshot["audit_sessions"]
    if len(cases) != 5 or len(sessions) != 5 or {s["view"] for s in sessions} != SLOTS:
        raise RetirementError("Complete five-view normalized review projection is required")
    if {c["id"] for c in cases} != {s["audit_session_id"] for s in sessions}:
        raise RetirementError("Review/projection session identity mismatch")
    if any(s["status"] != "complete" for s in sessions):
        raise RetirementError("All normalized sessions must be complete")


def _objects(snapshot):
    objects = {}
    def add(key, sha=None, size=None):
        if not key:
            return
        old = objects.setdefault(key, {"object_key": key, "sha256": sha, "byte_size": size})
        for field, value in (("sha256", sha), ("byte_size", size)):
            if value is not None:
                if old[field] is not None and old[field] != value:
                    raise RetirementError("Conflicting immutable object metadata")
                old[field] = value
    for a in snapshot["capture_assets"]:
        add(a["object_key"], a["sha256"], a["byte_size"])
    for j in snapshot["capture_jobs"]:
        add(j["manifest_object_key"])
        add(j["result_object_key"], j["result_sha256"])
        add(j["durable_result_object_key"], j["durable_result_sha256"], j["durable_result_byte_size"])
    for a in snapshot["capture_artifacts"]:
        add(a["object_key"], a["sha256"], a["byte_size"])
    return objects.values()


def prepare_retirement(db, store, *, owner, submission_ids, operation_id, backup_object, excluded_client_ids=()):
    """Read only. backup_object(sha256, bytes) must durably retain/read back bytes."""
    UUID(operation_id)
    ids = sorted(submission_ids)
    if not owner or not ids or len(ids) > 100 or len(ids) != len(set(ids)):
        raise RetirementError("Require one owner and 1..100 unique explicit submission IDs")
    _require_unenrolled(db, owner, ids)
    entries = []
    for sid in ids:
        snapshot = _snapshot(db, owner, sid)
        _validate_completed(snapshot)
        if snapshot["capture_submissions"][0]["client_submission_id"] in excluded_client_ids:
            raise RetirementError("Explicitly excluded recent capture appears in retirement scope")
        objects = []
        for obj in _objects(snapshot):
            raw = store.read(obj["object_key"])
            sha = hashlib.sha256(raw).hexdigest()
            if (obj["sha256"] is not None and obj["sha256"] != sha) or (obj["byte_size"] is not None and obj["byte_size"] != len(raw)):
                raise RetirementError("Object bytes do not match immutable metadata")
            backup_object(sha, raw)
            objects.append({"object_key": obj["object_key"], "sha256": sha, "byte_size": len(raw)})
        entries.append({"submission_id": sid, "snapshot": snapshot, "snapshot_sha256": digest(snapshot),
                        "evidence_sha256": _evidence(snapshot), "before": _fields(snapshot), "objects": objects})
    return {"schema_version": SCHEMA, "operation_id": operation_id, "owner": owner,
            "reason": "poor_capture_quality", "excluded_client_ids": sorted(excluded_client_ids),
            "prepared_at": datetime.now(timezone.utc).isoformat(), "entries": entries}


def _artifact_id(operation_id, sid, action):
    return str(uuid5(NAMESPACE_URL, f"{SCHEMA}:{operation_id}:{sid}:{action}"))


def apply_retirement(db, packet, *, action, expected_packet_sha256):
    """Apply/restore atomically in caller transaction, preserving evidence rows."""
    if action not in {"retire", "restore"} or packet.get("schema_version") != SCHEMA or digest(packet) != expected_packet_sha256:
        raise RetirementError("Invalid action/schema or packet digest mismatch")
    UUID(packet["operation_id"])
    owner, entries = packet["owner"], packet["entries"]
    ids = [entry["submission_id"] for entry in entries]
    if not ids or len(ids) > 100 or len(ids) != len(set(ids)):
        raise RetirementError("Invalid explicit scope")
    _require_unenrolled(db, owner, ids)
    prepared = []
    # Validate the entire batch under locks before changing any row.
    for entry in sorted(entries, key=lambda row: row["submission_id"]):
        sid = entry["submission_id"]
        current = _snapshot(db, owner, sid, lock=True)
        if current["capture_submissions"][0]["client_submission_id"] in packet.get("excluded_client_ids", []):
            raise RetirementError("Excluded capture in scope")
        if digest(entry["snapshot"]) != entry["snapshot_sha256"] or _evidence(entry["snapshot"]) != entry["evidence_sha256"] or _fields(entry["snapshot"]) != entry["before"]:
            raise RetirementError("Packet preimage integrity failure")
        retired = db.get(CaptureArtifact, _artifact_id(packet["operation_id"], sid, "retire"))
        restored = db.get(CaptureArtifact, _artifact_id(packet["operation_id"], sid, "restore"))
        after = {"retention_state": "excluded", "dataset_use_allowed": False,
                 "session_statuses": {key: "archived" for key in entry["before"]["session_statuses"]}}
        for artifact in (retired, restored):
            if artifact and (artifact.user_id != owner or artifact.submission_id != sid or artifact.inline_payload.get("packet_sha256") != expected_packet_sha256 or artifact.sha256 != digest(artifact.inline_payload)):
                raise RetirementError("Retirement receipt conflict or corruption")
        if action == "retire":
            if restored:
                raise RetirementError("Operation was restored; prepare a new retirement operation")
            if retired:
                if _fields(current) != after or _evidence(current) != entry["evidence_sha256"]:
                    raise RetirementError("Retired evidence changed")
                continue
            _validate_completed(current)
            if digest(current) != entry["snapshot_sha256"]:
                raise RetirementError("Live preimage changed; prepare and review a new packet")
            target = after
        else:
            if not retired:
                raise RetirementError("Retirement receipt missing")
            if restored:
                if _fields(current) != entry["before"] or _evidence(current) != entry["evidence_sha256"]:
                    raise RetirementError("Restored evidence changed")
                continue
            if _fields(current) != after or _evidence(current) != entry["evidence_sha256"]:
                raise RetirementError("Evidence changed after retirement; refusing to overwrite later work")
            target = entry["before"]
        prepared.append((sid, entry, target))
    for sid, entry, target in prepared:
        sub = db.get(CaptureSubmission, sid)
        sub.retention_state, sub.dataset_use_allowed = target["retention_state"], target["dataset_use_allowed"]
        for session in db.query(AuditSession).filter_by(user_id=owner, submission_id=sid):
            session.status = target["session_statuses"][session.audit_session_id]
        payload = {"schema_version": SCHEMA, "operation_id": packet["operation_id"], "action": action,
                   "reason": packet["reason"], "packet_sha256": expected_packet_sha256,
                   "before": entry["before"], "evidence_sha256": entry["evidence_sha256"],
                   "retakes_are_previously_exposed_copies": True}
        db.add(CaptureArtifact(id=_artifact_id(packet["operation_id"], sid, action), submission_id=sid, user_id=owner,
                              kind=KIND, schema_version=SCHEMA, producer="capture-retirement-operator", producer_version="1",
                              inline_payload=payload, sha256=digest(payload), byte_size=len(canonical(payload))))
    db.flush()
    # Read back exact fields and evidence before caller commits.
    for sid, entry, target in prepared:
        db.expire_all()
        actual = _snapshot(db, owner, sid)
        if _fields(actual) != target or _evidence(actual) != entry["evidence_sha256"]:
            raise RetirementError("Retirement/restore readback mismatch")
    return {"action": action, "operation_id": packet["operation_id"], "scope_count": len(entries),
            "changed": len(prepared), "idempotent": len(entries) - len(prepared), "packet_sha256": expected_packet_sha256}


def link_retake(db, packet, *, expected_packet_sha256, retired_submission_id,
                replacement_submission_id, owner_confirmed_same_physical_copy):
    """Record an explicit owner judgment; never infer copy identity or admission.

    The link survives restoration and never changes original review evidence.
    Replacement captures remain previously exposed copies for evaluation.
    """
    if owner_confirmed_same_physical_copy is not True or digest(packet) != expected_packet_sha256:
        raise RetirementError("Exact packet and explicit owner copy confirmation required")
    ids = {entry["submission_id"] for entry in packet["entries"]}
    if retired_submission_id not in ids or replacement_submission_id in ids:
        raise RetirementError("Retake must link one scoped retired submission to a separate new capture")
    owner = packet["owner"]
    old = _snapshot(db, owner, retired_submission_id, lock=True)
    new = _snapshot(db, owner, replacement_submission_id, lock=True)
    receipt = db.get(CaptureArtifact, _artifact_id(packet["operation_id"], retired_submission_id, "retire"))
    if old["capture_submissions"][0]["retention_state"] != "excluded" or receipt is None or receipt.inline_payload.get("packet_sha256") != expected_packet_sha256:
        raise RetirementError("Retired source receipt is required")
    assets = [a for a in new["capture_assets"] if a["state"] == "current"]
    if len(assets) != 5 or {a["slot"] for a in assets} != SLOTS:
        raise RetirementError("Replacement must have five preserved view assets")
    payload = {"schema_version": SCHEMA, "action": "link_retake", "operation_id": packet["operation_id"],
               "packet_sha256": expected_packet_sha256, "retired_submission_id": retired_submission_id,
               "replacement_submission_id": replacement_submission_id,
               "identity_basis": "explicit_owner_same_physical_copy_confirmation",
               "retakes_are_previously_exposed_copies": True, "grants_training_or_evaluation_admission": False,
               "replacement_assets": [{k: a[k] for k in ("id", "slot", "sha256")} for a in assets]}
    aid = _artifact_id(packet["operation_id"], retired_submission_id, "link:" + replacement_submission_id)
    existing = db.get(CaptureArtifact, aid)
    if existing:
        if existing.user_id != owner or existing.submission_id != retired_submission_id or existing.inline_payload != payload or existing.sha256 != digest(payload):
            raise RetirementError("Retake link receipt conflict")
        return {"action": "link_retake", "artifact_id": aid, "changed": 0}
    db.add(CaptureArtifact(id=aid, submission_id=retired_submission_id, user_id=owner, kind=KIND,
                          schema_version=SCHEMA, producer="capture-retirement-operator", producer_version="1",
                          inline_payload=payload, sha256=digest(payload), byte_size=len(canonical(payload))))
    db.flush()
    return {"action": "link_retake", "artifact_id": aid, "changed": 1}
