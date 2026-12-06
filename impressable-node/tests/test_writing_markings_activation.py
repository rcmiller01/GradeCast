from __future__ import annotations

from app.core.package_builders import build_packages
from app.core.premium_read_model import project_premium_payload
from app.core.provenance import build_provenance
from app.core.workspace_read_model import WorkspaceReadModel
from app.harness.families.lane_interface import FamilyLane
from app.harness.families.rubric_loader import InMemoryRubricLoader
from app.harness.families.writing_markings import WritingMarkingsLane
from app.harness.review.packet_creator import create_review_packet
from app.models.premium import (
    DefectEvidence,
    PremiumGradeResult,
    PressingAnalysis,
    SeverityLevel,
    ViewEvidence,
    ViewSlot,
)


_WRITING_RUBRIC = {
    "family_bucket": "writing_markings",
    "version": "1",
    "family_ruleset_version": "1.0",
    "description": "Test writing rubric",
    "impostor_patterns": [
        "printed_cover_text_or_signature_print",
        "production_registration_mark",
        "scanner_streak_or_dust",
    ],
    "severity_guidance": {
        k: {"score_range": "1-2", "description": "x"}
        for k in ("trace", "minor", "moderate", "major", "severe")
    },
    "note_themes": ["instrument", "contrast"],
    "model_version_refs": {
        "detector": "writing_markings_detector_v1_stub",
        "challenger": "writing_markings_challenger_v1_stub",
        "severity": "writing_markings_severity_v1_stub",
    },
}


def _make_lane() -> WritingMarkingsLane:
    loader = InMemoryRubricLoader()
    loader.register("writing_markings", "1", _WRITING_RUBRIC)
    return WritingMarkingsLane(rubric_loader=loader)


def _defect(
    defect_id: str,
    *,
    consensus_count: int,
    confidence: float,
    severity: SeverityLevel,
) -> DefectEvidence:
    return DefectEvidence(
        id=defect_id,
        defect_type="writing_marking",
        class_id=7,
        view=ViewSlot.FRONT_FLAT,
        bbox=[220.0, 110.0, 80.0, 20.0],
        confidence=confidence,
        severity=severity,
        color_break=True,
        proximity_zones=[],
        normalized_center=[0.55, 0.18],
        evidence_images={"masked_crop": "crop-ref"},
        detection_source="fused",
        consensus_sources=["yolo", "vlm"][:consensus_count] or ["yolo"],
        consensus_count=consensus_count,
        vlm_description="Pen notation crossing the upper logo area.",
    )


def _result() -> PremiumGradeResult:
    accepted = _defect(
        "marking-accepted",
        consensus_count=2,
        confidence=0.81,
        severity=SeverityLevel.MODERATE,
    )
    review = _defect(
        "marking-review",
        consensus_count=1,
        confidence=0.39,
        severity=SeverityLevel.MINOR,
    )
    return PremiumGradeResult(
        comic_id="comic-writing-001",
        current_grade="5.5",
        potential_grade="5.5",
        grade_confidence=0.77,
        dimension_scores={"surface_contamination": 0.28},
        views=[
            ViewEvidence(
                view=ViewSlot.FRONT_FLAT,
                image_width=1200,
                image_height=1600,
                defects=[accepted, review],
            )
        ],
        defects=[accepted, review],
        pressing=PressingAnalysis(recommendation="not_recommended"),
        warnings=[],
        model_version="premium-v1",
        views_processed=1,
        model_versions={"yolo": "yolo-v1", "vlm": "vlm-v1"},
        policy_version="policy-v1",
        telemetry_snapshot={"pipeline_ms": 987},
    )


def test_writing_markings_lane_executes_end_to_end():
    lane = _make_lane()
    assert isinstance(lane, FamilyLane)
    assert lane.family_bucket == "writing_markings"

    det = lane.run_detector(
        {
            "tool_access_bundle": {
                "_stub_existence_proposal": "present",
                "_stub_localization": [0.4, 0.12, 0.68, 0.2],
            }
        }
    )
    chal = lane.run_challenger({"detector_output": det})
    gate = lane.check_existence_gate(det, chal)
    sev = lane.run_severity_detector(
        {
            "existence_gate": gate,
            "detector_output": det,
            "crop_ids": [],
            "tool_access_bundle": {
                "_stub_severity_label": "major",
                "_stub_severity_score": 7.0,
            },
        }
    )
    sev_chal = lane.run_severity_challenger(
        {"severity_detector_output": sev, "existence_gate": gate, "crop_ids": []}
    )
    out = lane.emit_family_result(
        {
            "job_id": "job-writing-001",
            "lane_id": "lane-writing-001",
            "family_bucket": "writing_markings",
            "family_ruleset_version": "1.0",
            "detector_output": det,
            "refiner_output": None,
            "challenger_output": chal,
            "existence_gate": gate,
            "severity_detector_output": sev,
            "severity_challenger_output": sev_chal,
            "source_image_id": "img-front",
        }
    )

    family_result = out["family_result_dict"]
    assert family_result["family_scope"]["family_bucket"] == "writing_markings"
    assert family_result["family_scope"]["rubric_version_ref"] == "1.0"
    assert family_result["existence_outcome"]["existence_status"] == "approved"
    assert family_result["severity_outcome"]["severity_label"] == "major"


def test_writing_markings_review_packet_generation_works():
    lane = _make_lane()
    det = lane.run_detector(
        {"tool_access_bundle": {"_stub_existence_proposal": "present"}}
    )
    chal = lane.run_challenger(
        {
            "detector_output": det,
            "tool_access_bundle": {"_stub_challenge_decision": "escalate_to_review"},
        }
    )
    gate = lane.check_existence_gate(det, chal)
    family_result = lane.emit_family_result(
        {
            "job_id": "job-writing-review",
            "lane_id": "lane-writing-review",
            "family_bucket": "writing_markings",
            "family_ruleset_version": "1.0",
            "detector_output": det,
            "refiner_output": None,
            "challenger_output": chal,
            "existence_gate": gate,
            "severity_detector_output": None,
            "severity_challenger_output": None,
            "source_image_id": "img-front",
        }
    )["family_result_dict"]
    family_result["localization"] = {"localization_status": "unstable_localization"}

    packet = create_review_packet(
        {
            "family_result_dict": family_result,
            "review_reason_codes": ["localization_unstable"],
        }
    )
    assert packet["subject"]["family_bucket"] == "writing_markings"
    assert packet["review_trigger"]["review_priority"] == "high"
    assert packet["review_workflow"]["review_status"] == "required_unassigned"


def test_writing_markings_scanner_noise_biases_to_review_and_conservative_severity():
    lane = _make_lane()
    chal = lane.run_challenger(
        {
            "detector_output": {"existence_proposal": "present"},
            "tool_access_bundle": {"_stub_impostor_hypothesis": "scanner_color_noise"},
        }
    )
    gate = lane.check_existence_gate(
        {"existence_proposal": "present", "confidence": 0.66},
        chal,
    )
    sev = lane.run_severity_detector(
        {
            "existence_gate": {"severity_eligible": True},
            "tool_access_bundle": {"_stub_impostor_hypothesis": "scanner_color_noise"},
        }
    )

    assert chal["challenge_decision"] == "escalate_to_review"
    assert chal["reason_codes"] == ["scanner_noise_ambiguous"]
    assert gate["existence_status"] == "ambiguous_review_required"
    assert "severity_conservative_until_boundary_resolved" in sev["reason_codes"]


def test_writing_markings_workspace_projection_and_packages_are_ready():
    result = _result()
    provenance = build_provenance(
        model_refs={"yolo": "yolo-v1", "vlm": "vlm-v1"},
        run_id="run-writing-001",
    )
    ws = WorkspaceReadModel.from_result(result, provenance=provenance)
    projected = project_premium_payload(result)
    grading_pkg, valuation_pkg = build_packages(ws, partial=True)

    assert ws.provenance is not None
    assert ws.provenance.pipeline_run_id == "run-writing-001"
    assert projected["provenance"]["pipeline_run_id"] == "comic-writing-001"
    assert (
        projected["grade_report"]["provenance"]["pipeline_run_id"]
        == "comic-writing-001"
    )

    accepted = projected["accepted_defects"]["items"]
    assert len(accepted) == 1
    assert accepted[0]["defect_type"] == "writing_marking"
    assert accepted[0]["family"] == "marking"
    assert accepted[0]["trust_tier"] == "confirmed"

    review_items = projected["review_required"]["items"]
    assert len(review_items) == 1
    assert review_items[0]["family"] == "marking"
    assert "low_consensus" in review_items[0]["reason_codes"]
    assert "low_confidence" in review_items[0]["reason_codes"]

    assert "marking" in grading_pkg.severity_by_family
    assert grading_pkg.blocked_items[0]["family"] == "marking"
    assert valuation_pkg.defect_summary["by_family"]["marking"]["count"] == 1
