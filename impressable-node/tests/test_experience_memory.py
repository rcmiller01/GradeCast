from __future__ import annotations

import json
from datetime import datetime, timezone

from app.harness.experience_retriever import (
    ExperienceMemoryRetriever,
    memory_buckets_for_baseline_verdict,
)
from app.models.audit import AuditEventCreate
from app.services.experience_memory import (
    ExperienceMemoryPolicy,
    ExperienceMemoryStore,
    JudgeExperienceRecord,
    experience_record_from_audit_event,
    experience_record_from_export_candidate,
    record_audit_event_memory,
)


def _policy(path, *, retrieval_enabled=True) -> ExperienceMemoryPolicy:
    return ExperienceMemoryPolicy(
        policy_version="experience_memory.test",
        recording_enabled=True,
        retrieval_enabled=retrieval_enabled,
        shadow_judge_enabled=True,
        store_path=path,
        min_relevance=0.72,
        topk_success=1,
        topk_caution=1,
        topk_correction=1,
    )


def _audit_payload(**overrides) -> dict:
    payload = {
        "event_id": "event-1",
        "client_event_id": "client-event-1",
        "audit_session_id": "session-1",
        "view": "front_flat",
        "proposal_id": "proposal-1",
        "event_type": "proposal_accepted",
        "created_at_client": "2026-06-04T14:30:01.000Z",
        "reviewer_id": "reviewer-1",
        "online_state": "online",
        "source_models": {
            "detector": "rfdetr+yolo",
            "dino": "none",
            "vlm": "ollama:nemotron3:33b",
            "policy_version": "harness-policy-v1",
            "pipeline": "v4-harness-rfdetr",
        },
        "before": {
            "bbox": [10, 20, 80, 120],
            "family": "surface_wear",
            "status": "pending",
            "proposal_exists": True,
            "vlm_notes": "VLM thought this was surface rub.",
        },
        "after": {
            "bbox": [10, 20, 80, 120],
            "family": "surface_wear",
            "status": "accepted",
            "proposal_exists": True,
            "reviewer_note": "Confirmed physical surface rub.",
        },
        "page_color": "unknown",
        "display": {
            "action": "Proposal Accepted",
            "details": "Surface Wear accepted",
        },
        "sync_status": "queued",
    }
    payload.update(overrides)
    return payload


def test_record_audit_event_memory_writes_append_only_record(tmp_path):
    policy = _policy(tmp_path / "memory.jsonl")
    event = AuditEventCreate(**_audit_payload())

    record = record_audit_event_memory(
        event,
        storage_event_type="proposal_accepted",
        server_event_id="server-1",
        policy=policy,
    )

    assert record is not None
    assert record.human_action == "accepted"
    assert record.outcome_kind == "visual_positive"
    assert record.retrieval_tags == ["accepted_positive"]
    assert record.family_id == "surface_wear"
    assert record.eligible_for_retrieval is True
    stored = list(ExperienceMemoryStore(policy.store_path).iter_records())
    assert len(stored) == 1
    assert stored[0].source_server_event_id == "server-1"


def test_severity_session_memory_prefers_reviewer_note_over_generic_reason(tmp_path):
    policy = _policy(tmp_path / "memory.jsonl")
    severity_note = "\n".join(
        [
            "SEVERITY_SESSION_V1",
            "defect_present_y_n=y",
            "severity_1_to_5=5",
            "notes=staple detached",
            "severity_session_rank=54",
            "anchor_id=anchor_ea84486c00eedd9a",
        ]
    )
    event = AuditEventCreate(
        **_audit_payload(
            reason="Manual accept after severity review",
            after={
                "bbox": [10, 20, 80, 120],
                "family": "staple_issue",
                "status": "accepted",
                "proposal_exists": True,
                "reviewer_note": severity_note,
            },
        )
    )

    record = experience_record_from_audit_event(
        event,
        storage_event_type="proposal_accepted",
        server_event_id="server-1",
        policy=policy,
    )

    assert record is not None
    assert record.human_reason == severity_note


def test_save_book_auto_accept_memory_is_tagged_unverified_and_ineligible(tmp_path):
    policy = _policy(tmp_path / "memory.jsonl")
    event = AuditEventCreate(
        **_audit_payload(reason="Save Book accepts remaining visible defect entries")
    )

    record = record_audit_event_memory(
        event,
        storage_event_type="proposal_accepted",
        server_event_id="server-1",
        policy=policy,
    )

    assert record is not None
    assert record.human_verified is False
    assert record.eligible_for_retrieval is False
    assert record.eligible_for_training_export is False
    assert list(ExperienceMemoryStore(policy.store_path).iter_records()) == []


def test_unresolved_duplicate_event_memory_is_not_retrieval_or_training_truth(tmp_path):
    event = AuditEventCreate(
        **_audit_payload(
            event_type="proposal_rejected",
            reason="rejected_duplicate",
            after={
                "bbox": [10, 20, 80, 120],
                "family": "surface_wear",
                "status": "rejected",
                "proposal_exists": True,
                "rejection_reason": "rejected_duplicate",
                "duplicate_resolution": "needs_canonical",
            },
        )
    )

    record = experience_record_from_audit_event(
        event,
        storage_event_type="proposal_rejected",
        policy=_policy(tmp_path / "memory.jsonl"),
    )

    assert record is not None
    assert record.outcome_kind == "duplicate_or_overlap"
    assert record.eligible_for_retrieval is False
    assert record.eligible_for_training_export is False


def test_record_audit_event_memory_is_disabled_by_policy(tmp_path):
    policy = _policy(tmp_path / "memory.jsonl")
    policy.recording_enabled = False

    record = record_audit_event_memory(
        AuditEventCreate(**_audit_payload()),
        storage_event_type="proposal_accepted",
        policy=policy,
    )

    assert record is None
    assert not policy.store_path.exists()


def test_experience_store_append_if_new_is_idempotent(tmp_path):
    store = ExperienceMemoryStore(tmp_path / "memory.jsonl")
    record = JudgeExperienceRecord(
        record_id="rec-1",
        created_at=datetime.now(timezone.utc),
        job_id="job-1",
        image_id="image-1",
        view="front_flat",
        candidate_id="candidate-1",
        family_id="surface_wear",
        original_class="surface_wear",
        final_class="surface_wear",
        human_action="accepted",
        detector_source="rfdetr",
        model_version="model",
        harness_version="policy",
        eligible_for_retrieval=True,
        eligible_for_training_export=True,
    )

    assert store.append_if_new(record) is True
    assert store.append_if_new(record) is False
    assert len(list(store.iter_records())) == 1


def test_experience_store_hides_legacy_save_book_auto_accept_records(tmp_path):
    store = ExperienceMemoryStore(tmp_path / "memory.jsonl")
    contaminated = JudgeExperienceRecord(
        record_id="auto-accept",
        created_at=datetime.now(timezone.utc),
        job_id="job-1",
        image_id="image-1",
        view="front_flat",
        candidate_id="candidate-1",
        family_id="surface_wear",
        original_class="surface_wear",
        final_class="surface_wear",
        human_action="accepted",
        human_reason="Save Book accepts remaining visible defect entries",
        detector_source="rfdetr",
        model_version="model",
        harness_version="policy",
        eligible_for_retrieval=True,
        eligible_for_training_export=True,
    )
    clean = JudgeExperienceRecord(
        record_id="manual-accept",
        created_at=datetime.now(timezone.utc),
        job_id="job-1",
        image_id="image-1",
        view="front_flat",
        candidate_id="candidate-2",
        family_id="surface_wear",
        original_class="surface_wear",
        final_class="surface_wear",
        human_action="accepted",
        human_reason="Explicit manual accept.",
        detector_source="rfdetr",
        model_version="model",
        harness_version="policy",
        eligible_for_retrieval=True,
        eligible_for_training_export=True,
    )
    store.append(contaminated)
    store.append(clean)

    assert [record.record_id for record in store.iter_records()] == ["manual-accept"]
    assert [
        record.record_id
        for record in store.iter_records(include_save_book_auto_accept=True)
    ] == ["auto-accept", "manual-accept"]


def test_experience_record_from_audit_event_maps_relabel_and_bbox_delta(tmp_path):
    payload = _audit_payload(
        event_type="family_changed",
        before={
            "bbox": [10, 20, 80, 120],
            "family": "water_damage",
            "status": "pending",
            "proposal_exists": True,
        },
        after={
            "bbox": [12, 22, 84, 126],
            "family": "foxing",
            "status": "accepted",
            "proposal_exists": True,
        },
    )

    record = experience_record_from_audit_event(
        AuditEventCreate(**payload),
        storage_event_type="family_changed",
        policy=_policy(tmp_path / "memory.jsonl"),
    )

    assert record is not None
    assert record.human_action == "relabeled"
    assert record.outcome_kind == "class_correction"
    assert record.original_class == "water_damage"
    assert record.final_class == "foxing"
    assert record.bbox_edit_delta == {"dx": 2.0, "dy": 2.0, "dw": 4.0, "dh": 6.0}


def test_export_candidate_record_excludes_holdout_from_retrieval(tmp_path):
    row = {
        "candidate_id": "candidate-1",
        "book_key": "book-1",
        "audit_session_id": "session-1",
        "view": "front_flat",
        "image_uri": "/covers/front.jpg",
        "clean_reference_image_uri": "/covers/clean-front.jpg",
        "split_guard": "holdout",
        "training_targets": ["accepted_positive"],
        "source_models": {"detector": "rfdetr", "vlm": "judge", "policy_version": "p1"},
        "original": {
            "bbox": [1, 2, 30, 40],
            "family": "surface_wear",
            "status": "pending",
            "evidence": {"source": "rfdetr"},
        },
        "final": {
            "bbox": [1, 2, 30, 40],
            "family": "surface_wear",
            "status": "accepted",
            "reviewer_note": "Accepted rub.",
        },
    }

    record = experience_record_from_export_candidate(
        row,
        policy=_policy(tmp_path / "memory.jsonl"),
    )

    assert record is not None
    assert record.split_guard == "holdout"
    assert record.image_uri == "/covers/front.jpg"
    assert record.clean_reference_image_uri == "/covers/clean-front.jpg"
    assert record.outcome_kind == "visual_positive"
    assert record.eligible_for_retrieval is False


def test_duplicate_export_memory_stays_suppression_evidence_and_unresolved_is_ineligible(
    tmp_path,
):
    base = {
        "candidate_id": "duplicate-candidate",
        "audit_session_id": "session-1",
        "view": "front_flat",
        "source_models": {"detector": "rfdetr", "vlm": "judge"},
        "original": {
            "bbox": [1, 2, 30, 40],
            "family": "crease_bend",
            "status": "pending",
            "evidence": {"source": "rfdetr", "detector_confidence": 0.81},
        },
        "final": {
            "bbox": [1, 2, 30, 40],
            "family": "crease_bend",
            "status": "rejected",
            "rejection_reason": "rejected_duplicate",
            "duplicate_resolution": "linked",
            "canonical_duplicate_audit_session_id": "session-1",
            "canonical_duplicate_proposal_id": "canonical-1",
        },
    }
    policy = _policy(tmp_path / "memory.jsonl")

    linked = experience_record_from_export_candidate(
        {**base, "training_targets": ["rejected_duplicate"]},
        policy=policy,
    )
    unresolved = experience_record_from_export_candidate(
        {
            **base,
            "candidate_id": "unresolved-duplicate",
            "training_targets": ["duplicate_unresolved"],
        },
        policy=policy,
    )

    assert linked is not None
    assert linked.human_action == "rejected"
    assert linked.outcome_kind == "duplicate_or_overlap"
    assert linked.eligible_for_training_export is True
    assert unresolved is not None
    assert unresolved.outcome_kind == "duplicate_or_overlap"
    assert unresolved.eligible_for_retrieval is False
    assert unresolved.eligible_for_training_export is False


def test_retriever_caps_buckets_and_excludes_current_job_and_holdout(tmp_path):
    store = ExperienceMemoryStore(tmp_path / "memory.jsonl")
    policy = _policy(store.path)
    records = [
        ("success-1", "accepted", "other-job", "unknown"),
        ("success-2", "accepted", "other-job", "unknown"),
        ("caution-1", "deleted", "other-job", "unknown"),
        ("correction-1", "relabeled", "other-job", "unknown"),
        ("current-job", "accepted", "current-job", "unknown"),
        ("holdout", "accepted", "other-job", "holdout"),
    ]
    for record_id, action, job_id, split in records:
        store.append(
            JudgeExperienceRecord(
                record_id=record_id,
                job_id=job_id,
                image_id=f"{job_id}:front_flat",
                view="front_flat",
                candidate_id=record_id,
                family_id="surface_wear",
                original_class="surface_wear",
                final_class="surface_wear",
                human_action=action,
                human_reason=(
                    "Deleted printed glare false positive."
                    if action == "deleted"
                    else f"{action} reason"
                ),
                detector_source="rfdetr",
                model_version="model",
                harness_version="policy",
                split_guard=split,
                eligible_for_retrieval=True,
                eligible_for_training_export=True,
            )
        )

    retrieved = ExperienceMemoryRetriever(store, policy).retrieve(
        family_id="surface_wear",
        candidate_class="surface_wear",
        job_id="current-job",
    )

    assert retrieved.counts() == {"success": 1, "caution": 1, "correction": 1}
    dumped = json.dumps(
        [example.model_dump(mode="json") for example in retrieved.success_examples]
    )
    assert "current-job" not in dumped
    assert "holdout" not in dumped


def test_retriever_returns_empty_when_disabled(tmp_path):
    store = ExperienceMemoryStore(tmp_path / "memory.jsonl")
    store.append(
        JudgeExperienceRecord(
            record_id="rec-1",
            job_id="other-job",
            image_id="image-1",
            view="front_flat",
            candidate_id="candidate-1",
            family_id="surface_wear",
            original_class="surface_wear",
            final_class="surface_wear",
            human_action="accepted",
            human_reason="Accepted surface rub.",
            detector_source="rfdetr",
            model_version="model",
            harness_version="policy",
            eligible_for_retrieval=True,
            eligible_for_training_export=True,
        )
    )

    retrieved = ExperienceMemoryRetriever(store, _policy(store.path, retrieval_enabled=False)).retrieve(
        family_id="surface_wear",
        candidate_class="surface_wear",
        job_id="current-job",
    )

    assert retrieved.has_examples() is False
    assert retrieved.counts() == {"success": 0, "caution": 0, "correction": 0}


def test_retriever_returns_empty_for_no_relevant_examples(tmp_path):
    store = ExperienceMemoryStore(tmp_path / "memory.jsonl")
    store.append(
        JudgeExperienceRecord(
            record_id="rec-1",
            job_id="other-job",
            image_id="image-1",
            view="front_flat",
            candidate_id="candidate-1",
            family_id="stain_discoloration",
            original_class="stain",
            final_class="stain",
            human_action="accepted",
            human_reason="Accepted stain.",
            detector_source="rfdetr",
            model_version="model",
            harness_version="policy",
            eligible_for_retrieval=True,
            eligible_for_training_export=True,
        )
    )

    retrieved = ExperienceMemoryRetriever(store, _policy(store.path)).retrieve(
        family_id="surface_wear",
        candidate_class="surface_wear",
        job_id="current-job",
    )

    assert retrieved.has_examples() is False


def test_retriever_returns_rejected_impostor_as_caution_example(tmp_path):
    store = ExperienceMemoryStore(tmp_path / "memory.jsonl")
    store.append(
        JudgeExperienceRecord(
            record_id="rec-caution",
            job_id="other-job",
            image_id="image-1",
            view="front_flat",
            candidate_id="candidate-1",
            family_id="stain_discoloration",
            original_class="stain",
            final_class=None,
            human_action="deleted",
            human_reason="Deleted printed halftone texture.",
            vlm_impostor_hypothesis="printed_texture",
            detector_source="rfdetr",
            model_version="model",
            harness_version="policy",
            eligible_for_retrieval=True,
            eligible_for_training_export=True,
        )
    )

    retrieved = ExperienceMemoryRetriever(store, _policy(store.path)).retrieve(
        family_id="stain_discoloration",
        candidate_class="stain",
        job_id="current-job",
    )

    assert retrieved.counts() == {"success": 0, "caution": 1, "correction": 0}
    caution = retrieved.caution_examples[0]
    assert caution.record_id == "rec-caution"
    assert caution.human_action == "deleted"
    assert caution.outcome_kind == "visual_false_positive"
    assert caution.outcome_summary == "Deleted printed halftone texture."


def test_retriever_does_not_treat_ambiguous_delete_as_caution(tmp_path):
    store = ExperienceMemoryStore(tmp_path / "memory.jsonl")
    store.append(
        JudgeExperienceRecord(
            record_id="ambiguous-corner-delete",
            job_id="other-job",
            image_id="image-1",
            view="front_flat",
            candidate_id="candidate-1",
            family_id="corner_wear",
            original_class="corner_wear",
            final_class=None,
            human_action="deleted",
            human_reason="Deleted extra box.",
            detector_source="rfdetr",
            model_version="model",
            harness_version="policy",
            eligible_for_retrieval=True,
            eligible_for_training_export=True,
        )
    )

    retrieved = ExperienceMemoryRetriever(store, _policy(store.path)).retrieve(
        family_id="corner_edge_wear",
        candidate_class="corner_wear",
        job_id="current-job",
    )

    assert retrieved.counts() == {"success": 0, "caution": 0, "correction": 0}


def test_retriever_excludes_duplicate_delete_from_visual_caution(tmp_path):
    store = ExperienceMemoryStore(tmp_path / "memory.jsonl")
    store.append(
        JudgeExperienceRecord(
            record_id="duplicate-corner-delete",
            job_id="other-job",
            image_id="image-1",
            view="front_flat",
            candidate_id="candidate-1",
            family_id="corner_wear",
            original_class="corner_wear",
            final_class=None,
            human_action="deleted",
            human_reason="Duplicate overlap already covered by another corner box.",
            detector_source="rfdetr",
            model_version="model",
            harness_version="policy",
            eligible_for_retrieval=True,
            eligible_for_training_export=True,
        )
    )

    retrieved = ExperienceMemoryRetriever(store, _policy(store.path)).retrieve(
        family_id="corner_edge_wear",
        candidate_class="corner_wear",
        job_id="current-job",
    )

    assert retrieved.counts() == {"success": 0, "caution": 0, "correction": 0}


def test_retriever_filters_buckets_for_baseline_intent(tmp_path):
    store = ExperienceMemoryStore(tmp_path / "memory.jsonl")
    for record_id, action, reason in [
        ("success", "accepted", "Accepted clear surface rub."),
        ("caution", "deleted", "Deleted printed glare false positive."),
        ("correction", "resized", "Corrected box around the rub."),
    ]:
        store.append(
            JudgeExperienceRecord(
                record_id=record_id,
                job_id="other-job",
                image_id="image-1",
                view="front_flat",
                candidate_id=record_id,
                family_id="surface_wear",
                original_class="surface_wear",
                final_class="surface_wear" if action != "deleted" else None,
                human_action=action,
                human_reason=reason,
                detector_source="rfdetr",
                model_version="model",
                harness_version="policy",
                eligible_for_retrieval=True,
                eligible_for_training_export=True,
            )
        )
    retriever = ExperienceMemoryRetriever(store, _policy(store.path))

    confirm_challenge = retriever.retrieve(
        family_id="surface_wear",
        candidate_class="surface_wear",
        job_id="current-job",
        allowed_buckets=memory_buckets_for_baseline_verdict("confirm"),
    )
    reject_rescue = retriever.retrieve(
        family_id="surface_wear",
        candidate_class="surface_wear",
        job_id="current-job",
        allowed_buckets=memory_buckets_for_baseline_verdict("reject"),
    )

    assert confirm_challenge.counts() == {"success": 0, "caution": 1, "correction": 1}
    assert reject_rescue.counts() == {"success": 1, "caution": 0, "correction": 1}


def test_retriever_matches_class_keyed_records_to_family_bucket_queries(tmp_path):
    store = ExperienceMemoryStore(tmp_path / "memory.jsonl")
    store.append(
        JudgeExperienceRecord(
            record_id="water-class-keyed",
            job_id="other-job",
            image_id="image-1",
            view="front_flat",
            candidate_id="candidate-1",
            family_id="water_damage",
            original_class="water_damage",
            final_class="water_damage",
            human_action="accepted",
            human_reason="Accepted visible tide line.",
            detector_source="rfdetr",
            model_version="model",
            harness_version="policy",
            eligible_for_retrieval=True,
            eligible_for_training_export=True,
        )
    )

    retrieved = ExperienceMemoryRetriever(store, _policy(store.path)).retrieve(
        family_id="stain_discoloration",
        candidate_class="water_damage",
        job_id="current-job",
    )

    assert retrieved.counts() == {"success": 1, "caution": 0, "correction": 0}
    assert retrieved.success_examples[0].record_id == "water-class-keyed"


def test_retriever_prefers_exact_class_over_same_bucket_sibling(tmp_path):
    store = ExperienceMemoryStore(tmp_path / "memory.jsonl")
    for record_id, family_id, class_name in [
        ("sibling-staple", "staple_issue", "staple_issue"),
        ("exact-tape", "tape", "tape"),
    ]:
        store.append(
            JudgeExperienceRecord(
                record_id=record_id,
                job_id="other-job",
                image_id="image-1",
                view="front_flat",
                candidate_id=record_id,
                family_id=family_id,
                original_class=class_name,
                final_class=class_name,
                human_action="accepted",
                human_reason=f"Accepted {class_name}.",
                detector_source="rfdetr",
                model_version="model",
                harness_version="policy",
                eligible_for_retrieval=True,
                eligible_for_training_export=True,
            )
        )

    retrieved = ExperienceMemoryRetriever(store, _policy(store.path)).retrieve(
        family_id="tape_restoration",
        candidate_class="tape",
        job_id="current-job",
    )

    assert [example.record_id for example in retrieved.success_examples] == ["exact-tape"]


def test_retriever_is_deterministic_for_same_index_and_query(tmp_path):
    store = ExperienceMemoryStore(tmp_path / "memory.jsonl")
    for record_id in ["rec-b", "rec-a", "rec-c"]:
        store.append(
            JudgeExperienceRecord(
                record_id=record_id,
                created_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
                job_id="other-job",
                image_id="image-1",
                view="front_flat",
                candidate_id=record_id,
                family_id="surface_wear",
                original_class="surface_wear",
                final_class="surface_wear",
                human_action="accepted",
                human_reason="Accepted surface rub.",
                detector_source="rfdetr",
                model_version="model",
                harness_version="policy",
                eligible_for_retrieval=True,
                eligible_for_training_export=True,
            )
        )
    policy = _policy(store.path)
    policy.topk_success = 3
    retriever = ExperienceMemoryRetriever(store, policy)

    first = retriever.retrieve(
        family_id="surface_wear",
        candidate_class="surface_wear",
        job_id="current-job",
    )
    second = retriever.retrieve(
        family_id="surface_wear",
        candidate_class="surface_wear",
        job_id="current-job",
    )

    assert [ex.record_id for ex in first.success_examples] == ["rec-a", "rec-b", "rec-c"]
    assert first.counts() == second.counts()
    assert [ex.model_dump(mode="json") for ex in first.success_examples] == [
        ex.model_dump(mode="json") for ex in second.success_examples
    ]
