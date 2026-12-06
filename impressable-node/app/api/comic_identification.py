"""
Comic Identification API endpoints.

Provides OCR extraction and comic database lookups for identifying
comics from cover images.

API Sources:
- OCR: Google Cloud Vision, Azure Computer Vision, Tesseract (fallback)
- Comic Data: Grand Comics Database (GCD) - local PostgreSQL

Note: Shortboxed, ComicVine, Metron, and Marvel APIs have been deprecated.
GCD is now the sole source for comic cross-referencing.
"""
import logging
from typing import List, Optional

from fastapi import APIRouter, File, HTTPException, Path, Query, UploadFile
from pydantic import BaseModel

from app.services.ocr_providers import (
    OCRResult,
    extract_text,
)
from app.services.ocr_parser import parse_comic_from_ocr
from app.core.type_guards import FloatNotBool, IntNotBool

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/comic-identification", tags=["comic-identification"])


# =============================================================================
# Types
# =============================================================================

class ComicIdentification(BaseModel):
    """Comic identification result."""
    title: str
    issue_number: str
    publisher: str
    year: Optional[int] = None
    month: Optional[int] = None
    variant: Optional[str] = None
    volume: Optional[int] = None
    confidence: float
    source: str  # 'ocr', 'gcd'
    fmv: Optional[dict] = None
    cover_url: Optional[str] = None
    gcd_id: Optional[str] = None


# =============================================================================
# OCR Endpoint
# =============================================================================


@router.post("/ocr/extract", response_model=OCRResult)
async def extract_text_from_image(
    image: UploadFile = File(...),
    provider: str = Query(
        default="google",
        description="OCR provider: google, aws, azure, ximilar, tesseract",
    ),
):
    """
    Extract text from a comic cover image using OCR.

    Supported providers:
    - google: Google Cloud Vision API
    - aws: Amazon Textract
    - azure: Azure Computer Vision
    - ximilar: Ximilar OCR API
    - tesseract: Local Tesseract OCR (fallback)
    """
    try:
        image_bytes = await image.read()
        return await extract_text(image_bytes, provider)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"OCR extraction failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"OCR extraction failed: {str(e)}")


# =============================================================================
# Comic Identification Endpoint
# =============================================================================


@router.post("/identify", response_model=ComicIdentification)
async def identify_comic(
    image: UploadFile = File(...),
    ocr_provider: str = Query(
        default="ximilar", description="OCR provider: google, ximilar, tesseract"
    ),
):
    """
    Identify a comic from its cover image.

    Combines OCR text extraction with GCD database lookups to identify the comic.

    Steps:
    1. Extract text using OCR
    2. Parse series name, issue number, publisher from OCR text
    3. Search GCD database for matches
    4. Return best match with metadata
    """
    try:
        # Step 1: OCR extraction
        image_bytes = await image.read()
        ocr_result = await extract_text(image_bytes, ocr_provider)

        # Step 2: Parse extracted text
        ocr_parsed = parse_comic_from_ocr(ocr_result)

        # Step 3: Use unified search if we have a title
        if ocr_parsed.get("title"):
            from app.services.unified_comic_search import get_unified_search

            unified_search = get_unified_search()

            results = await unified_search.search(
                series_name=ocr_parsed["title"],
                issue_number=ocr_parsed.get("issue_number"),
                publisher=(
                    ocr_parsed.get("publisher")
                    if ocr_parsed.get("publisher") != "Unknown"
                    else None
                ),
                year=ocr_parsed.get("year"),
                limit=5,
            )

            if results:
                # Use best match
                best = results[0]
                return ComicIdentification(
                    title=best.series_name,
                    issue_number=best.issue_number,
                    publisher=best.publisher,
                    year=best.year,
                    variant=best.variant,
                    confidence=best.confidence,
                    source=best.source,
                    cover_url=best.cover_url,
                    gcd_id=str(best.gcd_issue_id) if best.gcd_issue_id else None,
                )

        # Fallback: return OCR-only results if no matches found
        return ComicIdentification(**ocr_parsed)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Comic identification failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Comic identification failed: {str(e)}")


# =============================================================================
# Unified Search (All Sources)
# =============================================================================


@router.get("/search")
async def unified_search(
    series_name: str = Query(..., description="Series/title name to search"),
    issue_number: Optional[str] = Query(default=None, description="Issue number"),
    publisher: Optional[str] = Query(default=None, description="Publisher name"),
    year: Optional[int] = Query(default=None, description="Publication year"),
    limit: int = Query(default=20, description="Maximum results to return"),
):
    """
    Search for comics in GCD database.

    Results are ranked by relevance.
    This is the recommended endpoint for comic identification.

    Returns results with GCD IDs.
    """
    try:
        from app.services.unified_comic_search import get_unified_search

        search_service = get_unified_search()
        results = await search_service.search(
            series_name=series_name,
            issue_number=issue_number,
            publisher=publisher,
            year=year,
            limit=limit,
        )

        return {
            "results": [r.to_dict() for r in results],
            "count": len(results),
            "sources": search_service.get_source_status(),
        }
    except Exception as e:
        logger.error(f"Search failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


# =============================================================================
# GCD (Grand Comics Database) Integration
# =============================================================================


@router.get("/gcd/search")
async def search_gcd_endpoint(
    query: str = Query(..., description="Search query (series name)"),
    issue_number: Optional[str] = Query(default=None, description="Issue number"),
    publisher: Optional[str] = Query(default=None, description="Publisher name filter"),
    limit: int = Query(default=10, description="Max results"),
):
    """
    Search Grand Comics Database.

    Searches the local PostgreSQL GCD database (localhost:5433/gcd)
    with 2.5M+ issues from 224K+ series.
    """
    try:
        from app.services.gcd_lookup import get_gcd_service

        gcd = get_gcd_service()
        issues = gcd.search_issues(
            series_name=query,
            issue_number=issue_number,
            publisher=publisher,
            limit=limit
        )

        return {
            "results": [
                {
                    "gcd_id": str(issue.id),
                    "title": issue.series_name,
                    "issue_number": issue.number,
                    "publisher": issue.publisher_name,
                    "year": issue.year,
                    "volume": issue.volume,
                    "publication_date": issue.publication_date,
                    "variant": issue.variant_name,
                    "barcode": issue.barcode,
                    "page_count": issue.page_count,
                    "price": issue.price,
                    "source": "gcd"
                }
                for issue in issues
            ],
            "count": len(issues)
        }
    except Exception as e:
        logger.warning(f"GCD search error: {e}", exc_info=True)
        return {"results": [], "count": 0}


@router.get("/gcd/series")
async def search_gcd_series(
    query: str = Query(..., description="Series name to search"),
    publisher: Optional[str] = Query(default=None, description="Publisher filter"),
    year: Optional[int] = Query(default=None, description="Year began filter"),
    limit: int = Query(default=20, description="Max results"),
):
    """
    Search GCD for comic series.

    Returns series with issue counts.
    """
    try:
        from app.services.gcd_lookup import get_gcd_service

        gcd = get_gcd_service()
        series = gcd.search_series(query, publisher=publisher, year=year, limit=limit)
        return {"results": [s.to_dict() for s in series], "count": len(series)}
    except Exception as e:
        logger.error(f"GCD lookup error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"GCD lookup error: {str(e)}")


@router.get("/gcd/issue/{issue_id}")
async def get_gcd_issue(issue_id: int):
    """
    Get a specific issue by GCD ID.
    """
    try:
        from app.services.gcd_lookup import get_gcd_service

        gcd = get_gcd_service()
        issue = gcd.get_issue_by_id(issue_id)
        if not issue:
            raise HTTPException(status_code=404, detail="Issue not found")
        return issue.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"GCD lookup error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"GCD lookup error: {str(e)}")


@router.get("/gcd/publishers")
async def search_gcd_publishers(
    query: str = Query(..., description="Publisher name to search"),
    limit: int = Query(default=20, description="Max results"),
):
    """
    Search GCD for publishers.
    """
    try:
        from app.services.gcd_lookup import get_gcd_service

        gcd = get_gcd_service()
        publishers = gcd.search_publishers(query, limit=limit)
        return {"results": [p.to_dict() for p in publishers], "count": len(publishers)}
    except Exception as e:
        logger.error(f"GCD lookup error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"GCD lookup error: {str(e)}")


@router.get("/gcd/match")
async def match_gcd_comic(
    title: str = Query(..., description="Comic title/series name"),
    issue_number: Optional[str] = Query(default=None, description="Issue number"),
    publisher: Optional[str] = Query(default=None, description="Publisher name"),
    year: Optional[int] = Query(default=None, description="Publication year"),
):
    """
    Quick match a comic against GCD database.

    Returns the best matching issue based on title, issue number, publisher, and year.
    Useful for manual entry or API integrations.
    """
    try:
        from app.services.gcd_lookup import get_gcd_service

        gcd = get_gcd_service()
        issue = gcd.match_comic(
            title=title, issue_number=issue_number, publisher=publisher, year=year
        )

        if not issue:
            return {
                "matched": False,
                "message": "No matching comic found",
                "query": {
                    "title": title,
                    "issue_number": issue_number,
                    "publisher": publisher,
                    "year": year,
                },
            }

        return {
            "matched": True,
            "result": issue.to_dict(),
            "query": {
                "title": title,
                "issue_number": issue_number,
                "publisher": publisher,
                "year": year,
            },
        }
    except Exception as e:
        logger.error(f"GCD match error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"GCD match error: {str(e)}")


# =============================================================================
# Variant Endpoints
# =============================================================================


@router.get("/gcd/issue/{issue_id}/variants")
async def get_issue_variants(issue_id: int = Path(..., description="GCD issue ID")):
    """
    Get all variants of a comic issue.

    Returns all variant editions (newsstand, direct, incentive, etc.)
    linked to the given issue. Works whether you pass the base or variant ID.
    """
    try:
        from app.services.gcd_lookup import get_gcd_service

        gcd = get_gcd_service()
        variants = gcd.get_variants(issue_id)
        return {
            "issue_id": issue_id,
            "variants": [v.to_dict() for v in variants],
            "count": len(variants),
        }
    except Exception as e:
        logger.error(f"Variant lookup error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Variant lookup error: {str(e)}")


@router.get("/gcd/issue/{issue_id}/base")
async def get_base_issue(
    issue_id: int = Path(..., description="GCD issue ID (variant or base)")
):
    """
    Get the base (non-variant) issue for a given issue.

    If the issue is already the base, returns it directly.
    If it's a variant, returns the original it's based on.
    """
    try:
        from app.services.gcd_lookup import get_gcd_service

        gcd = get_gcd_service()
        base = gcd.get_base_issue(issue_id)

        if not base:
            raise HTTPException(status_code=404, detail=f"Issue {issue_id} not found")

        return {
            "query_id": issue_id,
            "base": base.to_dict(),
            "is_same": base.id == issue_id,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Base issue lookup error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Base issue lookup error: {str(e)}")


@router.get("/gcd/issue/{issue_id}/printings")
async def get_all_printings(issue_id: int = Path(..., description="GCD issue ID")):
    """
    Get all printings of a comic (base + all variants).

    Useful for variant collectors and census tracking.
    Returns structured data with base issue and all known variants.
    """
    try:
        from app.services.gcd_lookup import get_gcd_service

        gcd = get_gcd_service()
        result = gcd.get_all_printings(issue_id)

        if not result["base"]:
            raise HTTPException(status_code=404, detail=f"Issue {issue_id} not found")

        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Printings lookup error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Printings lookup error: {str(e)}")


# =============================================================================
# Variant Correction Learning
# =============================================================================


class VariantCorrectionRequest(BaseModel):
    """Request for recording a variant correction."""

    image_hash: str
    comic_id: Optional[str] = None
    original_gcd_id: Optional[IntNotBool] = None
    original_title: Optional[str] = None
    original_confidence: Optional[FloatNotBool] = None
    corrected_gcd_id: IntNotBool
    corrected_title: str
    source_view: Optional[str] = None


@router.post("/corrections/variant")
async def record_variant_correction(request: VariantCorrectionRequest):
    """
    Record when a user corrects the identified variant/edition.

    This data is used to improve future variant detection models.
    Called when user clicks "Change Edition" and selects a different issue.
    """
    try:
        from app.models.variant_corrections import VariantCorrectionCreate
        from app.services.variant_correction_service import (
            get_variant_correction_service,
        )

        service = get_variant_correction_service()
        correction = VariantCorrectionCreate(
            image_hash=request.image_hash,
            comic_id=request.comic_id,
            original_gcd_id=request.original_gcd_id,
            original_title=request.original_title,
            original_confidence=request.original_confidence,
            corrected_gcd_id=request.corrected_gcd_id,
            corrected_title=request.corrected_title,
            source_view=request.source_view,
        )

        is_new = service.record_correction(correction)

        return {
            "status": "recorded" if is_new else "duplicate",
            "message": (
                "Correction saved for model training"
                if is_new
                else "Correction already exists"
            ),
        }
    except Exception as e:
        logger.error(f"Failed to record correction: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to record correction: {str(e)}")


@router.get("/corrections/stats")
async def get_correction_stats():
    """Get variant correction statistics."""
    try:
        from app.services.variant_correction_service import (
            get_variant_correction_service,
        )

        service = get_variant_correction_service()
        return service.get_stats()
    except Exception as e:
        logger.error(f"Failed to get stats: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to get stats: {str(e)}")
