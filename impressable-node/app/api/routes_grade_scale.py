"""Grade scale route: the ladder's full labels and short codes, served so the apps do not compile them.

Mounted under /grading-pipeline (canonical) ONLY, never /premium-grading (mobile/CLAUDE.md).
The response changes only with a release, so it is cacheable.
"""

from fastapi import APIRouter, Response

from app.core.grade_scale import grade_scale

router = APIRouter(tags=["Grade Scale"])


@router.get("/grade-scale", summary="The grade ladder with full labels and short codes")
async def get_grade_scale(response: Response) -> dict:
    response.headers["Cache-Control"] = "public, max-age=3600"
    return grade_scale()
