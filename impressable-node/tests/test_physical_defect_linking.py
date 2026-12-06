"""Synthetic audit-only physical-defect graph tests."""

from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.auth import get_current_user
from app.core.database import get_db
from app.main import app
from app.models.db_models import (
    AuditProposal,
    AuditSession,
    CaptureSubmission,
    PhysicalDefectInstance,
    PhysicalDefectLinkEvent,
    PhysicalDefectObservation,
)
from app.models.physical_defect import PhysicalDefectLinkEventCreate


TABLES = [
    CaptureSubmission.__table__,
    AuditSession.__table__,
    AuditProposal.__table__,
    PhysicalDefectInstance.__table__,
    PhysicalDefectObservation.__table__,
    PhysicalDefectLinkEvent.__table__,
]


@pytest.fixture()
def link_client(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'physical_defects.db'}",
        connect_args={"check_same_thread": False},
    )
    for table in TABLES:
        table.create(engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_db():
        db = session_factory()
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
        yield client, session_factory
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)
        engine.dispose()


def _seed_proposal(
    session_factory,
    *,
    session_id: str,
    proposal_id: str,
    view: str,
    family: str = "crease_bend",
    severity: int = 2,
    source: str = "manual",
    status: str = "accepted",
):
    with session_factory() as db:
        if db.get(CaptureSubmission, "comic-1") is None:
            db.add(CaptureSubmission(
                id="comic-1", user_id="unit-user", client_submission_id="capture-1",
            ))
        db.add(AuditSession(
            audit_session_id=session_id,
            user_id="unit-user",
            submission_id="comic-1",
            view=view,
            page_color="unknown",
            sync_state="synced",
            status="complete",
        ))
        db.add(AuditProposal(
            audit_session_id=session_id,
            proposal_id=proposal_id,
            user_id="unit-user",
            family=family,
            severity_band=severity,
            bbox=[10, 20, 30, 40],
            status=status,
            source=source,
        ))
        db.commit()


def _created_event(
    *,
    suffix: str,
    observation_id: str,
    session_id: str,
    proposal_id: str,
    defect_id: str,
    label: str,
    family: str = "crease_bend",
):
    return {
        "event_id": f"event-{suffix}",
        "client_event_id": f"client-{suffix}",
        "physical_comic_id": "comic-1",
        "event_type": "physical_defect_created",
        "actor_id": "reviewer-1",
        "created_at_client": "2026-09-04T12:00:00Z",
        "link_method": "human",
        "observation_definitions": [{
            "observation_id": observation_id,
            "audit_session_id": session_id,
            "proposal_id": proposal_id,
        }],
        "instance_definitions": [{
            "physical_defect_id": defect_id,
            "display_label": label,
            "canonical_family": family,
        }],
        "membership_changes": [{
            "observation_id": observation_id,
            "before_physical_defect_id": None,
            "after_physical_defect_id": defect_id,
            "after_state": "assigned",
        }],
        "before_instance_ids": [],
        "after_instance_ids": [defect_id],
    }


def test_create_singleton_uses_accepted_proposal_truth(link_client):
    client, session_factory = link_client
    _seed_proposal(
        session_factory,
        session_id="session-front",
        proposal_id="proposal-front",
        view="front_flat",
        severity=3,
        source="manual",
    )

    response = client.post(
        "/audit/physical-defects/events",
        json=_created_event(
            suffix="create-front",
            observation_id="observation-front",
            session_id="session-front",
            proposal_id="proposal-front",
            defect_id="defect-crease-1",
            label="Crease 1",
        ),
    )

    assert response.status_code == 200, response.text
    instance = response.json()["graph"]["instances"][0]
    assert instance["display_label"] == "Crease 1"
    assert instance["link_status"] == "singleton"
    assert instance["book_severity"] == 3
    assert instance["severity_basis_observation_id"] == "observation-front"
    assert instance["severity_evidence_view_slots"] == ["front_flat"]
    assert instance["observations"][0]["source_kind"] == "human_added"


def test_merge_split_and_offline_retry_are_idempotent(link_client):
    client, session_factory = link_client
    _seed_proposal(
        session_factory,
        session_id="session-front",
        proposal_id="proposal-front",
        view="front_flat",
        severity=2,
        source="manual",
    )
    _seed_proposal(
        session_factory,
        session_id="session-angled",
        proposal_id="proposal-angled",
        view="front_angled",
        severity=5,
        source="rfdetr",
    )
    first = _created_event(
        suffix="create-front",
        observation_id="observation-front",
        session_id="session-front",
        proposal_id="proposal-front",
        defect_id="defect-1",
        label="Crease 1",
    )
    second = _created_event(
        suffix="create-angled",
        observation_id="observation-angled",
        session_id="session-angled",
        proposal_id="proposal-angled",
        defect_id="defect-2",
        label="Crease 2",
    )
    assert client.post("/audit/physical-defects/events", json=first).status_code == 200
    assert client.post("/audit/physical-defects/events", json=second).status_code == 200

    merge = {
        "event_id": "event-merge",
        "client_event_id": "client-merge",
        "physical_comic_id": "comic-1",
        "event_type": "instances_merged",
        "actor_id": "reviewer-1",
        "created_at_client": "2026-09-04T12:05:00Z",
        "link_method": "human",
        "membership_changes": [
            {
                "observation_id": "observation-front",
                "before_physical_defect_id": "defect-1",
                "after_physical_defect_id": "defect-1",
                "after_state": "assigned",
            },
            {
                "observation_id": "observation-angled",
                "before_physical_defect_id": "defect-2",
                "after_physical_defect_id": "defect-1",
                "after_state": "assigned",
            },
        ],
        "before_instance_ids": ["defect-1", "defect-2"],
        "after_instance_ids": ["defect-1"],
    }
    merged = client.post(
        "/audit/physical-defects/events",
        headers={"Idempotency-Key": "client-merge"},
        json=merge,
    )
    assert merged.status_code == 200, merged.text
    merged_instance = merged.json()["graph"]["instances"][0]
    assert merged_instance["link_status"] == "linked"
    assert merged_instance["book_severity"] == 5
    assert merged_instance["severity_basis_observation_id"] == "observation-angled"
    assert len(merged_instance["observations"]) == 2

    replay = client.post(
        "/audit/physical-defects/events",
        headers={"Idempotency-Key": "client-merge"},
        json=merge,
    )
    assert replay.status_code == 200
    assert replay.json()["idempotent"] is True
    assert replay.json()["graph"]["link_event_count"] == 3

    drifted = deepcopy(merge)
    drifted["reason"] = "mutated after synchronization"
    conflict = client.post("/audit/physical-defects/events", json=drifted)
    assert conflict.status_code == 409

    split = {
        "event_id": "event-split",
        "client_event_id": "client-split",
        "physical_comic_id": "comic-1",
        "event_type": "instance_split",
        "actor_id": "reviewer-1",
        "created_at_client": "2026-09-04T12:10:00Z",
        "link_method": "human",
        "instance_definitions": [{
            "physical_defect_id": "defect-3",
            "display_label": "Crease 3",
            "canonical_family": "crease_bend",
        }],
        "membership_changes": [
            {
                "observation_id": "observation-front",
                "before_physical_defect_id": "defect-1",
                "after_physical_defect_id": "defect-1",
                "after_state": "assigned",
            },
            {
                "observation_id": "observation-angled",
                "before_physical_defect_id": "defect-1",
                "after_physical_defect_id": "defect-3",
                "after_state": "assigned",
            },
        ],
        "before_instance_ids": ["defect-1"],
        "after_instance_ids": ["defect-1", "defect-3"],
    }
    result = client.post("/audit/physical-defects/events", json=split)
    assert result.status_code == 200, result.text
    instances = {
        item["physical_defect_id"]: item for item in result.json()["graph"]["instances"]
    }
    assert instances["defect-1"]["book_severity"] == 2
    assert instances["defect-3"]["book_severity"] == 5
    assert instances["defect-1"]["link_status"] == "singleton"
    assert instances["defect-3"]["link_status"] == "singleton"


def test_cross_family_merge_requires_explicit_resolution(link_client):
    client, session_factory = link_client
    _seed_proposal(
        session_factory,
        session_id="session-crease",
        proposal_id="proposal-crease",
        view="front_flat",
        family="crease_bend",
    )
    _seed_proposal(
        session_factory,
        session_id="session-tear",
        proposal_id="proposal-tear",
        view="back_angled",
        family="tear_chip",
        severity=4,
    )
    assert client.post("/audit/physical-defects/events", json=_created_event(
        suffix="crease",
        observation_id="observation-crease",
        session_id="session-crease",
        proposal_id="proposal-crease",
        defect_id="defect-crease",
        label="Crease 1",
        family="crease_bend",
    )).status_code == 200
    assert client.post("/audit/physical-defects/events", json=_created_event(
        suffix="tear",
        observation_id="observation-tear",
        session_id="session-tear",
        proposal_id="proposal-tear",
        defect_id="defect-tear",
        label="Tear 1",
        family="tear_chip",
    )).status_code == 200

    merge = {
        "event_id": "event-cross-family",
        "client_event_id": "client-cross-family",
        "physical_comic_id": "comic-1",
        "event_type": "instances_merged",
        "actor_id": "reviewer-1",
        "created_at_client": "2026-09-04T12:15:00Z",
        "link_method": "human",
        "membership_changes": [
            {
                "observation_id": "observation-crease",
                "before_physical_defect_id": "defect-crease",
                "after_physical_defect_id": "defect-crease",
                "after_state": "assigned",
            },
            {
                "observation_id": "observation-tear",
                "before_physical_defect_id": "defect-tear",
                "after_physical_defect_id": "defect-crease",
                "after_state": "assigned",
            },
        ],
        "before_instance_ids": ["defect-crease", "defect-tear"],
        "after_instance_ids": ["defect-crease"],
    }
    rejected = client.post("/audit/physical-defects/events", json=merge)
    assert rejected.status_code == 409
    assert "canonical-family" in rejected.json()["detail"]

    merge["canonical_family_resolutions"] = {"defect-crease": "tear_chip"}
    accepted = client.post("/audit/physical-defects/events", json=merge)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["graph"]["instances"][0]["canonical_family"] == "tear_chip"
    with session_factory() as db:
        event = db.query(PhysicalDefectLinkEvent).filter_by(event_id="event-cross-family").one()
        assert event.before_state["instances"]["defect-crease"]["canonical_family"] == "crease_bend"
        assert event.after_state["instances"]["defect-crease"]["canonical_family"] == "tear_chip"


def test_link_then_unlink_preserves_observation_identity(link_client):
    client, session_factory = link_client
    _seed_proposal(
        session_factory,
        session_id="session-front",
        proposal_id="proposal-front",
        view="front_flat",
        severity=2,
    )
    _seed_proposal(
        session_factory,
        session_id="session-back",
        proposal_id="proposal-back",
        view="back_flat",
        severity=4,
        source="rfdetr",
    )
    assert client.post("/audit/physical-defects/events", json=_created_event(
        suffix="front-singleton",
        observation_id="observation-front",
        session_id="session-front",
        proposal_id="proposal-front",
        defect_id="defect-1",
        label="Crease 1",
    )).status_code == 200
    review_event = {
        "event_id": "event-back-review",
        "client_event_id": "client-back-review",
        "physical_comic_id": "comic-1",
        "event_type": "link_marked_review",
        "actor_id": "reviewer-1",
        "created_at_client": "2026-09-04T12:20:00Z",
        "link_method": "human",
        "observation_definitions": [{
            "observation_id": "observation-back",
            "audit_session_id": "session-back",
            "proposal_id": "proposal-back",
        }],
        "membership_changes": [{
            "observation_id": "observation-back",
            "before_physical_defect_id": None,
            "after_physical_defect_id": None,
            "after_state": "needs_review",
        }],
        "before_instance_ids": [],
        "after_instance_ids": [],
    }
    assert client.post("/audit/physical-defects/events", json=review_event).status_code == 200

    link_event = {
        "event_id": "event-link",
        "client_event_id": "client-link",
        "physical_comic_id": "comic-1",
        "event_type": "observation_linked",
        "actor_id": "reviewer-1",
        "created_at_client": "2026-09-04T12:21:00Z",
        "link_method": "human",
        "membership_changes": [{
            "observation_id": "observation-back",
            "before_physical_defect_id": None,
            "after_physical_defect_id": "defect-1",
            "after_state": "assigned",
        }],
        "before_instance_ids": [],
        "after_instance_ids": ["defect-1"],
    }
    linked = client.post("/audit/physical-defects/events", json=link_event)
    assert linked.status_code == 200, linked.text
    assert linked.json()["graph"]["instances"][0]["book_severity"] == 4
    assert linked.json()["graph"]["needs_review"] == []

    unlink_event = {
        "event_id": "event-unlink",
        "client_event_id": "client-unlink",
        "physical_comic_id": "comic-1",
        "event_type": "observation_unlinked",
        "actor_id": "reviewer-1",
        "created_at_client": "2026-09-04T12:22:00Z",
        "link_method": "human",
        "instance_definitions": [{
            "physical_defect_id": "defect-2",
            "display_label": "Crease 2",
            "canonical_family": "crease_bend",
        }],
        "membership_changes": [{
            "observation_id": "observation-back",
            "before_physical_defect_id": "defect-1",
            "after_physical_defect_id": "defect-2",
            "after_state": "assigned",
        }],
        "before_instance_ids": ["defect-1"],
        "after_instance_ids": ["defect-2"],
    }
    unlinked = client.post("/audit/physical-defects/events", json=unlink_event)
    assert unlinked.status_code == 200, unlinked.text
    listed = client.get("/audit/physical-defects/comics/comic-1")
    assert listed.status_code == 200
    instances = {item["physical_defect_id"]: item for item in listed.json()["instances"]}
    assert set(instances) == {"defect-1", "defect-2"}
    assert instances["defect-2"]["observations"][0]["observation_id"] == "observation-back"
    history = client.get("/audit/physical-defects/comics/comic-1/events")
    assert history.status_code == 200
    assert [event["event_type"] for event in history.json()["events"]] == [
        "physical_defect_created",
        "link_marked_review",
        "observation_linked",
        "observation_unlinked",
    ]
    assert history.json()["events"][-1]["before_state"]["memberships"][
        "observation-back"
    ]["physical_defect_id"] == "defect-1"


def test_automatic_suggestion_stays_needs_review(link_client):
    client, session_factory = link_client
    _seed_proposal(
        session_factory,
        session_id="session-back",
        proposal_id="proposal-back",
        view="back_flat",
        source="rfdetr",
    )
    event = {
        "event_id": "event-review",
        "client_event_id": "client-review",
        "physical_comic_id": "comic-1",
        "event_type": "link_marked_review",
        "actor_id": "link-suggester",
        "created_at_client": "2026-09-04T12:20:00Z",
        "link_method": "automatic_suggestion",
        "policy_version": "suggestions_only.v1",
        "observation_definitions": [{
            "observation_id": "observation-back",
            "audit_session_id": "session-back",
            "proposal_id": "proposal-back",
        }],
        "membership_changes": [{
            "observation_id": "observation-back",
            "before_physical_defect_id": None,
            "after_physical_defect_id": None,
            "after_state": "needs_review",
        }],
        "before_instance_ids": [],
        "after_instance_ids": [],
    }
    response = client.post("/audit/physical-defects/events", json=event)
    assert response.status_code == 200, response.text
    graph = response.json()["graph"]
    assert graph["instances"] == []
    assert graph["needs_review"][0]["observation_id"] == "observation-back"
    assert graph["needs_review"][0]["physical_defect_id"] is None


def test_rejected_proposal_cannot_enter_graph(link_client):
    client, session_factory = link_client
    _seed_proposal(
        session_factory,
        session_id="session-rejected",
        proposal_id="proposal-rejected",
        view="centerfold",
        family="detached_cover",
        status="rejected",
    )
    response = client.post("/audit/physical-defects/events", json=_created_event(
        suffix="rejected",
        observation_id="observation-rejected",
        session_id="session-rejected",
        proposal_id="proposal-rejected",
        defect_id="defect-rejected",
        label="Detached Cover 1",
        family="detached_cover",
    ))
    assert response.status_code == 409
    assert "only accepted" in response.json()["detail"]


def test_event_schema_rejects_confirmed_automatic_link():
    event = _created_event(
        suffix="automatic",
        observation_id="observation-automatic",
        session_id="session-automatic",
        proposal_id="proposal-automatic",
        defect_id="defect-automatic",
        label="Crease 1",
    )
    event["link_method"] = "automatic_suggestion"
    with pytest.raises(ValidationError, match="automatic suggestions"):
        PhysicalDefectLinkEventCreate(**event)


@pytest.mark.parametrize("binding", ["mismatch", "dangling", "other_owner"])
def test_new_observation_requires_owned_persisted_submission(link_client, binding):
    client, session_factory = link_client
    _seed_proposal(session_factory, session_id="s", proposal_id="p", view="front_flat")
    with session_factory() as db:
        session = db.query(AuditSession).filter_by(audit_session_id="s").one()
        if binding == "mismatch":
            session.submission_id = "different-submission"
        elif binding == "dangling":
            # Deliberately model an orphaned legacy binding without involving
            # unrelated capture-asset relationships in this synthetic fixture.
            db.execute(CaptureSubmission.__table__.delete().where(
                CaptureSubmission.id == "comic-1"
            ))
        else:
            db.get(CaptureSubmission, "comic-1").user_id = "different-user"
        db.commit()
    response = client.post("/audit/physical-defects/events", json=_created_event(
        suffix="identity", observation_id="o", session_id="s", proposal_id="p",
        defect_id="d", label="Crease 1",
    ))
    assert response.status_code in (404, 409), response.text
    with session_factory() as db:
        assert db.query(PhysicalDefectInstance).count() == 0
        assert db.query(PhysicalDefectObservation).count() == 0
        assert db.query(PhysicalDefectLinkEvent).count() == 0


def test_unbound_imported_audit_remains_reviewable_but_not_calibration_truth(link_client):
    client, session_factory = link_client
    _seed_proposal(session_factory, session_id="s", proposal_id="p", view="front_flat")
    with session_factory() as db:
        db.query(AuditSession).filter_by(audit_session_id="s").one().submission_id = None
        db.commit()
    event = _created_event(
        suffix="legacy", observation_id="o", session_id="s", proposal_id="p",
        defect_id="d", label="Crease 1",
    )
    event["physical_comic_id"] = "legacy-import-client-group"
    response = client.post("/audit/physical-defects/events", json=event)
    assert response.status_code == 200, response.text
    assert response.json()["graph"]["eligible_for_calibration"] is False
    assert response.json()["graph"]["instances"][0]["observations"][0]["proposal_id"] == "p"


def test_authenticated_attribution_preserves_retry_payload_and_legacy_claim(link_client):
    client, session_factory = link_client
    _seed_proposal(session_factory, session_id="s", proposal_id="p", view="front_flat")
    event = _created_event(
        suffix="actor", observation_id="o", session_id="s", proposal_id="p",
        defect_id="d", label="Crease 1",
    )
    event["actor_id"] = "someone-else"
    first = client.post("/audit/physical-defects/events", json=event)
    assert first.status_code == 200, first.text
    retry = client.post("/audit/physical-defects/events", json=event)
    assert retry.status_code == 200, retry.text
    assert retry.json()["idempotent"] is True
    assert retry.json()["server_event_id"] == first.json()["server_event_id"]
    assert first.json()["graph"]["eligible_for_calibration"] is False
    with session_factory() as db:
        record = db.query(PhysicalDefectLinkEvent).one()
        assert record.actor_id == "unit-user"
        assert record.request_payload["actor_id"] == "someone-else"
        # Historical rows keep their original claim; the separate authenticated
        # field must stay trustworthy without a migration or a history rewrite.
        record.actor_id = "legacy-client-claim"
        db.commit()
    history = client.get("/audit/physical-defects/comics/comic-1/events").json()
    assert history["eligible_for_calibration"] is False
    record = history["events"][0]
    assert record["actor_id"] == "legacy-client-claim"
    assert record["authenticated_user_id"] == "unit-user"
    assert record["client_actor_id"] == "someone-else"
    assert client.post("/audit/physical-defects/events", json=event).json()["idempotent"] is True
    altered = deepcopy(event)
    altered["actor_id"] = "yet-another-claim"
    assert client.post("/audit/physical-defects/events", json=altered).status_code == 409


def test_backdated_offline_event_history_replays_server_acceptance_order(link_client):
    client, session_factory = link_client
    _seed_proposal(session_factory, session_id="s", proposal_id="p", view="front_flat")
    created = _created_event(
        suffix="created", observation_id="o", session_id="s", proposal_id="p",
        defect_id="d", label="Crease 1",
    )
    created["created_at_client"] = "2099-01-01T00:00:00Z"
    assert client.post("/audit/physical-defects/events", json=created).status_code == 200
    review = {
        "event_id": "review", "client_event_id": "review-client",
        "physical_comic_id": "comic-1", "event_type": "link_marked_review",
        "actor_id": "reviewer", "created_at_client": "2000-01-01T00:00:00Z",
        "membership_changes": [{
            "observation_id": "o", "before_physical_defect_id": "d",
            "after_physical_defect_id": None, "after_state": "needs_review",
        }],
        "before_instance_ids": ["d"], "after_instance_ids": [],
    }
    result = client.post("/audit/physical-defects/events", json=review)
    assert result.status_code == 200, result.text
    history = client.get("/audit/physical-defects/comics/comic-1/events").json()["events"]
    assert [row["event_id"] for row in history] == ["event-created", "review"]
    memberships = {}
    for record in history:
        for observation_id, before in record["before_state"]["memberships"].items():
            assert memberships[observation_id] == before
        memberships.update(record["after_state"]["memberships"])
    assert memberships["o"]["membership_state"] == "needs_review"
    assert memberships["o"]["physical_defect_id"] is None
    assert result.json()["graph"]["needs_review"][0]["observation_id"] == "o"

    # Database timestamp precision/clock ties cannot be sold as a causal
    # sequence. Verify deterministic listing plus an explicit consumer warning.
    with session_factory() as db:
        rows = db.query(PhysicalDefectLinkEvent).all()
        timestamp = rows[0].created_at_server
        for row in rows:
            row.created_at_server = timestamp
        expected_order = [row.event_id for row in sorted(rows, key=lambda row: row.id)]
        db.commit()
    tied = client.get("/audit/physical-defects/comics/comic-1/events").json()
    assert tied["event_order"] == "server_timestamp_then_id"
    assert tied["causal_order_guaranteed"] is False
    assert [row["event_id"] for row in tied["events"]] == expected_order


def test_rejected_duplicate_is_preserved_when_graph_admission_fails(link_client):
    client, session_factory = link_client
    _seed_proposal(session_factory, session_id="s", proposal_id="p", view="front_flat")
    with session_factory() as db:
        db.add(AuditProposal(
            audit_session_id="s", proposal_id="duplicate", user_id="unit-user",
            family="crease_bend", status="rejected", source="rfdetr",
            bbox=[10, 20, 30, 40], rejection_reason="rejected_duplicate",
            duplicate_resolution="linked", canonical_duplicate_audit_session_id="s",
            canonical_duplicate_proposal_id="p",
        ))
        db.commit()
    response = client.post("/audit/physical-defects/events", json=_created_event(
        suffix="duplicate", observation_id="o", session_id="s", proposal_id="duplicate",
        defect_id="d", label="Crease 1",
    ))
    assert response.status_code == 409, response.text
    with session_factory() as db:
        proposal = db.query(AuditProposal).filter_by(proposal_id="duplicate").one()
        assert proposal.rejection_reason == "rejected_duplicate"
        assert proposal.canonical_duplicate_proposal_id == "p"
        assert proposal.duplicate_resolution == "linked"
        assert proposal.bbox == [10, 20, 30, 40]
        assert db.query(PhysicalDefectLinkEvent).count() == 0


@pytest.mark.parametrize("identity", [{}, {"sub": " "}, {"sub": "unknown"}])
def test_missing_authenticated_identity_fails_closed(link_client, identity):
    client, _ = link_client
    app.dependency_overrides[get_current_user] = lambda: identity
    response = client.get("/audit/physical-defects/comics/comic-1")
    assert response.status_code == 401
