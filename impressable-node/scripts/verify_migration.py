
import sys
from pathlib import Path

# Add project root to sys.path
project_root = Path(__file__).resolve().parents[1]
sys.path.append(str(project_root))

import logging
from app.core.annotation_store import read_entries

# Configure logging to see migration errors
logging.basicConfig(level=logging.INFO)


def main():
    print("Reading entries...")
    entries = read_entries()
    print(f"Read {len(entries)} entries.")
    
    # Check if migration happened
    data_dir = project_root / "data" / "annotations"
    jsonl_path = data_dir / "annotations.jsonl"
    bak_path = data_dir / "annotations.csv.bak"
    
    if jsonl_path.exists():
        print("SUCCESS: annotations.jsonl exists.")
    else:
        print("FAILURE: annotations.jsonl does not exist.")
        
    if bak_path.exists():
        print("SUCCESS: annotations.csv.bak exists.")
    else:
        print("FAILURE: annotations.csv.bak does not exist (or csv was already missing).")

if __name__ == "__main__":
    main()
