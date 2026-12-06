#!/usr/bin/env python3
"""
Migration script to add atomic_defects and condition_delta columns to existing annotations CSV.

This script reads the existing annotations.csv, adds the new columns with empty defaults,
and writes back to preserve backward compatibility.

Usage:
    python scripts/migrate_annotations_schema.py [--dry-run]
"""
import argparse
import csv
import sys
from pathlib import Path
from datetime import datetime

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.core.annotation_schema import AnnotationEntry, annotations_path


def migrate_csv(csv_path: Path, dry_run: bool = False) -> None:
    """
    Migrate existing CSV to new schema by adding atomic_defects and condition_delta columns.
    
    Args:
        csv_path: Path to annotations CSV file
        dry_run: If True, don't write changes
    """
    if not csv_path.exists():
        print(f"✓ No existing annotations file found at {csv_path}")
        print("  New annotations will automatically use the updated schema.")
        return
    
    print(f"Migrating annotations CSV: {csv_path}")
    
    # Read existing rows
    with csv_path.open('r', newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        existing_headers = reader.fieldnames
        rows = list(reader)
    
    print(f"  Found {len(rows)} existing annotations")
    print(f"  Current headers: {len(existing_headers)} columns")
    
    # Check if migration needed
    if 'atomic_defects' in existing_headers and 'condition_delta' in existing_headers:
        print("✓ Schema already migrated!")
        return
    
    # Add new columns to each row
    migrated_rows = []
    for row in rows:
        # Add empty values for new columns if they don't exist
        if 'atomic_defects' not in row:
            row['atomic_defects'] = ''
        if 'condition_delta' not in row:
            row['condition_delta'] = ''
        migrated_rows.append(row)
    
    # Get updated headers from AnnotationEntry.CSV_HEADERS
    new_headers = AnnotationEntry.CSV_HEADERS
    
    if dry_run:
        print("\n[DRY RUN] Would write updated CSV with:")
        print(f"  Headers: {new_headers}")
        print(f"  Rows: {len(migrated_rows)}")
        print("\nSample migrated row:")
        if migrated_rows:
            for key in ['comic_id', 'filename', 'view', 'atomic_defects', 'condition_delta']:
                if key in migrated_rows[0]:
                    print(f"  {key}: {migrated_rows[0][key][:50] if migrated_rows[0][key] else '(empty)'}")
        return
    
    # Backup existing file
    backup_path = csv_path.with_suffix('.csv.backup.' + datetime.now().strftime('%Y%m%d_%H%M%S'))
    csv_path.rename(backup_path)
    print(f"  Created backup: {backup_path.name}")
    
    # Write migrated data
    with csv_path.open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=new_headers)
        writer.writeheader()
        writer.writerows(migrated_rows)
    
    print(f"✓ Migration complete!")
    print(f"  Updated headers: {len(new_headers)} columns")
    print(f"  Wrote {len(migrated_rows)} annotations")


def main():
    parser = argparse.ArgumentParser(
        description="Migrate annotations CSV to new schema with atomic_defects and condition_delta"
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help="Show what would be done without making changes"
    )
    parser.add_argument(
        '--csv-path',
        type=Path,
        default=None,
        help="Path to annotations CSV (default: data/annotations/annotations.csv)"
    )
    
    args = parser.parse_args()
    
    # Determine CSV path
    if args.csv_path:
        csv_path = args.csv_path
    else:
        csv_path = annotations_path(PROJECT_ROOT)
    
    print("=" * 70)
    print("Annotation Schema Migration")
    print("=" * 70)
    print()
    
    migrate_csv(csv_path, dry_run=args.dry_run)
    
    print()
    print("=" * 70)
    if args.dry_run:
        print("Dry run complete. Run without --dry-run to apply changes.")
    else:
        print("Migration complete!")
    print("=" * 70)


if __name__ == '__main__':
    main()
