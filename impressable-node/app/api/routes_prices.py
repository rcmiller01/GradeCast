import csv
import io
import json

from fastapi import APIRouter, File, HTTPException, UploadFile

from app.core.roi import PRICE_TABLE_PATH

router = APIRouter(prefix="/prices", tags=["prices"])


@router.post("/update")
async def update_prices(file: UploadFile = File(...)):
    if not file.filename.endswith(".csv"):
        raise HTTPException(status_code=400, detail="File must be a CSV")

    content = await file.read()
    try:
        # Decode bytes to string
        text = content.decode("utf-8")
        reader = csv.DictReader(io.StringIO(text))

        # Normalize headers (strip whitespace, lowercase)
        if not reader.fieldnames:
            raise HTTPException(status_code=400, detail="CSV is empty")

        headers = [h.strip().lower() for h in reader.fieldnames]

        # Check for required columns
        if "grade" not in headers or "price" not in headers:
            raise HTTPException(
                status_code=400, detail="CSV must contain 'grade' and 'price' columns"
            )

        new_prices = {}
        rows_processed = 0

        # Re-create reader with normalized headers mapping if needed,
        # but for simplicity let's just assume the user provides "grade" and "price" headers.
        # A more robust way is to read rows and map by index, but DictReader is easier if headers match.
        # Let's re-read with the original reader and access by name, assuming case-insensitive match or strict match.
        # To be safe, let's just iterate and clean keys.

        reader = csv.DictReader(io.StringIO(text))  # Reset reader

        for row in reader:
            # Clean keys
            clean_row = {k.strip().lower(): v for k, v in row.items() if k}

            if "grade" in clean_row and "price" in clean_row:
                grade = clean_row["grade"].strip()
                try:
                    price = float(
                        clean_row["price"].replace("$", "").replace(",", "").strip()
                    )
                    new_prices[grade] = price
                    rows_processed += 1
                except ValueError:
                    continue  # Skip invalid prices

        if not new_prices:
            raise HTTPException(status_code=400, detail="No valid price data found")

        # Ensure directory exists
        PRICE_TABLE_PATH.parent.mkdir(parents=True, exist_ok=True)

        # Write to JSON
        with PRICE_TABLE_PATH.open("w", encoding="utf-8") as f:
            json.dump(new_prices, f, indent=2)

        return {
            "status": "success",
            "message": f"Updated {len(new_prices)} price tiers",
            "tiers": new_prices,
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to process CSV: {str(e)}")
