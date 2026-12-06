import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.api.dependencies import get_user_config_store
from app.core.inference_pipeline import analyze_image_b64
from app.core.user_config import UserConfigStore

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/analyze", tags=["analyze"])


class AnalyzeOptions(BaseModel):
    deep_grade: bool = False
    include_defect_map: bool = True


class AnalyzeRequest(BaseModel):
    image: str
    image_role: str = "front_cover"
    options: AnalyzeOptions | None = None


from app.core.combine_grades import compute_combined_grade
from app.core.limiter import limiter
from app.models.analysis import AnalysisResult, CombineGradeRequest, CombineGradeResponse
from app.models.grading_model import compute_full_grade
from app.models.grading_session import FullGradeRequest, FullGradingSession


@router.post("", response_model=AnalysisResult)
@limiter.limit("10/minute")
async def analyze(
    request: Request,
    req: AnalyzeRequest,
    config_store: UserConfigStore = Depends(get_user_config_store),
):
    if not req.image:
        raise HTTPException(status_code=400, detail="image is required")

    # Validate image size (approximate from base64 length)
    # Base64 size ~= 1.33 * original size
    # 10MB limit -> ~13.3MB base64 string
    if len(req.image) > 13_400_000:
        raise HTTPException(status_code=413, detail="Image too large. Max 10MB.")

    # Basic content check: allow either data URL (data:image/...) or raw base64
    # (tests use raw base64). We avoid strict validation here and let downstream
    # functions attempt decoding/processing.

    try:
        raw_result = await analyze_image_b64(
            image_b64=req.image,
            deep_grade=req.options.deep_grade if req.options else False,
            include_defect_map=req.options.include_defect_map if req.options else True,
            user_config=config_store.get_config(),
            image_role=req.image_role,
        )
    except Exception as exc:
        logger.error("analyze endpoint failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc))

    return AnalysisResult(**raw_result)


@router.post("/combine", response_model=CombineGradeResponse)
@limiter.limit("10/minute")
async def combine_grades(
    request: Request,
    req: CombineGradeRequest,
):
    """Combine defects from front and back covers into a single CIL grade."""
    if not req.front_defects and not req.back_defects:
        raise HTTPException(
            status_code=400,
            detail="At least one view must have defects",
        )

    result = await compute_combined_grade(
        front_defects=req.front_defects,
        back_defects=req.back_defects,
        comic_id=req.comic_name or "combined",
        comic_name=req.comic_name,
    )

    return CombineGradeResponse(**result)


@router.post("/session", response_model=FullGradingSession)
@limiter.limit("10/minute")
def analyze_session(
    request: Request,
    req: FullGradeRequest,
    config_store: UserConfigStore = Depends(get_user_config_store),
):
    return compute_full_grade(req)
