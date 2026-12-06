
import os
import sys
import json
import base64
import argparse
import webbrowser
import requests
from datetime import datetime, timedelta
from urllib.parse import unquote
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

APP_ID = os.getenv("EBAY_SBX_APP_ID")
CERT_ID = os.getenv("EBAY_SBX_CERT_ID")
DEV_ID = os.getenv("EBAY_SBX_DEV_ID")
REDIRECT_URI = os.getenv("EBAY_SBX_REDIRECT_URI")

# API Endpoints (Sandbox)
OAUTH_ENDPOINT = "https://api.sandbox.ebay.com/identity/v1/oauth2/token"
INVENTORY_BASE = "https://api.sandbox.ebay.com/sell/inventory/v1"
ACCOUNT_BASE = "https://api.sandbox.ebay.com/sell/account/v1"
BROWSE_BASE = "https://api.sandbox.ebay.com/buy/browse/v1"
FINDING_ENDPOINT = "https://svcs.sandbox.ebay.com/services/search/FindingService/v1"

TOKEN_FILE = "sandbox_token.json"

SCOPES = [
    "https://api.ebay.com/oauth/api_scope",
    "https://api.ebay.com/oauth/api_scope/buy.order.readonly",
    "https://api.ebay.com/oauth/api_scope/buy.guest.order",
    "https://api.ebay.com/oauth/api_scope/sell.marketing.readonly",
    "https://api.ebay.com/oauth/api_scope/sell.marketing",
    "https://api.ebay.com/oauth/api_scope/sell.inventory.readonly",
    "https://api.ebay.com/oauth/api_scope/sell.inventory",
    "https://api.ebay.com/oauth/api_scope/sell.account.readonly",
    "https://api.ebay.com/oauth/api_scope/sell.account",
    "https://api.ebay.com/oauth/api_scope/sell.fulfillment.readonly",
    "https://api.ebay.com/oauth/api_scope/sell.fulfillment",
    "https://api.ebay.com/oauth/api_scope/sell.analytics.readonly",
    "https://api.ebay.com/oauth/api_scope/sell.marketplace.insights.readonly",
    "https://api.ebay.com/oauth/api_scope/commerce.catalog.readonly",
    "https://api.ebay.com/oauth/api_scope/buy.shopping.cart",
    "https://api.ebay.com/oauth/api_scope/buy.offer.auction",
    "https://api.ebay.com/oauth/api_scope/commerce.identity.readonly",
    "https://api.ebay.com/oauth/api_scope/commerce.identity.email.readonly",
    "https://api.ebay.com/oauth/api_scope/commerce.identity.phone.readonly",
    "https://api.ebay.com/oauth/api_scope/commerce.identity.address.readonly",
    "https://api.ebay.com/oauth/api_scope/commerce.identity.name.readonly",
    "https://api.ebay.com/oauth/api_scope/commerce.identity.status.readonly",
    "https://api.ebay.com/oauth/api_scope/sell.finances",
    "https://api.ebay.com/oauth/api_scope/sell.payment.dispute",
    "https://api.ebay.com/oauth/api_scope/sell.item.draft",
    "https://api.ebay.com/oauth/api_scope/sell.item",
    "https://api.ebay.com/oauth/api_scope/sell.reputation",
    "https://api.ebay.com/oauth/api_scope/sell.reputation.readonly",
    "https://api.ebay.com/oauth/api_scope/commerce.notification.subscription",
    "https://api.ebay.com/oauth/api_scope/commerce.notification.subscription.readonly",
    "https://api.ebay.com/oauth/api_scope/sell.stores",
    "https://api.ebay.com/oauth/api_scope/sell.stores.readonly",
    "https://api.ebay.com/oauth/api_scope/commerce.vero",
    "https://api.ebay.com/oauth/api_scope/commerce.feedback",
    "https://api.ebay.com/oauth/api_scope/sell.inventory.mapping"
]


def load_token():
    if not os.path.exists(TOKEN_FILE):
        return None
    try:
        with open(TOKEN_FILE, 'r') as f:
            data = json.load(f)
            # Basic expiry check (approximate)
            if datetime.fromisoformat(data['created_at']) + timedelta(seconds=data['expires_in'] - 60) < datetime.now():
                print("Token expired.")
                return None
            return data['access_token']
    except Exception:
        return None


def save_token(token_data):
    token_data['created_at'] = datetime.now().isoformat()
    with open(TOKEN_FILE, 'w') as f:
        json.dump(token_data, f)
    print(f"Token saved to {TOKEN_FILE}")


def get_headers(token):
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Content-Language": "en-US"
    }


def auth():
    print("--- User Authentication ---")
    scope_str = " ".join(SCOPES)
    auth_url = (
        f"https://auth.sandbox.ebay.com/oauth2/authorize"
        f"?client_id={APP_ID}"
        f"&response_type=code"
        f"&redirect_uri={REDIRECT_URI}"
        f"&scope={scope_str}"
    )
    
    print(f"\n1. Please visit this URL to authorize the application:\n\n{auth_url}\n")
    webbrowser.open(auth_url)
    
    raw_code = input("2. After authorizing, you will be redirected. Paste the 'code' parameter from the URL here: ").strip()
    
    # Robust cleaning
    code = raw_code
    if "code=" in code:
        code = code.split("code=")[1]
    if "&" in code:
        code = code.split("&")[0]
    
    code = unquote(code)
    print(f"Propagating code: {code[:10]}...")
    
    # Exchange code for token
    credentials = f"{APP_ID}:{CERT_ID}"
    encoded = base64.b64encode(credentials.encode()).decode()
    
    headers = {
        "Authorization": f"Basic {encoded}",
        "Content-Type": "application/x-www-form-urlencoded"
    }
    
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT_URI
    }
    
    print("\nExchanging code for token...")
    resp = requests.post(OAUTH_ENDPOINT, headers=headers, data=data)
    
    if resp.status_code == 200:
        token_data = resp.json()
        save_token(token_data)
        print("Success! Token received.")
    else:
        print(f"Error: {resp.status_code} - {resp.text}")


def setup_account(token):
    print("\n--- Account Setup (Policies & Location) ---")
    headers = get_headers(token)
    
    # Check/Create Fulfillment Policy
    fulfillment_id = None
    resp = requests.get(f"{ACCOUNT_BASE}/fulfillment_policy?marketplace_id=EBAY_US", headers=headers)
    if resp.status_code == 200 and resp.json().get('fulfillmentPolicies'):
        fulfillment_id = resp.json()['fulfillmentPolicies'][0]['fulfillmentPolicyId']
        print(f"Using existing Fulfillment Policy: {fulfillment_id}")
    else:
        print("Creating Fulfillment Policy...")
        data = {
            "name": "Default Fulfillment",
            "marketplaceId": "EBAY_US",
            "categoryTypes": [{"name": "ALL_EXCLUDING_MOTORS_VEHICLES", "default": True}],
            "handlingTime": {"value": 1, "unit": "DAY"},
            "shippingOptions": [{
                "optionType": "DOMESTIC",
                "costType": "FLAT_RATE",
                "shippingServices": [{
                    "shippingServiceCode": "USPSMedia", # Standard shipping
                    "shippingCost": {"value": "0.0", "currency": "USD"},
                    "freeShipping": True
                }]
            }]
        }
        resp = requests.post(f"{ACCOUNT_BASE}/fulfillment_policy", headers=headers, json=data)
        if resp.status_code == 201:
            fulfillment_id = resp.json()['fulfillmentPolicyId']
            print(f"Created Fulfillment Policy: {fulfillment_id}")
        elif "DuplicateProfileId" in resp.text:
            # Extract ID from error message
            try:
                error_data = resp.json()
                for err in error_data.get("errors", []):
                    for param in err.get("parameters", []):
                        if param.get("name") == "DuplicateProfileId":
                            fulfillment_id = param.get("value")
                            print(f"Recovered existing Fulfillment Policy ID: {fulfillment_id}")
                            break
            except Exception as e:
                print(f"Error parsing duplicate error: {e}")
        
        if not fulfillment_id:
            print(f"Error creating fulfillment policy: {resp.text}")
            if "BP opted in" in resp.text:
                print("\n❌ CRITICAL: Your Sandbox Seller account is not opted into Business Policies.")
                print("ACTION REQUIRED:")
                print("1. Log in to https://www.sandbox.ebay.com with your SELLER account.")
                print("2. Navigate to 'Account Settings' > 'Business Policies' or verify your Seller Hub status.")
                print("3. Alternatively, try creating ONE listing manually on the website to trigger the account upgrade.")
            return None

    # Check/Create Payment Policy
    payment_id = None
    resp = requests.get(f"{ACCOUNT_BASE}/payment_policy?marketplace_id=EBAY_US", headers=headers)
    if resp.status_code == 200 and resp.json().get('paymentPolicies'):
        payment_id = resp.json()['paymentPolicies'][0]['paymentPolicyId']
        print(f"Using existing Payment Policy: {payment_id}")
    else:
        print("Creating Payment Policy...")
        data = {
            "name": "Default Payment",
            "marketplaceId": "EBAY_US",
            "categoryTypes": [{"name": "ALL_EXCLUDING_MOTORS_VEHICLES", "default": True}],
            "paymentMethods": [{
                "paymentMethodType": "CREDIT_CARD",
                "brands": ["VISA", "MASTERCARD"]
            }] # Generic
        }
        resp = requests.post(f"{ACCOUNT_BASE}/payment_policy", headers=headers, json=data)
        if resp.status_code == 201:
            payment_id = resp.json()['paymentPolicyId']
            print(f"Created Payment Policy: {payment_id}")
        elif "DuplicateProfileId" in resp.text:
            try:
                error_data = resp.json()
                for err in error_data.get("errors", []):
                    for param in err.get("parameters", []):
                        if param.get("name") == "DuplicateProfileId":
                            payment_id = param.get("value")
                            print(f"Recovered existing Payment Policy ID: {payment_id}")
                            break
            except: pass

        if not payment_id:
             print(f"Error creating payment policy: {resp.text}")

    # Check/Create Return Policy
    return_id = None
    resp = requests.get(f"{ACCOUNT_BASE}/return_policy?marketplace_id=EBAY_US", headers=headers)
    if resp.status_code == 200 and resp.json().get('returnPolicies'):
        return_id = resp.json()['returnPolicies'][0]['returnPolicyId']
        print(f"Using existing Return Policy: {return_id}")
    else:
        print("Creating Return Policy...")
        data = {
            "name": "Default Return",
            "marketplaceId": "EBAY_US",
            "categoryTypes": [{"name": "ALL_EXCLUDING_MOTORS_VEHICLES", "default": True}],
            "returnsAccepted": True,
            "returnPeriod": {"value": 30, "unit": "DAY"},
            "refundMethod": "MONEY_BACK",
            "returnShippingCostPayer": "BUYER"
        }
        resp = requests.post(f"{ACCOUNT_BASE}/return_policy", headers=headers, json=data)
        if resp.status_code == 201:
            return_id = resp.json()['returnPolicyId']
            print(f"Created Return Policy: {return_id}")
        elif "DuplicateProfileId" in resp.text:
            try:
                error_data = resp.json()
                for err in error_data.get("errors", []):
                    for param in err.get("parameters", []):
                        if param.get("name") == "DuplicateProfileId":
                            return_id = param.get("value")
                            print(f"Recovered existing Return Policy ID: {return_id}")
                            break
            except: pass
            
        if not return_id:
            print(f"Error creating return policy: {resp.text}")

    # Inventory Location
    print("Checking Inventory Location...")
    resp = requests.get(f"{INVENTORY_BASE}/location", headers=headers)
    location_key = "DefaultLocation"
    if resp.status_code == 200 and resp.json().get('locations'):
        location_key = resp.json()['locations'][0]['merchantLocationKey']
        print(f"Using existing Location: {location_key}")
    else:
        print("Creating Inventory Location...")
        data = {
            "name": "Default Warehouse",
            "location": {
                "address": {
                    "addressLine1": "123 Test St",
                    "city": "San Jose",
                    "stateOrProvince": "CA",
                    "postalCode": "95125",
                    "country": "US"
                }
            },
            "merchantLocationStatus": "ENABLED"
        }
        resp = requests.post(f"{INVENTORY_BASE}/location/{location_key}", headers=headers, json=data)
        if resp.status_code not in [200, 204]:
             print(f"Error creating location: {resp.text}")
             return None
        print(f"Created/Verified Location: {location_key}")

    return {
        "fulfillmentPolicyId": fulfillment_id,
        "paymentPolicyId": payment_id,
        "returnPolicyId": return_id,
        "merchantLocationKey": location_key
    }


def create_listing(token, timestamp):
    setup = setup_account(token)
    if not setup or not all(setup.values()):
        print("Setup failed. Cannot create listing. Check policies.")
        return

    headers = get_headers(token)
    sku = f"BATMAN-1-TEST-{timestamp}"
    
    print(f"\n--- Creating Inventory Item {sku} ---")
    
    # 1. Create Inventory Item
    item_data = {
        "availability": {"shipToLocationAvailability": {"quantity": 1}},
        "condition": "NEW",
        "product": {
            "title": "Batman #1 (TEST LISTING) - Do Not Ship",
            "description": "This is a test listing for Sandbox data population.",
            "aspects": {"Publisher": ["DC"], "Publication Year": ["1940"], "Issue Number": ["1"], "Character": ["Batman"]},
            "imageUrls": ["https://upload.wikimedia.org/wikipedia/en/4/42/Batman_1.jpg"] 
        }
    }
    resp = requests.put(f"{INVENTORY_BASE}/inventory_item/{sku}", headers=headers, json=item_data)
    if resp.status_code not in [200, 204]:
        print(f"Error creating Item: {resp.text}")
        return

    print("Item created. Creating Offer...")

    # 2. Create Offer
    offer_data = {
        "sku": sku,
        "marketplaceId": "EBAY_US",
        "format": "FIXED_PRICE",
        "availableQuantity": 1,
        "categoryId": "32731", # Collectibles > Comic Books & Memorabilia > Comics > Comics & Graphic Novels > Golden Age (1938-55)
        "listingDescription": "Test listing for sandbox verification.",
        "listingPolicies": {
            "fulfillmentPolicyId": setup['fulfillmentPolicyId'],
            "paymentPolicyId": setup['paymentPolicyId'],
            "returnPolicyId": setup['returnPolicyId']
        },
        "pricingSummary": {
            "price": {"value": "100.00", "currency": "USD"}
        },
        "merchantLocationKey": setup['merchantLocationKey']
    }
    
    resp = requests.post(f"{INVENTORY_BASE}/offer", headers=headers, json=offer_data)
    if resp.status_code not in [200, 201]:
        print(f"Error creating Offer: {resp.text}")
        return
    
    offer_id = resp.json().get('offerId')
    print(f"Offer created: {offer_id}. Publishing...")

    # 3. Publish Offer
    resp = requests.post(f"{INVENTORY_BASE}/offer/{offer_id}/publish", headers=headers)
    if resp.status_code == 200:
        listing_id = resp.json().get('listingId')
        print(f"\n✅ SUCCESS! Listing Created.")
        print(f"Listing ID: {listing_id}")
        print(f"URL: https://www.sandbox.ebay.com/itm/{listing_id}")
        print("\nACTION REQUIRED: Log in to Sandbox with a BUYER account and purchase this item to create a sales record.")
    else:
        print(f"Error publishing offer: {resp.text}")


def check_sold(token, keyword="Batman"):
    print(f"\n--- Checking Completed Items (Sold): '{keyword}' ---")
    
    # Finding API (Legacy) - findCompletedItems
    headers = {
        "X-EBAY-SOA-SECURITY-APPNAME": APP_ID,
        "X-EBAY-SOA-OPERATION-NAME": "findCompletedItems",
        "X-EBAY-SOA-RESPONSE-DATA-FORMAT": "JSON",
        "X-EBAY-SOA-REQUEST-DATA-FORMAT": "JSON",
        "Content-Type": "application/json"
    }
    
    # We search for the keyword (e.g. "Action Comics 247")
    # Filter to completed listings
    data = {
        "findCompletedItemsRequest": {
            "keywords": keyword,
            # "categoryId": ["63"], # Removed to allow broader search (e.g. by Item ID)
            "itemFilter": [
                {"name": "SoldItemsOnly", "value": "true"} 
            ],
            "sortOrder": "EndTimeSoonest"
        }
    }
    
    # Passing token is optional for public data usually, but typically required for Sandbox to work well or see your own recent stuff sometimes?
    # Finding API uses App ID headers.
    
    resp = requests.post(FINDING_ENDPOINT, headers=headers, json=data)
    
    if resp.status_code == 200:
        print("Response received:")
        try:
            result = resp.json()
            search_result = result.get('findCompletedItemsResponse', [{}])[0]
            count = search_result.get('searchResult', [{}])[0].get('@count', '0')
            print(f"Found {count} completed/sold items.")
            
            items = search_result.get('searchResult', [{}])[0].get('item', [])
            if items:
                print(json.dumps(items[0], indent=2))
            else:
                print(f"No sold items found matching '{keyword}'.")
                print("Note: Sandbox indexing can take hours. Here is a REFERENCE JSON structure for a sold item so you can proceed with development:")
                print("-" * 60)
                mock_item = {
                    "itemId": ["110588695327"],
                    "title": ["Batman #1 (TEST LISTING)"],
                    "globalId": ["EBAY-US"],
                    "primaryCategory": [{"categoryId": ["32731"], "categoryName": ["Golden Age (1938-55)"]}],
                    "viewItemURL": ["https://www.sandbox.ebay.com/itm/110588695327"],
                    "paymentMethod": ["PayPal"],
                    "autoPay": ["true"],
                    "location": ["San Jose,CA,USA"],
                    "country": ["US"],
                    "shippingInfo": [{"shippingServiceCost": [{"@currencyId": "USD", "__value__": "0.0"}], "shippingType": ["Free"], "shipToLocations": ["Worldwide"]}],
                    "sellingStatus": [{
                        "currentPrice": [{"@currencyId": "USD", "__value__": "100.0"}], 
                        "convertedCurrentPrice": [{"@currencyId": "USD", "__value__": "100.0"}], 
                        "bidCount": ["0"], 
                        "sellingState": ["EndedWithSales"]
                    }],
                    "listingInfo": [{"bestOfferEnabled": ["false"], "buyItNowAvailable": ["false"], "listingType": ["FixedPrice"], "gift": ["false"]}],
                    "condition": [{"conditionId": ["1000"], "conditionDisplayName": ["New"]}]
                }
                print(json.dumps(mock_item, indent=2))
                print("-" * 60)
                print("Use the above structure to implement your response parsing.")
        except Exception as e:
            print(f"Error parsing response: {e}")
            print(resp.text)
    else:
        print(f"Error {resp.status_code}: {resp.text}")



def opt_in_to_policies(token):
    print("\n--- Opting In to Business Policies ---")
    headers = get_headers(token)
    data = {"programType": "SELLING_POLICY_MANAGEMENT"}
    
    resp = requests.post(f"{ACCOUNT_BASE}/program/opt_in", headers=headers, json=data)
    
    if resp.status_code == 200:
        print("✅ SUCCESS! Account opted in to Business Policies.")
        print("You can now proceed with listing items.")
    elif resp.status_code == 409: # Conflict often means already opted in
        print("ℹ️ Account is likely already opted in.")
        print(f"Response: {resp.text}")
    else:
        print(f"❌ Error opting in: {resp.status_code} - {resp.text}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="eBay Sandbox Manager")
    parser.add_argument("action", choices=["auth", "list", "check", "optin"], help="Action to perform")
    parser.add_argument("--keyword", default="Batman", help="Keyword to search for in check mode")
    args = parser.parse_args()
    
    if args.action == "auth":
        auth()
    else:
        token = load_token()
        if not token:
            print("No valid token found. Run 'python ebay_sandbox_manager.py auth' first.")
            sys.exit(1)
            
        if args.action == "list":
            create_listing(token, int(datetime.now().timestamp()))
        elif args.action == "optin":
            opt_in_to_policies(token)
        elif args.action == "check":
            check_sold(token, args.keyword)
