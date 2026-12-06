from fastapi import APIRouter, Request

from app.core.limiter import limiter
from app.models.grading_session import FinalizeRequest, FinalizeResponse
from app.services.grading_service import finalize_grading_session

router = APIRouter(prefix="/finalize", tags=["Finalize"])


@router.post("", response_model=FinalizeResponse)
@limiter.limit("10/minute")
async def finalize(request: Request, payload: FinalizeRequest) -> FinalizeResponse:
    return finalize_grading_session(payload)
