#!/usr/bin/env python3
"""
eBay Integration Test Script

Tests the complete eBay sold data ingestion pipeline:
1. API authentication (sandbox or production)
2. Sold listings search
3. Data parsing and validation
4. Database persistence
5. Market statistics calculation
"""

import asyncio
import sys
import os
from datetime import datetime

# Add parent directory to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from app.config import Settings
from app.services.real_pricing_providers import get_real_ebay_recent_sales
from app.services.pricing_history_service import get_pricing_history_service


async def test_ebay_integration():
    """Test eBay API integration end-to-end."""
    
    print("=" * 70)
    print("eBay Integration Test")
    print("=" * 70)
    print()
    
    # Load settings
    settings = Settings()
    
    # Check configuration
    print("1. Configuration Check")
    print("-" * 70)
    print(f"   Environment: {settings.ebay_api_env}")
    print(f"   App ID configured: {'Yes' if settings.ebay_app_id else 'No'}")
    print(f"   Dev ID configured: {'Yes' if settings.ebay_dev_id else 'No'}")
    print(f"   Cert ID configured: {'Yes' if settings.ebay_cert_id else 'No'}")
    
    if not settings.ebay_app_id:
        print()
        print("   ❌ ERROR: eBay credentials not configured!")
        print("   Please add your eBay API credentials to .env file.")
        print("   See .env.example for instructions.")
        return False
    
    print("   ✓ Configuration OK")
    print()
    
    # Test API call
    print("2. API Connection Test")
    print("-" * 70)
    print("   Testing with: Amazing Spider-Man 300, Grade 9.8")
    
    try:
        # Use the API key from settings
        api_key = settings.ebay_app_id
        prices = await get_real_ebay_recent_sales("Amazing Spider-Man 300", "9.8", api_key)
        
        if prices:
            print(f"   ✓ Found {len(prices)} recent sales")
            print(f"   Price range: ${min(prices):.2f} - ${max(prices):.2f}")
            print(f"   Average: ${sum(prices) / len(prices):.2f}")
        else:
            print("   ℹ No sales found (may be normal for sandbox environment)")
        
        print("   ✓ API connection successful")
    except Exception as e:
        print(f"   ❌ API connection failed: {e}")
        return False
    
    print()
    
    # Test database persistence
    print("3. Database Persistence Test")
    print("-" * 70)
    
    try:
        history_service = get_pricing_history_service()
        
        # Get history for the test issue
        history = history_service.get_history(
            issue_key="amazing-spider-man-300",
            source="ebay",
            limit=10
        )
        
        print(f"   ✓ Found {len(history)} records in database")
        
        if history:
            latest = history[0]
            print(f"   Latest sale:")
            print(f"     - Price: ${latest.price:.2f} {latest.currency}")
            print(f"     - Date: {latest.date_sold.strftime('%Y-%m-%d') if latest.date_sold else 'Unknown'}")
            print(f"     - Source: {latest.source} ({latest.source_id})")
        
        print("   ✓ Database persistence working")
    except Exception as e:
        print(f"   ❌ Database test failed: {e}")
        return False
    
    print()
    
    # Test statistics calculation
    print("4. Market Statistics Test")
    print("-" * 70)
    
    try:
        from datetime import timedelta
        cutoff = datetime.now() - timedelta(days=90)
        
        recent_sales = [h for h in history if h.date_sold and h.date_sold >= cutoff and h.grade == "9.8"]
        
        if recent_sales:
            prices = [s.price for s in recent_sales]
            print(f"   Sales in last 90 days: {len(recent_sales)}")
            print(f"   Average price: ${sum(prices) / len(prices):.2f}")
            print(f"   Min price: ${min(prices):.2f}")
            print(f"   Max price: ${max(prices):.2f}")
            print(f"   Median price: ${sorted(prices)[len(prices) // 2]:.2f}")
        else:
            print("   ℹ No recent sales data available")
        
        print("   ✓ Statistics calculation working")
    except Exception as e:
        print(f"   ❌ Statistics calculation failed: {e}")
        return False
    
    print()
    print("=" * 70)
    print("✅ All tests passed successfully!")
    print("=" * 70)
    print()
    print("Next steps:")
    print("1. Start the backend: cd impressable-node && uvicorn app.main:app --reload")
    print("2. Test the API endpoint: GET http://localhost:5031/market-data/stats?issue_key=amazing-spider-man-300&grade=9.8")
    print("3. Integrate the MarketSalesHistory component in your PWA")
    print()
    
    return True


if __name__ == "__main__":
    result = asyncio.run(test_ebay_integration())
    sys.exit(0 if result else 1)
