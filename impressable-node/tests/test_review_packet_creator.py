"""
Tests for Issue #39 — Scaffold Review Packet Creation Flow.

Validates:
1. create_review_packet returns a dict with all required top-level sections.
2. review_packet_identity: new UUID, job_id, timestamps set.
3. subject: type=family_result, subject_id=family_result_id, family_bucket.
4. machine_result_refs: preserves machine family_result_id.
5. evidence_bundle: inherits source_image_ids, crop_ids, challenge/severity artifacts.
6. review_trigger: reason_codes and priority.
7. review_workflow: status=required_unassigned at creation.
8. review_resolution: empty (resolution_status=None) at creation.
9. canonicalization: empty (canonical_source=machine_result) at creation.
10. Priority drivers:
    - unstable_localization → high
    - image_quality_flag reason code → high
    - spine_defects/corner_edge_wear + major/severe severity → high
    - rare family → normal
    - force_priority override.
"""

from __future__ import annotations

import uuid

from app.harness.review.packet_creator import PacketCreationRequest, create_review_packet


# ---------------------------------------------------------------------------
# Minimal family result dict factory
# ---------------------------------------------------------------------------

def make_family_result(
    family_bucket: str = "spine_defects",
    job_id: str = "job-001",
    existence_status: str = "approved",
    localization_status: str = "localized",
    severity_label: str | None = "minor",
    severity_score: float | None = 3.0,
    source_image_id: str = "img-001",
    crop_ids: list[str] | None = None,
) -> dict:
    fr_id = str(uuid.uuid4())
    return {
        "result_identity": {
            "family_result_id": fr_id,
            "job_id": job_id,
        },
        "job_context": {
            "job_id": job_id,
            "job_state_at_emit": "family_analysis_in_progress",
            "source_image_id": source_image_id,
            "roi_artifact_id": None,
            "checkpoint_id": None,
        },
        "family_scope": {"family_bucket": family_bucket},
        "existence_outcome": {
            "existence_status": existence_status,
            "detector_status": "present",
            "challenger_status": "pass",
        },
        "localization": {
            "localization_status": localization_status,
            "normalized_box": [0.0, 0.3, 0.05, 0.7],
        },
        "challenge_outcome": {
            "challenge_final_state": "accepted_after_challenge",
            "challenge_reason_codes": [],
            "challenge_notes": "stub challenger note",
            "impostor_hypothesis": None,
        },
        "severity_outcome": {
            "severity_state": "confirmed" if severity_label else "not_run",
            "severity_label": severity_label,
            "severity_score_1_to_10": severity_score,
            "severity_detector_label": severity_label,
        },
        "evidence_refs": {
            "source_image_ids": [source_image_id],
            "crop_artifact_ids": crop_ids or ["crop-001"],
            "challenge_artifact_ids": ["chal-001"],
            "severity_artifact_ids": ["sev-001"] if severity_label else [],
        },
        "trust_review": {
            "trust_tier": "tier_a",
            "human_review_eligible": False,
            "review_required": False,
        },
    }


# ---------------------------------------------------------------------------
# 1. Required top-level sections
# ---------------------------------------------------------------------------

REQUIRED_SECTIONS = {
    "review_packet_identity", "job_context", "subject",
    "machine_result_refs", "evidence_bundle", "review_trigger",
    "review_workflow", "review_resolution", "canonicalization",
}


def test_packet_has_all_required_sections():
    fr = make_family_result()
    packet = create_review_packet({
        "family_result_dict": fr,
        "review_reason_codes": ["high_grade_impact"],
    })
    for key in REQUIRED_SECTIONS:
        assert key in packet, f"Missing section: {key!r}"


# ---------------------------------------------------------------------------
# 2. review_packet_identity
# ---------------------------------------------------------------------------

def test_packet_identity_has_uuid():
    fr = make_family_result()
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    pid = packet["review_packet_identity"]["review_packet_id"]
    # Should be a valid UUID string
    uuid.UUID(pid)  # raises ValueError if not UUID


def test_packet_identity_job_id_matches():
    fr = make_family_result(job_id="job-xyz")
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    assert packet["review_packet_identity"]["job_id"] == "job-xyz"


def test_packet_identity_has_timestamps():
    fr = make_family_result()
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    assert packet["review_packet_identity"]["created_at"] is not None
    assert packet["review_packet_identity"]["updated_at"] is not None


# ---------------------------------------------------------------------------
# 3. Subject
# ---------------------------------------------------------------------------

def test_subject_type_is_family_result():
    fr = make_family_result()
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    subj = packet["subject"]
    assert subj["subject_type"] == "family_result"


def test_subject_id_matches_family_result_id():
    fr = make_family_result()
    fr_id = fr["result_identity"]["family_result_id"]
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    assert packet["subject"]["subject_id"] == fr_id


def test_subject_family_bucket_matches():
    fr = make_family_result(family_bucket="corner_edge_wear")
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    assert packet["subject"]["family_bucket"] == "corner_edge_wear"


# ---------------------------------------------------------------------------
# 4. machine_result_refs: machine result preserved
# ---------------------------------------------------------------------------

def test_machine_result_refs_family_result_id():
    fr = make_family_result()
    fr_id = fr["result_identity"]["family_result_id"]
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    assert packet["machine_result_refs"]["family_result_id"] == fr_id


# ---------------------------------------------------------------------------
# 5. Evidence bundle
# ---------------------------------------------------------------------------

def test_evidence_bundle_has_source_image_ids():
    fr = make_family_result(source_image_id="img-abc")
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    assert "img-abc" in packet["evidence_bundle"]["source_image_ids"]


def test_evidence_bundle_has_crop_ids():
    fr = make_family_result(crop_ids=["crop-x1", "crop-x2"])
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    craps = packet["evidence_bundle"]["tight_crop_artifact_ids"]
    assert "crop-x1" in craps
    assert "crop-x2" in craps


def test_evidence_bundle_has_severity_proposals_when_severity_run():
    fr = make_family_result(severity_label="moderate", severity_score=5.0)
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    proposals = packet["evidence_bundle"]["severity_proposals"]
    assert len(proposals) >= 1
    assert proposals[0]["severity_label"] == "moderate"


def test_evidence_bundle_severity_proposals_empty_when_not_run():
    fr = make_family_result(severity_label=None, severity_score=None)
    fr["severity_outcome"]["severity_state"] = "not_run"
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    assert packet["evidence_bundle"]["severity_proposals"] == []


def test_evidence_bundle_reason_codes_propagated():
    fr = make_family_result()
    codes = ["detector_challenger_disagreement", "high_grade_impact"]
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": codes})
    assert packet["evidence_bundle"]["review_trigger_reason_codes"] == codes


def test_evidence_bundle_challenger_notes():
    fr = make_family_result()
    fr["challenge_outcome"]["challenge_notes"] = "possible glare"
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    assert packet["evidence_bundle"]["challenger_notes"] == "possible glare"


def test_extra_crop_ids_added():
    fr = make_family_result()
    packet = create_review_packet({
        "family_result_dict": fr,
        "review_reason_codes": [],
        "extra_crop_ids": ["context-crop-001"],
    })
    assert "context-crop-001" in packet["evidence_bundle"]["tight_crop_artifact_ids"]


def test_overlay_artifact_ids_added():
    fr = make_family_result()
    packet = create_review_packet({
        "family_result_dict": fr,
        "review_reason_codes": [],
        "overlay_artifact_ids": ["overlay-001"],
    })
    assert "overlay-001" in packet["evidence_bundle"]["overlay_artifact_ids"]


# ---------------------------------------------------------------------------
# 6. Review trigger
# ---------------------------------------------------------------------------

def test_review_trigger_reason_codes():
    fr = make_family_result()
    codes = ["rare_family"]
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": codes})
    assert packet["review_trigger"]["trigger_reason_codes"] == codes


# ---------------------------------------------------------------------------
# 7. Review workflow: required_unassigned at creation
# ---------------------------------------------------------------------------

def test_review_workflow_status_required_unassigned():
    fr = make_family_result()
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    assert packet["review_workflow"]["review_status"] == "required_unassigned"
    assert packet["review_workflow"]["assigned_reviewer_id"] is None


# ---------------------------------------------------------------------------
# 8. Review resolution: empty at creation
# ---------------------------------------------------------------------------

def test_review_resolution_empty_at_creation():
    fr = make_family_result()
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    res = packet["review_resolution"]
    assert res["resolution_status"] is None
    assert res["reviewed_severity_label"] is None
    assert res["reviewed_notes"] is None


# ---------------------------------------------------------------------------
# 9. Canonicalization: machine_result at creation (before review completes)
# ---------------------------------------------------------------------------

def test_canonicalization_machine_result_at_creation():
    fr = make_family_result()
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    canon = packet["canonicalization"]
    assert canon["canonical_source"] == "machine_result"
    assert canon["canonical_family_result_id"] is None
    assert canon["canonicalized_at"] is None


# ---------------------------------------------------------------------------
# 10. Priority assignment
# ---------------------------------------------------------------------------

def test_priority_high_for_unstable_localization():
    fr = make_family_result(localization_status="unstable_localization")
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    assert packet["review_trigger"]["review_priority"] == "high"


def test_priority_high_for_image_quality_reason_code():
    fr = make_family_result()
    packet = create_review_packet({
        "family_result_dict": fr,
        "review_reason_codes": ["image_quality_flag"],
    })
    assert packet["review_trigger"]["review_priority"] == "high"


def test_priority_high_for_spine_major():
    fr = make_family_result(family_bucket="spine_defects", severity_label="major")
    packet = create_review_packet({
        "family_result_dict": fr,
        "review_reason_codes": ["high_grade_impact"],
    })
    assert packet["review_trigger"]["review_priority"] == "high"


def test_priority_high_for_corner_severe():
    fr = make_family_result(family_bucket="corner_edge_wear", severity_label="severe")
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    assert packet["review_trigger"]["review_priority"] == "high"


def test_priority_normal_for_spine_minor():
    """Spine minor severity → not high grade impact."""
    fr = make_family_result(family_bucket="spine_defects", severity_label="minor")
    packet = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    assert packet["review_trigger"]["review_priority"] == "normal"


def test_priority_normal_for_rare_family():
    fr = make_family_result(family_bucket="foxing_aging")
    packet = create_review_packet({
        "family_result_dict": fr,
        "review_reason_codes": ["rare_family"],
    })
    assert packet["review_trigger"]["review_priority"] == "normal"


def test_force_priority_override():
    fr = make_family_result(family_bucket="spine_defects", severity_label="severe")
    packet = create_review_packet({
        "family_result_dict": fr,
        "review_reason_codes": [],
        "force_priority": "normal",
    })
    assert packet["review_trigger"]["review_priority"] == "normal"


# ---------------------------------------------------------------------------
# 11. Unique packet IDs per call
# ---------------------------------------------------------------------------

def test_each_packet_has_unique_id():
    fr = make_family_result()
    p1 = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    p2 = create_review_packet({"family_result_dict": fr, "review_reason_codes": []})
    assert (
        p1["review_packet_identity"]["review_packet_id"] !=
        p2["review_packet_identity"]["review_packet_id"]
    )
