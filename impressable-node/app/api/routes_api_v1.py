"""
Public API routes for external developers.

These endpoints provide core comic grading, identification, and pricing functionality
that can be accessed via API keys.

Endpoints:
- POST /api/v1/grade - Grade a comic from image(s)
- POST /api/v1/identify - Identify comic from image
- GET /api/v1/price - Get market pricing for an issue
- GET /api/v1/health - Health check
"""

import tempfile
import uuid
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from app.services.ocr_parser import parse_comic_from_ocr as _parse_comic_from_ocr
from app.services.ocr_providers import (
    google_vision_ocr as _google_vision_ocr,
    tesseract_ocr as _tesseract_ocr,
    ximilar_ocr as _ximilar_ocr,
)
from app.services.unified_comic_search import get_unified_search

router = APIRouter(prefix="/api/v1", tags=["Public API"])


# Request/Response Models


class DefectDetail(BaseModel):
    """Detailed defect information."""

    category: str = Field(
        ..., description="Defect category (e.g., 'spine_issue', 'corner_bend')"
    )
    severity: str = Field(..., description="Severity level (minor/moderate/major)")
    location: str = Field(..., description="Location description")
    impact: float = Field(..., description="Grade impact (-0.5 to -3.0)")


class GradeResponse(BaseModel):
    """Response from grading endpoint."""

    session_id: str = Field(..., description="Grading session ID")
    current_grade: float = Field(..., description="Current estimated grade (0.5-10.0)")
    potential_grade: float = Field(
        ..., description="Potential grade after pressing/cleaning"
    )
    confidence: float = Field(..., description="Confidence score (0.0-1.0)")
    defects: Optional[List[DefectDetail]] = Field(None, description="Detected defects")
    pressing_recommended: Optional[bool] = Field(
        None, description="Whether pressing is recommended"
    )
    pressing_expected_improvement: Optional[float] = Field(
        None, description="Expected grade improvement from pressing"
    )
    current_value: Optional[float] = Field(
        None, description="Estimated current value (USD)"
    )
    potential_value: Optional[float] = Field(
        None, description="Estimated value after pressing (USD)"
    )


class IdentifyResponse(BaseModel):
    """Response from identification endpoint."""

    issue_id: str = Field(..., description="Canonical issue ID (GCD preferred)")
    series_name: str = Field(..., description="Series title")
    issue_number: str = Field(..., description="Issue number")
    publisher: str = Field(..., description="Publisher name")
    year: Optional[int] = Field(None, description="Publication year")
    variant: Optional[str] = Field(None, description="Variant description")
    confidence: float = Field(..., description="Identification confidence (0.0-1.0)")
    source: str = Field(..., description="Data source (gcd)")


class PriceDataPoint(BaseModel):
    """Single market data point."""

    sale_date: str = Field(..., description="Sale date (ISO 8601)")
    sale_price: float = Field(..., description="Sale price (USD)")
    grade: Optional[float] = Field(None, description="Graded condition (if slabbed)")
    slab_company: Optional[str] = Field(
        None, description="Grading company (CGC/CBCS/etc)"
    )
    source: str = Field(..., description="Marketplace (ebay/gocollect/etc)")


class PriceResponse(BaseModel):
    """Response from pricing endpoint."""

    issue_id: str = Field(..., description="Issue ID")
    series_name: str = Field(..., description="Series title")
    issue_number: str = Field(..., description="Issue number")
    market_data: List[PriceDataPoint] = Field(..., description="Recent sales data")
    average_price: Optional[float] = Field(None, description="Average recent price")
    price_trend: Optional[str] = Field(
        None, description="Trend (rising/falling/stable)"
    )
    last_updated: str = Field(..., description="Data refresh timestamp (ISO 8601)")


# Endpoints


@router.post("/grade", response_model=GradeResponse, summary="Grade a comic book")
async def grade_comic(
    images: List[UploadFile] = File(
        ..., description="Comic images (front/back covers, spine)"
    ),
    issue_id: Optional[str] = None,
    series_name: Optional[str] = None,
    issue_number: Optional[str] = None,
    include_defects: bool = True,
    include_pressing_recommendation: bool = True,
    include_pricing: bool = False,
):
    """
    Grade a comic book from uploaded images.

    Uses the vision ensemble to analyze comic images and produce a grade.
    The first image is treated as the front cover.

    Returns:
    - Current grade estimate (0.5-10.0 scale)
    - Potential grade after pressing/cleaning
    - Confidence score
    - Detailed defect analysis
    - Pressing recommendation
    """

    # Validate file count
    if len(images) == 0:
        raise HTTPException(status_code=400, detail="At least 1 image required")
    if len(images) > 5:
        raise HTTPException(status_code=400, detail="Maximum 5 images allowed")

    # Validate file sizes
    for img in images:
        if img.size and img.size > 10 * 1024 * 1024:  # 10MB
            raise HTTPException(
                status_code=400, detail=f"Image {img.filename} exceeds 10MB limit"
            )

    from app.models.grading_model import quick_grade_inference

    # Analyze the front cover (first image)
    image_bytes = await images[0].read()
    suffix = ".jpg"
    if images[0].filename and "." in images[0].filename:
        suffix = "." + images[0].filename.rsplit(".", 1)[-1]

    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(image_bytes)
        tmp_path = tmp.name

    comic_id = issue_id or "unknown"
    try:
        result = await quick_grade_inference(
            tmp_path, role="front_cover", comic_id=comic_id
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Grading analysis failed: {exc}"
        )

    # Parse grades
    try:
        current_grade = float(result.current_grade)
    except (ValueError, TypeError):
        current_grade = 0.5

    try:
        potential_grade = float(result.potential_grade)
    except (ValueError, TypeError):
        potential_grade = current_grade

    # Build defect list
    defect_details = None
    if include_defects and result.defects:
        defect_details = []
        for d in result.defects:
            impact = d.expected_grade_delta_min or 0.0
            defect_details.append(
                DefectDetail(
                    category=d.type,
                    severity=d.severity or "minor",
                    location=d.roi_region or "unknown",
                    impact=round(impact, 2),
                )
            )

    # Pressing recommendation
    pressing_rec = None
    pressing_improvement = None
    if include_pressing_recommendation:
        improvement = potential_grade - current_grade
        pressing_rec = improvement >= 0.5
        pressing_improvement = round(improvement, 1) if pressing_rec else 0.0

    session_id = f"api-{uuid.uuid4().hex[:12]}"

    return GradeResponse(
        session_id=session_id,
        current_grade=current_grade,
        potential_grade=potential_grade,
        confidence=result.confidence_score,
        defects=defect_details,
        pressing_recommended=pressing_rec,
        pressing_expected_improvement=pressing_improvement,
        current_value=result.fmv_current if include_pricing else None,
        potential_value=result.fmv_potential if include_pricing else None,
    )


@router.post("/identify", response_model=IdentifyResponse, summary="Identify a comic")
async def identify_comic(
    image: UploadFile = File(..., description="Comic cover image"),
    ocr_provider: str = Query(
        default="ximilar", description="OCR provider: google, ximilar, tesseract"
    ),
):
    """
    Identify a comic from its cover image.

    **Free Tier**: 10 identifications/month
    **Pro Tier**: 100 identifications/month
    **Pro+ Tier**: Unlimited

    Uses OCR + GCD database search to identify the comic.

    Returns:
    - Issue ID (canonical identifier)
    - Series name, issue number, publisher, year
    - Variant information (if applicable)
    - Confidence score
    """

    # Validate file
    if image.size and image.size > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Image exceeds 10MB limit")
    try:
        image_bytes = await image.read()

        if ocr_provider == "google":
            ocr_result = await _google_vision_ocr(image_bytes)
        elif ocr_provider == "tesseract":
            ocr_result = await _tesseract_ocr(image_bytes)
        else:
            ocr_result = await _ximilar_ocr(image_bytes)

        parsed = _parse_comic_from_ocr(ocr_result)

        search_results = []
        if parsed.get("title"):
            unified_search = get_unified_search()
            search_results = await unified_search.search(
                series_name=parsed["title"],
                issue_number=parsed.get("issue_number"),
                publisher=(
                    parsed.get("publisher")
                    if parsed.get("publisher") != "Unknown"
                    else None
                ),
                year=parsed.get("year"),
                limit=5,
            )

        if search_results:
            best = search_results[0]

            issue_id = str(best.gcd_issue_id) if best.gcd_issue_id else None
            if not issue_id:
                issue_id = f"{best.series_name}-{best.issue_number}".strip()

            year = None
            if best.year is not None:
                try:
                    year = int(best.year)
                except Exception:
                    year = None

            confidence = best.confidence or best.relevance_score or 0.5

            return IdentifyResponse(
                issue_id=issue_id,
                series_name=best.series_name,
                issue_number=str(best.issue_number),
                publisher=best.publisher,
                year=year,
                variant=best.variant,
                confidence=confidence,
                source=best.source,
            )

        fallback_title = parsed.get("title") or "Unknown"
        fallback_issue = parsed.get("issue_number") or "Unknown"
        fallback_publisher = parsed.get("publisher") or "Unknown"

        return IdentifyResponse(
            issue_id=f"ocr:{fallback_title}",
            series_name=fallback_title,
            issue_number=str(fallback_issue),
            publisher=fallback_publisher,
            year=parsed.get("year"),
            variant=parsed.get("variant"),
            confidence=parsed.get("confidence") or 0.3,
            source="ocr",
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Identification failed: {exc}")


@router.get("/price", response_model=PriceResponse, summary="Get market pricing")
async def get_pricing(
    issue_id: Optional[str] = None,
    series_name: Optional[str] = None,
    issue_number: Optional[str] = None,
    grade: Optional[float] = None,
    days_back: int = 90,
):
    """
    Get market pricing data for a comic issue.

    Uses the composite pricing engine (PriceCharting + eBay data) to return
    current market values. Falls back to static pricing when live providers
    are unavailable.

    Requires either `issue_id` OR both `series_name` and `issue_number`.

    Returns:
    - Average market price
    - Price source information
    - Data freshness timestamp
    """

    # Validate input
    if not issue_id and not (series_name and issue_number):
        raise HTTPException(
            status_code=400,
            detail="Provide either issue_id OR both series_name and issue_number",
        )

    from app.services.pricing_providers import get_composite_price

    # Build issue string for pricing lookup
    if series_name and issue_number:
        issue_str = f"{series_name} #{issue_number}"
    else:
        issue_str = issue_id or ""

    grade_str = str(grade) if grade else "9.2"  # Default to 9.2 if no grade specified

    try:
        price_data = await get_composite_price(issue_str, grade_str)
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Pricing lookup failed: {exc}"
        )

    if not price_data:
        return PriceResponse(
            issue_id=issue_id or issue_str,
            series_name=series_name or "",
            issue_number=issue_number or "",
            market_data=[],
            average_price=None,
            price_trend=None,
            last_updated=datetime.utcnow().isoformat(),
        )

    return PriceResponse(
        issue_id=issue_id or issue_str,
        series_name=series_name or "",
        issue_number=issue_number or "",
        market_data=[],  # Individual sales not tracked in composite pricing
        average_price=price_data.current_price,
        price_trend=None,
        last_updated=(
            price_data.last_updated.isoformat()
            if price_data.last_updated
            else datetime.utcnow().isoformat()
        ),
    )


@router.get("/health", summary="API health check")
async def health_check():
    """
    Health check endpoint for monitoring.

    Returns service status and version information.
    """
    return {
        "status": "healthy",
        "service": "comic-grader-api",
        "version": "1.0.0",
        "timestamp": datetime.utcnow().isoformat(),
    }
