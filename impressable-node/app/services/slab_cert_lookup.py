"""CGC certificate lookup interface with fixture-friendly parsing."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Mapping, Optional

import httpx
from pydantic import BaseModel, Field


CGC_CERT_LOOKUP_BASE_URL = "https://www.cgccomics.com/certlookup"
_NUMERIC_CERT_RE = re.compile(r"^\d{7,20}$")


class InvalidCertNumber(ValueError):
    """Raised when a certificate number is not safe to look up."""


class CertLookupResult(BaseModel):
    cert_no: str
    service: str = "cgc"
    title: Optional[str] = None
    issue_no: Optional[str] = None
    publisher: Optional[str] = None
    issue_date: Optional[str] = None
    grade: Optional[str] = None
    page_quality: Optional[str] = None
    restoration: Optional[str] = None
    raw: dict[str, Any] = Field(default_factory=dict)


class CertLookupClient(ABC):
    @abstractmethod
    async def lookup(self, cert_no: str) -> CertLookupResult:
        ...


def validate_numeric_cert(cert_no: str) -> str:
    """Return a normalized numeric cert or raise before any lookup occurs."""
    normalized = re.sub(r"\s+", "", str(cert_no or ""))
    if not _NUMERIC_CERT_RE.fullmatch(normalized):
        raise InvalidCertNumber("CGC certificate number must be 7-20 digits")
    return normalized


def cgc_cert_lookup_url(cert_no: str) -> str:
    normalized = validate_numeric_cert(cert_no)
    return f"{CGC_CERT_LOOKUP_BASE_URL}/{normalized}/"


class CGCCertLookupClient(CertLookupClient):
    """Live CGC lookup client.

    The client is implemented behind an interface and should be exercised with
    fixtures in tests. Production callers must opt into calling `lookup`.
    """

    def __init__(self, *, client: Optional[httpx.AsyncClient] = None) -> None:
        self._client = client

    async def lookup(self, cert_no: str) -> CertLookupResult:
        normalized = validate_numeric_cert(cert_no)
        url = cgc_cert_lookup_url(normalized)
        client = self._client or httpx.AsyncClient(timeout=20.0)
        close_client = self._client is None
        try:
            response = await client.get(url)
            response.raise_for_status()
            return parse_cgc_cert_html(normalized, response.text)
        finally:
            if close_client:
                await client.aclose()


class FixtureCGCCertLookupClient(CertLookupClient):
    """Cert lookup client backed by recorded fixture HTML or dictionaries."""

    def __init__(self, fixtures: Mapping[str, str | Path | Mapping[str, Any]]) -> None:
        self.fixtures = dict(fixtures)

    async def lookup(self, cert_no: str) -> CertLookupResult:
        normalized = validate_numeric_cert(cert_no)
        fixture = self.fixtures.get(normalized)
        if fixture is None:
            raise KeyError(f"No CGC cert fixture for {normalized}")
        if isinstance(fixture, Mapping):
            return CertLookupResult(cert_no=normalized, **dict(fixture))
        html = Path(fixture).read_text() if isinstance(fixture, Path) else str(fixture)
        return parse_cgc_cert_html(normalized, html)


def parse_cgc_cert_html(cert_no: str, html: str) -> CertLookupResult:
    normalized = validate_numeric_cert(cert_no)
    text = _html_to_text(html)
    data = {
        "title": _extract_after_label(text, "Title"),
        "issue_no": _extract_after_label(text, "Issue"),
        "publisher": _extract_after_label(text, "Publisher"),
        "issue_date": _extract_after_label(text, "Issue Date"),
        "grade": _extract_after_label(text, "Grade"),
        "page_quality": _extract_after_label(text, "Page Quality"),
        "restoration": _extract_after_label(text, "Restoration"),
    }
    return CertLookupResult(
        cert_no=normalized,
        **{key: value for key, value in data.items() if value},
        raw={"text": text},
    )


def _html_to_text(html: str) -> str:
    without_scripts = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.I | re.S)
    text = re.sub(r"<[^>]+>", "\n", without_scripts)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"&amp;", "&", text)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "\n".join(lines)


def _extract_after_label(text: str, label: str) -> Optional[str]:
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        clean = line.strip().rstrip(":")
        if clean.lower() == label.lower() and idx + 1 < len(lines):
            return lines[idx + 1].strip()
        prefix = f"{label}:"
        if line.lower().startswith(prefix.lower()):
            value = line[len(prefix):].strip()
            return value or None
    return None
