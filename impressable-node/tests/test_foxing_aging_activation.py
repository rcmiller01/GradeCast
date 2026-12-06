from __future__ import annotations

from app.core.package_builders import build_packages
from app.core.premium_read_model import project_premium_payload
from app.core.provenance import build_provenance
from app.core.workspace_read_model import WorkspaceReadModel
from app.harness.families.lane_interface import FamilyLane
from app.harness.families.rubric_loader import InMemoryRubricLoader
from app.harness.families.foxing_aging import FoxingAgingLane
from app.harness.review.packet_creator import create_review_packet
from app.models.premium import (
    DefectEvidence,
    PremiumGradeResult,
    PressingAnalysis,
    SeverityLevel,
    ViewEvidence,
    ViewSlot,
)


_FOXING_RUBRIC = {
    "family_bucket": "foxing_aging",
    "version": "1",
    "family_ruleset_version": "1.0",
    "description": "Test foxing rubric",
    "impostor_patterns": [
        "stain_like_irregular_patch",
        "scanner_color_noise",
        "surface_wear_like_exposure",
        "uncertain_age_toning",
    ],
    "severity_guidance": {
        k: {"score_range": "1-2", "description": "x"}
        for k in ("trace", "minor", "moderate", "major", "severe")
    },
    "note_themes": ["aging", "spotting"],
    "model_version_refs": {
        "detector": "foxing_detector_v1_stub",
        "challenger": "foxing_challenger_v1_stub",
        "severity": "foxing_severity_v1_stub",
    },
}


def _make_lane() -> FoxingAgingLane:
    loader = InMemoryRubricLoader()
    loader.register("foxing_aging", "1", _FOXING_RUBRIC)
    return FoxingAgingLane(rubric_loader=loader)


def _defect(
    defect_id: str,
    *,
    consensus_count: int,
    confidence: float,
    severity: SeverityLevel,
) -> DefectEvidence:
    return DefectEvidence(
        id=defect_id,
        defect_type="foxing",
        class_id=5,
        view=ViewSlot.FRONT_FLAT,
        bbox=[260.0, 180.0, 72.0, 54.0],
        confidence=confidence,
        severity=severity,
        color_break=False,
        proximity_zones=[],
        normalized_center=[0.41, 0.27],
        evidence_images={"masked_crop": "crop-ref"},
        detection_source="fused",
        consensus_sources=["yolo", "vlm"][:consensus_count] or ["yolo"],
        consensus_count=consensus_count,
        vlm_description="Small age-spotting cluster with diffuse browning.",
    )


def _result() -> PremiumGradeResult:
    accepted = _defect(
        "foxing-accepted",
        consensus_count=2,
        confidence=0.76,
        severity=SeverityLevel.MODERATE,
    )
    review = _defect(
        "foxing-review",
        consensus_count=1,
        confidence=0.43,
        severity=SeverityLevel.MINOR,
    )
    return PremiumGradeResult(
        comic_id="comic-foxing-001",
        current_grade="5.0",
        potential_grade="5.0",
        grade_confidence=0.73,
        dimension_scores={"surface_contamination": 0.35},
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
        telemetry_snapshot={"pipeline_ms": 1104},
    )


def test_foxing_aging_lane_executes_end_to_end():
    lane = _make_lane()
    assert isinstance(lane, FamilyLane)
    assert lane.family_bucket == "foxing_aging"

    det = lane.run_detector(
        {
            "tool_access_bundle": {
                "_stub_existence_proposal": "present",
                "_stub_localization": [0.28, 0.18, 0.39, 0.31],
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
            "job_id": "job-foxing-001",
            "lane_id": "lane-foxing-001",
            "family_bucket": "foxing_aging",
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
    assert family_result["family_scope"]["family_bucket"] == "foxing_aging"
    assert family_result["family_scope"]["rubric_version_ref"] == "1.0"
    assert family_result["existence_outcome"]["existence_status"] == "approved"
    assert family_result["severity_outcome"]["severity_label"] == "major"


def test_foxing_aging_boundary_against_stain_is_explicit():
    lane = _make_lane()

    age_spotting = lane.run_challenger(
        {
            "detector_output": {"existence_proposal": "present"},
        }
    )
    assert age_spotting["challenge_decision"] == "pass"

    stain_like = lane.run_challenger(
        {
            "detector_output": {"existence_proposal": "present"},
            "tool_access_bundle": {
                "_stub_challenge_decision": "fail",
                "_stub_impostor_hypothesis": "stain_like_irregular_patch",
            },
        }
    )
    assert stain_like["challenge_decision"] == "fail"
    assert stain_like["reason_codes"] == ["stain_family_more_plausible"]
    assert stain_like["impostor_hypothesis"] == "stain_like_irregular_patch"


def test_foxing_aging_ambiguous_tonal_cases_bias_to_review():
    lane = _make_lane()
    chal = lane.run_challenger(
        {
            "detector_output": {"existence_proposal": "present"},
            "tool_access_bundle": {
                "_stub_impostor_hypothesis": "uncertain_age_toning",
            },
        }
    )
    gate = lane.check_existence_gate(
        {"existence_proposal": "present", "confidence": 0.67},
        chal,
    )

    assert chal["challenge_decision"] == "escalate_to_review"
    assert chal["reason_codes"] == ["tonal_boundary_ambiguous"]
    assert gate["existence_status"] == "ambiguous_review_required"
    assert gate["severity_eligible"] is False


def test_foxing_aging_review_packet_generation_works():
    lane = _make_lane()
    det = lane.run_detector(
        {"tool_access_bundle": {"_stub_existence_proposal": "present"}}
    )
    chal = lane.run_challenger(
        {
            "detector_output": det,
            "tool_access_bundle": {"_stub_impostor_hypothesis": "uncertain_age_toning"},
        }
    )
    gate = lane.check_existence_gate(det, chal)
    family_result = lane.emit_family_result(
        {
            "job_id": "job-foxing-review",
            "lane_id": "lane-foxing-review",
            "family_bucket": "foxing_aging",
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
            "review_reason_codes": ["localization_unstable", "tonal_boundary_ambiguous"],
        }
    )
    assert packet["subject"]["family_bucket"] == "foxing_aging"
    assert packet["review_trigger"]["review_priority"] == "high"
    assert packet["review_workflow"]["review_status"] == "required_unassigned"


def test_foxing_aging_workspace_projection_and_packages_are_ready():
    result = _result()
    provenance = build_provenance(
        model_refs={"yolo": "yolo-v1", "vlm": "vlm-v1"},
        run_id="run-foxing-001",
    )
    ws = WorkspaceReadModel.from_result(result, provenance=provenance)
    projected = project_premium_payload(result)
    grading_pkg, valuation_pkg = build_packages(ws, partial=True)

    assert ws.provenance is not None
    assert ws.provenance.pipeline_run_id == "run-foxing-001"
    assert projected["provenance"]["pipeline_run_id"] == "comic-foxing-001"
    assert projected["grade_report"]["provenance"]["pipeline_run_id"] == "comic-foxing-001"

    accepted = projected["accepted_defects"]["items"]
    assert len(accepted) == 1
    assert accepted[0]["defect_type"] == "foxing"
    assert accepted[0]["family"] == "stain"
    assert accepted[0]["trust_tier"] == "confirmed"

    review_items = projected["review_required"]["items"]
    assert len(review_items) == 1
    assert review_items[0]["family"] == "stain"
    assert "low_consensus" in review_items[0]["reason_codes"]
    assert "low_confidence" in review_items[0]["reason_codes"]

    assert "stain" in grading_pkg.severity_by_family
    assert grading_pkg.blocked_items[0]["family"] == "stain"
    assert valuation_pkg.defect_summary["by_family"]["stain"]["count"] == 1
