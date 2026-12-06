"""API routes for annotation-related endpoints."""

import logging

from fastapi import APIRouter, Depends, HTTPException

from app.api.schemas.annotation_requests import AnnotationsCreateRequest
from app.core.annotation_mapper import ui_annotations_to_entries
from app.core.annotation_store import append_entries
from app.core.annotation_styles import load_annotation_styles
from app.core.auth import get_current_user_optional

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/annotations", tags=["Annotations"])


@router.get("/styles")
def get_annotation_styles() -> dict[str, str]:
    """
    Return the defect-type → color mapping used for annotation overlays.

    The response is a plain JSON object where keys are defect taxonomy labels
    (normalized to lowercase snake_case) and values are hex color strings
    (e.g. "#FF0000").

    Returns:
        Dict[str, str]: Defect type to color mapping

    Raises:
        HTTPException: 500 if the styles file is missing or invalid
    """
    try:
        return load_annotation_styles()
    except FileNotFoundError as e:
        logger.error(f"Annotation styles file missing: {e}")
        raise HTTPException(
            status_code=500, detail=f"Server misconfiguration: {str(e)}"
        )
    except ValueError as e:
        logger.error(f"Invalid annotation styles configuration: {e}")
        raise HTTPException(
            status_code=500, detail=f"Invalid annotation styles config: {str(e)}"
        )


@router.post("/", status_code=201)
def create_annotations(
    payload: AnnotationsCreateRequest, user: dict | None = Depends(get_current_user_optional)
) -> dict:
    """
    Append UI-provided annotations to the canonical CSV store.

    This is append-only: no updates or deletes.
    Each annotation is converted to AnnotationEntry and persisted.

    Request format:
        {
            "annotations": [{
                "comic_id": "asm-300-cgc",
                "filename": "scan_12345.jpg",
                "view": "front_cover",
                "defect_type": "spine_tick",
                "bbox": [100, 150, 200, 250],  # [x1, y1, x2, y2] in 0-1000 virtual canvas space
                "severity": "minor",
                "notes": "User annotation"
            }]
        }

    Returns:
        {"saved": int} - Number of annotations saved

    Raises:
        400: Invalid request data or bbox out of bounds
        500: Failed to persist to CSV
    """
    if not payload.annotations:
        raise HTTPException(status_code=400, detail="No annotations provided")

    try:
        entries = ui_annotations_to_entries(payload.annotations)
    except ValueError as e:
        logger.warning(f"Invalid annotation data: {e}")
        raise HTTPException(status_code=400, detail=f"Invalid annotation data: {e}")

    try:
        csv_path = append_entries(entries)
        logger.info(f"Saved {len(entries)} annotation(s) to {csv_path}")
    except Exception as e:
        logger.error(f"Failed to persist annotations: {e}")
        raise HTTPException(
            status_code=500, detail=f"Failed to persist annotations: {e}"
        )

    return {"saved": len(entries)}
