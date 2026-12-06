"""
GoCollect API Service.

Provides comic pricing and valuation data from GoCollect.
"""

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)


class GoCollectService:
    """
    Service for interacting with GoCollect API.

    GoCollect provides:
    - Comic pricing data
    - Sales history
    - Market valuations
    - Grade-specific pricing
    """

    BASE_URL = "https://api.gocollect.com/api"

    def __init__(self, api_key: str):
        """
        Initialize GoCollect service.

        Args:
            api_key: GoCollect API key
        """
        self.api_key = api_key
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            }
        )
        self._cache = {}
        self._cache_ttl = timedelta(hours=24)

    def search_comic(
        self,
        series: str,
        issue: str,
        publisher: Optional[str] = None,
        year: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Search for a comic in GoCollect database.

        Args:
            series: Comic series name
            issue: Issue number
            publisher: Publisher name (optional)
            year: Publication year (optional)

        Returns:
            Comic data if found, None otherwise
        """
        cache_key = f"search:{series}:{issue}:{publisher}:{year}"

        if cache_key in self._cache:
            cached_time, cached_data = self._cache[cache_key]
            if datetime.now() - cached_time < self._cache_ttl:
                return cached_data

        try:
            # Try different endpoint patterns
            endpoints_to_try = [
                f"{self.BASE_URL}/comics/search",
                f"{self.BASE_URL}/v1/comics/search",
                f"{self.BASE_URL}/search",
            ]

            params = {
                "series": series,
                "issue": issue,
            }
            if publisher:
                params["publisher"] = publisher
            if year:
                params["year"] = year

            for endpoint in endpoints_to_try:
                try:
                    response = self.session.get(endpoint, params=params, timeout=10)
                    if response.status_code == 200:
                        data = response.json()
                        self._cache[cache_key] = (datetime.now(), data)
                        return data
                    elif response.status_code == 404:
                        continue  # Try next endpoint
                except requests.RequestException:
                    continue

            logger.warning(f"Could not find comic: {series} #{issue}")
            return None

        except Exception as e:
            logger.error(f"GoCollect API error: {e}")
            return None

    def get_pricing(
        self, comic_id: str, grade: Optional[float] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Get pricing data for a specific comic.

        Args:
            comic_id: GoCollect comic ID
            grade: Specific grade to get pricing for (0.5-10.0)

        Returns:
            Pricing data including FMV, sales history
        """
        cache_key = f"pricing:{comic_id}:{grade}"

        if cache_key in self._cache:
            cached_time, cached_data = self._cache[cache_key]
            if datetime.now() - cached_time < self._cache_ttl:
                return cached_data

        try:
            endpoint = f"{self.BASE_URL}/comics/{comic_id}/pricing"
            params = {}
            if grade:
                params["grade"] = grade

            response = self.session.get(endpoint, params=params, timeout=10)

            if response.status_code == 200:
                data = response.json()
                self._cache[cache_key] = (datetime.now(), data)
                return data
            else:
                logger.warning(f"Could not get pricing for comic {comic_id}")
                return None

        except Exception as e:
            logger.error(f"GoCollect pricing API error: {e}")
            return None

    def get_sales_history(
        self, comic_id: str, limit: int = 50
    ) -> Optional[List[Dict[str, Any]]]:
        """
        Get recent sales history for a comic.

        Args:
            comic_id: GoCollect comic ID
            limit: Maximum number of sales to return

        Returns:
            List of recent sales with price, grade, date
        """
        try:
            endpoint = f"{self.BASE_URL}/comics/{comic_id}/sales"
            params = {"limit": limit}

            response = self.session.get(endpoint, params=params, timeout=10)

            if response.status_code == 200:
                return response.json()
            else:
                logger.warning(f"Could not get sales history for comic {comic_id}")
                return None

        except Exception as e:
            logger.error(f"GoCollect sales API error: {e}")
            return None

    def test_connection(self) -> bool:
        """
        Test if API key is valid and service is accessible.

        Returns:
            True if connection successful, False otherwise
        """
        try:
            # Try a simple search
            response = self.session.get(
                f"{self.BASE_URL}/comics/search",
                params={"series": "Amazing Spider-Man", "issue": "1"},
                timeout=5,
            )
            return response.status_code in [
                200,
                404,
            ]  # 404 means endpoint works, just no results
        except Exception as e:
            logger.error(f"GoCollect connection test failed: {e}")
            return False


# Singleton instance
_gocollect_service = None


def get_gocollect_service(api_key: Optional[str] = None) -> Optional[GoCollectService]:
    """
    Get GoCollect service singleton.

    Args:
        api_key: API key (required on first call)

    Returns:
        GoCollectService instance or None if no API key configured
    """
    global _gocollect_service

    if _gocollect_service is None and api_key:
        _gocollect_service = GoCollectService(api_key)

    return _gocollect_service
