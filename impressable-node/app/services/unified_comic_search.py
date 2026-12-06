"""
Unified Comic Search Service

Uses GCD (Grand Comics Database) as the primary and sole source
for comic identification and cross-referencing.

GCD provides comprehensive data for comics across all publishers.
"""

import logging
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional

from .gcd_local import get_gcd_service

logger = logging.getLogger(__name__)


@dataclass
class ComicSearchResult:
    """Unified comic search result."""

    # Identification
    series_name: str
    issue_number: str
    publisher: str
    year: Optional[int] = None
    variant: Optional[str] = None

    # Source tracking
    source: str = "gcd"
    gcd_issue_id: Optional[int] = None
    gcd_series_id: Optional[int] = None

    # Metadata
    cover_url: Optional[str] = None
    description: Optional[str] = None
    upc: Optional[str] = None
    isbn: Optional[str] = None

    # Ranking
    confidence: float = 0.0
    relevance_score: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for API responses."""
        return {
            "series_name": self.series_name,
            "issue_number": self.issue_number,
            "publisher": self.publisher,
            "year": self.year,
            "variant": self.variant,
            "source": self.source,
            "gcd_issue_id": self.gcd_issue_id,
            "gcd_series_id": self.gcd_series_id,
            "cover_url": self.cover_url,
            "description": self.description,
            "upc": self.upc,
            "isbn": self.isbn,
            "confidence": self.confidence,
            "relevance_score": self.relevance_score,
        }


class UnifiedComicSearch:
    """Service for searching comics using GCD database."""

    def __init__(self):
        self.gcd = get_gcd_service()

    async def search(
        self,
        series_name: str,
        issue_number: Optional[str] = None,
        publisher: Optional[str] = None,
        year: Optional[int] = None,
        limit: int = 20,
    ) -> List[ComicSearchResult]:
        """
        Search for comics in GCD database.

        Args:
            series_name: Series/title name (required)
            issue_number: Issue number (optional)
            publisher: Publisher name (optional)
            year: Publication year (optional)
            limit: Maximum results to return (default 20)

        Returns:
            List of search results, sorted by relevance
        """
        results = []

        # Query GCD
        if self.gcd.is_available():
            import asyncio
            gcd_results = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: self._search_gcd(
                    series_name, issue_number, publisher, year, limit
                ),
            )
            results.extend(gcd_results)
        else:
            logger.warning("GCD database not available - no search results")

        # Sort by relevance score
        results.sort(key=lambda x: x.relevance_score, reverse=True)

        return results[:limit]

    def _search_gcd(
        self,
        series_name: str,
        issue_number: Optional[str],
        publisher: Optional[str],
        year: Optional[int],
        limit: int = 20,
    ) -> List[ComicSearchResult]:
        """Search GCD database."""
        try:
            gcd_results = self.gcd.search_issues(
                series_name=series_name,
                issue_number=issue_number,
                publisher=publisher,
                year=year,
                limit=limit,
            )

            results = []
            for item in gcd_results:
                results.append(
                    ComicSearchResult(
                        series_name=item.get("series_name", ""),
                        issue_number=str(item.get("issue_number", "")),
                        publisher=item.get("publisher", ""),
                        year=item.get("year_on_sale"),
                        variant=item.get("variant_name"),
                        source="gcd",
                        gcd_issue_id=item.get("gcd_issue_id"),
                        gcd_series_id=item.get("gcd_series_id"),
                        upc=item.get("barcode"),
                        isbn=item.get("isbn"),
                        confidence=item.get("name_similarity", 0.5),
                        relevance_score=self._calculate_relevance(
                            item.get("series_name", ""),
                            series_name,
                            item.get("issue_number"),
                            issue_number,
                        ),
                    )
                )

            return results
        except Exception as e:
            logger.error(f"GCD search failed: {e}")
            return []

    def _calculate_relevance(
        self,
        result_series: str,
        query_series: str,
        result_issue: Optional[str],
        query_issue: Optional[str],
    ) -> float:
        """
        Calculate relevance score for a result.

        Returns:
            Score from 0.0 to 1.0
        """
        # Series name similarity (primary factor)
        series_similarity = SequenceMatcher(
            None, result_series.lower(), query_series.lower()
        ).ratio()

        # Issue number match (secondary factor)
        issue_match = 1.0
        if query_issue and result_issue:
            if str(result_issue) == str(query_issue):
                issue_match = 1.0
            else:
                issue_match = 0.3  # Penalize mismatches
        elif query_issue and not result_issue:
            issue_match = 0.5  # Partial penalty for missing issue

        # Weighted score
        return (series_similarity * 0.7) + (issue_match * 0.3)

    def get_source_status(self) -> Dict[str, bool]:
        """Get status of GCD database."""
        return {
            "gcd": self.gcd.is_available(),
        }


# Singleton instance
_unified_search = None


def get_unified_search() -> UnifiedComicSearch:
    """Get unified search service singleton."""
    global _unified_search
    if _unified_search is None:
        _unified_search = UnifiedComicSearch()
    return _unified_search
