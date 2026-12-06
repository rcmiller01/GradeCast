"""
Centralized HTTP Client with Networking Gate.

Enforces the `enable_networking` setting and domain allowlist
for all outbound HTTP requests.

Usage:
    from app.core.http_client import get_http_client

    async with get_http_client() as client:
        response = await client.get("https://api.example.com/data")
"""

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncGenerator, Optional, Set

import httpx

from app.config import Settings

# =============================================================================
# Domain Allowlist
# =============================================================================

# Domains allowed when enable_networking=True
ALLOWED_DOMAINS: Set[str] = {
    # OCR providers
    "vision.googleapis.com",
    "api.ximilar.com",
    "cognitiveservices.azure.com",
    # Comic data APIs
    "metron.cloud",
    "gateway.marvel.com",
    # Pricing sources
    "api.ebay.com",
    "svcs.ebay.com",
    "www.ebay.com",  # For scraping sold listings
    # Local services (always allowed)
    "localhost",
    "127.0.0.1",
    # Ollama (local VLM)
    "localhost:11434",
}


# =============================================================================
# Networking Gate
# =============================================================================


class NetworkingDisabledError(Exception):
    """Raised when outbound networking is disabled but a request was attempted."""

    pass


class DomainNotAllowedError(Exception):
    """Raised when a request is made to a non-allowlisted domain."""

    pass


def _is_domain_allowed(url: str) -> bool:
    """Check if a URL's domain is in the allowlist."""
    try:
        from urllib.parse import urlparse

        parsed = urlparse(url)
        host = parsed.netloc.split(":")[0]  # Remove port

        # Check exact match or suffix match (for subdomains)
        for allowed in ALLOWED_DOMAINS:
            if host == allowed or host.endswith(f".{allowed}"):
                return True

        # Always allow localhost variants
        if host in ("localhost", "127.0.0.1") or host.startswith("127."):
            return True

        return False
    except Exception:
        return False


class GatedHttpClient:
    """
    HTTP client that enforces networking policy.

    Raises NetworkingDisabledError if enable_networking=False.
    Raises DomainNotAllowedError if domain not in allowlist.
    """

    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or Settings()
        self._client: Optional[httpx.AsyncClient] = None

    async def __aenter__(self) -> "GatedHttpClient":
        self._client = httpx.AsyncClient(timeout=30.0)
        return self

    async def __aexit__(self, *args):
        if self._client:
            await self._client.aclose()

    def _check_request(self, url: str) -> None:
        """Validate that the request is allowed."""
        # Always allow localhost
        if "localhost" in url or "127.0.0.1" in url:
            return

        # Check networking flag
        if not self.settings.enable_networking:
            raise NetworkingDisabledError(
                f"Outbound networking is disabled. Cannot reach: {url}\n"
                "Set enable_networking=True in settings or .env to allow external requests."
            )

        # Check domain allowlist
        if not _is_domain_allowed(url):
            raise DomainNotAllowedError(
                f"Domain not in allowlist: {url}\n"
                "Add the domain to ALLOWED_DOMAINS in http_client.py if needed."
            )

    async def get(self, url: str, **kwargs) -> httpx.Response:
        """HTTP GET with networking gate."""
        self._check_request(url)
        if self._client is None:
            raise RuntimeError(
                "Client not initialized. Use 'async with' context manager."
            )
        return await self._client.get(url, **kwargs)

    async def post(self, url: str, **kwargs) -> httpx.Response:
        """HTTP POST with networking gate."""
        self._check_request(url)
        if self._client is None:
            raise RuntimeError(
                "Client not initialized. Use 'async with' context manager."
            )
        return await self._client.post(url, **kwargs)

    async def request(self, method: str, url: str, **kwargs) -> httpx.Response:
        """Generic HTTP request with networking gate."""
        self._check_request(url)
        if self._client is None:
            raise RuntimeError(
                "Client not initialized. Use 'async with' context manager."
            )
        return await self._client.request(method, url, **kwargs)


# =============================================================================
# Factory Function
# =============================================================================


@asynccontextmanager
async def get_http_client(
    settings: Optional[Settings] = None,
) -> AsyncGenerator[GatedHttpClient, None]:
    """
    Get a gated HTTP client that enforces networking policy.

    Usage:
        async with get_http_client() as client:
            response = await client.get("https://api.example.com/data")
    """
    client = GatedHttpClient(settings)
    async with client:
        yield client


# =============================================================================
# Convenience Functions
# =============================================================================


async def fetch_json(url: str, settings: Optional[Settings] = None) -> dict:
    """Fetch JSON from a URL with networking gate."""
    async with get_http_client(settings) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response.json()


async def post_json(url: str, data: dict, settings: Optional[Settings] = None) -> dict:
    """POST JSON to a URL with networking gate."""
    async with get_http_client(settings) as client:
        response = await client.post(url, json=data)
        response.raise_for_status()
        return response.json()
