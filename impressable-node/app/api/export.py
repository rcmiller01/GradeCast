"""
Data Export API endpoints.

``GET /csv`` and ``GET /json`` export the caller's own collection and are open to every account
(alpha plan M2.4). The summary and import routes are older and operator-only.
"""

from datetime import datetime
from typing import Optional

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.database import get_db
from app.core.permissions import require_feature
from app.models.collection_models import CollectionState
from app.models.feature_flags import Feature
from app.services import collection_export
from app.services.collection_service import get_collection_service
from app.services.csv_import_service import CSVImportError, get_csv_import_service

router = APIRouter(prefix="/api/export", tags=["export"])


# ============================================================================
# Export Endpoints
# ============================================================================


def _file(body: str, media_type: str, extension: str) -> Response:
    return Response(content=body, media_type=media_type, headers={
        "Content-Disposition": f'attachment; filename="{collection_export.filename(extension)}"',
        "Cache-Control": "no-store",
    })


def _owner(user: dict) -> str:
    return user.get("sub") or user.get("user_id") or "unknown"


@router.get("/csv")
def export_csv(
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
    state: Optional[CollectionState] = Query(default=None, description="Only comics in this state"),
):
    """The caller's whole collection as a CSV file, for a spreadsheet (alpha plan M2.4).

    Every comic of the caller and no one else's. Open to every account: it is their own data.
    """
    rows = collection_export.items(db, _owner(user), state.value if state else None)
    return _file(collection_export.as_csv(rows), "text/csv; charset=utf-8", "csv")


@router.get("/json")
def export_json(
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
    state: Optional[CollectionState] = Query(default=None, description="Only comics in this state"),
):
    """The caller's whole collection as JSON, with every value as stored."""
    rows = collection_export.items(db, _owner(user), state.value if state else None)
    return _file(collection_export.as_json(rows), "application/json", "json")


# The routes below still read the legacy shared store, not the caller's collection, and the CSV import
# does not record whose comics it adds. They are operator-only (app/core/route_policy.py) until rebuilt.


@router.get("/summary")
@require_feature(Feature.EXPORT_RAW)  # Available to all tiers
async def export_summary(request: Request, user: dict = Depends(get_current_user)):
    """
    Get a summary of the collection for quick overview.

    Useful for dashboards and quick stats.
    Available to all tiers.
    """
    svc = get_collection_service()
    stats = svc.get_stats()

    # Get top publishers
    items = svc.list_items(limit=10000)
    publisher_counts = {}
    for item in items:
        pub = item.publisher or "Unknown"
        publisher_counts[pub] = publisher_counts.get(pub, 0) + 1

    top_publishers = sorted(publisher_counts.items(), key=lambda x: x[1], reverse=True)[
        :10
    ]

    return {
        "stats": stats.model_dump(),
        "top_publishers": [{"name": p[0], "count": p[1]} for p in top_publishers],
        "export_date": datetime.now().isoformat(),
    }


# ============================================================================
# Import Endpoints
# ============================================================================


@router.post("/import/csv/validate")
async def validate_csv_import(
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
    auto_match_gcd: bool = Query(
        default=True, description="Auto-match to GCD database"
    ),
):
    """
    Validate a CSV file for import without actually importing.

    Returns preview of valid items and any errors found.
    Supports flexible CSV formats with automatic column mapping.

    Available to Free tier for validation, actual import requires Pro+.
    """
    # Read file content
    try:
        content = await file.read()
        csv_content = content.decode("utf-8")
    except Exception as e:
        raise HTTPException(
            status_code=400, detail=f"Failed to read CSV file: {str(e)}"
        )

    # Parse and validate
    import_service = get_csv_import_service()

    try:
        valid_items, error_rows, detected_format = import_service.parse_csv(
            csv_content=csv_content, auto_match_gcd=auto_match_gcd
        )
    except CSVImportError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Import validation failed: {str(e)}"
        )

    return {
        "success": True,
        "total_rows": len(valid_items) + len(error_rows),
        "valid_count": len(valid_items),
        "error_count": len(error_rows),
        "detected_format": detected_format,
        "valid_items": valid_items[:100],  # Limit preview to 100 items
        "error_rows": error_rows,
        "message": f"Validated {len(valid_items)} items with {len(error_rows)} errors (Format: {detected_format})",
    }


@router.post("/import/csv")
@require_feature(Feature.EXPORT_RAW)  # Available to all tiers
async def import_csv(
    request: Request,
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
    auto_match_gcd: bool = Query(
        default=True, description="Auto-match to GCD database"
    ),
    skip_errors: bool = Query(default=True, description="Skip rows with errors"),
):
    """
    Import collection from CSV file.

    Supports flexible CSV formats including CLZ Comics exports.

    Expected columns (flexible, case-insensitive):
    - title (required)
    - issue_number, publisher, year, volume, variant
    - acquisition_cost (purchase_price), acquisition_date, acquisition_source
    - grade (raw_grade), location, notes, tags

    Free tier: Basic CSV import
    Pro+ tier: Advanced features (auto-matching, bulk operations)
    """
    # Read file content
    try:
        content = await file.read()
        csv_content = content.decode("utf-8")
    except Exception as e:
        raise HTTPException(
            status_code=400, detail=f"Failed to read CSV file: {str(e)}"
        )

    # Parse and validate
    import_service = get_csv_import_service()

    try:
        valid_items, error_rows, detected_format = import_service.parse_csv(
            csv_content=csv_content, auto_match_gcd=auto_match_gcd
        )
    except CSVImportError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"CSV parsing failed: {str(e)}")

    # Check if there are errors and skip_errors is False
    if error_rows and not skip_errors:
        raise HTTPException(
            status_code=400,
            detail=f"CSV has {len(error_rows)} errors. Fix them or set skip_errors=true",
            headers={"X-Error-Count": str(len(error_rows))},
        )

    # Import valid items
    if not valid_items:
        return {
            "success": False,
            "message": "No valid items to import",
            "error_count": len(error_rows),
            "error_rows": error_rows,
        }

    # Extract just the data from valid items
    items_to_import = [item["data"] for item in valid_items]

    try:
        result = import_service.import_items(
            items=items_to_import, user_id=user.get("user_id")
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Import failed: {str(e)}")

    return {
        "success": True,
        **result,
        "detected_format": detected_format,
        "validation_errors": len(error_rows),
        "message": f"Imported {result['imported']} of {result['total']} items from {detected_format} export",
    }


@router.post("/import/clz", status_code=501)
async def import_clz(user: dict = Depends(get_current_user)):
    """
    Import collection from CLZ Comics export.

    Status: Use /import/csv instead - CLZ exports are CSV compatible.
    """
    return {
        "status": "use_csv_import",
        "message": "CLZ Comics exports are CSV compatible. Use /import/csv endpoint instead.",
        "endpoint": "/api/export/import/csv",
    }
