"""
CSV Import Service.

Handles bulk import of comics from CSV files from multiple sources:
- ComicBookRealm (CBR)
- CLZ Comics
- League of Comic Geeks
- Generic CSV
Performs validation, GCD matching, and collection creation.
"""

import csv
import io
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple

from app.models.collection_models import (
    AcquisitionSource,
    CollectionItemCreate,
    CollectionState,
    OwnedDetailsCreate,
)
from app.services.csv_parsers import parse_csv_smart
from app.services.gcd_local import GCDService
from app.services.postgres_collection_adapter import get_collection_service
from app.core.type_guards import is_strict_int, is_strict_number


class CSVImportError(Exception):
    """Raised when CSV import encounters an error."""

    pass


class CSVImportService:
    """
    Service for importing comics from CSV files.

    Supports flexible CSV formats with automatic column mapping.
    """

    # Standard column names we recognize (case-insensitive)
    COLUMN_MAPPING = {
        # Comic identity
        "title": ["title", "series", "series_name", "comic_title"],
        "issue_number": ["issue_number", "issue", "number", "issue_num", "#"],
        "publisher": ["publisher", "pub", "imprint"],
        "year": ["year", "publication_year", "pub_year", "date"],
        "volume": ["volume", "vol", "volume_number"],
        "variant": ["variant", "cover", "variant_type", "cover_type"],
        # Acquisition
        "acquisition_cost": [
            "acquisition_cost",
            "purchase_price",
            "cost",
            "price_paid",
            "paid",
        ],
        "acquisition_date": [
            "acquisition_date",
            "purchase_date",
            "date_acquired",
            "bought_date",
        ],
        "acquisition_source": ["acquisition_source", "source", "bought_from", "store"],
        # Condition
        "raw_grade": ["grade", "raw_grade", "condition", "condition_grade"],
        "is_slabbed": ["slabbed", "is_slabbed", "graded"],
        "slab_grade": ["slab_grade", "certified_grade", "cgc_grade", "cbcs_grade"],
        "slab_company": ["slab_company", "grading_company", "grader", "company"],
        # Storage
        "location": ["location", "box", "storage", "storage_location"],
        "notes": ["notes", "comments", "description"],
        "tags": ["tags", "labels", "categories"],
    }

    def __init__(self):
        self.gcd_service = GCDService()
        self.collection_service = get_collection_service()

    def parse_csv(
        self,
        csv_content: str,
        delimiter: str = ",",
        auto_match_gcd: bool = True,
        use_smart_parser: bool = True,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
        """
        Parse CSV content and return validated items and errors.

        Args:
            csv_content: CSV file content as string
            delimiter: CSV delimiter (default: comma)
            auto_match_gcd: Whether to automatically match comics to GCD
            use_smart_parser: Use format detection and specialized parsers

        Returns:
            Tuple of (valid_items, error_rows, detected_format)
        """
        # Try smart parser first (auto-detects CBR, CLZ, etc.)
        if use_smart_parser:
            try:
                valid_items, error_rows, detected_format = parse_csv_smart(csv_content)

                # Apply GCD matching if enabled
                if auto_match_gcd:
                    for item in valid_items:
                        if not item["data"].get("gcd_issue_id"):
                            gcd_match = self._match_to_gcd(item["data"])
                            if gcd_match:
                                item["data"]["gcd_issue_id"] = gcd_match

                return valid_items, error_rows, detected_format
            except Exception as e:
                # Fall back to generic parser
                pass

        valid_items = []
        error_rows = []

        # Parse CSV
        csv_file = io.StringIO(csv_content)
        reader = csv.DictReader(csv_file, delimiter=delimiter)

        if not reader.fieldnames:
            raise CSVImportError("CSV file has no headers")

        # Map CSV columns to our schema
        column_map = self._map_columns(reader.fieldnames)

        for row_num, row in enumerate(reader, start=2):  # Start at 2 (1 is header)
            try:
                # Parse and validate row
                item_data = self._parse_row(row, column_map)

                # Validate required fields
                errors = self._validate_item(item_data)
                if errors:
                    error_rows.append({"row": row_num, "data": row, "errors": errors})
                    continue

                # Auto-match to GCD if enabled
                if auto_match_gcd and not item_data.get("gcd_issue_id"):
                    gcd_match = self._match_to_gcd(item_data)
                    if gcd_match:
                        item_data["gcd_issue_id"] = gcd_match

                valid_items.append({"row": row_num, "data": item_data})

            except Exception as e:
                error_rows.append(
                    {"row": row_num, "data": row, "errors": [f"Parse error: {str(e)}"]}
                )

        return valid_items, error_rows, "Generic CSV"

    def import_items(
        self, items: List[Dict[str, Any]], user_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Import validated items into the collection.

        Args:
            items: List of validated item data dicts
            user_id: User ID for multi-user support (future)

        Returns:
            Import summary with counts and any errors
        """
        imported = []
        failed = []

        for item_data in items:
            try:
                # Create collection item
                new_item = self.collection_service.add_item(
                    title=item_data["title"],
                    issue_number=item_data.get("issue_number", ""),
                    publisher=item_data.get("publisher", ""),
                    year=item_data.get("year"),
                    volume=item_data.get("volume"),
                    variant=item_data.get("variant"),
                    gcd_issue_id=item_data.get("gcd_issue_id"),
                    state=CollectionState.OWNED,
                    notes=item_data.get("notes"),
                    tags=item_data.get("tags", []),
                )

                # Add owned details if present
                if any(
                    key in item_data
                    for key in [
                        "acquisition_cost",
                        "acquisition_date",
                        "location",
                        "raw_grade",
                    ]
                ):
                    self.collection_service.add_owned_details(
                        item_id=new_item.id,
                        acquisition_date=item_data.get("acquisition_date"),
                        acquisition_cost=item_data.get("acquisition_cost"),
                        acquisition_source=self._parse_acquisition_source(
                            item_data.get("acquisition_source")
                        ),
                        raw_grade=item_data.get("raw_grade"),
                        is_slabbed=item_data.get("is_slabbed", False),
                        slab_grade=item_data.get("slab_grade"),
                        slab_company=item_data.get("slab_company"),
                        location=item_data.get("location"),
                    )

                imported.append(
                    {
                        "id": new_item.id,
                        "title": new_item.display_name,
                        "row": item_data.get("row"),
                    }
                )

            except Exception as e:
                failed.append(
                    {
                        "title": item_data.get("title", "Unknown"),
                        "row": item_data.get("row"),
                        "error": str(e),
                    }
                )

        return {
            "total": len(items),
            "imported": len(imported),
            "failed": len(failed),
            "imported_items": imported,
            "failed_items": failed,
        }

    def _map_columns(self, csv_columns: List[str]) -> Dict[str, str]:
        """
        Map CSV column names to our schema fields.

        Returns dict of {our_field: csv_column}
        """
        column_map = {}
        csv_columns_lower = {col.lower(): col for col in csv_columns}

        for our_field, possible_names in self.COLUMN_MAPPING.items():
            for name in possible_names:
                if name.lower() in csv_columns_lower:
                    column_map[our_field] = csv_columns_lower[name.lower()]
                    break

        return column_map

    def _parse_row(
        self, row: Dict[str, str], column_map: Dict[str, str]
    ) -> Dict[str, Any]:
        """
        Parse a CSV row into our data format.
        """
        data = {}

        # Extract mapped fields
        for our_field, csv_column in column_map.items():
            value = row.get(csv_column, "").strip()
            if not value:
                continue

            # Type conversion
            try:
                if our_field in ["year", "volume"]:
                    data[our_field] = int(value)
                elif our_field in ["acquisition_cost", "raw_grade", "slab_grade"]:
                    # Remove currency symbols and parse
                    clean_value = value.replace("$", "").replace(",", "").strip()
                    data[our_field] = float(clean_value)
                elif our_field == "acquisition_date":
                    # Try common date formats
                    data[our_field] = self._parse_date(value)
                elif our_field == "is_slabbed":
                    data[our_field] = value.lower() in ["yes", "true", "1", "y"]
                elif our_field == "tags":
                    # Split by comma or semicolon
                    data[our_field] = [
                        t.strip()
                        for t in value.replace(";", ",").split(",")
                        if t.strip()
                    ]
                else:
                    data[our_field] = value
            except (ValueError, InvalidOperation) as e:
                # Keep as string if conversion fails
                data[our_field] = value

        return data

    def _validate_item(self, item_data: Dict[str, Any]) -> List[str]:
        """
        Validate item data and return list of errors.
        """
        errors = []

        # Required fields
        if not item_data.get("title"):
            errors.append("Missing required field: title")

        # Data type validation
        if "year" in item_data:
            year = item_data["year"]
            if (
                not is_strict_int(year)
                or year < 1900
                or year > datetime.now().year + 1
            ):
                errors.append(f"Invalid year: {year}")

        if "raw_grade" in item_data:
            grade = item_data["raw_grade"]
            if not is_strict_number(grade) or grade < 0.1 or grade > 10.0:
                errors.append(f"Invalid grade: {grade} (must be 0.1-10.0)")

        return errors

    def _parse_date(self, date_str: str) -> Optional[datetime]:
        """
        Parse date from common formats.
        """
        formats = [
            "%Y-%m-%d",
            "%m/%d/%Y",
            "%d/%m/%Y",
            "%Y/%m/%d",
            "%m-%d-%Y",
            "%B %d, %Y",
            "%b %d, %Y",
        ]

        for fmt in formats:
            try:
                return datetime.strptime(date_str, fmt).date()
            except ValueError:
                continue

        return None

    def _parse_acquisition_source(self, source_str: Optional[str]) -> AcquisitionSource:
        """
        Parse acquisition source from string.
        """
        if not source_str:
            return AcquisitionSource.OTHER

        source_lower = source_str.lower().strip()

        # Map common terms to our enum
        mapping = {
            "lcs": AcquisitionSource.PURCHASE_LCS,
            "local": AcquisitionSource.PURCHASE_LCS,
            "comic shop": AcquisitionSource.PURCHASE_LCS,
            "store": AcquisitionSource.PURCHASE_LCS,
            "online": AcquisitionSource.PURCHASE_ONLINE,
            "ebay": AcquisitionSource.PURCHASE_ONLINE,
            "internet": AcquisitionSource.PURCHASE_ONLINE,
            "convention": AcquisitionSource.PURCHASE_CONVENTION,
            "con": AcquisitionSource.PURCHASE_CONVENTION,
            "show": AcquisitionSource.PURCHASE_CONVENTION,
            "trade": AcquisitionSource.TRADE,
            "traded": AcquisitionSource.TRADE,
            "gift": AcquisitionSource.GIFT,
            "present": AcquisitionSource.GIFT,
            "inheritance": AcquisitionSource.INHERITANCE,
            "inherited": AcquisitionSource.INHERITANCE,
        }

        for key, value in mapping.items():
            if key in source_lower:
                return value

        return AcquisitionSource.OTHER

    def _match_to_gcd(self, item_data: Dict[str, Any]) -> Optional[int]:
        """
        Attempt to match comic to GCD database.

        Returns GCD issue ID if found, None otherwise.
        """
        try:
            # Search by title and issue number
            results = self.gcd_service.search_issues(
                series_name=item_data.get("title", ""),
                issue_number=item_data.get("issue_number", ""),
                publisher=item_data.get("publisher"),
                year=item_data.get("year"),
                limit=1,
            )

            if results and len(results) > 0:
                return results[0]["id"]
        except Exception:
            # GCD matching is best-effort, don't fail import on match errors
            pass

        return None


# Singleton instance
_csv_import_service = None


def get_csv_import_service() -> CSVImportService:
    """Get CSV import service singleton."""
    global _csv_import_service
    if _csv_import_service is None:
        _csv_import_service = CSVImportService()
    return _csv_import_service
