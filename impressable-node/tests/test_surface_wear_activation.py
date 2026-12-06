from __future__ import annotations

from app.core.package_builders import build_packages
from app.core.premium_read_model import project_premium_payload
from app.core.provenance import build_provenance
from app.core.workspace_read_model import WorkspaceReadModel
from app.harness.families.lane_interface import FamilyLane
from app.harness.families.rubric_loader import InMemoryRubricLoader
from app.harness.families.surface_wear import SurfaceWearLane
from app.harness.review.packet_creator import create_review_packet
from app.models.premium import (
    DefectEvidence,
    PremiumGradeResult,
    PressingAnalysis,
    SeverityLevel,
    ViewEvidence,
    ViewSlot,
)


_SURFACE_RUBRIC = {
    "family_bucket": "surface_wear",
    "version": "1",
    "family_ruleset_version": "1.0",
    "description": "Test surface-wear rubric",
    "impostor_patterns": [
        "lighting_sheen_without_color_break",
        "printed_texture_or_ink_gradient",
        "stain_discoloration_patch",
    ],
    "severity_guidance": {
        k: {"score_range": "1-2", "description": "x"}
        for k in ("trace", "minor", "moderate", "major", "severe")
    },
    "note_themes": ["color_break", "affected_area"],
    "model_version_refs": {
        "detector": "surface_wear_detector_v1_stub",
        "challenger": "surface_wear_challenger_v1_stub",
        "severity": "surface_wear_severity_v1_stub",
    },
}


def _make_lane() -> SurfaceWearLane:
    loader = InMemoryRubricLoader()
    loader.register("surface_wear", "1", _SURFACE_RUBRIC)
    return SurfaceWearLane(rubric_loader=loader)


def _defect(
    defect_id: str,
    *,
    consensus_count: int,
    confidence: float,
    severity: SeverityLevel,
) -> DefectEvidence:
    return DefectEvidence(
        id=defect_id,
        defect_type="surface_wear",
        class_id=6,
        view=ViewSlot.FRONT_FLAT,
        bbox=[180.0, 240.0, 120.0, 48.0],
        confidence=confidence,
        severity=severity,
        color_break=True,
        proximity_zones=[],
        normalized_center=[0.46, 0.34],
        evidence_images={"masked_crop": "crop-ref"},
        detection_source="fused",
        consensus_sources=["yolo", "vlm"][:consensus_count] or ["yolo"],
        consensus_count=consensus_count,
        vlm_description="Broad abrasion with broken color across mid-cover.",
    )


def _result() -> PremiumGradeResult:
    accepted = _defect(
        "surface-accepted",
        consensus_count=2,
        confidence=0.79,
        severity=SeverityLevel.MODERATE,
    )
    review = _defect(
        "surface-review",
        consensus_count=1,
        confidence=0.41,
        severity=SeverityLevel.MINOR,
    )
    return PremiumGradeResult(
        comic_id="comic-surface-001",
        current_grade="6.0",
        potential_grade="6.0",
        grade_confidence=0.75,
        dimension_scores={"surface_integrity": 0.31},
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
        telemetry_snapshot={"pipeline_ms": 1002},
    )


def test_surface_wear_lane_executes_end_to_end():
    lane = _make_lane()
    assert isinstance(lane, FamilyLane)
    assert lane.family_bucket == "surface_wear"

    det = lane.run_detector(
        {
            "tool_access_bundle": {
                "_stub_existence_proposal": "present",
                "_stub_localization": [0.32, 0.28, 0.62, 0.39],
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
            "job_id": "job-surface-001",
            "lane_id": "lane-surface-001",
            "family_bucket": "surface_wear",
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
    assert family_result["family_scope"]["family_bucket"] == "surface_wear"
    assert family_result["family_scope"]["rubric_version_ref"] == "1.0"
    assert family_result["existence_outcome"]["existence_status"] == "approved"
    assert family_result["severity_outcome"]["severity_label"] == "major"


def test_surface_wear_review_packet_generation_works():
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
            "job_id": "job-surface-review",
            "lane_id": "lane-surface-review",
            "family_bucket": "surface_wear",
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
    assert packet["subject"]["family_bucket"] == "surface_wear"
    assert packet["review_trigger"]["review_priority"] == "high"
    assert packet["review_workflow"]["review_status"] == "required_unassigned"


def test_surface_wear_boundary_against_sheen_and_stain_is_explicit():
    lane = _make_lane()

    sheen = lane.run_challenger(
        {
            "detector_output": {"existence_proposal": "present"},
            "tool_access_bundle": {
                "_stub_challenge_decision": "fail",
                "_stub_impostor_hypothesis": "lighting_sheen_without_color_break",
            },
        }
    )
    assert sheen["challenge_decision"] == "fail"
    assert sheen["reason_codes"] == ["lighting_sheen_more_plausible"]

    stain = lane.run_challenger(
        {
            "detector_output": {"existence_proposal": "present"},
            "tool_access_bundle": {
                "_stub_impostor_hypothesis": "stain_discoloration_patch",
            },
        }
    )
    assert stain["challenge_decision"] == "escalate_to_review"
    assert stain["reason_codes"] == ["stain_family_boundary_review"]
    assert stain["impostor_hypothesis"] == "stain_discoloration_patch"

    foxing = lane.run_challenger(
        {
            "detector_output": {"existence_proposal": "present"},
            "tool_access_bundle": {
                "_stub_impostor_hypothesis": "foxing_like_spotting",
            },
        }
    )
    assert foxing["challenge_decision"] == "escalate_to_review"
    assert foxing["reason_codes"] == ["foxing_family_boundary_review"]


def test_surface_wear_workspace_projection_and_packages_are_ready():
    result = _result()
    provenance = build_provenance(
        model_refs={"yolo": "yolo-v1", "vlm": "vlm-v1"},
        run_id="run-surface-001",
    )
    ws = WorkspaceReadModel.from_result(result, provenance=provenance)
    projected = project_premium_payload(result)
    grading_pkg, valuation_pkg = build_packages(ws, partial=True)

    assert ws.provenance is not None
    assert ws.provenance.pipeline_run_id == "run-surface-001"
    assert projected["provenance"]["pipeline_run_id"] == "comic-surface-001"
    assert (
        projected["grade_report"]["provenance"]["pipeline_run_id"]
        == "comic-surface-001"
    )

    accepted = projected["accepted_defects"]["items"]
    assert len(accepted) == 1
    assert accepted[0]["defect_type"] == "surface_wear"
    assert accepted[0]["family"] == "surface"
    assert accepted[0]["trust_tier"] == "confirmed"

    review_items = projected["review_required"]["items"]
    assert len(review_items) == 1
    assert review_items[0]["family"] == "surface"
    assert "low_consensus" in review_items[0]["reason_codes"]
    assert "low_confidence" in review_items[0]["reason_codes"]

    assert "surface" in grading_pkg.severity_by_family
    assert grading_pkg.blocked_items[0]["family"] == "surface"
    assert valuation_pkg.defect_summary["by_family"]["surface"]["count"] == 1
