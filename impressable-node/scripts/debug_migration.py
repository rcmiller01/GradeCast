
import sys
import csv
import traceback
from pathlib import Path

# Add project root to sys.path
project_root = Path(__file__).resolve().parents[1]
sys.path.append(str(project_root))

from app.core.annotation_schema import AnnotationEntry

def debug_migration():
    csv_path = project_root / "data" / "annotations" / "annotations.csv"
    jsonl_path = project_root / "data" / "annotations" / "annotations.jsonl"
    
    print(f"Checking CSV: {csv_path}")
    if not csv_path.exists():
        print("CSV does not exist!")
        return

    try:
        print("Reading CSV...")
        entries = []
        with csv_path.open("r", newline="", encoding="utf-8") as fp:
            reader = csv.DictReader(fp)
            for i, row in enumerate(reader):
                print(f"Row {i}: {row.keys()}") 
                try:
                    entry = AnnotationEntry.from_csv_row(row)
                    entries.append(entry)
                except Exception as e:
                    print(f"Failed to parse row {i}: {e}")
                    raise
        
        print(f"Parsed {len(entries)} entries.")
        
        print("Writing JSONL...")
        with jsonl_path.open("w", encoding="utf-8") as fp:
            for entry in entries:
                fp.write(entry.to_json_entry() + "\n")
        
        print("Write successful.")
        
    except Exception:
        traceback.print_exc()

if __name__ == "__main__":
    debug_migration()
