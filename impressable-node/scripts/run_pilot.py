import sys
import os
import io
import random
from pathlib import Path
from PIL import Image, ImageDraw

# Add project root to path
sys.path.append(str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)

def create_dummy_image(text: str) -> bytes:
    img = Image.new('RGB', (800, 1200), color=(255, 255, 255))
    d = ImageDraw.Draw(img)
    d.text((100, 100), text, fill=(0, 0, 0))
    # Add some random noise to simulate different images
    for _ in range(10):
        x = random.randint(0, 800)
        y = random.randint(0, 1200)
        d.rectangle([x, y, x+50, y+50], fill=(random.randint(0, 255), 0, 0))
    
    buf = io.BytesIO()
    img.save(buf, format='JPEG')
    return buf.getvalue()

def run_pilot(num_comics: int = 5):
    print(f"Starting Pilot Run with {num_comics} comics...")
    
    success_count = 0
    
    for i in range(num_comics):
        comic_id = f"pilot_comic_{i+1:03d}"
        print(f"\nProcessing {comic_id}...")
        
        # 1. Upload Front Cover
        print("  - Uploading front cover...")
        img_bytes = create_dummy_image(f"{comic_id} Front Cover")
        response = client.post(
            "/grading/upload",
            data={"comic_id": comic_id, "view": "front_cover"},
            files={"file": ("front.jpg", img_bytes, "image/jpeg")}
        )
        
        if response.status_code != 200:
            print(f"  FAILED to upload: {response.text}")
            continue
            
        result = response.json()
        defects = result.get("defects", [])
        print(f"  - Analysis complete. Found {len(defects)} defects.")
        
        # 2. Simulate User Review (Accept all, maybe modify one)
        print("  - Simulating review...")
        if defects:
            # Modify the first defect slightly
            defects[0]["notes"] = "Verified by pilot script"
            
        # 3. Finalize
        print("  - Finalizing...")
        finalize_payload = {
            "comic_id": comic_id,
            "view": "front_cover",
            "defects": defects,
            "notes": "Pilot run auto-finalized"
        }
        
        fin_response = client.post("/grading/finalize", json=finalize_payload)
        
        if fin_response.status_code == 200:
            print("  - Finalized successfully.")
            success_count += 1
        else:
            print(f"  FAILED to finalize: {fin_response.text}")
            
    print(f"\nPilot Run Complete. Success: {success_count}/{num_comics}")

if __name__ == "__main__":
    run_pilot()
