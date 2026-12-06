"""
GCD (Grand Comics Database) Lookup Service.

Provides search and lookup functionality against the local PostgreSQL
GCD database for comic identification and normalization.

Database: localhost:5433/gcd
Tables: gcd_issue, gcd_series, gcd_publisher, gcd_story
"""

import os
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

import psycopg2
from psycopg2.extras import RealDictCursor

# Database configuration
GCD_DB_CONFIG = {
    "host": os.getenv("GCD_DB_HOST", "localhost"),
    "port": int(os.getenv("GCD_DB_PORT", "5434")),
    "dbname": os.getenv("GCD_DB_NAME", "gcd"),
    "user": os.getenv("GCD_DB_USER", "dev"),
    "password": os.getenv("GCD_DB_PASSWORD", "devpassword"),
}


@dataclass
class GCDIssue:
    """Represents a comic issue from GCD."""

    id: int
    number: str
    series_name: str
    publisher_name: str
    year: Optional[int] = None
    volume: Optional[str] = None
    publication_date: Optional[str] = None
    variant_name: Optional[str] = None
    variant_of_id: Optional[int] = None  # ID of base issue if this is a variant
    barcode: Optional[str] = None
    page_count: Optional[int] = None
    page_count: Optional[int] = None
    price: Optional[str] = None

    @property
    def cover_url(self) -> str:
        """Construct a best-guess URL for the cover image (remote)."""
        # Note: This is a simplified URL structure.
        # Real GCD image paths are more complex and require hashing/subdirs.
        # For this prototype, we'll use a predictable fallback or the real site pattern if possible.
        # Actually, GCD uses: https://files1.comics.org//img/gcd/covers_by_id/<hundreds>/<id>.jpg
        # e.g. ID 12345 -> .../123/12345.jpg
        # We will try this pattern.
        return f"https://files1.comics.org//img/gcd/covers_by_id/{int(self.id/100)}/{self.id}.jpg"

    @property
    def is_variant(self) -> bool:
        """Check if this issue is a variant of another."""
        return self.variant_of_id is not None

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["is_variant"] = self.is_variant
        d["cover_url"] = self.cover_url
        return d


@dataclass
class GCDSeries:
    """Represents a comic series from GCD."""

    id: int
    name: str
    publisher_name: str
    year_began: Optional[int] = None
    year_ended: Optional[int] = None
    issue_count: Optional[int] = None
    country: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class GCDPublisher:
    """Represents a publisher from GCD."""

    id: int
    name: str
    country: Optional[str] = None
    year_began: Optional[int] = None
    year_ended: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class GCDLookupService:
    """Service for searching and looking up comics in the GCD database."""

    def __init__(self, config: Optional[Dict] = None):
        self.config = config or GCD_DB_CONFIG
        self._connection = None

    @contextmanager
    def get_connection(self):
        """Get a database connection with automatic cleanup."""
        conn = psycopg2.connect(**self.config)
        try:
            yield conn
        finally:
            conn.close()

    def search_series(
        self,
        name: str,
        publisher: Optional[str] = None,
        year: Optional[int] = None,
        limit: int = 20,
    ) -> List[GCDSeries]:
        """
        Search for comic series by name.

        Args:
            name: Series name to search for (supports partial matching)
            publisher: Optional publisher name filter
            year: Optional year filter (year_began)
            limit: Maximum results to return

        Returns:
            List of matching GCDSeries objects
        """
        with self.get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                query = """
                    SELECT 
                        s.id,
                        s.name,
                        s.year_began,
                        s.year_ended,
                        p.name as publisher_name,
                        (SELECT COUNT(*) FROM gcd_issue i WHERE i.series_id = s.id) as issue_count
                    FROM gcd_series s
                    LEFT JOIN gcd_publisher p ON s.publisher_id = p.id
                    WHERE LOWER(s.name) LIKE LOWER(%s)
                """
                params = [f"%{name}%"]

                if publisher:
                    query += " AND LOWER(p.name) LIKE LOWER(%s)"
                    params.append(f"%{publisher}%")

                if year:
                    query += " AND s.year_began = %s"
                    params.append(year)

                query += " ORDER BY s.name, s.year_began LIMIT %s"
                params.append(limit)

                cur.execute(query, params)
                rows = cur.fetchall()

                return [
                    GCDSeries(
                        id=row["id"],
                        name=row["name"],
                        publisher_name=row["publisher_name"] or "Unknown",
                        year_began=row["year_began"],
                        year_ended=row["year_ended"],
                        issue_count=row["issue_count"],
                        country=None,
                    )
                    for row in rows
                ]

    def search_issues(
        self,
        series_name: str,
        issue_number: Optional[str] = None,
        publisher: Optional[str] = None,
        year: Optional[int] = None,
        limit: int = 20,
    ) -> List[GCDIssue]:
        """
        Search for comic issues by series name and optionally issue number.

        Args:
            series_name: Series name to search for
            issue_number: Optional issue number filter
            publisher: Optional publisher name filter
            year: Optional year filter
            limit: Maximum results to return

        Returns:
            List of matching GCDIssue objects
        """
        with self.get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                query = """
                    SELECT 
                        i.id,
                        i.number,
                        i.volume,
                        i.publication_date,
                        i.variant_name,
                        i.barcode,
                        i.page_count,
                        i.price,
                        s.name as series_name,
                        s.year_began,
                        p.name as publisher_name
                    FROM gcd_issue i
                    JOIN gcd_series s ON i.series_id = s.id
                    LEFT JOIN gcd_publisher p ON s.publisher_id = p.id
                    WHERE LOWER(s.name) LIKE LOWER(%s)
                """
                params = [f"%{series_name}%"]

                if issue_number:
                    # Handle various issue number formats
                    query += " AND (i.number = %s OR i.number LIKE %s)"
                    params.extend([issue_number, f"%{issue_number}%"])

                if publisher:
                    query += " AND LOWER(p.name) LIKE LOWER(%s)"
                    params.append(f"%{publisher}%")

                if year:
                    query += " AND s.year_began = %s"
                    params.append(year)

                query += " ORDER BY s.name, i.sort_code LIMIT %s"
                params.append(limit)

                cur.execute(query, params)
                rows = cur.fetchall()

                return [
                    GCDIssue(
                        id=row["id"],
                        number=row["number"] or "",
                        series_name=row["series_name"],
                        publisher_name=row["publisher_name"] or "Unknown",
                        year=row["year_began"],
                        volume=row["volume"],
                        publication_date=row["publication_date"],
                        variant_name=row["variant_name"],
                        barcode=row["barcode"],
                        page_count=row["page_count"],
                        price=row["price"],
                    )
                    for row in rows
                ]

    def get_issue_by_id(self, issue_id: int) -> Optional[GCDIssue]:
        """Get a specific issue by its GCD ID."""
        with self.get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT 
                        i.id,
                        i.number,
                        i.volume,
                        i.publication_date,
                        i.variant_name,
                        i.barcode,
                        i.page_count,
                        i.price,
                        s.name as series_name,
                        s.year_began,
                        p.name as publisher_name
                    FROM gcd_issue i
                    JOIN gcd_series s ON i.series_id = s.id
                    LEFT JOIN gcd_publisher p ON s.publisher_id = p.id
                    WHERE i.id = %s
                """,
                    (issue_id,),
                )

                row = cur.fetchone()
                if not row:
                    return None

                return GCDIssue(
                    id=row["id"],
                    number=row["number"] or "",
                    series_name=row["series_name"],
                    publisher_name=row["publisher_name"] or "Unknown",
                    year=row["year_began"],
                    volume=row["volume"],
                    publication_date=row["publication_date"],
                    variant_name=row["variant_name"],
                    barcode=row["barcode"],
                    page_count=row["page_count"],
                    price=row["price"],
                )

    def search_publishers(self, name: str, limit: int = 20) -> List[GCDPublisher]:
        """Search for publishers by name."""
        with self.get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT 
                        p.id,
                        p.name,
                        p.year_began,
                        p.year_ended
                    FROM gcd_publisher p
                    WHERE LOWER(p.name) LIKE LOWER(%s)
                    ORDER BY p.name
                    LIMIT %s
                """,
                    (f"%{name}%", limit),
                )

                rows = cur.fetchall()

                return [
                    GCDPublisher(
                        id=row["id"],
                        name=row["name"],
                        country=None,
                        year_began=row["year_began"],
                        year_ended=row["year_ended"],
                    )
                    for row in rows
                ]

    def get_series_issues(self, series_id: int, limit: int = 100) -> List[GCDIssue]:
        """Get all issues for a specific series."""
        with self.get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT 
                        i.id,
                        i.number,
                        i.volume,
                        i.publication_date,
                        i.variant_name,
                        i.barcode,
                        i.page_count,
                        i.price,
                        s.name as series_name,
                        s.year_began,
                        p.name as publisher_name
                    FROM gcd_issue i
                    JOIN gcd_series s ON i.series_id = s.id
                    LEFT JOIN gcd_publisher p ON s.publisher_id = p.id
                    WHERE s.id = %s
                    ORDER BY i.sort_code
                    LIMIT %s
                """,
                    (series_id, limit),
                )

                rows = cur.fetchall()

                return [
                    GCDIssue(
                        id=row["id"],
                        number=row["number"] or "",
                        series_name=row["series_name"],
                        publisher_name=row["publisher_name"] or "Unknown",
                        year=row["year_began"],
                        volume=row["volume"],
                        publication_date=row["publication_date"],
                        variant_name=row["variant_name"],
                        barcode=row["barcode"],
                        page_count=row["page_count"],
                        price=row["price"],
                    )
                    for row in rows
                ]

    def match_comic(
        self,
        title: str,
        issue_number: Optional[str] = None,
        publisher: Optional[str] = None,
        year: Optional[int] = None,
    ) -> Optional[GCDIssue]:
        """
        Attempt to match a comic based on extracted OCR data.

        This is the main entry point for comic identification.
        Returns the best matching issue or None if no match found.
        """
        # First, try to find an exact match
        issues = self.search_issues(
            series_name=title,
            issue_number=issue_number,
            publisher=publisher,
            year=year,
            limit=10,
        )

        if issues:
            # Return the best match (first result)
            return issues[0]

        # If no exact match, try with just title and issue
        if publisher or year:
            issues = self.search_issues(
                series_name=title, issue_number=issue_number, limit=10
            )
            if issues:
                return issues[0]

        return None

    # ========================================================================
    # Variant Methods
    # ========================================================================

    def get_variants(self, issue_id: int) -> List[GCDIssue]:
        """
        Get all variants of a given issue.

        Args:
            issue_id: The GCD issue ID (can be base or variant)

        Returns:
            List of all variant issues (excluding the base issue)
        """
        with self.get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # First, get the base issue ID
                cur.execute(
                    """
                    SELECT COALESCE(variant_of_id, id) as base_id
                    FROM gcd_issue
                    WHERE id = %s
                """,
                    (issue_id,),
                )
                result = cur.fetchone()
                if not result:
                    return []

                base_id = result["base_id"]

                # Get all variants of this base
                cur.execute(
                    """
                    SELECT 
                        i.id, i.number, i.publication_date, i.variant_name,
                        i.variant_of_id, i.barcode, i.page_count, i.price,
                        s.name as series_name, s.year_began,
                        p.name as publisher_name
                    FROM gcd_issue i
                    JOIN gcd_series s ON i.series_id = s.id
                    JOIN gcd_publisher p ON s.publisher_id = p.id
                    WHERE i.variant_of_id = %s
                    ORDER BY i.id
                """,
                    (base_id,),
                )

                rows = cur.fetchall()
                return [
                    GCDIssue(
                        id=row["id"],
                        number=row["number"],
                        series_name=row["series_name"],
                        publisher_name=row["publisher_name"],
                        year=row["year_began"],
                        publication_date=row["publication_date"],
                        variant_name=row["variant_name"],
                        variant_of_id=row["variant_of_id"],
                        barcode=row["barcode"],
                        page_count=row["page_count"],
                        price=row["price"],
                    )
                    for row in rows
                ]

    def get_base_issue(self, issue_id: int) -> Optional[GCDIssue]:
        """
        Get the base (non-variant) issue for a given issue ID.

        If the issue is already the base, returns the issue itself.
        If it's a variant, returns the original it's based on.
        """
        with self.get_connection() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # Get the issue and check if it's a variant
                cur.execute(
                    """
                    SELECT 
                        i.id, i.number, i.publication_date, i.variant_name,
                        i.variant_of_id, i.barcode, i.page_count, i.price,
                        s.name as series_name, s.year_began,
                        p.name as publisher_name
                    FROM gcd_issue i
                    JOIN gcd_series s ON i.series_id = s.id
                    JOIN gcd_publisher p ON s.publisher_id = p.id
                    WHERE i.id = %s
                """,
                    (issue_id,),
                )

                row = cur.fetchone()
                if not row:
                    return None

                # If it's not a variant, return the issue itself
                if not row["variant_of_id"]:
                    return GCDIssue(
                        id=row["id"],
                        number=row["number"],
                        series_name=row["series_name"],
                        publisher_name=row["publisher_name"],
                        year=row["year_began"],
                        publication_date=row["publication_date"],
                        variant_name=row["variant_name"],
                        variant_of_id=row["variant_of_id"],
                        barcode=row["barcode"],
                        page_count=row["page_count"],
                        price=row["price"],
                    )

                # Otherwise, fetch the base issue
                cur.execute(
                    """
                    SELECT 
                        i.id, i.number, i.publication_date, i.variant_name,
                        i.variant_of_id, i.barcode, i.page_count, i.price,
                        s.name as series_name, s.year_began,
                        p.name as publisher_name
                    FROM gcd_issue i
                    JOIN gcd_series s ON i.series_id = s.id
                    JOIN gcd_publisher p ON s.publisher_id = p.id
                    WHERE i.id = %s
                """,
                    (row["variant_of_id"],),
                )

                base = cur.fetchone()
                if not base:
                    return None

                return GCDIssue(
                    id=base["id"],
                    number=base["number"],
                    series_name=base["series_name"],
                    publisher_name=base["publisher_name"],
                    year=base["year_began"],
                    publication_date=base["publication_date"],
                    variant_name=base["variant_name"],
                    variant_of_id=base["variant_of_id"],
                    barcode=base["barcode"],
                    page_count=base["page_count"],
                    price=base["price"],
                )

    def get_all_printings(self, issue_id: int) -> Dict[str, Any]:
        """
        Get all printings (base + variants) for an issue.

        Returns a structured response with the base issue and all variants.
        """
        base = self.get_base_issue(issue_id)
        if not base:
            return {"base": None, "variants": [], "total_count": 0}

        variants = self.get_variants(base.id)

        return {
            "base": base.to_dict(),
            "variants": [v.to_dict() for v in variants],
            "total_count": 1 + len(variants),
        }


# Singleton instance for easy import
_gcd_service: Optional[GCDLookupService] = None


def get_gcd_service() -> GCDLookupService:
    """Get the singleton GCD lookup service instance."""
    global _gcd_service
    if _gcd_service is None:
        _gcd_service = GCDLookupService()
    return _gcd_service
