from __future__ import annotations

from app.core.package_builders import build_packages
from app.core.premium_read_model import project_premium_payload
from app.core.provenance import build_provenance
from app.core.workspace_read_model import WorkspaceReadModel
from app.harness.families.lane_interface import FamilyLane
from app.harness.families.rubric_loader import InMemoryRubricLoader
from app.harness.families.tear_chip_loss import TearChipLossLane
from app.harness.review.packet_creator import create_review_packet
from app.models.premium import (
    DefectEvidence,
    PremiumGradeResult,
    PressingAnalysis,
    SeverityLevel,
    ViewEvidence,
    ViewSlot,
)


_TEAR_RUBRIC = {
    "family_bucket": "tear_chip_loss",
    "version": "1",
    "family_ruleset_version": "1.0",
    "description": "Test tear/chip rubric",
    "impostor_patterns": [
        "corner_edge_wear_without_material_loss",
        "printed_white_border_or_art_boundary",
        "scanner_crop_edge",
    ],
    "severity_guidance": {
        k: {"score_range": "1-2", "description": "x"}
        for k in ("trace", "minor", "moderate", "major", "severe")
    },
    "note_themes": ["location", "material_loss"],
    "model_version_refs": {
        "detector": "tear_chip_loss_detector_v1_stub",
        "challenger": "tear_chip_loss_challenger_v1_stub",
        "severity": "tear_chip_loss_severity_v1_stub",
    },
}


def _make_lane() -> TearChipLossLane:
    loader = InMemoryRubricLoader()
    loader.register("tear_chip_loss", "1", _TEAR_RUBRIC)
    return TearChipLossLane(rubric_loader=loader)


def _defect(
    defect_id: str,
    *,
    consensus_count: int,
    confidence: float,
    severity: SeverityLevel,
) -> DefectEvidence:
    return DefectEvidence(
        id=defect_id,
        defect_type="tear_chip",
        class_id=3,
        view=ViewSlot.FRONT_FLAT,
        bbox=[120.0, 60.0, 45.0, 18.0],
        confidence=confidence,
        severity=severity,
        color_break=True,
        proximity_zones=[],
        normalized_center=[0.84, 0.08],
        evidence_images={"masked_crop": "crop-ref"},
        detection_source="fused",
        consensus_sources=["yolo", "vlm"][:consensus_count] or ["yolo"],
        consensus_count=consensus_count,
        vlm_description="Edge tear with visible paper loss.",
    )


def _result() -> PremiumGradeResult:
    accepted = _defect(
        "tear-accepted",
        consensus_count=2,
        confidence=0.88,
        severity=SeverityLevel.MODERATE,
    )
    review = _defect(
        "tear-review",
        consensus_count=1,
        confidence=0.42,
        severity=SeverityLevel.MINOR,
    )
    return PremiumGradeResult(
        comic_id="comic-tear-001",
        current_grade="6.5",
        potential_grade="6.5",
        grade_confidence=0.81,
        dimension_scores={"structural_integrity": 0.34},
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
        telemetry_snapshot={"pipeline_ms": 1234},
    )


def test_tear_chip_loss_lane_executes_end_to_end():
    lane = _make_lane()
    assert isinstance(lane, FamilyLane)
    assert lane.family_bucket == "tear_chip_loss"

    det = lane.run_detector(
        {
            "tool_access_bundle": {
                "_stub_existence_proposal": "present",
                "_stub_localization": [0.78, 0.02, 0.92, 0.14],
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
            "job_id": "job-tear-001",
            "lane_id": "lane-tear-001",
            "family_bucket": "tear_chip_loss",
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
    assert family_result["family_scope"]["family_bucket"] == "tear_chip_loss"
    assert family_result["family_scope"]["rubric_version_ref"] == "1.0"
    assert family_result["existence_outcome"]["existence_status"] == "approved"
    assert family_result["severity_outcome"]["severity_label"] == "major"


def test_tear_chip_loss_review_packet_generation_works():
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
            "job_id": "job-tear-review",
            "lane_id": "lane-tear-review",
            "family_bucket": "tear_chip_loss",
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
    assert packet["subject"]["family_bucket"] == "tear_chip_loss"
    assert packet["review_trigger"]["review_priority"] == "high"
    assert packet["review_workflow"]["review_status"] == "required_unassigned"


def test_tear_chip_loss_workspace_projection_and_packages_are_ready():
    result = _result()
    provenance = build_provenance(
        model_refs={"yolo": "yolo-v1", "vlm": "vlm-v1"},
        run_id="run-tear-001",
    )
    ws = WorkspaceReadModel.from_result(result, provenance=provenance)
    projected = project_premium_payload(result)
    grading_pkg, valuation_pkg = build_packages(ws, partial=True)

    assert ws.provenance is not None
    assert ws.provenance.pipeline_run_id == "run-tear-001"
    assert projected["provenance"]["pipeline_run_id"] == "comic-tear-001"
    assert (
        projected["grade_report"]["provenance"]["pipeline_run_id"]
        == "comic-tear-001"
    )

    accepted = projected["accepted_defects"]["items"]
    assert len(accepted) == 1
    assert accepted[0]["defect_type"] == "tear_chip"
    assert accepted[0]["family"] == "tear"
    assert accepted[0]["trust_tier"] == "confirmed"

    review_items = projected["review_required"]["items"]
    assert len(review_items) == 1
    assert review_items[0]["family"] == "tear"
    assert "low_consensus" in review_items[0]["reason_codes"]
    assert "low_confidence" in review_items[0]["reason_codes"]

    assert "tear" in grading_pkg.severity_by_family
    assert grading_pkg.blocked_items[0]["family"] == "tear"
    assert valuation_pkg.defect_summary["by_family"]["tear"]["count"] == 1
