"""
Unit tests for the eBay Browse API client.

Tests OAuth token management and listing parsing.
"""
import pytest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch, MagicMock

from app.services.ebay_client import (
    EbayBrowseClient,
    EbayListing,
    get_ebay_client,
)


# =============================================================================
# Fixtures
# =============================================================================

@pytest.fixture
def sample_item_summary():
    """Sample eBay item summary response."""
    return {
        "itemId": "v1|123456789|0",
        "title": "Amazing Spider-Man #300 CGC 9.8 First Venom",
        "price": {
            "value": "500.00",
            "currency": "USD"
        },
        "shippingOptions": [{
            "shippingCost": {
                "value": "15.00",
                "currency": "USD"
            },
            "shippingCostType": "FIXED"
        }],
        "seller": {
            "username": "comic_seller_99",
            "feedbackScore": 1250,
            "feedbackPercentage": "99.5"
        },
        "buyingOptions": ["FIXED_PRICE"],
        "condition": "Graded",
        "conditionDescription": "CGC 9.8 NM/MT White Pages",
        "image": {
            "imageUrl": "https://i.ebayimg.com/images/g/xyz/s-l1600.jpg"
        },
        "itemWebUrl": "https://www.ebay.com/itm/123456789",
        "itemLocation": {
            "city": "New York",
            "country": "US"
        }
    }


@pytest.fixture
def sample_auction_item():
    """Sample eBay auction item."""
    return {
        "itemId": "v1|987654321|0",
        "title": "Batman #1 Golden Age Comic",
        "price": {
            "value": "1000.00",
            "currency": "USD"
        },
        "shippingOptions": [],
        "seller": {
            "username": "vintage_comics",
            "feedbackScore": 500,
            "feedbackPercentage": "98.0"
        },
        "buyingOptions": ["AUCTION"],
        "condition": "Good",
        "itemEndDate": "2026-02-15T18:00:00Z",
        "itemWebUrl": "https://www.ebay.com/itm/987654321",
    }


@pytest.fixture
def mock_client():
    """Create an EbayBrowseClient with mocked credentials."""
    with patch.dict('os.environ', {
        'EBAY_APP_ID': 'test_app_id',
        'EBAY_CERT_ID': 'test_cert_id',
        'EBAY_DEV_ID': 'test_dev_id',
        'EBAY_API_ENV': 'sandbox'
    }):
        client = EbayBrowseClient()
        yield client


# =============================================================================
# Tests: EbayListing Model
# =============================================================================

class TestEbayListingModel:
    """Tests for the EbayListing Pydantic model."""

    def test_creates_listing_with_all_fields(self):
        """Should create a listing with all required fields."""
        listing = EbayListing(
            listing_id="123",
            title="Test Comic",
            price=100.0,
            currency="USD",
            total_cost=115.0,
            url="https://ebay.com/123",
            seller_name="seller",
            listing_type="FIXED_PRICE",
            raw_data={}
        )

        assert listing.listing_id == "123"
        assert listing.price == 100.0
        assert listing.total_cost == 115.0

    def test_optional_fields_default_to_none(self):
        """Optional fields should default to None."""
        listing = EbayListing(
            listing_id="123",
            title="Test",
            price=50.0,
            currency="USD",
            total_cost=50.0,
            url="https://ebay.com/123",
            seller_name="seller",
            listing_type="AUCTION",
            raw_data={}
        )

        assert listing.shipping_cost is None
        assert listing.image_url is None
        assert listing.condition is None
        assert listing.auction_end_time is None


# =============================================================================
# Tests: Item Summary Parsing
# =============================================================================

class TestItemSummaryParsing:
    """Tests for parsing eBay item summaries."""

    def test_parses_fixed_price_listing(self, mock_client, sample_item_summary):
        """Should correctly parse a fixed price listing."""
        listing = mock_client._parse_item_summary(sample_item_summary)

        assert listing is not None
        assert listing.listing_id == "v1|123456789|0"
        assert listing.title == "Amazing Spider-Man #300 CGC 9.8 First Venom"
        assert listing.price == 500.0
        assert listing.shipping_cost == 15.0
        assert listing.total_cost == 515.0
        assert listing.listing_type == "FIXED_PRICE"
        assert listing.buy_it_now_available is True

    def test_parses_auction_listing(self, mock_client, sample_auction_item):
        """Should correctly parse an auction listing."""
        listing = mock_client._parse_item_summary(sample_auction_item)

        assert listing is not None
        assert listing.listing_type == "AUCTION"
        assert listing.buy_it_now_available is False
        assert listing.auction_end_time is not None

    def test_parses_seller_info(self, mock_client, sample_item_summary):
        """Should extract seller information."""
        listing = mock_client._parse_item_summary(sample_item_summary)

        assert listing.seller_name == "comic_seller_99"
        assert listing.seller_feedback_score == 1250
        assert listing.seller_feedback_percent == 99.5

    def test_parses_condition_info(self, mock_client, sample_item_summary):
        """Should extract condition information."""
        listing = mock_client._parse_item_summary(sample_item_summary)

        assert listing.condition == "Graded"
        assert listing.condition_description == "CGC 9.8 NM/MT White Pages"

    def test_parses_image_url(self, mock_client, sample_item_summary):
        """Should extract image URL."""
        listing = mock_client._parse_item_summary(sample_item_summary)

        assert listing.image_url == "https://i.ebayimg.com/images/g/xyz/s-l1600.jpg"

    def test_handles_missing_shipping(self, mock_client, sample_auction_item):
        """Should handle items with no shipping options."""
        listing = mock_client._parse_item_summary(sample_auction_item)

        assert listing.shipping_cost is None
        assert listing.total_cost == 1000.0  # Just the price

    def test_handles_missing_image(self, mock_client):
        """Should handle items with no image."""
        item = {
            "itemId": "123",
            "title": "Test",
            "price": {"value": "10.00", "currency": "USD"},
            "seller": {"username": "test"},
            "buyingOptions": ["FIXED_PRICE"],
            "itemWebUrl": "https://ebay.com/123"
        }

        listing = mock_client._parse_item_summary(item)

        assert listing is not None
        assert listing.image_url is None

    def test_returns_none_on_parse_error(self, mock_client):
        """Should return None when parsing fails."""
        invalid_item = {"invalid": "data"}

        listing = mock_client._parse_item_summary(invalid_item)

        assert listing is None


# =============================================================================
# Tests: Client Initialization
# =============================================================================

class TestClientInitialization:
    """Tests for EbayBrowseClient initialization."""

    def test_initializes_with_env_vars(self):
        """Should initialize using environment variables."""
        with patch.dict('os.environ', {
            'EBAY_APP_ID': 'my_app_id',
            'EBAY_CERT_ID': 'my_cert_id'
        }):
            client = EbayBrowseClient()

            assert client.app_id == 'my_app_id'
            assert client.cert_id == 'my_cert_id'

    def test_initializes_with_explicit_params(self):
        """Should initialize with explicit parameters."""
        client = EbayBrowseClient(
            app_id="explicit_app",
            cert_id="explicit_cert",
            environment="production"
        )

        assert client.app_id == "explicit_app"
        assert client.cert_id == "explicit_cert"
        assert client.environment == "production"

    def test_raises_without_credentials(self):
        """Should raise ValueError without required credentials."""
        with patch.dict('os.environ', {}, clear=True):
            with pytest.raises(ValueError, match="App ID and Cert ID are required"):
                EbayBrowseClient(app_id=None, cert_id=None)

    def test_sandbox_urls(self):
        """Should use sandbox URLs in sandbox mode."""
        with patch.dict('os.environ', {
            'EBAY_APP_ID': 'test',
            'EBAY_CERT_ID': 'test'
        }):
            client = EbayBrowseClient(environment="sandbox")

            assert "sandbox" in client.oauth_url
            assert "sandbox" in client.browse_url

    def test_production_urls(self):
        """Should use production URLs in production mode."""
        with patch.dict('os.environ', {
            'EBAY_APP_ID': 'test',
            'EBAY_CERT_ID': 'test'
        }):
            client = EbayBrowseClient(environment="production")

            assert "sandbox" not in client.oauth_url
            assert "sandbox" not in client.browse_url


# =============================================================================
# Tests: Token Caching
# =============================================================================

class TestTokenCaching:
    """Tests for OAuth token caching behavior."""

    def test_token_initially_none(self, mock_client):
        """Token should be None initially."""
        assert mock_client._access_token is None
        assert mock_client._token_expires_at is None

    @pytest.mark.asyncio
    async def test_caches_token_after_fetch(self, mock_client):
        """Should cache token after fetching."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "access_token": "test_token_123",
            "expires_in": 7200
        }
        mock_response.raise_for_status = MagicMock()

        with patch('httpx.AsyncClient') as MockClient:
            mock_client_instance = AsyncMock()
            mock_client_instance.post = AsyncMock(return_value=mock_response)
            MockClient.return_value.__aenter__ = AsyncMock(return_value=mock_client_instance)
            MockClient.return_value.__aexit__ = AsyncMock()

            token = await mock_client._get_access_token()

            assert token == "test_token_123"
            assert mock_client._access_token == "test_token_123"
            assert mock_client._token_expires_at is not None

    @pytest.mark.asyncio
    async def test_returns_cached_token_if_valid(self, mock_client):
        """Should return cached token if not expired."""
        # Set up cached token
        mock_client._access_token = "cached_token"
        mock_client._token_expires_at = datetime.utcnow() + timedelta(hours=1)

        token = await mock_client._get_access_token()

        assert token == "cached_token"


# =============================================================================
# Tests: Singleton
# =============================================================================

class TestSingleton:
    """Tests for the singleton pattern."""

    def test_get_ebay_client_returns_instance(self):
        """Should return an EbayBrowseClient instance."""
        with patch.dict('os.environ', {
            'EBAY_APP_ID': 'test',
            'EBAY_CERT_ID': 'test'
        }):
            # Reset singleton
            import app.services.ebay_client as module
            module._ebay_client = None

            client = get_ebay_client()

            assert isinstance(client, EbayBrowseClient)

    def test_get_ebay_client_returns_same_instance(self):
        """Should return the same instance on repeated calls."""
        with patch.dict('os.environ', {
            'EBAY_APP_ID': 'test',
            'EBAY_CERT_ID': 'test'
        }):
            # Reset singleton
            import app.services.ebay_client as module
            module._ebay_client = None

            client1 = get_ebay_client()
            client2 = get_ebay_client()

            assert client1 is client2
