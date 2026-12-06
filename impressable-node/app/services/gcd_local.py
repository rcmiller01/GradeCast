"""
GCD (Grand Comics Database) Local Service

Queries local PostgreSQL database with imported GCD data dump.
The GCD database should be hosted on the host machine, accessible via
environment variable GCD_DATABASE_URL.

GCD Data: https://www.comics.org/download/
"""

import logging
import os
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

import psycopg2
from psycopg2.extras import RealDictCursor

logger = logging.getLogger(__name__)


class GCDService:
    """Service for querying local GCD database."""

    def __init__(self):
        # GCD database connection string
        # Format: postgresql://user:password@host:port/database
        # Prefer GCD_DATABASE_URL, but also assemble from individual env vars
        # (ECS task def provides GCD_DB_HOST/PORT/NAME/USER/PASSWORD separately)
        urls: list[str] = []
        url = os.getenv("GCD_DATABASE_URL")
        if not url:
            host = os.getenv("GCD_DB_HOST")
            port = os.getenv("GCD_DB_PORT", "5432")
            name = os.getenv("GCD_DB_NAME", "gcd")
            user = os.getenv("GCD_DB_USER", "postgres")
            password = os.getenv("GCD_DB_PASSWORD")
            if host:
                auth = f"{user}:{password}" if password else user
                url = f"postgresql://{auth}@{host}:{port}/{name}"
        if url:
            urls.append(url)
        else:
            urls.extend(
                [
                    "postgresql://dev@localhost:5434/gcd",
                    "postgresql://postgres@localhost:5433/gcd",
                    "postgresql://postgres@host.docker.internal:5432/gcd",
                ]
            )
        self.connection_string = urls[0]
        for candidate_url in urls:
            self.connection_string = candidate_url
            if self._test_connection():
                break

    def _test_connection(self) -> bool:
        """Test database connection on initialization."""
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) FROM gcd_series LIMIT 1")
                    logger.info("GCD database connection successful")
            return True
        except Exception as e:
            logger.warning(f"GCD database not available: {e}")
            logger.warning("GCD search will be disabled until database is accessible")
            return False

    @contextmanager
    def _get_connection(self):
        """Get database connection with automatic cleanup."""
        conn = None
        try:
            conn = psycopg2.connect(self.connection_string)
            yield conn
            conn.commit()
        except Exception as e:
            if conn:
                conn.rollback()
            raise e
        finally:
            if conn:
                conn.close()

    def search_issues(
        self,
        series_name: str,
        issue_number: Optional[str] = None,
        publisher: Optional[str] = None,
        year: Optional[int] = None,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        """
        Search for comic issues in GCD database.

        Args:
            series_name: Series/title name (fuzzy match supported)
            issue_number: Issue number (optional)
            publisher: Publisher name (optional)
            year: Publication year (optional)
            limit: Maximum results to return

        Returns:
            List of matching issues with series and publisher info
        """
        try:
            with self._get_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    # Build query with fuzzy matching
                    # Note: GCD stores dates as varchar, extract 4-digit year pattern
                    # Use raw strings to avoid escape sequence warnings
                    query = r"""
                        SELECT 
                            i.id as gcd_issue_id,
                            s.id as gcd_series_id,
                            s.name as series_name,
                            i.number as issue_number,
                            i.publication_date,
                            CASE 
                                WHEN i.key_date ~ '^\d{4}' THEN SUBSTRING(i.key_date FROM 1 FOR 4)::int
                                WHEN i.on_sale_date ~ '^\d{4}' THEN SUBSTRING(i.on_sale_date FROM 1 FOR 4)::int
                                ELSE s.year_began
                            END as year_on_sale,
                            p.name as publisher,
                            i.price,
                            i.barcode,
                            i.variant_name,
                            i.isbn,
                            s.year_began,
                            s.year_ended,
                            SIMILARITY(s.name, %s) as name_similarity
                        FROM gcd_issue i
                        INNER JOIN gcd_series s ON i.series_id = s.id
                        INNER JOIN gcd_publisher p ON s.publisher_id = p.id
                        WHERE s.name %% %s  -- pg_trgm similarity operator
                    """
                    params = [series_name, series_name]

                    if issue_number:
                        query += " AND i.number = %s"
                        params.append(issue_number)

                    if publisher:
                        query += " AND p.name %% %s"
                        params.append(publisher)

                    if year:
                        query += r""" AND (
                            (i.key_date ~ '^\d{4}' AND SUBSTRING(i.key_date FROM 1 FOR 4)::int = %s)
                            OR (i.on_sale_date ~ '^\d{4}' AND SUBSTRING(i.on_sale_date FROM 1 FOR 4)::int = %s)
                            OR s.year_began = %s
                        )"""
                        params.extend([year, year, year])

                    query += (
                        " ORDER BY name_similarity DESC, s.year_began DESC NULLS LAST"
                    )
                    query += f" LIMIT {limit}"

                    cur.execute(query, params)
                    results = cur.fetchall()

                    return [dict(row) for row in results]

        except Exception as e:
            logger.error(f"GCD search failed: {e}")
            return []

    def get_issue_by_id(self, gcd_issue_id: int) -> Optional[Dict[str, Any]]:
        """
        Get detailed information for a specific GCD issue.

        Args:
            gcd_issue_id: GCD issue ID

        Returns:
            Issue details or None if not found
        """
        try:
            with self._get_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    query = """
                        SELECT 
                            i.*,
                            s.name as series_name,
                            s.year_began as series_year_began,
                            p.name as publisher_name,
                            p.country_id as publisher_country
                        FROM gcd_issue i
                        INNER JOIN gcd_series s ON i.series_id = s.id
                        INNER JOIN gcd_publisher p ON s.publisher_id = p.id
                        WHERE i.id = %s
                    """
                    cur.execute(query, (gcd_issue_id,))
                    result = cur.fetchone()

                    return dict(result) if result else None

        except Exception as e:
            logger.error(f"GCD issue lookup failed: {e}")
            return None

    def search_series(
        self,
        series_name: str,
        publisher: Optional[str] = None,
        year: Optional[int] = None,
        limit: int = 10,
    ) -> List[Dict[str, Any]]:
        """
        Search for comic series in GCD database.

        Args:
            series_name: Series name (fuzzy match)
            publisher: Publisher name (optional)
            year: Year series began (optional)
            limit: Maximum results

        Returns:
            List of matching series
        """
        try:
            with self._get_connection() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    query = """
                        SELECT 
                            s.id as gcd_series_id,
                            s.name as series_name,
                            s.year_began,
                            s.year_ended,
                            s.issue_count,
                            p.name as publisher,
                            SIMILARITY(s.name, %s) as name_similarity
                        FROM gcd_series s
                        INNER JOIN gcd_publisher p ON s.publisher_id = p.id
                        WHERE s.name %% %s
                    """
                    params = [series_name, series_name]

                    if publisher:
                        query += " AND p.name %% %s"
                        params.append(publisher)

                    if year:
                        query += " AND s.year_began = %s"
                        params.append(year)

                    query += " ORDER BY name_similarity DESC"
                    query += f" LIMIT {limit}"

                    cur.execute(query, params)
                    results = cur.fetchall()

                    return [dict(row) for row in results]

        except Exception as e:
            logger.error(f"GCD series search failed: {e}")
            return []

    def is_available(self) -> bool:
        """Check if GCD database is available."""
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    return True
        except:
            return False


# Singleton instance
_gcd_service = None


def get_gcd_service() -> GCDService:
    """Get GCD service singleton."""
    global _gcd_service
    if _gcd_service is None:
        _gcd_service = GCDService()
    return _gcd_service
