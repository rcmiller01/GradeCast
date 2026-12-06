
import os
import base64
import requests
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

APP_ID = os.getenv("EBAY_SBX_APP_ID")
CERT_ID = os.getenv("EBAY_SBX_CERT_ID")
DEV_ID = os.getenv("EBAY_SBX_DEV_ID")

print(f"Testing eBay Sandbox Keys:")
print(f"App ID: {APP_ID[:5]}..." if APP_ID else "App ID: Not Found")
print(f"Cert ID: {CERT_ID[:5]}..." if CERT_ID else "Cert ID: Not Found")

if not APP_ID or not CERT_ID:
    print("Error: Missing eBay Sandbox keys in .env")
    exit(1)

# eBay Sandbox OAuth Endpoint
OAUTH_URL = "https://api.sandbox.ebay.com/identity/v1/oauth2/token"

# Base64 encode credentials
credentials = f"{APP_ID}:{CERT_ID}"
encoded_credentials = base64.b64encode(credentials.encode()).decode()

headers = {
    "Authorization": f"Basic {encoded_credentials}",
    "Content-Type": "application/x-www-form-urlencoded"
}

data = {
    "grant_type": "client_credentials",
    "scope": "https://api.ebay.com/oauth/api_scope"
}

print("\nAttempting to fetch OAuth token...")
try:
    response = requests.post(OAUTH_URL, headers=headers, data=data)
    
    if response.status_code == 200:
        token_data = response.json()
        access_token = token_data.get("access_token")
        print("✅ SUCCESS: OAuth Token received!")
        print(f"Token type: {token_data.get('token_type')}")
        print(f"Expires in: {token_data.get('expires_in')} seconds")
        
        # Optional: Try a simple search to verify API access
        print("\nAttempting simple search query (Batman #1)...")
        search_url = "https://api.sandbox.ebay.com/buy/browse/v1/item_summary/search"
        search_headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "X-EBAY-C-MARKETPLACE-ID": "EBAY_US" 
        }
        search_params = {
            "q": "Batman #1",
            "limit": 3
        }
        
        search_response = requests.get(search_url, headers=search_headers, params=search_params)
        if search_response.status_code == 200:
            search_data = search_response.json()
            print("✅ SUCCESS: Search API call successful!")
            print(f"Found {search_data.get('total', 0)} items (mock/sandbox data)")
            items = search_data.get("itemSummaries", [])
            for item in items:
                print(f" - {item.get('title')} (${item.get('price', {}).get('value')})")
        else:
            print(f"⚠️ Search API Warning: {search_response.status_code} - {search_response.text}")
            print("Note: Sandbox Search API sometimes requires additional setup/inventory.")

    else:
        print(f"❌ FAILED: Status {response.status_code}")
        print(f"Response: {response.text}")

except Exception as e:
    print(f"❌ ERROR: {e}")
