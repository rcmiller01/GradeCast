"""Transactional audit-only physical-defect identity graph operations."""

from datetime import datetime, timezone
from typing import Dict, Iterable, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.db_models import (
    AuditProposal,
    AuditSession,
    CaptureSubmission,
    PhysicalDefectInstance,
    PhysicalDefectLinkEvent,
    PhysicalDefectObservation,
)
from app.models.physical_defect import (
    PhysicalDefectEventType,
    PhysicalDefectGraphResponse,
    PhysicalDefectInstanceResponse,
    PhysicalDefectLinkEventCreate,
    PhysicalDefectLinkEventListResponse,
    PhysicalDefectLinkEventRecord,
    PhysicalDefectLinkEventResponse,
    PhysicalDefectMembershipState,
    PhysicalDefectObservationResponse,
)


class PhysicalDefectLinkError(ValueError):
    """Expected client conflict or validation failure."""

    def __init__(self, message: str, *, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _payload(body: PhysicalDefectLinkEventCreate) -> dict:
    return body.model_dump(mode="json")


def _observation_response(row: PhysicalDefectObservation) -> PhysicalDefectObservationResponse:
    return PhysicalDefectObservationResponse(
        observation_id=row.observation_id,
        audit_session_id=row.audit_session_id,
        proposal_id=row.proposal_id,
        view=row.view,
        family=row.family,
        view_severity=row.view_severity,
        source_kind=row.source_kind,
        membership_state=row.membership_state,
        physical_defect_id=row.physical_defect_id,
    )


def get_physical_defect_graph(
    db: Session,
    *,
    user_id: str,
    physical_comic_id: str,
) -> PhysicalDefectGraphResponse:
    """Return the current owner-scoped graph used by the future audit selector."""

    observations = (
        db.query(PhysicalDefectObservation)
        .filter(
            PhysicalDefectObservation.user_id == user_id,
            PhysicalDefectObservation.physical_comic_id == physical_comic_id,
        )
        .order_by(
            PhysicalDefectObservation.view.asc(),
            PhysicalDefectObservation.observation_id.asc(),
        )
        .all()
    )
    members_by_instance: Dict[str, list[PhysicalDefectObservation]] = {}
    needs_review: list[PhysicalDefectObservationResponse] = []
    for observation in observations:
        if observation.membership_state == "needs_review":
            needs_review.append(_observation_response(observation))
        elif observation.physical_defect_id:
            members_by_instance.setdefault(observation.physical_defect_id, []).append(observation)

    instances = (
        db.query(PhysicalDefectInstance)
        .filter(
            PhysicalDefectInstance.user_id == user_id,
            PhysicalDefectInstance.physical_comic_id == physical_comic_id,
            PhysicalDefectInstance.state == "active",
        )
        .order_by(
            PhysicalDefectInstance.display_label.asc(),
            PhysicalDefectInstance.physical_defect_id.asc(),
        )
        .all()
    )
    event_count = (
        db.query(PhysicalDefectLinkEvent)
        .filter(
            PhysicalDefectLinkEvent.user_id == user_id,
            PhysicalDefectLinkEvent.physical_comic_id == physical_comic_id,
        )
        .count()
    )
    return PhysicalDefectGraphResponse(
        physical_comic_id=physical_comic_id,
        instances=[
            PhysicalDefectInstanceResponse(
                physical_defect_id=instance.physical_defect_id,
                display_label=instance.display_label,
                canonical_family=instance.canonical_family,
                state=instance.state,
                link_status=instance.link_status,
                book_severity=instance.book_severity,
                severity_basis_observation_id=instance.severity_basis_observation_id,
                severity_evidence_view_slots=list(instance.severity_evidence_view_slots or []),
                observations=[
                    _observation_response(row)
                    for row in members_by_instance.get(instance.physical_defect_id, [])
                ],
            )
            for instance in instances
        ],
        needs_review=needs_review,
        link_event_count=event_count,
    )


def list_physical_defect_link_events(
    db: Session,
    *,
    user_id: str,
    physical_comic_id: str,
) -> PhysicalDefectLinkEventListResponse:
    """Return timestamp-ordered audit history, not a guaranteed causal replay log."""

    rows = (
        db.query(PhysicalDefectLinkEvent)
        .filter(
            PhysicalDefectLinkEvent.user_id == user_id,
            PhysicalDefectLinkEvent.physical_comic_id == physical_comic_id,
        )
        .order_by(
            PhysicalDefectLinkEvent.created_at_server.asc(),
            PhysicalDefectLinkEvent.id.asc(),
        )
        .all()
    )
    return PhysicalDefectLinkEventListResponse(
        physical_comic_id=physical_comic_id,
        events=[
            PhysicalDefectLinkEventRecord(
                server_event_id=row.id,
                event_id=row.event_id,
                client_event_id=row.client_event_id,
                event_type=row.event_type,
                actor_id=row.actor_id,
                authenticated_user_id=row.user_id,
                client_actor_id=(row.request_payload or {}).get("actor_id"),
                created_at_client=row.created_at_client,
                created_at_server=row.created_at_server,
                source_observation_ids=list(row.source_observation_ids or []),
                before_instance_ids=list(row.before_instance_ids or []),
                after_instance_ids=list(row.after_instance_ids or []),
                link_method=row.link_method,
                reason=row.reason,
                before_state=dict(row.before_state or {}),
                after_state=dict(row.after_state or {}),
                request_payload=dict(row.request_payload or {}),
            )
            for row in rows
        ],
    )


def _find_existing_event(
    db: Session,
    *,
    user_id: str,
    body: PhysicalDefectLinkEventCreate,
) -> Optional[PhysicalDefectLinkEvent]:
    return (
        db.query(PhysicalDefectLinkEvent)
        .filter(
            PhysicalDefectLinkEvent.user_id == user_id,
            or_(
                PhysicalDefectLinkEvent.event_id == body.event_id,
                PhysicalDefectLinkEvent.client_event_id == body.client_event_id,
            ),
        )
        .first()
    )


def _load_instances(
    db: Session,
    *,
    user_id: str,
    physical_comic_id: str,
    instance_ids: Iterable[str],
) -> Dict[str, PhysicalDefectInstance]:
    ids = set(instance_ids)
    if not ids:
        return {}
    rows = (
        db.query(PhysicalDefectInstance)
        .filter(PhysicalDefectInstance.physical_defect_id.in_(ids))
        .with_for_update()
        .all()
    )
    by_id = {row.physical_defect_id: row for row in rows}
    for instance_id, row in by_id.items():
        if row.user_id != user_id or row.physical_comic_id != physical_comic_id:
            raise PhysicalDefectLinkError(
                f"physical defect {instance_id} does not belong to this comic",
                status_code=404,
            )
    return by_id


def _create_or_validate_instances(
    db: Session,
    *,
    user_id: str,
    body: PhysicalDefectLinkEventCreate,
    instances: Dict[str, PhysicalDefectInstance],
) -> set[str]:
    created: set[str] = set()
    for definition in body.instance_definitions:
        current = instances.get(definition.physical_defect_id)
        if current:
            if current.display_label != definition.display_label:
                raise PhysicalDefectLinkError("physical-defect display labels are immutable")
            if current.canonical_family != definition.canonical_family:
                raise PhysicalDefectLinkError(
                    "canonical-family changes require canonical_family_resolutions"
                )
            continue
        current = PhysicalDefectInstance(
            physical_defect_id=definition.physical_defect_id,
            user_id=user_id,
            physical_comic_id=body.physical_comic_id,
            display_label=definition.display_label.strip(),
            canonical_family=definition.canonical_family,
            state="active",
            link_status="singleton",
            severity_evidence_view_slots=[],
        )
        db.add(current)
        instances[current.physical_defect_id] = current
        created.add(current.physical_defect_id)
    return created


def _create_or_validate_observations(
    db: Session,
    *,
    user_id: str,
    body: PhysicalDefectLinkEventCreate,
) -> Dict[str, PhysicalDefectObservation]:
    requested_ids = {
        change.observation_id for change in body.membership_changes
    } | {definition.observation_id for definition in body.observation_definitions}
    rows = (
        db.query(PhysicalDefectObservation)
        .filter(PhysicalDefectObservation.observation_id.in_(requested_ids))
        .with_for_update()
        .all()
        if requested_ids
        else []
    )
    observations = {row.observation_id: row for row in rows}
    for observation_id, row in observations.items():
        if row.user_id != user_id or row.physical_comic_id != body.physical_comic_id:
            raise PhysicalDefectLinkError(
                f"observation {observation_id} does not belong to this comic",
                status_code=404,
            )

    for definition in body.observation_definitions:
        current = observations.get(definition.observation_id)
        if current:
            if (
                current.audit_session_id != definition.audit_session_id
                or current.proposal_id != definition.proposal_id
            ):
                raise PhysicalDefectLinkError("observation identity cannot be rebound")
            continue

        session = (
            db.query(AuditSession)
            .filter(
                AuditSession.audit_session_id == definition.audit_session_id,
                AuditSession.user_id == user_id,
            )
            .first()
        )
        if not session:
            raise PhysicalDefectLinkError("audit session was not found", status_code=404)
        if session.submission_id and session.submission_id != body.physical_comic_id:
            raise PhysicalDefectLinkError(
                "physical_comic_id must match the capture submission for this session"
            )
        # Imported/legacy sessions remain usable for ordinary manual review.
        # Neither their client grouping nor a capture ID establishes admitted
        # physical-copy identity: all graph responses stay calibration-ineligible.
        if session.submission_id:
            submission = (
                db.query(CaptureSubmission)
                .filter(
                    CaptureSubmission.id == session.submission_id,
                    CaptureSubmission.user_id == user_id,
                )
                .first()
            )
            if not submission:
                raise PhysicalDefectLinkError(
                    "capture submission was not found", status_code=404
                )
        proposal = (
            db.query(AuditProposal)
            .filter(
                AuditProposal.audit_session_id == definition.audit_session_id,
                AuditProposal.proposal_id == definition.proposal_id,
                AuditProposal.user_id == user_id,
            )
            .first()
        )
        if not proposal:
            raise PhysicalDefectLinkError("audit proposal was not found", status_code=404)
        if proposal.status != "accepted":
            raise PhysicalDefectLinkError(
                "only accepted audit proposals can become physical-defect observations"
            )
        if not proposal.family:
            raise PhysicalDefectLinkError("accepted proposal is missing a defect family")
        current = PhysicalDefectObservation(
            observation_id=definition.observation_id,
            user_id=user_id,
            physical_comic_id=body.physical_comic_id,
            audit_session_id=definition.audit_session_id,
            proposal_id=definition.proposal_id,
            view=session.view,
            family=proposal.family,
            view_severity=proposal.severity_band,
            source_kind=(
                "human_added"
                if proposal.source in {"manual", "human", "human_added"}
                else "automatic"
            ),
            membership_state="needs_review",
            physical_defect_id=None,
        )
        db.add(current)
        observations[current.observation_id] = current

    missing = requested_ids - set(observations)
    if missing:
        raise PhysicalDefectLinkError(
            f"unknown observations: {', '.join(sorted(missing))}",
            status_code=404,
        )
    return observations


def _validate_event_membership_shape(body: PhysicalDefectLinkEventCreate) -> None:
    before_from_changes = {
        change.before_physical_defect_id
        for change in body.membership_changes
        if change.before_physical_defect_id
    }
    after_from_changes = {
        change.after_physical_defect_id
        for change in body.membership_changes
        if change.after_physical_defect_id
    }
    if body.event_type != PhysicalDefectEventType.BOOK_SEVERITY_RESOLVED:
        if before_from_changes != set(body.before_instance_ids):
            raise PhysicalDefectLinkError("before_instance_ids must match membership changes")
        if after_from_changes != set(body.after_instance_ids):
            raise PhysicalDefectLinkError("after_instance_ids must match membership changes")
    defined_ids = {item.physical_defect_id for item in body.instance_definitions}
    if not defined_ids.issubset(set(body.after_instance_ids)):
        raise PhysicalDefectLinkError("instance definitions must be event targets")


def _validate_complete_partition(
    db: Session,
    *,
    user_id: str,
    body: PhysicalDefectLinkEventCreate,
) -> None:
    if body.event_type not in {
        PhysicalDefectEventType.INSTANCES_MERGED,
        PhysicalDefectEventType.INSTANCE_SPLIT,
    }:
        return
    current_ids = {
        row.observation_id
        for row in db.query(PhysicalDefectObservation.observation_id)
        .filter(
            PhysicalDefectObservation.user_id == user_id,
            PhysicalDefectObservation.physical_comic_id == body.physical_comic_id,
            PhysicalDefectObservation.physical_defect_id.in_(body.before_instance_ids),
        )
        .with_for_update()
        .all()
    }
    changed_ids = {change.observation_id for change in body.membership_changes}
    if current_ids != changed_ids:
        raise PhysicalDefectLinkError(
            "merge/split must explicitly partition every member of its source instances"
        )


def _apply_memberships(
    *,
    body: PhysicalDefectLinkEventCreate,
    observations: Dict[str, PhysicalDefectObservation],
    instances: Dict[str, PhysicalDefectInstance],
) -> None:
    for change in body.membership_changes:
        observation = observations[change.observation_id]
        if observation.physical_defect_id != change.before_physical_defect_id:
            raise PhysicalDefectLinkError(
                f"stale membership for observation {change.observation_id}"
            )
        if (
            body.link_method.value == "automatic_suggestion"
            and observation.physical_defect_id is not None
        ):
            raise PhysicalDefectLinkError(
                "automatic suggestions cannot replace a confirmed membership"
            )
        if change.after_physical_defect_id:
            target = instances.get(change.after_physical_defect_id)
            if not target or target.state != "active":
                raise PhysicalDefectLinkError("target physical defect is not active")
        observation.physical_defect_id = change.after_physical_defect_id
        observation.membership_state = change.after_state.value
        observation.updated_at = _now()


def _event_state(
    db: Session,
    *,
    user_id: str,
    physical_comic_id: str,
    instance_ids: Iterable[str],
    observation_ids: Iterable[str],
) -> dict:
    """Capture the redacted graph state needed to reproduce an event."""

    instance_id_set = set(instance_ids)
    observation_id_set = set(observation_ids)
    instances = (
        db.query(PhysicalDefectInstance)
        .filter(
            PhysicalDefectInstance.user_id == user_id,
            PhysicalDefectInstance.physical_comic_id == physical_comic_id,
            PhysicalDefectInstance.physical_defect_id.in_(instance_id_set),
        )
        .all()
        if instance_id_set
        else []
    )
    observation_filter = []
    if instance_id_set:
        observation_filter.append(
            PhysicalDefectObservation.physical_defect_id.in_(instance_id_set)
        )
    if observation_id_set:
        observation_filter.append(
            PhysicalDefectObservation.observation_id.in_(observation_id_set)
        )
    observations = (
        db.query(PhysicalDefectObservation)
        .filter(
            PhysicalDefectObservation.user_id == user_id,
            PhysicalDefectObservation.physical_comic_id == physical_comic_id,
            or_(*observation_filter),
        )
        .all()
        if observation_filter
        else []
    )
    return {
        "instances": {
            row.physical_defect_id: {
                "display_label": row.display_label,
                "canonical_family": row.canonical_family,
                "state": row.state,
                "link_status": row.link_status,
                "book_severity": row.book_severity,
                "severity_basis_observation_id": row.severity_basis_observation_id,
                "severity_evidence_view_slots": list(
                    row.severity_evidence_view_slots or []
                ),
            }
            for row in sorted(instances, key=lambda item: item.physical_defect_id)
        },
        "memberships": {
            row.observation_id: {
                "physical_defect_id": row.physical_defect_id,
                "membership_state": row.membership_state,
                "family": row.family,
                "view": row.view,
                "view_severity": row.view_severity,
            }
            for row in sorted(observations, key=lambda item: item.observation_id)
        },
    }


def _recompute_instance(
    db: Session,
    *,
    user_id: str,
    body: PhysicalDefectLinkEventCreate,
    instance: PhysicalDefectInstance,
) -> None:
    members = (
        db.query(PhysicalDefectObservation)
        .filter(
            PhysicalDefectObservation.user_id == user_id,
            PhysicalDefectObservation.physical_comic_id == body.physical_comic_id,
            PhysicalDefectObservation.physical_defect_id == instance.physical_defect_id,
            PhysicalDefectObservation.membership_state == "assigned",
        )
        .order_by(PhysicalDefectObservation.observation_id.asc())
        .all()
    )
    if not members:
        instance.state = "superseded"
        instance.book_severity = None
        instance.severity_basis_observation_id = None
        instance.severity_evidence_view_slots = []
        instance.updated_at = _now()
        return

    session_ids = {member.audit_session_id for member in members}
    proposals = (
        db.query(AuditProposal)
        .filter(
            AuditProposal.user_id == user_id,
            AuditProposal.audit_session_id.in_(session_ids),
        )
        .all()
    )
    proposal_by_key = {
        (proposal.audit_session_id, proposal.proposal_id): proposal
        for proposal in proposals
    }
    unaccepted = [
        member.observation_id
        for member in members
        if (
            proposal_by_key.get((member.audit_session_id, member.proposal_id)) is None
            or proposal_by_key[(member.audit_session_id, member.proposal_id)].status != "accepted"
        )
    ]
    if unaccepted:
        raise PhysicalDefectLinkError(
            "physical-defect membership contains observations that are no longer accepted: "
            + ", ".join(sorted(unaccepted))
        )

    families = {member.family for member in members}
    if families != {instance.canonical_family}:
        resolution = body.canonical_family_resolutions.get(instance.physical_defect_id)
        if not resolution or resolution not in families:
            raise PhysicalDefectLinkError(
                "cross-family membership requires an explicit canonical-family resolution"
            )
        instance.canonical_family = resolution

    severity_members = [member for member in members if member.view_severity is not None]
    if severity_members:
        worst = max(member.view_severity for member in severity_members)
        supporting = [member for member in severity_members if member.view_severity == worst]
        instance.book_severity = worst
        instance.severity_basis_observation_id = supporting[0].observation_id
        instance.severity_evidence_view_slots = sorted({member.view for member in supporting})
    else:
        instance.book_severity = None
        instance.severity_basis_observation_id = None
        instance.severity_evidence_view_slots = []
    instance.state = "active"
    instance.link_status = "singleton" if len(members) == 1 else "linked"
    instance.updated_at = _now()


def apply_physical_defect_link_event(
    db: Session,
    *,
    user_id: str,
    body: PhysicalDefectLinkEventCreate,
) -> PhysicalDefectLinkEventResponse:
    """Validate, project, and append one owner-scoped graph event."""

    payload = _payload(body)
    existing = _find_existing_event(db, user_id=user_id, body=body)
    if existing:
        if existing.request_payload != payload:
            raise PhysicalDefectLinkError("event UUID was already used with different content")
        return PhysicalDefectLinkEventResponse(
            server_event_id=existing.id,
            created_at_server=existing.created_at_server,
            idempotent=True,
            graph=get_physical_defect_graph(
                db, user_id=user_id, physical_comic_id=body.physical_comic_id
            ),
        )

    _validate_event_membership_shape(body)
    all_instance_ids = set(body.before_instance_ids) | set(body.after_instance_ids)
    changed_observation_ids = {
        change.observation_id for change in body.membership_changes
    }
    instances = _load_instances(
        db,
        user_id=user_id,
        physical_comic_id=body.physical_comic_id,
        instance_ids=all_instance_ids,
    )
    before_state = _event_state(
        db,
        user_id=user_id,
        physical_comic_id=body.physical_comic_id,
        instance_ids=all_instance_ids,
        observation_ids=changed_observation_ids,
    )
    created_instance_ids = _create_or_validate_instances(
        db, user_id=user_id, body=body, instances=instances
    )
    missing_instances = all_instance_ids - set(instances)
    if missing_instances:
        raise PhysicalDefectLinkError(
            f"unknown physical defects: {', '.join(sorted(missing_instances))}",
            status_code=404,
        )

    observations = _create_or_validate_observations(
        db, user_id=user_id, body=body
    )
    _validate_complete_partition(db, user_id=user_id, body=body)

    if body.event_type == PhysicalDefectEventType.OBSERVATION_UNLINKED:
        if not set(body.after_instance_ids).issubset(created_instance_ids):
            raise PhysicalDefectLinkError("observation_unlinked must create a new instance")
    if body.event_type == PhysicalDefectEventType.PHYSICAL_DEFECT_CREATED:
        if not set(body.after_instance_ids).issubset(created_instance_ids):
            raise PhysicalDefectLinkError("physical_defect_created must use a new instance ID")

    _apply_memberships(body=body, observations=observations, instances=instances)
    db.flush()

    affected_ids = set(body.before_instance_ids) | set(body.after_instance_ids)
    for instance_id in sorted(affected_ids):
        _recompute_instance(
            db,
            user_id=user_id,
            body=body,
            instance=instances[instance_id],
        )
    db.flush()
    after_state = _event_state(
        db,
        user_id=user_id,
        physical_comic_id=body.physical_comic_id,
        instance_ids=all_instance_ids,
        observation_ids=changed_observation_ids,
    )

    record = PhysicalDefectLinkEvent(
        event_id=body.event_id,
        client_event_id=body.client_event_id,
        user_id=user_id,
        physical_comic_id=body.physical_comic_id,
        event_type=body.event_type.value,
        # Retain the client claim verbatim in request_payload for offline retry,
        # but attribute newly accepted events to the authenticated principal.
        actor_id=user_id,
        source_observation_ids=[change.observation_id for change in body.membership_changes],
        before_instance_ids=list(body.before_instance_ids),
        after_instance_ids=list(body.after_instance_ids),
        link_method=body.link_method.value,
        policy_version=body.policy_version,
        model_version=body.model_version,
        activation_threshold=body.activation_threshold,
        link_confidence=body.link_confidence,
        reason=body.reason,
        before_state=before_state,
        after_state=after_state,
        created_at_client=body.created_at_client,
        request_payload=payload,
    )
    db.add(record)
    db.flush()
    graph = get_physical_defect_graph(
        db, user_id=user_id, physical_comic_id=body.physical_comic_id
    )
    return PhysicalDefectLinkEventResponse(
        server_event_id=record.id,
        created_at_server=record.created_at_server,
        idempotent=False,
        graph=graph,
    )
