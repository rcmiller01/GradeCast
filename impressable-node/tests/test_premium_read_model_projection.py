from __future__ import annotations

from app.core.premium_read_model import project_premium_payload
from app.models.premium import (
    ComicIssueIdentity,
    CoverIdentityEvidence,
    DefectEvidence,
    GeometryMetrics,
    IdentityMatchVerdict,
    IdentitySource,
    PremiumGradeResult,
    PressingAnalysis,
    SeverityLevel,
    ViewEvidence,
    ViewSlot,
)
from app.services.harness_pipeline import aggregate_auto_accept_summary


def _premium_result() -> PremiumGradeResult:
    defect = DefectEvidence(
        id="d1",
        defect_type="spine_stress",
        class_id=0,
        view=ViewSlot.FRONT_FLAT,
        bbox=[10.0, 10.0, 20.0, 20.0],
        confidence=0.9,
        severity=SeverityLevel.MINOR,
        geometry=GeometryMetrics(area_pct=0.2),
        consensus_sources=["yolo", "vlm"],
        consensus_count=2,
        consensus_group_id="front_flat:spine_stress:abc123",
        proposal_sources=["rfdetr:spine_tick_v4", "yolo"],
        proposal_source_count=2,
        fused_group_size=2,
        geometry_snap_applied=True,
        geometry_snap_source="sam_box_prompt",
        geometry_snap_original_bbox=[9.0, 9.0, 24.0, 24.0],
        geometry_snap_reason="mask bounds",
        audit_auto_accept=True,
        auto_accept_policy_version="audit_20_pairs_2026_06_09_v1",
        auto_accept_reason="meets_seed_precision_floor",
        auto_accept_accept_rate=0.733,
        auto_accept_labeled_samples=75,
        auto_accept_min_confidence=0.7,
        detection_source="fused",
    )
    return PremiumGradeResult(
        comic_id="comic-1",
        current_grade="8.5",
        potential_grade="9.0",
        grade_confidence=0.9,
        views=[ViewEvidence(view=ViewSlot.FRONT_FLAT, image_width=1000, image_height=1400, defects=[defect])],
        defects=[defect],
        pressing=PressingAnalysis(),
    )


def test_project_premium_result_to_workspace_shape():
    projected = project_premium_payload(_premium_result())
    assert "metadata" in projected
    assert "accepted_defects" in projected
    assert "grade_report" in projected
    assert "defects" not in projected
    assert "provenance" in projected
    item = projected["accepted_defects"]["items"][0]
    assert item["consensus_group_id"] == "front_flat:spine_stress:abc123"
    assert item["proposal_sources"] == ["rfdetr:spine_tick_v4", "yolo"]
    assert item["proposal_source_count"] == 2
    assert item["fused_group_size"] == 2
    assert item["geometry_snap_applied"] is True
    assert item["geometry_snap_source"] == "sam_box_prompt"
    assert item["geometry_snap_original_bbox"] == [9.0, 9.0, 24.0, 24.0]
    assert item["geometry_snap_reason"] == "mask bounds"
    assert item["audit_auto_accept"] is True
    assert item["auto_accept_policy_version"] == "audit_20_pairs_2026_06_09_v1"
    assert item["auto_accept_reason"] == "meets_seed_precision_floor"
    assert item["auto_accept_accept_rate"] == 0.733
    assert item["auto_accept_labeled_samples"] == 75
    assert item["auto_accept_min_confidence"] == 0.7


def test_project_persisted_premium_dict_to_workspace_shape():
    projected = project_premium_payload(_premium_result().model_dump())
    assert projected["metadata"]["comic_id"] == "comic-1"
    assert projected["accepted_defects"]["total_count"] == 1
    assert projected["provenance"]["pipeline_run_id"] == "comic-1"
    assert "auto_accept_summary" not in projected


def test_auto_accept_summary_aggregates_by_family_and_projects_additively():
    summary = aggregate_auto_accept_summary(
        [
            {
                "auto_accept_evaluated": True,
                "auto_accept_evaluation_family": "tear_chip",
                "audit_auto_accept": True,
            },
            {
                "auto_accept_evaluated": True,
                "auto_accept_evaluation_family": "tear_chip",
                "auto_accept_evaluation_reason": "confidence_below_calibrated_floor",
            },
            {
                "auto_accept_evaluated": True,
                "auto_accept_evaluation_family": "water_damage",
                "auto_accept_evaluation_reason": "family_not_auto_accept_enabled",
            },
        ],
        policy_version="unit-v3",
    )
    result = _premium_result().model_copy(update={"auto_accept_summary": summary})

    projected = project_premium_payload(result)

    assert summary["evaluated"] == 3
    assert summary["accepted"] == 1
    assert summary["families"]["tear_chip"]["rejected_by_reason"] == {
        "confidence_below_calibrated_floor": 1
    }
    assert projected["auto_accept_summary"] == summary


def test_project_stub_worker_payload_to_workspace_shape():
    projected = project_premium_payload(
        {
            "job_id": "job-1",
            "pipeline_version": "premium_v1",
            "current_grade": 8.0,
            "potential_grade": 8.5,
            "grade_confidence": 0.88,
            "vlm_assessment": {"page_quality": "OW"},
            "pressing_analysis": {"recommendation": "possible", "grade_lift_estimate": 0.5},
            "defects": [
                {
                    "id": "stub-1",
                    "defect_type": "writing_marking",
                    "view": "front_cover",
                    "bbox": [0.1, 0.1, 0.2, 0.2],
                    "confidence": 0.7,
                    "severity": "moderate",
                    "source": "mask2former_vlm",
                    "consensus_group_id": "front_flat:writing_marking:def456",
                    "proposal_sources": ["qwen:235b", "rfdetr:writing_marking"],
                    "proposal_source_count": 2,
                    "fused_group_size": 2,
                    "geometry_snap_applied": True,
                    "geometry_snap_source": "sam_box_prompt",
                    "geometry_snap_original_bbox": [0.0, 0.0, 0.1, 0.1],
                    "geometry_snap_reason": "mask bounds",
                    "audit_auto_accept": True,
                    "auto_accept_policy_version": "audit_20_pairs_2026_06_09_v1",
                    "auto_accept_reason": "meets_seed_precision_floor",
                    "auto_accept_accept_rate": 0.647,
                    "auto_accept_labeled_samples": 51,
                    "auto_accept_min_confidence": 0.62,
                }
            ],
        }
    )
    assert projected["metadata"]["comic_id"] == "job-1"
    assert projected["accepted_defects"]["total_count"] == 1
    assert isinstance(projected["grade_report"]["current_grade"], str)


def test_project_stub_worker_payload_preserves_pending_audit_lock():
    projected = project_premium_payload(
        {
            "job_id": "job-pending-audit",
            "current_grade": "8.0",
            "potential_grade": "8.5",
            "grade_confidence": 0.88,
            "grading_status": "pending_audit",
            "pipeline_action": "grading",
            "defects": [],
        }
    )

    report = projected["grade_report"]
    assert report["grading_status"] == "pending_audit"
    assert report["audit_lock_required"] is True
    assert report["current_grade"] is None
    assert report["potential_grade"] is None


def test_project_stub_worker_payload_carries_metadata_edits_ledger():
    projected = project_premium_payload(
        {
            "job_id": "job-2",
            "pipeline_version": "premium_v1",
            "current_grade": 8.0,
            "potential_grade": 8.5,
            "grade_confidence": 0.88,
            "metadata_edits": [
                {
                    "field": "identity.series_name",
                    "original_value": "Actoin Comics",
                    "original_source": "cover_ocr",
                    "new_value": "Action Comics",
                    "edited_by": "user",
                    "edited_at": "2026-07-09T12:00:00+00:00",
                }
            ],
            "defects": [],
        }
    )
    assert projected["metadata"]["metadata_edits"][0]["field"] == "identity.series_name"
    assert projected["metadata"]["metadata_edits"][0]["original_value"] == "Actoin Comics"
    assert projected["metadata"]["metadata_edits"][0]["new_value"] == "Action Comics"


def test_project_premium_result_carries_identity_audit_fields():
    result = _premium_result()
    result.cover_identity_evidence = CoverIdentityEvidence(
        series_title="Amazing Spider-Man",
        issue_number="300",
        publisher="Marvel Comics",
        mode_used="title_band",
    )
    result.identity_match_verdict = IdentityMatchVerdict(
        verdict="same_issue",
        confidence=0.92,
        matched_elements=["logo_trade_dress", "cover_art", "issue_number"],
        mismatch_reasons=[],
        model="qwen/qwen3-vl-8b",
        latency_ms=1983.4,
    )

    projected = project_premium_payload(result)

    evidence = projected["metadata"]["cover_identity_evidence"]
    assert evidence["series_title"] == "Amazing Spider-Man"
    assert evidence["issue_number"] == "300"
    verdict = projected["metadata"]["identity_match_verdict"]
    assert verdict["verdict"] == "same_issue"
    assert verdict["confidence"] == 0.92
    assert verdict["matched_elements"] == ["logo_trade_dress", "cover_art", "issue_number"]
    assert verdict["mismatch_reasons"] == []


def test_project_premium_result_carries_additive_cover_ocr_packet():
    result = _premium_result()
    result.cover_identity_evidence = CoverIdentityEvidence(
        series_title="Batman",
        issue_number="608",
        field_provenance={
            "series_title": "ocr_exact",
            "issue_number": "ocr_normalized",
        },
        ocr_engine=(
            "rapidocr/3.9.2+onnxruntime/1.27.0;models_sha256=" + "a" * 64
        ),
        ocr_regions=[
            {
                "text": "BATMAN",
                "normalized_bbox": [0.1, 0.1, 0.5, 0.1],
                "confidence": 0.98,
                "region_type": "title",
                "source_pass": "title_band",
            }
        ],
        ocr_latency_ms=211.3,
        barcode={
            "symbology": "EAN13",
            "digits": "1234567890123",
            "source_crop": "bottom_band",
        },
    )

    projected = project_premium_payload(result)

    evidence = projected["metadata"]["cover_identity_evidence"]
    assert evidence["field_provenance"]["series_title"] == "ocr_exact"
    assert evidence["ocr_regions"][0]["source_pass"] == "title_band"
    assert evidence["ocr_latency_ms"] == 211.3
    assert evidence["barcode"]["digits"] == "1234567890123"


def test_project_stub_worker_payload_carries_identity_audit_fields():
    projected = project_premium_payload(
        {
            "job_id": "job-3",
            "pipeline_version": "premium_v1",
            "current_grade": 8.0,
            "potential_grade": 8.5,
            "grade_confidence": 0.88,
            "cover_identity_evidence": {
                "series_title": "Batman",
                "issue_number": "608",
                "mode_used": "title_band",
            },
            "identity_match_verdict": {
                "verdict": "different_issue",
                "confidence": 1.0,
                "matched_elements": [],
                "mismatch_reasons": ["cover art does not match"],
                "model": "qwen/qwen3-vl-8b",
                "latency_ms": 2582.7,
            },
            "defects": [],
        }
    )
    assert projected["metadata"]["cover_identity_evidence"]["series_title"] == "Batman"
    assert projected["metadata"]["identity_match_verdict"]["verdict"] == "different_issue"
    assert projected["metadata"]["identity_match_verdict"]["mismatch_reasons"] == [
        "cover art does not match"
    ]


def test_project_premium_result_identity_audit_fields_default_none():
    """Flag off / stages never ran: both fields must project as None."""
    projected = project_premium_payload(_premium_result())
    assert projected["metadata"]["cover_identity_evidence"] is None
    assert projected["metadata"]["identity_match_verdict"] is None
    assert projected["metadata"]["identity"] is None


def test_project_premium_result_carries_identity_object():
    """job status / import-ready-results must surface the full ComicIssueIdentity,
    not just the flattened title/issue_number/publisher/year strings."""
    result = _premium_result()
    result.identity = ComicIssueIdentity(
        series_name="Action Comics",
        issue_number="1",
        publisher="DC Comics",
        year=1938,
        source=IdentitySource.LABEL_OCR,
        verification_state="gcd_confirmed",
        gcd_issue_id=123,
        gcd_series_id=456,
    )

    projected = project_premium_payload(result)

    identity = projected["metadata"]["identity"]
    assert identity["series_name"] == "Action Comics"
    assert identity["issue_number"] == "1"
    assert identity["publisher"] == "DC Comics"
    assert identity["year"] == 1938
    assert identity["source"] == "label_ocr"
    assert identity["verification_state"] == "gcd_confirmed"
    assert identity["gcd_issue_id"] == 123
    assert identity["gcd_series_id"] == 456
    # Flattened fields stay populated too — additive, not a replacement.
    assert projected["metadata"]["title"] == "Action Comics"
    assert projected["metadata"]["issue_number"] == "1"


def test_project_stub_worker_payload_carries_identity_object():
    projected = project_premium_payload(
        {
            "job_id": "job-4",
            "pipeline_version": "premium_v1",
            "current_grade": 8.0,
            "potential_grade": 8.5,
            "grade_confidence": 0.88,
            "identity": {
                "series_name": "Detective Comics",
                "issue_number": "27",
                "publisher": "DC Comics",
                "year": 1939,
                "source": "cover_ocr",
            },
            "defects": [],
        }
    )
    identity = projected["metadata"]["identity"]
    assert identity["series_name"] == "Detective Comics"
    assert identity["issue_number"] == "27"
    assert identity["source"] == "cover_ocr"


def test_project_payload_with_structured_model_versions():
    projected = project_premium_payload(
        {
            "job_id": "job-structured-models",
            "pipeline_version": "v4-harness-rfdetr",
            "current_grade": "9.4",
            "potential_grade": "9.6",
            "grade_confidence": 0.72,
            "model_versions": {
                "vlm": "ollama:nemotron3:33b",
                "rfdetr_specialists": {
                    "corner_wear": "corner_wear_highresqa:abc123",
                    "spine_stress": "spine_stress_highresqa:def456",
                },
            },
            "defects": [],
        }
    )

    assert projected["metadata"]["comic_id"] == "job-structured-models"
    assert projected["accepted_defects"]["total_count"] == 0
    assert projected["provenance"]["model_refs"]["pipeline"] == "v4-harness-rfdetr"
    assert '"corner_wear":"corner_wear_highresqa:abc123"' in projected["provenance"]["model_refs"]["rfdetr_specialists"]


def test_workspace_payload_passthrough():
    payload = {"metadata": {}, "accepted_defects": {}, "notes": {}, "review_required": {}, "grade_report": {}}
    assert project_premium_payload(payload) is payload
