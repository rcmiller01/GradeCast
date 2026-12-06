"""
GoCollect API endpoints.

Provides comic pricing and valuation data.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.auth import get_current_user
from app.core.config import settings
from app.services.gocollect_service import get_gocollect_service

router = APIRouter(prefix="/api/gocollect", tags=["gocollect"])


@router.get("/search")
async def search_comic(
    user: dict = Depends(get_current_user),
    series: str = Query(..., description="Comic series name"),
    issue: str = Query(..., description="Issue number"),
    publisher: Optional[str] = Query(default=None, description="Publisher name"),
    year: Optional[int] = Query(default=None, description="Publication year"),
):
    """
    Search for a comic in GoCollect database.

    Returns pricing and valuation data if found.
    """
    gocollect = get_gocollect_service(api_key=settings.GOCOLLECT_API_KEY)

    if not gocollect:
        raise HTTPException(
            status_code=501,
            detail="GoCollect integration not configured. Set GOCOLLECT_API_KEY in environment.",
        )

    result = gocollect.search_comic(
        series=series, issue=issue, publisher=publisher, year=year
    )

    if not result:
        return {"success": False, "message": f"Comic not found: {series} #{issue}"}

    return {"success": True, "data": result}


@router.get("/pricing/{comic_id}")
async def get_pricing(
    comic_id: str,
    user: dict = Depends(get_current_user),
    grade: Optional[float] = Query(default=None, description="Grade (0.5-10.0)"),
):
    """
    Get pricing data for a specific comic.

    Returns FMV, sales history, and grade-specific pricing.
    """
    gocollect = get_gocollect_service(api_key=settings.GOCOLLECT_API_KEY)

    if not gocollect:
        raise HTTPException(
            status_code=501, detail="GoCollect integration not configured"
        )

    result = gocollect.get_pricing(comic_id=comic_id, grade=grade)

    if not result:
        return {
            "success": False,
            "message": f"Pricing not available for comic {comic_id}",
        }

    return {"success": True, "data": result}


@router.get("/sales/{comic_id}")
async def get_sales_history(
    comic_id: str,
    user: dict = Depends(get_current_user),
    limit: int = Query(default=50, description="Max sales to return"),
):
    """
    Get recent sales history for a comic.
    """
    gocollect = get_gocollect_service(api_key=settings.GOCOLLECT_API_KEY)

    if not gocollect:
        raise HTTPException(
            status_code=501, detail="GoCollect integration not configured"
        )

    result = gocollect.get_sales_history(comic_id=comic_id, limit=limit)

    if not result:
        return {
            "success": False,
            "message": f"Sales history not available for comic {comic_id}",
        }

    return {"success": True, "data": result}


@router.get("/test")
async def test_connection(user: dict = Depends(get_current_user)):
    """
    Test GoCollect API connection.
    """
    gocollect = get_gocollect_service(api_key=settings.GOCOLLECT_API_KEY)

    if not gocollect:
        return {"success": False, "message": "GoCollect API key not configured"}

    is_working = gocollect.test_connection()

    return {
        "success": is_working,
        "message": (
            "GoCollect API is working"
            if is_working
            else "GoCollect API connection failed"
        ),
    }
