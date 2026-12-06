"""
Enhanced CSV Import Parsers.

Specialized parsers for popular comic collection apps:
- ComicBookRealm (CBR)
- CLZ Comics
- League of Comic Geeks (LoCG)
"""

import csv
import io
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple


class ComicBookRealmParser:
    """
    Parser for ComicBookRealm (CBR) exports.

    CBR Schema:
    - Publisher, Series, Volume, Years, Type, Issue
    - Current Value, Price Paid, Grade, Pile
    - Notes, CERT, Signed, Date Added, Issue Date
    """

    GRADE_MAPPING = {
        # Text grades to numeric (0.5-10.0 scale)
        "gem mint": 10.0,
        "mint": 9.9,
        "near mint+": 9.6,
        "near mint": 9.4,
        "near mint-": 9.2,
        "very fine+": 8.5,
        "very fine": 8.0,
        "very fine-": 7.5,
        "fine+": 6.5,
        "fine": 6.0,
        "fine-": 5.5,
        "very good+": 4.5,
        "very good": 4.0,
        "very good-": 3.5,
        "very good/fine": 5.0,  # Average of VG and Fine
        "good+": 2.5,
        "good": 2.0,
        "good-": 1.5,
        "good/very good": 3.0,  # Average
        "fair": 1.0,
        "poor": 0.5,
    }

    @staticmethod
    def parse(csv_content: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        Parse ComicBookRealm CSV export.

        Returns:
            Tuple of (valid_items, error_rows)
        """
        valid_items = []
        error_rows = []

        reader = csv.DictReader(io.StringIO(csv_content))

        for row_num, row in enumerate(reader, start=2):
            try:
                item_data = {
                    "title": row.get("Series", "").strip(),
                    "issue_number": row.get("Issue", "").strip(),
                    "publisher": row.get("Publisher", "").strip(),
                    "variant": (
                        row.get("Type", "").strip()
                        if row.get("Type", "").strip() not in ["Issue", "issue"]
                        else None
                    ),
                    "notes": row.get("Notes", "").strip(),
                }

                # Parse year from "Years" field (e.g., "2006-2007" or "1988")
                years = row.get("Years", "").strip()
                if years:
                    year_parts = years.split("-")[0].split(",")[0].strip()
                    try:
                        item_data["year"] = int(year_parts)
                    except ValueError:
                        pass

                # Parse volume
                volume = row.get("Volume", "").strip()
                if volume and volume.lower().startswith("vol"):
                    try:
                        item_data["volume"] = int(
                            volume.lower()
                            .replace("vol.", "")
                            .replace("vol", "")
                            .strip()
                        )
                    except ValueError:
                        pass

                # Acquisition data
                price_paid = row.get("Price Paid", "").strip()
                if price_paid:
                    try:
                        item_data["acquisition_cost"] = float(price_paid)
                    except ValueError:
                        pass

                # Parse date added
                date_added = row.get("Date Added", "").strip()
                if date_added:
                    try:
                        item_data["acquisition_date"] = datetime.strptime(
                            date_added, "%Y-%m-%d"
                        ).date()
                    except ValueError:
                        pass

                # Parse grade (text to numeric)
                grade_text = row.get("Grade", "").strip().lower()
                if grade_text in ComicBookRealmParser.GRADE_MAPPING:
                    item_data["raw_grade"] = ComicBookRealmParser.GRADE_MAPPING[
                        grade_text
                    ]

                # Check if slabbed (CERT field)
                cert = row.get("CERT", "").strip()
                if cert:
                    item_data["is_slabbed"] = True
                    item_data["slab_cert_number"] = cert

                # Storage location (Pile field)
                pile = row.get("Pile", "").strip()
                if pile:
                    item_data["location"] = pile

                # Current value (for comparison)
                current_value = row.get("Current Value", "").strip()
                if current_value:
                    try:
                        item_data["_cbr_current_value"] = float(current_value)
                    except ValueError:
                        pass

                # Signed
                signed = row.get("Signed", "").strip().lower()
                if signed in ["yes", "true", "1"]:
                    if item_data.get("notes"):
                        item_data["notes"] += " [SIGNED]"
                    else:
                        item_data["notes"] = "[SIGNED]"

                valid_items.append({"row": row_num, "data": item_data})

            except Exception as e:
                error_rows.append(
                    {"row": row_num, "data": row, "errors": [f"Parse error: {str(e)}"]}
                )

        return valid_items, error_rows


class CLZComicsParser:
    """
    Parser for CLZ Comics exports.

    CLZ Schema:
    - Series, Issue, Variant Description
    - Publisher, Release Date, Format
    - Added Date
    """

    @staticmethod
    def parse(csv_content: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        Parse CLZ Comics CSV export.

        Returns:
            Tuple of (valid_items, error_rows)
        """
        valid_items = []
        error_rows = []

        reader = csv.DictReader(io.StringIO(csv_content))

        for row_num, row in enumerate(reader, start=2):
            try:
                item_data = {
                    "title": row.get("Series", "").strip(),
                    "issue_number": row.get("Issue", "").strip(),
                    "publisher": row.get("Publisher", "").strip(),
                    "variant": row.get("Variant Description", "").strip() or None,
                }

                # Parse release date for year
                release_date = row.get("Release Date", "").strip()
                if release_date:
                    try:
                        # Try various date formats
                        for fmt in ["%Y-%m-%d", "%m/%d/%Y", "%Y", "%b %Y"]:
                            try:
                                dt = datetime.strptime(release_date, fmt)
                                item_data["year"] = dt.year
                                break
                            except ValueError:
                                continue
                    except:
                        pass

                # Parse added date for acquisition date
                added_date = row.get("Added Date", "").strip()
                if added_date:
                    try:
                        item_data["acquisition_date"] = datetime.strptime(
                            added_date, "%Y-%m-%d"
                        ).date()
                    except ValueError:
                        pass

                # Format (e.g., "Comic", "TPB", "Hardcover")
                format_type = row.get("Format", "").strip()
                if format_type and format_type.lower() not in ["comic", "issue"]:
                    if item_data.get("notes"):
                        item_data["notes"] += f" [Format: {format_type}]"
                    else:
                        item_data["notes"] = f"[Format: {format_type}]"

                valid_items.append({"row": row_num, "data": item_data})

            except Exception as e:
                error_rows.append(
                    {"row": row_num, "data": row, "errors": [f"Parse error: {str(e)}"]}
                )

        return valid_items, error_rows


class GenericParser:
    """
    Generic parser with intelligent column detection.

    Falls back to this if no specific format detected.
    """

    @staticmethod
    def detect_format(headers: List[str]) -> Optional[str]:
        """
        Detect which format a CSV is likely to be.

        Returns:
            'cbr', 'clz', or None (generic)
        """
        headers_lower = [h.lower() for h in headers]

        # ComicBookRealm detection
        if "price paid" in headers_lower and "current value" in headers_lower:
            return "cbr"

        # CLZ Comics detection
        if "variant description" in headers_lower and "added date" in headers_lower:
            return "clz"

        return None


def parse_csv_smart(
    csv_content: str,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], str]:
    """
    Smart CSV parser that auto-detects format.

    Args:
        csv_content: CSV file content as string

    Returns:
        Tuple of (valid_items, error_rows, detected_format)
    """
    # Peek at headers
    first_line = csv_content.split("\n")[0]
    reader = csv.DictReader(io.StringIO(first_line + "\n"))
    headers = reader.fieldnames or []

    # Detect format
    detected_format = GenericParser.detect_format(headers)

    # Use appropriate parser
    if detected_format == "cbr":
        valid, errors = ComicBookRealmParser.parse(csv_content)
        return valid, errors, "ComicBookRealm"
    elif detected_format == "clz":
        valid, errors = CLZComicsParser.parse(csv_content)
        return valid, errors, "CLZ Comics"
    else:
        # Fall back to generic parser (from csv_import_service)
        from app.services.csv_import_service import get_csv_import_service

        svc = get_csv_import_service()
        valid, errors = svc.parse_csv(csv_content, auto_match_gcd=False)
        return valid, errors, "Generic CSV"
