"""
Market Data Models.

Pydantic models for persisting pricing data from external sources.
"""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class MarketDataPoint(BaseModel):
    """
    A single recorded sale from an external source.

    Used to build price history for ROI calculations and value trending.
    """

    # Unique identifier for deduplication (source + source_id)
    source: str = Field(description="Data source (e.g., 'ebay', 'heritage')")
    source_id: str = Field(description="Unique ID from the source (e.g., eBay itemId)")

    # Comic identity (flexible keys for matching)
    title: str = Field(description="Listing title as returned by the source")
    issue_key: Optional[str] = Field(
        default=None, description="Normalized issue key (e.g., 'batman-1')"
    )
    grade: Optional[str] = Field(
        default=None, description="Grade if detectable (e.g., '9.0', 'VF')"
    )

    # Sale data
    price: float = Field(description="Sale price")
    currency: str = Field(default="USD", description="Currency code")
    date_sold: datetime = Field(description="When the sale completed")

    # Metadata
    url: Optional[str] = Field(default=None, description="Link to the listing")
    recorded_at: datetime = Field(
        default_factory=datetime.now, description="When we captured this data"
    )


class PricingHistoryEntry(BaseModel):
    """
    A lookup event that triggered the capture of market data.

    Groups multiple MarketDataPoints from a single API call.
    """

    lookup_key: str = Field(
        description="The query used (e.g., 'Amazing Spider-Man #300 9.8')"
    )
    lookup_time: datetime = Field(default_factory=datetime.now)
    source: str = Field(description="Which provider was queried")
    data_points: list[MarketDataPoint] = Field(default_factory=list)
