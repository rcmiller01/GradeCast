from typing import Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query

from app.models.community import CommunityResult, PressOutcome

router = APIRouter(prefix="/community", tags=["Community"])

# In-memory store for MVP (replace with DB later)
community_results: List[CommunityResult] = []


@router.post("/result", status_code=201)
async def submit_result(result: CommunityResult):
    """
    Submit an anonymized press result to the community database.
    """
    community_results.append(result)
    return {"status": "success", "count": len(community_results)}


@router.get("/stats")
async def get_stats(
    defect_type: Optional[str] = Query(None, description="Filter stats by defect type")
):
    """
    Get aggregated community stats, optionally filtered by defect type.
    """
    filtered_results = community_results
    if defect_type:
        filtered_results = [
            r for r in community_results if r.defect_type == defect_type
        ]

    if not filtered_results:
        return {"sample_size": 0, "success_rate": 0, "avg_grade_improvement": 0}

    # Calculate stats
    improved_count = sum(
        1 for r in filtered_results if r.press_outcome == PressOutcome.IMPROVED
    )
    success_rate = improved_count / len(filtered_results)

    # Calculate average grade improvement for those that improved
    grade_deltas = []
    for r in filtered_results:
        if r.after_grade and r.before_grade and r.after_grade > r.before_grade:
            grade_deltas.append(r.after_grade - r.before_grade)

    avg_improvement = sum(grade_deltas) / len(grade_deltas) if grade_deltas else 0

    return {
        "defect_type": defect_type or "all",
        "sample_size": len(filtered_results),
        "success_rate": round(success_rate, 2),
        "avg_grade_improvement": round(avg_improvement, 2),
    }
