"""
Market Data API Routes.

Provides access to historical pricing data from eBay and other sources.
"""

from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query

from app.models.market_data import MarketDataPoint
from app.services.pricing_history_service import get_pricing_history_service

router = APIRouter(prefix="/market-data", tags=["market-data"])


@router.get("/history")
async def get_market_history(
    issue_key: Optional[str] = Query(
        None, description="Comic issue key (e.g., 'amazing-spider-man-300')"
    ),
    grade: Optional[str] = Query(None, description="Grade filter (e.g., '9.8')"),
    source: Optional[str] = Query(
        None, description="Source filter (e.g., 'ebay', 'heritage')"
    ),
    limit: int = Query(100, ge=1, le=500, description="Maximum results to return"),
):
    """
    Get historical market data for a comic issue.

    Returns sold prices from eBay and other sources with sale dates,
    titles, and URLs for verification.
    """
    try:
        service = get_pricing_history_service()
        history = service.get_history(issue_key=issue_key, source=source, limit=limit)

        # Filter by grade if provided (service doesn't support grade filtering directly)
        if grade:
            history = [dp for dp in history if dp.grade == grade]

        return {
            "count": len(history),
            "sales": [
                {
                    "source": dp.source,
                    "source_id": dp.source_id,
                    "title": dp.title,
                    "issue_key": dp.issue_key,
                    "grade": dp.grade,
                    "price": dp.price,
                    "currency": dp.currency,
                    "date_sold": dp.date_sold.isoformat() if dp.date_sold else None,
                    "url": dp.url,
                    "recorded_at": (
                        dp.recorded_at.isoformat() if dp.recorded_at else None
                    ),
                }
                for dp in history
            ],
        }
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to retrieve market data: {str(e)}"
        )


@router.get("/stats")
async def get_market_stats(
    issue_key: str = Query(..., description="Comic issue key"),
    grade: str = Query(..., description="Grade (e.g., '9.8')"),
    days: int = Query(90, ge=1, le=365, description="Number of days to analyze"),
):
    """
    Get market statistics for a specific issue and grade.

    Returns average price, min/max, sale count, and price trends.
    """
    try:
        service = get_pricing_history_service()
        history = service.get_history(issue_key=issue_key, limit=500)

        # Filter by grade and recency
        from datetime import timedelta

        cutoff_date = datetime.now() - timedelta(days=days)

        relevant_sales = [
            dp for dp in history if dp.grade == grade and dp.date_sold >= cutoff_date
        ]

        if not relevant_sales:
            return {
                "issue_key": issue_key,
                "grade": grade,
                "days_analyzed": days,
                "sale_count": 0,
                "average_price": None,
                "min_price": None,
                "max_price": None,
                "latest_sale": None,
            }

        prices = [dp.price for dp in relevant_sales]
        sorted_sales = sorted(relevant_sales, key=lambda x: x.date_sold, reverse=True)

        return {
            "issue_key": issue_key,
            "grade": grade,
            "days_analyzed": days,
            "sale_count": len(relevant_sales),
            "average_price": sum(prices) / len(prices),
            "min_price": min(prices),
            "max_price": max(prices),
            "median_price": sorted(prices)[len(prices) // 2] if prices else None,
            "latest_sale": (
                {
                    "price": sorted_sales[0].price,
                    "date_sold": sorted_sales[0].date_sold.isoformat(),
                    "source": sorted_sales[0].source,
                    "url": sorted_sales[0].url,
                }
                if sorted_sales
                else None
            ),
        }
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to calculate market stats: {str(e)}"
        )
