import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

# Ensure settings are fresh between tests
from app.api import dependencies as dependencies_module
from app.config import Settings
from app.models.pricing import PriceData, PriceSource

# monkeypatching providers and settings
from app.services.pricing_cache import set_cached_price


@pytest.fixture(autouse=True)
def clear_settings_cache():
    # Clear cached settings before each test to avoid cross-test contamination
    try:
        dependencies_module.get_settings.cache_clear()
    except Exception:
        pass

    # Clear DB table
    from sqlalchemy import text

    from app.core.user_config import SessionLocal

    db = SessionLocal()
    try:
        db.execute(text("DELETE FROM pricing_cache"))
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()

    yield


def make_settings(**kwargs):
    s = Settings()
    for k, v in kwargs.items():
        setattr(s, k, v)
    return s


# Helper: Use pro tier headers so pricing responses include all fields
# ALLOW_TIER_OVERRIDE must be set for auth_service to honor X-User-Tier
os.environ["ALLOW_TIER_OVERRIDE"] = "true"
PRO_HEADERS = {"X-User-Tier": "pro"}


def test_pricing_disabled(monkeypatch):
    # Ensure the endpoint returns enabled:false when disabled
    os.environ["LIVE_PRICING_ENABLED"] = "false"
    os.environ.pop("PRICING_CACHE_TTL_SECONDS", None)
    dependencies_module.get_settings.cache_clear()

    import app.main as app_main

    client = TestClient(app_main.app)

    r = client.get("/pricing?issue=Detective+27&grade=9.8", headers=PRO_HEADERS)
    assert r.status_code == 200
    j = r.json()
    assert j["enabled"] is False
    assert j["price"] is None


def test_no_cache_provider_success(monkeypatch):
    # Live pricing enabled, provider returns success, no cache
    os.environ["LIVE_PRICING_ENABLED"] = "true"
    os.environ["PRICING_CACHE_TTL_SECONDS"] = "3600"
    dependencies_module.get_settings.cache_clear()

    async def fake_provider(issue, grade, **kwargs):
        return PriceData(
            issue=issue,
            grade=grade,
            current_price=123.45,
            source=PriceSource.live,
            last_updated=datetime.now(timezone.utc),
            stale=False,
            sources={"unit": 123.45},
        )

    import app.api.routes_pricing as routes_pricing_module

    monkeypatch.setattr(routes_pricing_module, "get_composite_price", fake_provider)

    import app.main as app_main

    client = TestClient(app_main.app)

    r = client.get("/pricing?issue=Amazing+Fantasy+15&grade=9.4", headers=PRO_HEADERS)
    assert r.status_code == 200
    j = r.json()
    assert j["enabled"] is True
    assert j["price"] is not None
    assert "current_price" in j["price"]


def test_no_cache_provider_failure(monkeypatch):
    # Live pricing enabled, provider fails (returns None), no cache -> 502
    os.environ["LIVE_PRICING_ENABLED"] = "true"
    os.environ["PRICING_CACHE_TTL_SECONDS"] = "1"
    dependencies_module.get_settings.cache_clear()

    async def fail_provider(issue, grade, **kwargs):
        return None

    import app.api.routes_pricing as routes_pricing_module

    monkeypatch.setattr(routes_pricing_module, "get_composite_price", fail_provider)
    import app.main as app_main

    client = TestClient(app_main.app)

    r = client.get("/pricing?issue=Unk+Book&grade=1.0", headers=PRO_HEADERS)
    assert r.status_code == 502
    assert r.json()["detail"]["error"] == "NO_LIVE_PRICE"


def test_fresh_cache_returned(monkeypatch):
    os.environ["LIVE_PRICING_ENABLED"] = "true"
    os.environ["PRICING_CACHE_TTL_SECONDS"] = "3600"
    dependencies_module.get_settings.cache_clear()
    import app.main as app_main

    client = TestClient(app_main.app)

    issue = "FreshIssue"
    grade = "9.6"

    # Set a fresh cached price (now)
    now = datetime.now(timezone.utc)
    pd = PriceData(
        issue=issue,
        grade=grade,
        current_price=99.9,
        source=PriceSource.static,
        last_updated=now,
        stale=False,
        sources={},
    )
    asyncio.run(set_cached_price(pd))

    r = client.get(f"/pricing?issue={issue}&grade={grade}", headers=PRO_HEADERS)
    assert r.status_code == 200
    j = r.json()
    assert j["enabled"] is True
    assert j["price"]["current_price"] == 99.9
    assert j["price"]["stale"] is False


def test_expired_cache_provider_success(monkeypatch):
    # Provider returns success; cache exists but expired -> new live price returned
    os.environ["LIVE_PRICING_ENABLED"] = "true"
    os.environ["PRICING_CACHE_TTL_SECONDS"] = "1"
    dependencies_module.get_settings.cache_clear()

    async def fake_provider(issue, grade, **kwargs):
        return PriceData(
            issue=issue,
            grade=grade,
            current_price=88.8,
            source=PriceSource.live,
            last_updated=datetime.now(timezone.utc),
            stale=False,
            sources={"unit": 88.8},
        )

    import app.api.routes_pricing as routes_pricing_module

    monkeypatch.setattr(routes_pricing_module, "get_composite_price", fake_provider)

    import app.main as app_main

    client = TestClient(app_main.app)

    issue = "ExpIssue"
    grade = "8.0"

    # Set expired cache older than TTL
    old = datetime.now(timezone.utc) - timedelta(seconds=1200)
    pd = PriceData(
        issue=issue,
        grade=grade,
        current_price=10.0,
        source=PriceSource.static,
        last_updated=old,
        stale=False,
        sources={},
    )
    asyncio.run(set_cached_price(pd))

    r = client.get(f"/pricing?issue={issue}&grade={grade}", headers=PRO_HEADERS)
    assert r.status_code == 200
    j = r.json()
    assert j["enabled"] is True
    assert j["price"]["stale"] is False
    # Provider returns deterministic composite > 10; verify it's not the old 10.0
    assert j["price"]["current_price"] != 10.0


def test_expired_cache_provider_failure(monkeypatch):
    # Provider fails but cache exists (expired) -> return stale cache
    os.environ["LIVE_PRICING_ENABLED"] = "true"
    os.environ["PRICING_CACHE_TTL_SECONDS"] = "1"
    dependencies_module.get_settings.cache_clear()

    async def fail_provider(issue, grade, **kwargs):
        return None

    import app.api.routes_pricing as routes_pricing_module

    monkeypatch.setattr(routes_pricing_module, "get_composite_price", fail_provider)

    import app.main as app_main

    client = TestClient(app_main.app)

    issue = "ExpFailIssue"
    grade = "1.0"

    old = datetime.now(timezone.utc) - timedelta(seconds=1200)
    pd = PriceData(
        issue=issue,
        grade=grade,
        current_price=20.0,
        source=PriceSource.static,
        last_updated=old,
        stale=False,
        sources={},
    )
    asyncio.run(set_cached_price(pd))

    r = client.get(f"/pricing?issue={issue}&grade={grade}", headers=PRO_HEADERS)
    assert r.status_code == 200
    j = r.json()
    assert j["enabled"] is True
    assert j["price"]["stale"] is True
    assert j["price"]["current_price"] == 20.0


def test_default_provider_mode_returns_no_fake_price():
    # Stub providers intentionally return no fake data unless real mode is wired.
    from app.services.pricing_providers import get_composite_price

    issue = "DeterministicIssue"
    grade = "9.8"

    price1 = asyncio.run(get_composite_price(issue, grade))
    price2 = asyncio.run(get_composite_price(issue, grade))

    assert price1 is None
    assert price2 is None


def test_real_provider_mode(monkeypatch):
    # Test that setting mode='real' calls the real provider functions
    os.environ["LIVE_PRICING_ENABLED"] = "true"
    os.environ["LIVE_PRICING_MODE"] = "real"
    os.environ["PRICING_PROVIDER_KEY"] = "test-key"
    dependencies_module.get_settings.cache_clear()

    # Mock the real provider module to avoid actual HTTP calls
    import app.services.real_pricing_providers as real_providers

    async def mock_get_pricecharting(issue, grade, key):
        return 999.0  # Distinct from stub value

    async def mock_get_ebay(issue, grade, key):
        return [1000.0]

    monkeypatch.setattr(
        real_providers, "get_real_pricecharting_price", mock_get_pricecharting
    )
    monkeypatch.setattr(real_providers, "get_real_ebay_recent_sales", mock_get_ebay)

    import app.main as app_main

    client = TestClient(app_main.app)

    r = client.get("/pricing?issue=RealTest&grade=9.8", headers=PRO_HEADERS)
    assert r.status_code == 200
    j = r.json()

    # Composite of 999 and 1000 is roughly 999.3
    assert j["price"]["current_price"] > 900
    assert j["price"]["sources"]["pricecharting"] == 999.0
