"""
Combined grade computation using CIL.

Takes defects from multiple views (front/back) and runs them through
the DefectMapper -> ConditionProfile -> compute_grade_from_profile pipeline
to produce a single unified grade.
"""

import uuid
from typing import Any, Dict, List, Optional

from app.core.condition_deltas import normalize_severity_input
from app.core.condition_grading import compute_grade_from_profile
from app.core.defect_mapper import SAHIDetection, get_defect_mapper
from app.core.roi_simulation import simulate_roi_with_pricing
from app.models.analysis import Defect


def defect_to_sahi_detection(defect: Defect) -> SAHIDetection:
    """Convert a frontend Defect to SAHIDetection for CIL mapping."""
    numeric_severity = normalize_severity_input(defect.severity)
    return SAHIDetection(
        id=defect.id or str(uuid.uuid4()),
        defect_type=defect.type,
        bbox=defect.bbox,
        severity=numeric_severity,
        description=defect.description,
        confidence=defect.confidence,
    )


async def compute_combined_grade(
    front_defects: List[Defect],
    back_defects: List[Defect],
    comic_id: str = "combined",
    comic_name: Optional[str] = None,
    issue_number: Optional[str] = None,
    year: Optional[str] = None,
    publisher: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Compute a combined CIL grade from front + back defects.

    1. Converts all Defect objects to SAHIDetections
    2. Feeds combined list through DefectMapper -> ConditionProfile
    3. Computes grade via compute_grade_from_profile
    4. Runs ROI simulation (with live pricing when comic identity available)

    Returns a dict matching CombineGradeResponse fields.
    """
    mapper = get_defect_mapper()

    # Convert all defects to SAHIDetection
    sahi_detections: List[SAHIDetection] = []
    for d in front_defects:
        sahi_detections.append(defect_to_sahi_detection(d))
    for d in back_defects:
        sahi_detections.append(defect_to_sahi_detection(d))

    # Run CIL pipeline
    profile, _evidence = mapper.map_detections(sahi_detections)
    grade_result = compute_grade_from_profile(profile)

    # Build confidence display
    grade_dict = grade_result.to_dict()
    confidence_display = grade_dict.get("confidence_display")

    # ROI simulation with combined grade (uses live pricing when available)
    all_defects = list(front_defects) + list(back_defects)
    roi_result = await simulate_roi_with_pricing(
        current_grade=grade_result.current_grade,
        potential_grade=grade_result.potential_grade,
        defects=all_defects,
        comic_id=comic_id,
        comic_name=comic_name,
        issue_number=issue_number,
        year=year,
        publisher=publisher,
    )

    return {
        "current_grade": grade_result.current_grade_str,
        "potential_grade": grade_result.potential_grade_str,
        "confidence_score": round(grade_result.confidence_score, 2),
        "grade_range": list(grade_result.grade_range),
        "confidence_display": confidence_display,
        "dimension_scores": grade_result.dimension_scores,
        "deduction_breakdown": {
            k: round(v, 3) for k, v in grade_result.deduction_breakdown.items()
        },
        "total_deduction": round(grade_result.total_deduction, 2),
        "caps_applied": grade_result.caps_applied,
        "notes": grade_result.notes,
        "total_defect_count": len(sahi_detections),
        "front_defect_count": len(front_defects),
        "back_defect_count": len(back_defects),
        "roi": {
            "current_value": roi_result.current_value,
            "potential_value": roi_result.potential_value_range[1],
            "estimated_profit": (
                roi_result.potential_value_range[1]
                - roi_result.current_value
                - (roi_result.pressing_scenario.cost if roi_result.pressing_scenario else 0)
            ),
            "recommendation": roi_result.recommendation,
            "pressing_cost": roi_result.pressing_scenario.cost if roi_result.pressing_scenario else 0,
            "pressing_probability": (
                roi_result.pressing_scenario.success_probability
                if roi_result.pressing_scenario
                else 0.0
            ),
            "value_range": list(roi_result.potential_value_range),
            "pressing_notes": (
                roi_result.pressing_scenario.description
                if roi_result.pressing_scenario
                else ""
            ),
            "pricing_source": roi_result.pricing_source,
        },
    }
