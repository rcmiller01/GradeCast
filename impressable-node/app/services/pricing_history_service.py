"""
Pricing History Service.

Persists market data from external lookups for ROI calculations and trending.
Uses PostgreSQL storage (same database as GCD).
"""

import os
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, List, Optional

import psycopg2
from psycopg2.extras import RealDictCursor

from app.models.market_data import MarketDataPoint

# Database configuration (same as GCD)
MARKET_DB_CONFIG = {
    "host": os.getenv("GCD_DB_HOST", "localhost"),
    "port": int(os.getenv("GCD_DB_PORT", "5433")),
    "dbname": os.getenv("GCD_DB_NAME", "gcd"),
    "user": os.getenv("GCD_DB_USER", "postgres"),
    "password": os.getenv("GCD_DB_PASSWORD", "postgres"),
}


class PricingHistoryService:
    """
    Service for storing and retrieving historical pricing data.

    Stores all sales found during external API lookups to build a
    local database of market prices over time.
    """

    def __init__(self, config: Optional[Dict] = None):
        self.config = config or MARKET_DB_CONFIG

    @contextmanager
    def get_connection(self):
        """Get a database connection with automatic cleanup."""
        conn = psycopg2.connect(**self.config)
        try:
            yield conn
        finally:
            conn.close()

    # ========================================================================
    # Public API
    # ========================================================================

    def record_sales(self, sales: List[MarketDataPoint], lookup_key: str = "") -> int:
        """
        Record a list of sales from an external lookup.

        Returns the number of NEW sales added (deduplicates by source:source_id).
        Uses UPSERT (INSERT ... ON CONFLICT DO NOTHING) for deduplication.
        """
        if not sales:
            return 0

        new_count = 0
        with self.get_connection() as conn:
            with conn.cursor() as cur:
                for dp in sales:
                    try:
                        cur.execute(
                            """
                            INSERT INTO market_data_points 
                                (source, source_id, title, issue_key, grade, price, currency, date_sold, url, recorded_at)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (source, source_id) DO NOTHING
                        """,
                            (
                                dp.source,
                                dp.source_id,
                                dp.title,
                                dp.issue_key,
                                dp.grade,
                                dp.price,
                                dp.currency,
                                dp.date_sold,
                                dp.url,
                                datetime.now(),
                            ),
                        )
                        # rowcount is 1 if inserted, 0 if conflict/skipped
                        new_count += cur.rowcount
                    except Exception as e:
                        print(f"Error inserting market data point: {e}")
                        continue

                conn.commit()

        return new_count

    def get_history(
        self,
        issue_key: Optional[str] = None,
        source: Optional[str] = None,
        limit: int = 100,
    ) -> List[MarketDataPoint]:
        """
        Retrieve historical sales, optionally filtered.

        Returns newest first.
        """
        with self.get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                query = """
                    SELECT source, source_id, title, issue_key, grade, 
                           price, currency, date_sold, url, recorded_at
                    FROM market_data_points
                    WHERE 1=1
                """
                params = []

                if issue_key:
                    query += " AND issue_key = %s"
                    params.append(issue_key)

                if source:
                    query += " AND source = %s"
                    params.append(source)

                query += " ORDER BY date_sold DESC LIMIT %s"
                params.append(limit)

                cur.execute(query, params)
                rows = cur.fetchall()

                return [
                    MarketDataPoint(
                        source=row["source"],
                        source_id=row["source_id"],
                        title=row["title"],
                        issue_key=row["issue_key"],
                        grade=row["grade"],
                        price=float(row["price"]),
                        currency=row["currency"],
                        date_sold=row["date_sold"],
                        url=row["url"],
                        recorded_at=row["recorded_at"],
                    )
                    for row in rows
                ]

    def get_latest_price(self, issue_key: str) -> Optional[float]:
        """Get the most recent sale price for an issue."""
        history = self.get_history(issue_key=issue_key, limit=1)
        return history[0].price if history else None

    def get_stats(self) -> Dict[str, Any]:
        """Get summary statistics."""
        with self.get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("""
                    SELECT 
                        COUNT(*) as total_sales,
                        COUNT(DISTINCT source) as source_count,
                        MIN(date_sold) as earliest_sale,
                        MAX(date_sold) as latest_sale
                    FROM market_data_points
                """)
                row = cur.fetchone()

                cur.execute("SELECT DISTINCT source FROM market_data_points")
                sources = [r["source"] for r in cur.fetchall()]

                return {
                    "total_sales_recorded": row["total_sales"],
                    "sources": sources,
                    "earliest_sale": row["earliest_sale"],
                    "latest_sale": row["latest_sale"],
                }


# Singleton
_pricing_history_service: Optional[PricingHistoryService] = None


def get_pricing_history_service() -> PricingHistoryService:
    """Get the singleton pricing history service instance."""
    global _pricing_history_service
    if _pricing_history_service is None:
        _pricing_history_service = PricingHistoryService()
    return _pricing_history_service
