
"""Helper script to promote all annotations to a new dataset version."""
import argparse
import logging
import sys
from pathlib import Path

# Add project root to sys.path
project_root = Path(__file__).resolve().parents[1]
sys.path.append(str(project_root))

from app.core.annotation_store import read_entries, append_entries
from app.core.annotation_schema import annotations_path, DEFAULT_DATASET_VERSION

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

def promote_version(new_version: str, regex_filter: str = None):
    """
    Promote annotations to a new version.
    
    Args:
        new_version: The new version string (e.g. "v0.2_pilot").
        regex_filter: Optional regex to match specific comic_ids (not implemented yet for simplicity).
    """
    entries = read_entries()
    if not entries:
        logger.warning("No annotations found to promote.")
        return

    logger.info(f"Scanning {len(entries)} entries for version promotion...")
    
    updated_entries = []
    count = 0
    
    for entry in entries:
        # Update version if it differs
        if entry.dataset_version != new_version:
            entry.dataset_version = new_version
            count += 1
        updated_entries.append(entry)

    if count == 0:
        logger.info(f"All entries are already at version {new_version}. No changes made.")
        return

    # Write back all entries
    # Note: append_entries appends. We need a 'overwrite_entries' or similar. 
    # But annotation_store.py only has read/append.
    # We should probably strictly overwrite the file.
    # Let's do it manually here to be safe and atomic-ish.
    
    jsonl_path = project_root / "data" / "annotations" / "annotations.jsonl"
    bak_path = jsonl_path.with_suffix(".jsonl.bak")
    
    # Backup
    import shutil
    shutil.copy(jsonl_path, bak_path)
    logger.info(f"Backed up annotations to {bak_path}")

    # Rewrite
    with jsonl_path.open("w", encoding="utf-8") as fp:
        for entry in updated_entries:
            fp.write(entry.to_json_entry() + "\n")
            
    logger.info(f"Successfully promoted {count} entries to version '{new_version}'.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Promote dataset version.")
    parser.add_argument("version", help="New version string (e.g. v0.2)")
    args = parser.parse_args()
    
    promote_version(args.version)
