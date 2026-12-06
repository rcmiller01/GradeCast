"""
Image Quality API routes.

Provides endpoints for checking image quality before grading.
"""

import base64

from typing import Any, Dict, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from app.models.upload_quality import UploadQualityGateEvidence
from app.services.upload_quality_gate import get_upload_quality_gate

router = APIRouter(prefix="/quality", tags=["Quality"])


class QualityCheckRequest(BaseModel):
    """Request for quality check via base64 image."""

    image_base64: str  # Base64-encoded image data
    view: Optional[str] = None  # Capture slot id (wo20260822B archetype policy)


@router.post(
    "/check",
    response_model=UploadQualityGateEvidence,
    summary="Check image quality",
)
async def check_image_quality(
    file: UploadFile = File(...),
    view: Optional[str] = Form(None),
) -> UploadQualityGateEvidence:
    """
    Analyze an uploaded image for quality issues.

    Returns a detailed quality report with:
    - Overall score (0-100)
    - Pass/fail status
    - Individual issue checks (glare, skew, shadow, blur, resolution)
    - Recommendations for improvement

    Use this before grading to ensure the image is suitable.
    """
    # Validate file type
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(
            status_code=400, detail="File must be an image (JPEG, PNG, etc.)"
        )

    try:
        return get_upload_quality_gate().evaluate_bytes(
            await file.read(),
            filename=file.filename or "upload.jpg",
            view=view,
        )
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to analyze image: {str(e)}"
        )


@router.post(
    "/check-base64",
    response_model=UploadQualityGateEvidence,
    summary="Check image quality from base64",
)
async def check_image_quality_base64(
    request: QualityCheckRequest,
) -> UploadQualityGateEvidence:
    """
    Analyze a base64-encoded image for quality issues.

    This endpoint accepts the image as a base64 string, useful for
    checking camera preview frames before capture.

    The image_base64 field should contain the base64 data, optionally
    with a data URL prefix (e.g., "data:image/jpeg;base64,...").
    """
    try:
        # Parse base64 data
        image_data = request.image_base64

        # Handle data URL format
        if "," in image_data:
            # Extract format and data
            header, image_data = image_data.split(",", 1)
            # Determine extension from header
            if "png" in header.lower():
                ext = ".png"
            elif "webp" in header.lower():
                ext = ".webp"
            else:
                ext = ".jpg"
        else:
            ext = ".jpg"

        # Decode base64
        try:
            image_bytes = base64.b64decode(image_data)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid base64 image data")

        return get_upload_quality_gate().evaluate_bytes(
            image_bytes,
            filename=f"capture{ext}",
            view=request.view,
        )

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to analyze image: {str(e)}"
        )


@router.get("/thresholds", summary="Get quality check thresholds")
async def get_quality_thresholds():
    """
    Get the current thresholds used for quality checks.

    Useful for understanding what scores mean and for
    displaying quality meters in the UI.
    """
    gate = get_upload_quality_gate()
    thresholds = gate.policy.get("thresholds") or {}
    view_archetypes: Dict[str, Any] = dict(gate.policy.get("view_archetypes") or {})
    archetype_overrides: Dict[str, Any] = dict(
        gate.policy.get("archetype_overrides") or {}
    )
    return {
        "policy_version": gate.policy_version,
        "enabled": gate.enabled,
        "dry_run": gate.dry_run,
        "severity_verdicts": gate.policy.get("severity_verdicts") or {},
        "advisory_issues": gate.policy.get("advisory_issues") or [],
        "analysis_failure_verdict": gate.policy.get("analysis_failure_verdict", "block"),
        "thresholds": thresholds,
        # wo20260822B archetype policy (additive; flat keys above unchanged).
        "view_archetypes": view_archetypes,
        "archetype_overrides": archetype_overrides,
    }
