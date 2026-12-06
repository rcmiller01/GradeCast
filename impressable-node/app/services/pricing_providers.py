from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Dict, List, Optional

from app.models.pricing import PriceData, PriceSource

logger = logging.getLogger(__name__)


async def get_pricecharting_price(issue: str, grade: str) -> Optional[float]:
    """
    Stub implementation — returns None (no fake data in production).
    Live pricing requires LIVE_PRICING_MODE=real with API keys.
    """
    return None


async def get_ebay_recent_sales(issue: str, grade: str) -> List[float]:
    """
    Stub implementation — returns empty list (no fake data in production).
    Live pricing requires LIVE_PRICING_MODE=real with API keys.
    """
    return []


# ---------------------------------------------------------------------------
# GoCollect integration
# ---------------------------------------------------------------------------

async def get_gocollect_price(issue: str, grade: str) -> Optional[float]:
    """
    Fetch FMV from GoCollect for a specific issue and grade.

    Runs the synchronous GoCollect client in a thread executor so it
    doesn't block the event loop.

    Returns:
        Fair market value as float, or None if unavailable.
    """
    try:
        from app.api.dependencies import get_settings

        settings = get_settings()
        api_key = settings.gocollect_api_key
        if not api_key:
            return None

        from app.services.gocollect_service import get_gocollect_service

        gocollect = get_gocollect_service(api_key=api_key)
        if not gocollect:
            return None

        # Parse issue into series + number for GoCollect search
        # e.g., "Amazing Spider-Man #300" → series="Amazing Spider-Man", issue_num="300"
        parts = issue.rsplit("#", 1)
        if len(parts) == 2:
            series = parts[0].strip()
            issue_num = parts[1].strip()
        else:
            series = issue.strip()
            issue_num = ""

        if not series:
            return None

        # Run sync GoCollect calls in thread pool
        loop = asyncio.get_event_loop()

        # Step 1: Search for the comic
        search_result = await loop.run_in_executor(
            None, gocollect.search_comic, series, issue_num
        )
        if not search_result:
            return None

        # Extract comic_id from search result
        # GoCollect response format may vary — try common patterns
        comic_id = None
        if isinstance(search_result, dict):
            comic_id = search_result.get("id") or search_result.get("comic_id")
            # If search returns a list of results
            results_list = search_result.get("results", search_result.get("data", []))
            if isinstance(results_list, list) and results_list:
                first = results_list[0]
                if isinstance(first, dict):
                    comic_id = first.get("id") or first.get("comic_id")

        if not comic_id:
            return None

        # Step 2: Get grade-specific pricing
        pricing = await loop.run_in_executor(
            None, gocollect.get_pricing, str(comic_id), float(grade)
        )
        if not pricing:
            return None

        # Extract FMV from pricing response
        if isinstance(pricing, dict):
            fmv = (
                pricing.get("fmv")
                or pricing.get("fair_market_value")
                or pricing.get("value")
                or pricing.get("price")
            )
            if fmv is not None:
                return float(fmv)

        return None

    except Exception as e:
        logger.warning(f"GoCollect pricing lookup failed: {e}")
        return None


# ---------------------------------------------------------------------------
# Composite pricing (combines all sources)
# ---------------------------------------------------------------------------

async def get_composite_price(
    issue: str, grade: str, year: Optional[str] = None, publisher: Optional[str] = None
) -> Optional[PriceData]:
    """
    Composite price from up to 3 sources: GoCollect, PriceCharting, eBay.

    In 'real' mode:
      - Attempts GoCollect (grade-specific FMV, most accurate for comics)
      - Attempts PriceCharting
      - Attempts eBay recent sales
      Weighting (when all 3 available): 40% GoCollect + 35% PriceCharting + 25% eBay

    In 'stub' mode, and when no real source answers, there is no price: this returns None.
    No price is made up (alpha plan M2.8).
    """
    from app.api.dependencies import get_settings

    settings = get_settings()

    pricecharting: Optional[float] = None
    ebay_list: List[float] = []
    gocollect_fmv: Optional[float] = None

    # Check mode
    if settings.live_pricing_mode == "real":
        # --- GoCollect (doesn't need pricing_provider_key, has own key) ---
        try:
            gocollect_fmv = await get_gocollect_price(issue, grade)
            if gocollect_fmv is not None:
                logger.info(
                    f"GoCollect FMV for '{issue}' {grade}: ${gocollect_fmv:.2f}"
                )
        except Exception as e:
            logger.warning(f"GoCollect pricing failed: {e}")

        # --- PriceCharting + eBay (need pricing_provider_key or ebay keys) ---
        if settings.pricing_provider_key or settings.ebay_sbx_app_id:
            from app.services.real_pricing_providers import (
                get_real_ebay_recent_sales,
                get_real_pricecharting_price,
            )

            try:
                if settings.pricing_provider_key:
                    pricecharting = await get_real_pricecharting_price(
                        issue, grade, settings.pricing_provider_key
                    )
                ebay_key = settings.ebay_sbx_app_id or settings.pricing_provider_key or ""
                if ebay_key:
                    ebay_list = await get_real_ebay_recent_sales(issue, grade, ebay_key)
            except Exception as e:
                logger.warning(f"PriceCharting/eBay pricing failed: {e}")

    # No real data: the stubs below return nothing, so the answer is "no price".
    if gocollect_fmv is None and pricecharting is None and not ebay_list:
        pricecharting = await get_pricecharting_price(issue, grade)
        ebay_list = await get_ebay_recent_sales(issue, grade)

    ebay_avg: Optional[float] = None
    if ebay_list:
        ebay_avg = sum(ebay_list) / len(ebay_list)

    if gocollect_fmv is None and pricecharting is None and ebay_avg is None:
        return None

    # --- Composite weighting ---
    # Count available sources and compute weighted average
    available: List[tuple[float, float]] = []  # (value, weight)

    if gocollect_fmv is not None:
        available.append((gocollect_fmv, 0.40))
    if pricecharting is not None:
        available.append((pricecharting, 0.35))
    if ebay_avg is not None:
        available.append((ebay_avg, 0.25))

    # Normalize weights so they sum to 1.0
    total_weight = sum(w for _, w in available)
    composite = sum(v * (w / total_weight) for v, w in available)

    # Determine source label
    if len(available) >= 2:
        source = PriceSource.mixed
    elif gocollect_fmv is not None or pricecharting is not None or ebay_avg is not None:
        source = PriceSource.live
    else:
        source = PriceSource.static

    # Identity Verification Logic (Batman #47 specific for now)
    if "batman" in issue.lower() and "47" in issue.split():
        # User warned about the 1948 vs modern issue collision
        # If year provided and it's NOT 1948 (allowing fuzzy match), it's likely wrong.
        if year and "1948" not in year:
            return PriceData(
                issue=issue,
                grade=grade,
                current_price=0.0,
                source=PriceSource.static,
                last_updated=datetime.utcnow(),
                value_status="no_match",
                status_reason=f"Year mismatch: Requested {year}, expected 1948 for Golden Age key",
            )

    sources: Dict[str, float] = {}
    if gocollect_fmv is not None:
        sources["gocollect"] = float(gocollect_fmv)
    if pricecharting is not None:
        sources["pricecharting"] = float(pricecharting)
    if ebay_avg is not None:
        sources["ebay_avg"] = float(ebay_avg)

    # Status determination
    status = "ok"
    reason = None

    if composite == 0.0:
        if not sources:
            status = "insufficient_comps"
            reason = "No sales data found"
        else:
            status = "insufficient_comps"
            reason = "Computed price is zero"

    return PriceData(
        issue=issue,
        grade=grade,
        current_price=float(round(composite, 2)),
        source=source,
        last_updated=datetime.utcnow(),
        stale=False,
        sources=sources,
        value_status=status,
        status_reason=reason,
    )
