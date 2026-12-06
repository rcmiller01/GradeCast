"""
Comic ID API endpoints.

  GET  /comics/typeahead   — lightweight series name autocomplete
  POST /comics/resolve     — full disambiguation: ranked candidates grouped by series year
"""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.services.comic_id_service import (
    TypeaheadSuggestion,
    _resolve_response_to_dict,
    fetch_typeahead_suggestions,
    resolve_comic,
)

router = APIRouter(prefix="/comics", tags=["Comic ID"])


# ---------------------------------------------------------------------------
# Typeahead
# ---------------------------------------------------------------------------


class TypeaheadSuggestionOut(BaseModel):
    series_name: str
    series_start_year: Optional[int] = None
    publisher: str
    normalized: str


class TypeaheadResponse(BaseModel):
    suggestions: List[TypeaheadSuggestionOut]


@router.get("/typeahead", response_model=TypeaheadResponse)
async def typeahead(
    q: str = Query(..., min_length=1, description="Partial series title"),
    limit: int = Query(8, ge=1, le=20),
) -> TypeaheadResponse:
    """
    Lightweight series-title suggestions for autocomplete.

    Returns deduplicated series-level results (not per-issue) with publisher and
    start-year context so the user can disambiguate at search time.

    Example: GET /comics/typeahead?q=amazing+spider
    """
    suggestions = fetch_typeahead_suggestions(q, limit=limit)
    return TypeaheadResponse(
        suggestions=[
            TypeaheadSuggestionOut(
                series_name=s.series_name,
                series_start_year=s.series_start_year,
                publisher=s.publisher,
                normalized=s.normalized,
            )
            for s in suggestions
        ]
    )


# ---------------------------------------------------------------------------
# Resolve
# ---------------------------------------------------------------------------


class ResolveRequest(BaseModel):
    title: str = Field(..., min_length=1, description="Comic series title")
    issue_number: str = Field(..., min_length=1, description="Issue number (e.g. '1', '300', 'annual #1')")
    publisher: Optional[str] = Field(None, description="Publisher hint (optional)")
    image_s3_key: Optional[str] = Field(
        None,
        description="S3 key of a pre-uploaded front cover image (enables Gemini/WebDetection enrichment)",
    )
    use_image_match: bool = Field(
        False,
        description="Force Web Detection escalation even when candidate count is low",
    )
    image_sha256: Optional[str] = Field(
        None,
        description="Client-computed SHA-256 hex of the front cover (used as cache key component)",
    )


@router.post("/resolve")
async def resolve(req: ResolveRequest) -> Dict[str, Any]:
    """
    Resolve a comic title + issue number into ranked, grouped disambiguation candidates.

    **Response shape:**
    ```json
    {
      "query_norm": { "title_norm": "...", "issue_number": "...", ... },
      "candidate_count": 12,
      "groups": [
        {
          "group_key": "Amazing Spider-Man (1963)",
          "series_start_year": 1963,
          "volume": null,
          "items": [
            {
              "comic_catalog_id": "gcd:12345",
              "series_name": "Amazing Spider-Man",
              "issue_number": "1",
              "publisher": "Marvel Comics",
              "format": "regular",
              "variant": null,
              "cover_date": "1963-03-01",
              "confidence": 0.92,
              "why": ["exact title match", "exact issue number match", "publisher matched"]
            }
          ]
        }
      ],
      "escalation": {
        "triggered": false,
        "reason": "",
        "providers_used": ["catalog_only"]
      }
    }
    ```

    **Enrichment stages** (controlled by server-side feature flags):
    - `ENABLE_GEMINI_METADATA=true` + `image_s3_key` → Gemini analyzes cover for year/publisher/format
    - `ENABLE_WEB_DETECTION=true` + `image_s3_key` → Cloud Vision Web Detection re-ranks if needed
    """
    title = req.title.strip()
    issue = req.issue_number.strip()

    if not title:
        raise HTTPException(status_code=422, detail="title must not be blank")
    if not issue:
        raise HTTPException(status_code=422, detail="issue_number must not be blank")

    response = resolve_comic(
        title=title,
        issue_number=issue,
        publisher=req.publisher,
        image_s3_key=req.image_s3_key,
        use_image_match=req.use_image_match,
        image_sha256=req.image_sha256,
    )

    return _resolve_response_to_dict(response)
