#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Test the authentication flow end-to-end.

Tests:
1. User registration
2. Login
3. Token verification
4. Token refresh
5. Logout
"""

import sys
from pathlib import Path
import os

# Load environment variables FIRST (before importing app modules)
from dotenv import load_dotenv
load_dotenv()

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.core.database import init_db
from app.services import local_auth_service


def test_auth_flow():
    """Test complete authentication flow."""

    print("=" * 70)
    print("AUTHENTICATION FLOW TEST")
    print("=" * 70)

    # Initialize database
    database_url = os.getenv("DATABASE_URL", "postgresql://dev:devpassword@127.0.0.1:5434/comic_grader")
    print(f"\n[1] Initializing database: {database_url}")
    init_db(database_url)
    print("[OK] Database initialized")

    # Test 1: User Registration
    print("\n[2] Testing user registration...")
    test_email = "test@example.com"
    test_password = "SecurePass123!"

    try:
        user = local_auth_service.create_user(
            email=test_email,
            password=test_password,
            username="testuser",
            given_name="Test",
            family_name="User"
        )
        print(f"[OK] User created:")
        print(f"  - Sub: {user.sub}")
        print(f"  - Email: {user.email}")
        print(f"  - Username: {user.username}")
    except Exception as e:
        error_msg = getattr(e, 'detail', str(e))
        print(f"[FAIL] User registration failed: {error_msg}")
        if "already registered" in str(error_msg).lower():
            print("  (User already exists - continuing with existing user)")
        else:
            import traceback
            traceback.print_exc()
            return False

    # Test 2: Login
    print("\n[3] Testing login...")
    try:
        auth_result = local_auth_service.login(
            email=test_email,
            password=test_password,
            device_id="test-device-1"
        )
        print("[OK] Login successful:")
        print(f"  - Access token: {auth_result['access_token'][:50]}...")
        print(f"  - Refresh token: {auth_result['refresh_token'][:50]}...")
        print(f"  - Expires in: {auth_result['expires_in']} seconds")
        print(f"  - User sub: {auth_result['user']['sub']}")

        access_token = auth_result['access_token']
        refresh_token = auth_result['refresh_token']
    except Exception as e:
        print(f"[FAIL] Login failed: {e}")
        return False

    # Test 3: Token Verification
    print("\n[4] Testing access token verification...")
    try:
        payload = local_auth_service.verify_access_token(access_token)
        print("[OK] Access token verified:")
        print(f"  - Sub: {payload['sub']}")
        print(f"  - Email: {payload['email']}")
        print(f"  - Type: {payload['type']}")
    except Exception as e:
        print(f"[FAIL] Token verification failed: {e}")
        return False

    # Test 4: Get User Info
    print("\n[5] Testing get user by sub...")
    try:
        user = local_auth_service.get_user_by_sub(payload['sub'])
        print("[OK] User retrieved:")
        print(f"  - Email: {user.email}")
        print(f"  - Username: {user.username}")
        print(f"  - Created: {user.created_at}")
        print(f"  - Last login: {user.last_login_at}")
    except Exception as e:
        print(f"[FAIL] Get user failed: {e}")
        return False

    # Test 5: Token Refresh
    print("\n[6] Testing token refresh...")
    try:
        token_result = local_auth_service.refresh_access_token(refresh_token)
        print("[OK] Token refreshed:")
        print(f"  - New access token: {token_result['access_token'][:50]}...")
        print(f"  - Expires in: {token_result['expires_in']} seconds")
    except Exception as e:
        print(f"[FAIL] Token refresh failed: {e}")
        return False

    # Test 6: Logout
    print("\n[7] Testing logout...")
    try:
        success = local_auth_service.logout(refresh_token)
        if success:
            print("[OK] Logout successful (refresh token revoked)")
        else:
            print("[FAIL] Logout failed (token not found)")
            return False
    except Exception as e:
        print(f"[FAIL] Logout failed: {e}")
        return False

    # Test 7: Verify token is revoked
    print("\n[8] Testing revoked token (should fail)...")
    try:
        token_result = local_auth_service.refresh_access_token(refresh_token)
        print("[FAIL] Revoked token still works (SECURITY ISSUE!)")
        return False
    except Exception as e:
        print(f"[OK] Revoked token correctly rejected")

    print("\n" + "=" * 70)
    print("ALL TESTS PASSED [OK]")
    print("=" * 70)

    return True


if __name__ == "__main__":
    try:
        success = test_auth_flow()
        sys.exit(0 if success else 1)
    except Exception as e:
        print(f"\n[FAIL] Test failed with exception: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
