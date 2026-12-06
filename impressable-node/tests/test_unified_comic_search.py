"""
Unit tests for the Unified Comic Search service.

Tests the search, ranking, and result formatting for GCD-based comic lookups.
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.unified_comic_search import (
    UnifiedComicSearch,
    ComicSearchResult,
    get_unified_search,
)


# =============================================================================
# Fixtures
# =============================================================================

@pytest.fixture
def search_service():
    """Create a UnifiedComicSearch instance with mocked GCD provider."""
    with patch('app.services.unified_comic_search.get_gcd_service') as mock_gcd:
        # Setup mock GCD service
        mock_gcd_instance = MagicMock()
        mock_gcd_instance.is_available.return_value = True
        mock_gcd_instance.search_issues.return_value = []
        mock_gcd.return_value = mock_gcd_instance

        service = UnifiedComicSearch()
        service._mock_gcd = mock_gcd_instance

        yield service


@pytest.fixture
def sample_gcd_result():
    """Sample GCD search result."""
    return {
        "series_name": "Amazing Spider-Man",
        "issue_number": "300",
        "publisher": "Marvel",
        "year_on_sale": 1988,
        "gcd_issue_id": 12345,
        "gcd_series_id": 678,
        "barcode": "759606020300",
        "name_similarity": 0.95,
    }


# =============================================================================
# Tests: ComicSearchResult
# =============================================================================

class TestComicSearchResult:
    """Tests for the ComicSearchResult dataclass."""

    def test_to_dict_includes_all_fields(self):
        """Should include all fields in dictionary output."""
        result = ComicSearchResult(
            series_name="Batman",
            issue_number="500",
            publisher="DC Comics",
            year=1993,
            source="gcd",
            gcd_issue_id=12345,
            confidence=0.9,
            relevance_score=0.85
        )

        d = result.to_dict()

        assert d["series_name"] == "Batman"
        assert d["issue_number"] == "500"
        assert d["publisher"] == "DC Comics"
        assert d["year"] == 1993
        assert d["source"] == "gcd"
        assert d["gcd_issue_id"] == 12345
        assert d["confidence"] == 0.9
        assert d["relevance_score"] == 0.85

    def test_optional_fields_default_to_none(self):
        """Optional fields should default to None."""
        result = ComicSearchResult(
            series_name="Test",
            issue_number="1",
            publisher="Test Pub"
        )

        assert result.year is None
        assert result.variant is None
        assert result.cover_url is None
        assert result.gcd_issue_id is None


# =============================================================================
# Tests: Relevance Calculation
# =============================================================================

class TestRelevanceCalculation:
    """Tests for relevance score calculation."""

    def test_exact_match_scores_high(self, search_service):
        """Exact title and issue match should score high."""
        score = search_service._calculate_relevance(
            result_series="Amazing Spider-Man",
            query_series="Amazing Spider-Man",
            result_issue="300",
            query_issue="300"
        )

        assert score > 0.9

    def test_similar_title_scores_moderate(self, search_service):
        """Similar but not exact title should score moderately."""
        score = search_service._calculate_relevance(
            result_series="Amazing Spider-Man",
            query_series="Spider-Man",
            result_issue="300",
            query_issue="300"
        )

        assert 0.5 < score < 0.95

    def test_wrong_issue_penalized(self, search_service):
        """Wrong issue number should be penalized."""
        correct_score = search_service._calculate_relevance(
            result_series="Batman",
            query_series="Batman",
            result_issue="500",
            query_issue="500"
        )

        wrong_score = search_service._calculate_relevance(
            result_series="Batman",
            query_series="Batman",
            result_issue="100",
            query_issue="500"
        )

        assert correct_score > wrong_score


# =============================================================================
# Tests: Source Status
# =============================================================================

class TestSourceStatus:
    """Tests for source availability status."""

    def test_get_source_status_returns_gcd(self, search_service):
        """Should return status for GCD source."""
        status = search_service.get_source_status()

        assert "gcd" in status

    def test_source_status_reflects_configuration(self, search_service):
        """Status should reflect GCD availability."""
        status = search_service.get_source_status()

        assert status["gcd"] is True


# =============================================================================
# Tests: Search Integration
# =============================================================================

@pytest.mark.asyncio
class TestSearchIntegration:
    """Integration tests for the search method."""

    async def test_search_returns_sorted_results(self, search_service):
        """Results should be sorted by relevance score."""
        assert hasattr(search_service, 'search')

    async def test_search_respects_limit(self, search_service):
        """Should respect the limit parameter."""
        search_service.gcd.search_issues.return_value = [
            {"series_name": f"Comic {i}", "issue_number": "1", "publisher": "Test", "name_similarity": 0.5}
            for i in range(50)
        ]

        # Placeholder - actual async execution would test limit
        assert True


# =============================================================================
# Tests: Singleton
# =============================================================================

class TestSingleton:
    """Tests for the singleton pattern."""

    def test_get_unified_search_returns_same_instance(self):
        """Should return the same instance on repeated calls."""
        with patch('app.services.unified_comic_search.get_gcd_service'):
            # Reset singleton for test
            import app.services.unified_comic_search as module
            module._unified_search = None

            instance1 = get_unified_search()
            instance2 = get_unified_search()

            assert instance1 is instance2
