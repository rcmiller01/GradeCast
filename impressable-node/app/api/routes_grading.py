import io
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse

# Authentication
from app.core.auth import get_current_user
from app.core.defect_mapper import SAHIDetection, get_defect_mapper
from app.core.limiter import limiter

# Tier-based permissions
from app.core.permissions import require_feature
from app.core.telemetry import telemetry
from app.models.analysis import AnalysisResult, FinalizeRequest
from app.models.feature_flags import Feature
from app.services.grading_service import grading_service
from app.services.heatmap_service import heatmap_service
from scripts.rl.prediction_cache import get_prediction_cache

router = APIRouter(prefix="/grading", tags=["grading"])


@router.post("/upload", response_model=AnalysisResult)
@limiter.limit("5/minute")
@require_feature(Feature.GRADE_FUZZY)  # Free tier gets fuzzy grades
async def upload_for_grading(
    request: Request,
    user: dict = Depends(get_current_user),
    file: UploadFile = File(...),
    comic_id: str = Form(...),
    view: str = Form("front_cover"),
):
    """
    Upload an image for a specific comic view and trigger grading analysis.
    Free tier: Fuzzy grades (front+back only)
    Pro tier: Full AI grades with interior support
    """
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="File must be an image")

    # Log upload attempt (size might be 0 if streamed, but let's try)
    file_size = 0
    try:
        file.file.seek(0, 2)
        file_size = file.file.tell()
        file.file.seek(0)
    except:
        pass
    if file_size == 0:
        raise HTTPException(status_code=400, detail="Empty image upload")

    telemetry.log_upload(comic_id, view, file_size)

    return await grading_service.process_upload(file, comic_id, view)


@router.post("/finalize")
@require_feature(Feature.GRADE_FUZZY)  # All tiers can finalize their grades
async def finalize_grading(
    req: Request, request: FinalizeRequest, user: dict = Depends(get_current_user)
):
    """
    Save verified defects to the annotation store.
    Available to all tiers.
    """
    return await grading_service.finalize_grading(request)


@router.get("/{comic_id}/{view}/heatmap")
@require_feature(Feature.GRADE_FUZZY)  # Heatmaps available to all tiers
async def get_heatmap(
    request: Request,
    comic_id: str,
    view: str,
    user: dict = Depends(get_current_user),
    dimension: Optional[str] = None,
):
    """
    Generate a heatmap for a previously graded comic view.
    Available to all tiers.
    """
    cache = get_prediction_cache()
    cached = cache.get(comic_id, view)

    if not cached:
        raise HTTPException(
            status_code=404, detail="No grading data found for this view"
        )

    # Reconstruct evidence from cached defects
    mapper = get_defect_mapper()
    sahi_detections = []

    for d in cached.defects:
        # Cached defects are dicts
        sahi_detections.append(
            SAHIDetection(
                id=d.get("id", "unknown"),
                defect_type=d.get("type", "unknown"),
                bbox=d.get("bbox", [0, 0, 0, 0]),
                severity=5.0 if d.get("severity") == "moderate" else 1.0,
                confidence=d.get("confidence", 1.0),
            )
        )

    _, evidence = mapper.map_detections(sahi_detections)

    # Generate heatmap
    try:
        from pathlib import Path

        image = heatmap_service.generate_heatmap(
            image_path=Path(cached.image_path),
            evidence=evidence,
            dimension_filter=dimension,
        )

        img_byte_arr = io.BytesIO()
        image.save(img_byte_arr, format="PNG")
        img_byte_arr.seek(0)

        return StreamingResponse(img_byte_arr, media_type="image/png")

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to generate heatmap: {e}")
