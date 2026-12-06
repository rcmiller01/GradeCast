"""
eBay Browse API client for finding comic book listings.

Uses the eBay Browse API to search for comics matching wantlist criteria.
Supports both sandbox and production environments.

Documentation: https://developer.ebay.com/api-docs/buy/browse/overview.html
"""

import base64
import logging
import os
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import httpx
from pydantic import BaseModel

logger = logging.getLogger(__name__)


class EbayListing(BaseModel):
    """eBay listing data."""

    listing_id: str
    title: str
    price: float
    currency: str
    shipping_cost: Optional[float] = None
    total_cost: float
    url: str
    image_url: Optional[str] = None
    seller_name: str
    seller_feedback_score: Optional[int] = None
    seller_feedback_percent: Optional[float] = None
    listing_type: str  # 'FIXED_PRICE' or 'AUCTION'
    condition: Optional[str] = None
    condition_description: Optional[str] = None
    auction_end_time: Optional[datetime] = None
    location: Optional[str] = None
    buy_it_now_available: bool = False
    raw_data: Dict[str, Any]


class EbayBrowseClient:
    """
    eBay Browse API client.

    Handles OAuth token management and item searching.
    """

    def __init__(
        self,
        app_id: Optional[str] = None,
        cert_id: Optional[str] = None,
        dev_id: Optional[str] = None,
        environment: str = "sandbox",
    ):
        """
        Initialize eBay client.

        Args:
            app_id: eBay App ID (Client ID)
            cert_id: eBay Cert ID (Client Secret)
            dev_id: eBay Dev ID
            environment: 'sandbox' or 'production'
        """
        self.app_id = app_id or os.getenv("EBAY_APP_ID")
        self.cert_id = cert_id or os.getenv("EBAY_CERT_ID")
        self.dev_id = dev_id or os.getenv("EBAY_DEV_ID")
        self.environment = environment or os.getenv("EBAY_API_ENV", "sandbox")

        if not all([self.app_id, self.cert_id]):
            raise ValueError("eBay App ID and Cert ID are required")

        # API endpoints
        if self.environment == "production":
            self.oauth_url = "https://api.ebay.com/identity/v1/oauth2/token"
            self.browse_url = "https://api.ebay.com/buy/browse/v1"
        else:
            self.oauth_url = "https://api.sandbox.ebay.com/identity/v1/oauth2/token"
            self.browse_url = "https://api.sandbox.ebay.com/buy/browse/v1"

        # Token cache
        self._access_token: Optional[str] = None
        self._token_expires_at: Optional[datetime] = None

    async def _get_access_token(self) -> str:
        """
        Get OAuth access token (application token).

        Uses client credentials flow for application-level access.
        Token is cached and refreshed when expired.
        """
        # Return cached token if still valid
        if self._access_token and self._token_expires_at:
            if datetime.utcnow() < self._token_expires_at - timedelta(minutes=5):
                return self._access_token

        # Request new token
        credentials = f"{self.app_id}:{self.cert_id}"
        encoded_credentials = base64.b64encode(credentials.encode()).decode()

        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": f"Basic {encoded_credentials}",
        }

        data = {
            "grant_type": "client_credentials",
            "scope": "https://api.ebay.com/oauth/api_scope",
        }

        async with httpx.AsyncClient() as client:
            response = await client.post(
                self.oauth_url, headers=headers, data=data, timeout=10.0
            )
            response.raise_for_status()

            token_data = response.json()
            self._access_token = token_data["access_token"]
            expires_in = token_data.get("expires_in", 7200)  # Default 2 hours
            self._token_expires_at = datetime.utcnow() + timedelta(seconds=expires_in)

            return self._access_token

    async def search(
        self,
        keywords: str,
        category_id: Optional[str] = "63",  # Comic Books category
        max_price: Optional[float] = None,
        condition: Optional[
            str
        ] = None,  # NEW, LIKE_NEW, VERY_GOOD, GOOD, ACCEPTABLE, FOR_PARTS_OR_NOT_WORKING
        listing_type: Optional[str] = None,  # FIXED_PRICE, AUCTION, ALL
        sort: str = "price",  # price, newlyListed, endingSoonest
        limit: int = 50,
        offset: int = 0,
    ) -> List[EbayListing]:
        """
        Search for items on eBay.

        Args:
            keywords: Search keywords (e.g., "Amazing Spider-Man 300")
            category_id: eBay category ID (63 = Comic Books)
            max_price: Maximum price filter
            condition: Item condition filter
            listing_type: Type of listing
            sort: Sort order
            limit: Results per page (max 200)
            offset: Pagination offset

        Returns:
            List of EbayListing objects
        """
        token = await self._get_access_token()

        # Build search query
        filters = []
        if max_price:
            filters.append(f"price:[..{max_price}]")
        if condition:
            filters.append(f"conditions:{{{condition}}}")
        if listing_type and listing_type != "ALL":
            filters.append(f"buyingOptions:{{{listing_type}}}")

        params = {
            "q": keywords,
            "category_ids": category_id,
            "limit": min(limit, 200),
            "offset": offset,
            "sort": sort,
        }

        if filters:
            params["filter"] = ",".join(filters)

        headers = {
            "Authorization": f"Bearer {token}",
            "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
            "X-EBAY-C-ENDUSERCTX": f"affiliateCampaignId=<ePNCampaignId>,affiliateReferenceId=<referenceId>",
        }

        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{self.browse_url}/item_summary/search",
                params=params,
                headers=headers,
                timeout=15.0,
            )

            # Handle rate limiting
            if response.status_code == 429:
                raise Exception("eBay API rate limit exceeded")

            response.raise_for_status()
            data = response.json()

            # Parse results
            listings = []
            for item in data.get("itemSummaries", []):
                listing = self._parse_item_summary(item)
                if listing:
                    listings.append(listing)

            return listings

    def _parse_item_summary(self, item: Dict[str, Any]) -> Optional[EbayListing]:
        """Parse eBay item summary into EbayListing model."""
        try:
            # Extract price
            price_obj = item.get("price", {})
            price_value = float(price_obj.get("value", 0))
            currency = price_obj.get("currency", "USD")

            # Extract shipping
            shipping_options = item.get("shippingOptions", [])
            shipping_cost = None
            if shipping_options:
                shipping_obj = shipping_options[0]
                if shipping_obj.get("shippingCost"):
                    shipping_cost = float(shipping_obj["shippingCost"].get("value", 0))

            total_cost = price_value
            if shipping_cost:
                total_cost += shipping_cost

            # Extract seller info
            seller_name = item.get("seller", {}).get("username", "Unknown")
            seller_feedback = item.get("seller", {}).get("feedbackScore")
            seller_percent = item.get("seller", {}).get("feedbackPercentage")

            # Listing type
            buying_options = item.get("buyingOptions", [])
            if "FIXED_PRICE" in buying_options:
                listing_type = "FIXED_PRICE"
            elif "AUCTION" in buying_options:
                listing_type = "AUCTION"
            else:
                listing_type = "UNKNOWN"

            # Condition
            condition = item.get("condition")
            condition_desc = item.get("conditionDescription")

            # Image
            image_url = None
            if item.get("image"):
                image_url = item["image"].get("imageUrl")

            # Auction end time
            auction_end = None
            if "itemEndDate" in item:
                auction_end = datetime.fromisoformat(
                    item["itemEndDate"].replace("Z", "+00:00")
                )

            return EbayListing(
                listing_id=item["itemId"],
                title=item["title"],
                price=price_value,
                currency=currency,
                shipping_cost=shipping_cost,
                total_cost=total_cost,
                url=item["itemWebUrl"],
                image_url=image_url,
                seller_name=seller_name,
                seller_feedback_score=seller_feedback,
                seller_feedback_percent=seller_percent,
                listing_type=listing_type,
                condition=condition,
                condition_description=condition_desc,
                auction_end_time=auction_end,
                location=item.get("itemLocation", {}).get("city"),
                buy_it_now_available="FIXED_PRICE" in buying_options,
                raw_data=item,
            )
        except (KeyError, ValueError, TypeError) as e:
            logger.warning(f"Failed to parse eBay item: {e}", exc_info=True)
            return None

    async def get_item(self, item_id: str) -> Optional[EbayListing]:
        """
        Get detailed information about a specific item.

        Args:
            item_id: eBay item ID

        Returns:
            EbayListing or None if not found
        """
        token = await self._get_access_token()

        headers = {
            "Authorization": f"Bearer {token}",
            "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
        }

        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{self.browse_url}/item/{item_id}", headers=headers, timeout=10.0
            )

            if response.status_code == 404:
                return None

            response.raise_for_status()
            item = response.json()

            # Convert to item summary format
            summary = {
                "itemId": item["itemId"],
                "title": item["title"],
                "price": item.get("price"),
                "shippingOptions": item.get("shippingOptions"),
                "seller": item.get("seller"),
                "buyingOptions": item.get("buyingOptions"),
                "condition": item.get("condition"),
                "conditionDescription": item.get("conditionDescription"),
                "image": item.get("image"),
                "itemWebUrl": item.get("itemWebUrl"),
                "itemLocation": item.get("itemLocation"),
            }

            return self._parse_item_summary(summary)


# Singleton instance
_ebay_client: Optional[EbayBrowseClient] = None


def get_ebay_client() -> EbayBrowseClient:
    """Get or create the global eBay client instance."""
    global _ebay_client
    if _ebay_client is None:
        _ebay_client = EbayBrowseClient()
    return _ebay_client
