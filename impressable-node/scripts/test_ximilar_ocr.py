"""Test Ximilar OCR API integration."""
import asyncio
import base64
import os
import sys
from pathlib import Path

# Add parent to path
sys.path.insert(0, str(Path(__file__).parents[1]))

# Load .env
from dotenv import load_dotenv
load_dotenv()

import httpx

async def test_ximilar_ocr(image_path: str):
    """Test Ximilar OCR with a sample image."""
    api_key = os.getenv("XIMILAR_API_KEY")
    if not api_key:
        print("ERROR: XIMILAR_API_KEY not set in .env")
        return
    
    print(f"API Key: {api_key[:8]}...{api_key[-4:]}")
    print(f"Testing with image: {image_path}")
    
    # Read and encode image
    with open(image_path, "rb") as f:
        image_bytes = f.read()
    
    base64_image = base64.b64encode(image_bytes).decode("utf-8")
    
    endpoint = "https://api.ximilar.com/ocr/v2/read"
    payload = {"records": [{"_base64": base64_image}]}
    headers = {
        "Authorization": f"Token {api_key}",
        "Content-Type": "application/json"
    }
    
    print(f"\nCalling: {endpoint}")
    print(f"Payload size: {len(base64_image)} bytes (base64)")
    
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(endpoint, json=payload, headers=headers)
        
        print(f"\nResponse status: {response.status_code}")
        
        if response.status_code == 200:
            data = response.json()
            print("\n=== SUCCESS ===")
            
            import json
            print(f"Full response:\n{json.dumps(data, indent=2)[:2000]}")
            
            records = data.get("records", [])
            if records:
                record = records[0]
                # Ximilar returns OCR in _ocr field
                ocr_data = record.get("_ocr", {})
                print(f"\n--- OCR Data ---")
                print(f"Text: {ocr_data.get('text', 'N/A')}")
                print(f"Confidence: {record.get('_status', {}).get('confidence', 'N/A')}")
        else:
            print(f"\n=== ERROR ===")
            print(f"Response: {response.text}")

if __name__ == "__main__":
    # Use a sample image from test_images
    test_images_dir = Path(__file__).parents[1] / "data" / "test_images"
    
    # Find first image
    sample_image = None
    for ext in ["*.jpg", "*.jpeg", "*.png"]:
        images = list(test_images_dir.glob(ext))
        if images:
            sample_image = images[0]
            break
    
    if sample_image:
        asyncio.run(test_ximilar_ocr(str(sample_image)))
    else:
        print("No test images found in data/test_images/")
