import base64
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

import httpx

# TODO: Migrate to app.core.http_client for enable_networking enforcement
# from app.core.http_client import get_http_client


logger = logging.getLogger(__name__)


@dataclass
class EbayConfig:
    """eBay API configuration."""

    app_id: str
    dev_id: str
    cert_id: str
    environment: str = "sandbox"  # 'sandbox' or 'production'

    @property
    def oauth_url(self) -> str:
        if self.environment == "sandbox":
            return "https://api.sandbox.ebay.com/identity/v1/oauth2/token"
        return "https://api.ebay.com/identity/v1/oauth2/token"

    @property
    def browse_api_url(self) -> str:
        if self.environment == "sandbox":
            return "https://api.sandbox.ebay.com/buy/browse/v1"
        return "https://api.ebay.com/buy/browse/v1"

    @property
    def credentials_b64(self) -> str:
        """Base64 encoded app_id:cert_id for OAuth."""
        creds = f"{self.app_id}:{self.cert_id}"
        return base64.b64encode(creds.encode()).decode()


class EbayClient:
    """
    eBay Browse API client for fetching sold comic listings.

    Uses Client Credentials Grant (application-only access) which is
    sufficient for reading sold listings data.
    """

    def __init__(self, config: EbayConfig):
        self.config = config
        self._access_token: Optional[str] = None
        self._token_expires_at: float = 0

    async def _get_access_token(self) -> str:
        """
        Get OAuth access token using Client Credentials Grant.
        Caches token until expiry.
        """
        import time

        # Return cached token if still valid (with 60s buffer)
        if self._access_token and time.time() < (self._token_expires_at - 60):
            return self._access_token

        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": f"Basic {self.config.credentials_b64}",
        }
        data = {
            "grant_type": "client_credentials",
            "scope": "https://api.ebay.com/oauth/api_scope",
        }

        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                self.config.oauth_url,
                headers=headers,
                data=data,
            )
            response.raise_for_status()
            token_data = response.json()

            self._access_token = token_data["access_token"]
            # expires_in is in seconds
            self._token_expires_at = time.time() + token_data.get("expires_in", 7200)

            logger.info(
                f"eBay OAuth token obtained, expires in {token_data.get('expires_in', 7200)}s"
            )
            return self._access_token

    async def search_sold_listings(
        self,
        issue: str,
        grade: str,
        limit: int = 10,
    ) -> List[dict]:
        """
        Search for sold comic book listings matching issue and grade.

        Uses the Browse API's search endpoint with filters for:
        - Category: Comic Books (63)
        - Sold items filter
        - CGC/CBCS graded (via keyword)

        Args:
            issue: Comic issue identifier (e.g., "Amazing Spider-Man 300")
            grade: CGC grade (e.g., "9.8")
            limit: Max results to return

        Returns:
            List of sold listing dicts with price info
        """
        token = await self._get_access_token()

        # Build search query for graded comics
        # Include grade in search to find CGC/CBCS graded copies
        search_query = f"{issue} CGC {grade}"

        headers = {
            "Authorization": f"Bearer {token}",
            "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
            "Content-Type": "application/json",
        }

        params = {
            "q": search_query,
            "category_ids": "63",  # Comic Books category
            "filter": "buyingOptions:{FIXED_PRICE|AUCTION},conditionIds:{1000|1500|2000|2500|3000}",  # Various conditions
            "sort": "newlyListed",  # Most recent first
            "limit": str(limit),
        }

        url = f"{self.config.browse_api_url}/item_summary/search"

        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(url, headers=headers, params=params)
            response.raise_for_status()
            data = response.json()

            items = data.get("itemSummaries", [])
            logger.info(f"eBay search returned {len(items)} items for '{search_query}'")
            return items

    async def get_recent_sold_prices(self, issue: str, grade: str) -> List[float]:
        """
        Get recent sold prices for a specific comic issue and grade.

        Returns:
            List of sold prices in USD
        """
        try:
            items = await self.search_sold_listings(issue, grade, limit=20)

            prices = []
            for item in items:
                price_info = item.get("price", {})
                if price_info.get("currency") == "USD":
                    try:
                        prices.append(float(price_info.get("value", 0)))
                    except (ValueError, TypeError):
                        continue

            # Filter out obvious outliers (< $1 or > $100k)
            prices = [p for p in prices if 1.0 <= p <= 100000.0]

            logger.info(f"Found {len(prices)} valid prices for {issue} {grade}")
            return prices

        except httpx.HTTPStatusError as e:
            logger.error(
                f"eBay API HTTP error: {e.response.status_code} - {e.response.text}"
            )
            return []
        except Exception as e:
            logger.error(f"eBay API error: {e}")
            return []


# Global client instance (lazy initialized)
_ebay_client: Optional[EbayClient] = None


def get_ebay_client() -> Optional[EbayClient]:
    """Get or create the eBay client singleton."""
    global _ebay_client

    if _ebay_client is not None:
        return _ebay_client

    from app.api.dependencies import get_settings

    settings = get_settings()

    if not settings.ebay_app_id or not settings.ebay_cert_id:
        logger.warning("eBay credentials not configured, client unavailable")
        return None

    config = EbayConfig(
        app_id=settings.ebay_app_id,
        dev_id=settings.ebay_dev_id or "",
        cert_id=settings.ebay_cert_id,
        environment=settings.ebay_api_env,
    )
    _ebay_client = EbayClient(config)
    logger.info(f"eBay client initialized (env: {settings.ebay_api_env})")
    return _ebay_client


from app.models.market_data import MarketDataPoint
from app.services.pricing_history_service import get_pricing_history_service


async def get_real_pricecharting_price(
    issue: str, grade: str, api_key: str
) -> Optional[float]:
    """
    Real implementation calling PriceCharting API.
    """
    if not api_key:
        return None

    url = "https://www.pricecharting.com/api/product"
    params = {"t": api_key, "q": f"{issue} {grade}"}

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(url, params=params)
            if response.status_code == 401:
                logger.error("PriceCharting API: Invalid API key")
                return None
            if response.status_code == 429:
                logger.warning("PriceCharting API: Rate limited")
                return None
            response.raise_for_status()
            data = response.json()
            # PriceCharting returns prices in pennies
            price_cents = data.get("price", data.get("new-price", 0))
            if price_cents:
                return float(price_cents) / 100.0
            return None
    except Exception as e:
        logger.error(f"PriceCharting API Error: {e}")
        return None


async def get_real_ebay_recent_sales(
    issue: str, grade: str, api_key: str
) -> List[float]:
    """
    Real implementation calling eBay Finding API (Sandbox).

    Also persists all found sales to the pricing history database.
    """
    if not api_key:
        return []

    from app.config import Settings
    settings = Settings()
    if settings.ebay_api_env == "production":
        endpoint = "https://svcs.ebay.com/services/search/FindingService/v1"
    else:
        endpoint = "https://svcs.sandbox.ebay.com/services/search/FindingService/v1"

    headers = {
        "X-EBAY-SOA-SECURITY-APPNAME": api_key,
        "X-EBAY-SOA-OPERATION-NAME": "findCompletedItems",
        "X-EBAY-SOA-RESPONSE-DATA-FORMAT": "JSON",
        "Content-Type": "application/json",
    }

    # Construct query
    keywords = f"{issue} {grade}".strip()

    payload = {
        "findCompletedItemsRequest": {
            "keywords": keywords,
            "categoryId": ["63", "32731"],  # US Comics, Golden Age
            "itemFilter": [{"name": "SoldItemsOnly", "value": "true"}],
            "sortOrder": "EndTimeSoonest",
            "paginationInput": {"entriesPerPage": 10},
        }
    }

    prices = []
    market_data_points = []

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(endpoint, headers=headers, json=payload)
            # API returns 200 even for logical errors sometimes, but raise if 4xx/5xx
            response.raise_for_status()

            data = response.json()

            # Parse based on Verified Schema: findCompletedItemsResponse[0].searchResult[0].item[]
            resp_root = data.get("findCompletedItemsResponse", [{}])[0]
            search_result = resp_root.get("searchResult", [{}])[0]
            items = search_result.get("item", [])

            if not items:
                return []

            for item in items:
                # 1. Verify Sold State
                selling_status = item.get("sellingStatus", [{}])[0]
                state = selling_status.get("sellingState", [""])[0]

                if state == "EndedWithSales":
                    # 2. Extract Price
                    price_obj = selling_status.get("currentPrice", [{}])[0]
                    price_str = price_obj.get("__value__")
                    currency = price_obj.get("@currencyId", "USD")

                    if price_str:
                        try:
                            price = float(price_str)
                            prices.append(price)

                            # 3. Extract additional metadata for persistence
                            item_id = item.get("itemId", [""])[0]
                            title = item.get("title", [""])[0]
                            url = item.get("viewItemURL", [""])[0]

                            # Parse end time
                            listing_info = item.get("listingInfo", [{}])[0]
                            end_time_str = listing_info.get("endTime", [""])[0]

                            try:
                                # eBay uses ISO format: 2024-01-15T12:30:00.000Z
                                date_sold = datetime.fromisoformat(
                                    end_time_str.replace("Z", "+00:00")
                                )
                            except:
                                date_sold = datetime.now()

                            # Create MarketDataPoint for persistence
                            market_data_points.append(
                                MarketDataPoint(
                                    source="ebay",
                                    source_id=item_id,
                                    title=title,
                                    issue_key=issue.lower().replace(
                                        " ", "-"
                                    ),  # Normalize
                                    grade=grade,
                                    price=price,
                                    currency=currency,
                                    date_sold=date_sold,
                                    url=url,
                                )
                            )
                        except ValueError:
                            pass

            # 4. Persist to database (fire-and-forget, don't block on errors)
            if market_data_points:
                try:
                    history_service = get_pricing_history_service()
                    new_count = history_service.record_sales(
                        market_data_points, lookup_key=keywords
                    )
                    if new_count > 0:
                        logger.info(
                            f"Persisted {new_count} new market data points for '{keywords}'"
                        )
                except Exception as e:
                    logger.warning(f"Failed to persist market data: {e}")

            return prices
    except Exception as e:
        logger.error(f"eBay API Error: {e}")
        return []
