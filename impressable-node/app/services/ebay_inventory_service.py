"""
eBay Sell Inventory API Service

Integrates with eBay's Sell Inventory API to:
- Create/update inventory items
- Create offers with pricing and shipping
- Publish offers to list items for sale
- Sync listing status back to local inventory

Uses OAuth 2.0 Client Credentials flow for sandbox/production.
"""

import os
import logging
import httpx
import base64
from typing import Optional, Dict, Any, List
from datetime import datetime, timedelta
from dataclasses import dataclass
from enum import Enum

# Load environment variables
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

logger = logging.getLogger(__name__)


class EbayEnvironment(str, Enum):
    """eBay API environment."""
    SANDBOX = "sandbox"
    PRODUCTION = "production"


@dataclass
class EbayToken:
    """OAuth token with expiration tracking."""
    access_token: str
    expires_at: datetime
    
    @property
    def is_expired(self) -> bool:
        return datetime.utcnow() >= self.expires_at - timedelta(minutes=5)


@dataclass
class EbayInventoryItem:
    """Representation of an eBay inventory item."""
    sku: str
    title: str
    description: str
    condition: str  # "NEW", "LIKE_NEW", "VERY_GOOD", "GOOD", "ACCEPTABLE"
    condition_description: Optional[str] = None
    image_urls: List[str] = None
    aspects: Dict[str, List[str]] = None  # e.g., {"Publisher": ["Marvel"], "Year": ["1963"]}
    quantity: int = 1
    
    def __post_init__(self):
        if self.image_urls is None:
            self.image_urls = []
        if self.aspects is None:
            self.aspects = {}


@dataclass
class EbayOffer:
    """Representation of an eBay offer (price, shipping, etc.)."""
    sku: str
    marketplace_id: str = "EBAY_US"
    format: str = "FIXED_PRICE"  # or "AUCTION"
    price: float = 0.0
    currency: str = "USD"
    quantity: int = 1
    listing_duration: str = "GTC"  # Good 'Til Cancelled
    category_id: Optional[str] = None
    fulfillment_policy_id: Optional[str] = None
    payment_policy_id: Optional[str] = None
    return_policy_id: Optional[str] = None


class EbayInventoryService:
    """
    eBay Sell Inventory API client.
    
    Handles OAuth, inventory item creation, offer management, and publishing.
    """
    
    SANDBOX_AUTH_URL = "https://api.sandbox.ebay.com/identity/v1/oauth2/token"
    SANDBOX_API_URL = "https://api.sandbox.ebay.com"
    PRODUCTION_AUTH_URL = "https://api.ebay.com/identity/v1/oauth2/token"
    PRODUCTION_API_URL = "https://api.ebay.com"
    
    # OAuth scopes for Client Credentials flow (app-level, for search/pricing)
    CLIENT_CREDENTIALS_SCOPES = [
        "https://api.ebay.com/oauth/api_scope",
    ]
    
    # Full scopes needed for Sell Inventory API (requires user authorization)
    SELL_INVENTORY_SCOPES = [
        "https://api.ebay.com/oauth/api_scope/sell.inventory",
        "https://api.ebay.com/oauth/api_scope/sell.inventory.readonly",
        "https://api.ebay.com/oauth/api_scope/sell.account",
        "https://api.ebay.com/oauth/api_scope/sell.account.readonly",
    ]
    
    # Sandbox and Production consent URLs
    SANDBOX_CONSENT_URL = "https://auth.sandbox.ebay.com/oauth2/authorize"
    PRODUCTION_CONSENT_URL = "https://auth.ebay.com/oauth2/authorize"
    
    def __init__(self, environment: EbayEnvironment = EbayEnvironment.SANDBOX):
        self.environment = environment
        self._app_token: Optional[EbayToken] = None  # Client credentials token (for search)
        self._user_tokens: Dict[str, EbayToken] = {}  # User tokens keyed by user_id
        
        # Load credentials from environment
        if environment == EbayEnvironment.SANDBOX:
            self.app_id = os.getenv("EBAY_SBX_APP_ID", "")
            self.dev_id = os.getenv("EBAY_SBX_DEV_ID", "")
            self.cert_id = os.getenv("EBAY_SBX_CERT_ID", "")
            self.redirect_uri = os.getenv("EBAY_SBX_REDIRECT_URI", "")
            self.auth_url = self.SANDBOX_AUTH_URL
            self.api_url = self.SANDBOX_API_URL
            self.consent_url = self.SANDBOX_CONSENT_URL
        else:
            self.app_id = os.getenv("EBAY_APP_ID", "")
            self.dev_id = os.getenv("EBAY_DEV_ID", "")
            self.cert_id = os.getenv("EBAY_CERT_ID", "")
            self.redirect_uri = os.getenv("EBAY_REDIRECT_URI", "")
            self.auth_url = self.PRODUCTION_AUTH_URL
            self.api_url = self.PRODUCTION_API_URL
            self.consent_url = self.PRODUCTION_CONSENT_URL
        
        if not all([self.app_id, self.cert_id]):
            logger.warning(f"eBay {environment.value} credentials not fully configured")
    
    @property
    def is_configured(self) -> bool:
        """Check if eBay credentials are configured."""
        return bool(self.app_id and self.cert_id)
    
    # =========================================================================
    # Client Credentials Flow (App-level token for search/pricing)
    # =========================================================================
    
    async def _get_app_token(self) -> str:
        """Get or refresh app-level OAuth token using Client Credentials flow."""
        if self._app_token and not self._app_token.is_expired:
            return self._app_token.access_token
        
        # Base64 encode credentials
        credentials = f"{self.app_id}:{self.cert_id}"
        encoded_creds = base64.b64encode(credentials.encode()).decode()
        
        async with httpx.AsyncClient() as client:
            response = await client.post(
                self.auth_url,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Authorization": f"Basic {encoded_creds}",
                },
                data={
                    "grant_type": "client_credentials",
                    "scope": " ".join(self.CLIENT_CREDENTIALS_SCOPES),
                },
            )
            
            if response.status_code != 200:
                logger.error(f"eBay OAuth failed: {response.status_code} - {response.text}")
                raise Exception(f"eBay OAuth failed: {response.text}")
            
            data = response.json()
            expires_in = data.get("expires_in", 7200)
            
            self._app_token = EbayToken(
                access_token=data["access_token"],
                expires_at=datetime.utcnow() + timedelta(seconds=expires_in),
            )
            
            logger.info(f"eBay app token obtained, expires in {expires_in}s")
            return self._app_token.access_token
    
    # For backward compatibility
    async def _get_token(self) -> str:
        """Alias for _get_app_token for backward compatibility."""
        return await self._get_app_token()
    
    # =========================================================================
    # Authorization Code Flow (User-level token for listing/selling)
    # =========================================================================
    
    def get_consent_url(self, state: str = "") -> str:
        """
        Generate the eBay consent URL for user authorization.
        
        The user should be redirected to this URL to grant permissions.
        After consent, eBay redirects back to redirect_uri with an auth code.
        
        Args:
            state: Optional state parameter for CSRF protection
            
        Returns:
            URL to redirect user to for eBay authorization
        """
        from urllib.parse import urlencode
        
        params = {
            "client_id": self.app_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": " ".join(self.SELL_INVENTORY_SCOPES),
        }
        
        if state:
            params["state"] = state
        
        return f"{self.consent_url}?{urlencode(params)}"
    
    async def exchange_auth_code(self, auth_code: str, user_id: str) -> Dict[str, Any]:
        """
        Exchange authorization code for user access token.
        
        Called after user is redirected back from eBay with auth code.
        
        Args:
            auth_code: The authorization code from eBay callback
            user_id: Local user ID to associate with this token
            
        Returns:
            Dict with access_token, refresh_token, expires_in
        """
        credentials = f"{self.app_id}:{self.cert_id}"
        encoded_creds = base64.b64encode(credentials.encode()).decode()
        
        async with httpx.AsyncClient() as client:
            response = await client.post(
                self.auth_url,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Authorization": f"Basic {encoded_creds}",
                },
                data={
                    "grant_type": "authorization_code",
                    "code": auth_code,
                    "redirect_uri": self.redirect_uri,
                },
            )
            
            if response.status_code != 200:
                logger.error(f"eBay token exchange failed: {response.status_code} - {response.text}")
                raise Exception(f"eBay token exchange failed: {response.text}")
            
            data = response.json()
            expires_in = data.get("expires_in", 7200)
            
            # Store user token in memory (should be persisted to DB in production)
            self._user_tokens[user_id] = EbayToken(
                access_token=data["access_token"],
                expires_at=datetime.utcnow() + timedelta(seconds=expires_in),
            )
            
            logger.info(f"eBay user token obtained for user {user_id}")
            
            return {
                "access_token": data["access_token"],
                "refresh_token": data.get("refresh_token"),
                "expires_in": expires_in,
                "token_type": data.get("token_type", "Bearer"),
            }
    
    async def refresh_user_token(self, refresh_token: str, user_id: str) -> Dict[str, Any]:
        """
        Refresh an expired user token.
        
        Args:
            refresh_token: The refresh token from initial authorization
            user_id: Local user ID
            
        Returns:
            Dict with new access_token, refresh_token, expires_in
        """
        credentials = f"{self.app_id}:{self.cert_id}"
        encoded_creds = base64.b64encode(credentials.encode()).decode()
        
        async with httpx.AsyncClient() as client:
            response = await client.post(
                self.auth_url,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Authorization": f"Basic {encoded_creds}",
                },
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "scope": " ".join(self.SELL_INVENTORY_SCOPES),
                },
            )
            
            if response.status_code != 200:
                logger.error(f"eBay token refresh failed: {response.status_code} - {response.text}")
                raise Exception(f"eBay token refresh failed: {response.text}")
            
            data = response.json()
            expires_in = data.get("expires_in", 7200)
            
            # Update stored token
            self._user_tokens[user_id] = EbayToken(
                access_token=data["access_token"],
                expires_at=datetime.utcnow() + timedelta(seconds=expires_in),
            )
            
            logger.info(f"eBay user token refreshed for user {user_id}")
            
            return {
                "access_token": data["access_token"],
                "refresh_token": data.get("refresh_token", refresh_token),
                "expires_in": expires_in,
            }
    
    def get_user_token(self, user_id: str) -> Optional[str]:
        """Get the stored user token if valid."""
        token = self._user_tokens.get(user_id)
        if token and not token.is_expired:
            return token.access_token
        return None
    
    def set_user_token(self, user_id: str, access_token: str, expires_in: int = 7200):
        """Manually set a user token (for loading from DB)."""
        self._user_tokens[user_id] = EbayToken(
            access_token=access_token,
            expires_at=datetime.utcnow() + timedelta(seconds=expires_in),
        )

    
    async def _request(
        self,
        method: str,
        endpoint: str,
        json_data: Optional[Dict] = None,
        params: Optional[Dict] = None,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Make authenticated API request.
        
        Args:
            method: HTTP method
            endpoint: API endpoint
            json_data: Optional JSON body
            params: Optional query params
            user_id: Optional user ID to use user-level token. 
                     If None, uses app-level token (Client Credentials).
        """
        if user_id:
            token = self.get_user_token(user_id)
            if not token:
                raise Exception(f"No valid token found for user {user_id}. Please authorize eBay access.")
        else:
            token = await self._get_app_token()
        
        url = f"{self.api_url}{endpoint}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Content-Language": "en-US",
        }
        
        async with httpx.AsyncClient() as client:
            response = await client.request(
                method=method,
                url=url,
                headers=headers,
                json=json_data,
                params=params,
                timeout=30.0,
            )
            
            # Log request details for debugging
            logger.debug(f"eBay API {method} {endpoint}: {response.status_code}")
            
            if response.status_code == 204:
                return {"success": True}
            
            if response.status_code >= 400:
                error_data = response.json() if response.text else {}
                logger.error(f"eBay API error: {response.status_code} - {error_data}")
                raise Exception(f"eBay API error: {response.status_code} - {error_data}")
            
            return response.json() if response.text else {"success": True}
    
    # =========================================================================
    # Inventory Item Methods
    # =========================================================================
    
    async def create_or_update_inventory_item(self, item: EbayInventoryItem, user_id: str) -> Dict[str, Any]:
        """
        Create or update an inventory item.
        
        PUT /sell/inventory/v1/inventory_item/{sku}
        """
        payload = {
            "product": {
                "title": item.title,
                "description": item.description,
                "imageUrls": item.image_urls,
            },
            "condition": item.condition,
            "availability": {
                "shipToLocationAvailability": {
                    "quantity": item.quantity,
                }
            },
        }
        
        if item.condition_description:
            payload["conditionDescription"] = item.condition_description
        
        if item.aspects:
            payload["product"]["aspects"] = item.aspects
        
        result = await self._request(
            "PUT",
            f"/sell/inventory/v1/inventory_item/{item.sku}",
            json_data=payload,
            user_id=user_id
        )
        
        logger.info(f"Created/updated eBay inventory item: {item.sku}")
        return result
    
    async def get_inventory_item(self, sku: str, user_id: str) -> Dict[str, Any]:
        """
        Get an inventory item by SKU.
        
        GET /sell/inventory/v1/inventory_item/{sku}
        """
        return await self._request("GET", f"/sell/inventory/v1/inventory_item/{sku}", user_id=user_id)
    
    async def delete_inventory_item(self, sku: str, user_id: str) -> Dict[str, Any]:
        """
        Delete an inventory item.
        
        DELETE /sell/inventory/v1/inventory_item/{sku}
        """
        return await self._request("DELETE", f"/sell/inventory/v1/inventory_item/{sku}", user_id=user_id)
    
    async def list_inventory_items(self, user_id: str, limit: int = 25, offset: int = 0) -> Dict[str, Any]:
        """
        List inventory items.
        
        GET /sell/inventory/v1/inventory_item
        """
        return await self._request(
            "GET",
            "/sell/inventory/v1/inventory_item",
            params={"limit": limit, "offset": offset},
            user_id=user_id
        )
    
    # =========================================================================
    # Offer Methods
    # =========================================================================
    
    async def create_offer(self, offer: EbayOffer, user_id: str) -> Dict[str, Any]:
        """
        Create an offer for an inventory item.
        
        POST /sell/inventory/v1/offer
        """
        payload = {
            "sku": offer.sku,
            "marketplaceId": offer.marketplace_id,
            "format": offer.format,
            "pricingSummary": {
                "price": {
                    "value": str(offer.price),
                    "currency": offer.currency,
                }
            },
            "availableQuantity": offer.quantity,
            "listingDuration": offer.listing_duration,
        }
        
        if offer.category_id:
            payload["categoryId"] = offer.category_id
        
        if offer.fulfillment_policy_id:
            payload["listingPolicies"] = payload.get("listingPolicies", {})
            payload["listingPolicies"]["fulfillmentPolicyId"] = offer.fulfillment_policy_id
        
        if offer.payment_policy_id:
            payload["listingPolicies"] = payload.get("listingPolicies", {})
            payload["listingPolicies"]["paymentPolicyId"] = offer.payment_policy_id
        
        if offer.return_policy_id:
            payload["listingPolicies"] = payload.get("listingPolicies", {})
            payload["listingPolicies"]["returnPolicyId"] = offer.return_policy_id
        
        result = await self._request("POST", "/sell/inventory/v1/offer", json_data=payload, user_id=user_id)
        
        logger.info(f"Created eBay offer for SKU: {offer.sku}")
        return result
    
    async def get_offers(self, sku: str, user_id: str) -> Dict[str, Any]:
        """
        Get offers for an inventory item.
        
        GET /sell/inventory/v1/offer
        """
        return await self._request(
            "GET",
            "/sell/inventory/v1/offer",
            params={"sku": sku},
            user_id=user_id
        )
    
    async def publish_offer(self, offer_id: str, user_id: str) -> Dict[str, Any]:
        """
        Publish an offer to make it live.
        
        POST /sell/inventory/v1/offer/{offerId}/publish
        """
        result = await self._request(
            "POST",
            f"/sell/inventory/v1/offer/{offer_id}/publish",
            user_id=user_id
        )
        
        logger.info(f"Published eBay offer: {offer_id}")
        return result
    
    async def withdraw_offer(self, offer_id: str, user_id: str) -> Dict[str, Any]:
        """
        Withdraw (end) a published offer.
        
        POST /sell/inventory/v1/offer/{offerId}/withdraw
        """
        return await self._request(
            "POST",
            f"/sell/inventory/v1/offer/{offer_id}/withdraw",
            user_id=user_id
        )
    
    # =========================================================================
    # Helper Methods
    # =========================================================================
    
    def grade_to_condition(self, grade: float) -> str:
        """
        Convert comic grade to eBay condition.
        
        eBay Condition Reference:
        - NEW: 9.8+
        - LIKE_NEW: 9.0-9.7
        - VERY_GOOD: 7.0-8.9
        - GOOD: 4.0-6.9
        - ACCEPTABLE: below 4.0
        """
        if grade >= 9.8:
            return "NEW"
        elif grade >= 9.0:
            return "LIKE_NEW"
        elif grade >= 7.0:
            return "VERY_GOOD"
        elif grade >= 4.0:
            return "GOOD"
        else:
            return "ACCEPTABLE"
    
    async def create_listing_from_collection_item(
        self,
        item_id: str,
        title: str,
        description: str,
        grade: float,
        price: float,
        user_id: str,
        image_urls: List[str] = None,
        publisher: str = None,
        issue_number: str = None,
    ) -> Dict[str, Any]:
        """
        Convenience method to create a complete eBay listing from a collection item.
        
        1. Creates inventory item
        2. Creates offer with pricing
        3. Returns offer_id for publishing
        """
        # Generate SKU from item ID
        sku = f"COMIC-{item_id}"
        
        # Build aspects
        aspects = {}
        if publisher:
            aspects["Publisher"] = [publisher]
        if issue_number:
            aspects["Issue Number"] = [issue_number]
        
        # Create inventory item
        inventory_item = EbayInventoryItem(
            sku=sku,
            title=title[:80],  # eBay title limit
            description=description,
            condition=self.grade_to_condition(grade),
            condition_description=f"Grade: {grade:.1f}",
            image_urls=image_urls or [],
            aspects=aspects,
            quantity=1,
        )
        
        await self.create_or_update_inventory_item(inventory_item, user_id=user_id)
        
        # Create offer
        offer = EbayOffer(
            sku=sku,
            price=price,
            quantity=1,
        )
        
        offer_result = await self.create_offer(offer, user_id=user_id)
        
        return {
            "sku": sku,
            "offer_id": offer_result.get("offerId"),
            "status": "ready_to_publish",
        }


# Singleton instance
_ebay_service: Optional[EbayInventoryService] = None


def get_ebay_service(environment: EbayEnvironment = EbayEnvironment.SANDBOX) -> EbayInventoryService:
    """Get the eBay inventory service singleton."""
    global _ebay_service
    if _ebay_service is None or _ebay_service.environment != environment:
        _ebay_service = EbayInventoryService(environment)
    return _ebay_service
