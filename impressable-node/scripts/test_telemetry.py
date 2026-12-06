import sys
import os
import json
import asyncio
from pathlib import Path

# Add project root to path
sys.path.append(str(Path(__file__).resolve().parents[1]))

from app.core.telemetry import telemetry
from app.models.analysis import FinalizeRequest, Defect
from app.services.grading_service import grading_service

async def test_telemetry():
    print("Testing Telemetry Logging...")
    
    # 1. Test direct logging
    telemetry.log_error("test_context", "This is a test error")
    
    # 2. Test via service (Finalize)
    req = FinalizeRequest(
        comic_id="test_comic_telemetry",
        view="front_cover",
        defects=[
            Defect(id="1", type="spine_tick", color_break=True, pressability="none", fix_method_category="none", safety_level="low", expected_grade_delta_min=0.1, expected_grade_delta_max=0.2, bbox=[0,0,10,10], confidence=0.9)
        ],
        notes="Test telemetry notes"
    )
    
    await grading_service.finalize_grading(req)
    
    # 3. Verify Log File
    log_file = Path("logs/telemetry.jsonl")
    if not log_file.exists():
        print("FAIL: Log file not created")
        return

    print(f"Reading {log_file}...")
    found_error = False
    found_correction = False
    
    with open(log_file, "r") as f:
        for line in f:
            try:
                entry = json.loads(line)
                if entry.get("event") == "error" and entry.get("context") == "test_context":
                    found_error = True
                if entry.get("event") == "correction" and entry.get("comic_id") == "test_comic_telemetry":
                    found_correction = True
            except json.JSONDecodeError:
                pass
                
    if found_error and found_correction:
        print("SUCCESS: Telemetry events found in log.")
    else:
        print(f"FAIL: Missing events. Error: {found_error}, Correction: {found_correction}")

if __name__ == "__main__":
    asyncio.run(test_telemetry())
