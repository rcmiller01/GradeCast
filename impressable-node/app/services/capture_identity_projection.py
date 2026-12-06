"""Durable, queue-safe projection of capture result identity metadata."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping
from uuid import UUID

from app.models.premium import (
    ComicIssueIdentity,
    CoverIdentityEvidence,
    IdentityMatchVerdict,
    MetadataFieldEdit,
    PremiumGradeResult,
)


IDENTITY_RESULT_FIELDS = (
    "identity",
    "cover_identity_evidence",
    "identity_match_verdict",
    "metadata_edits",
)


def identity_snapshot_from_result(
    result: PremiumGradeResult,
    *,
    source: str = "pipeline_result",
) -> dict[str, Any]:
    """Build the small mutable read model; the immutable result stays unchanged."""
    return identity_snapshot_from_components(
        identity=result.identity,
        evidence=result.cover_identity_evidence,
        verdict=result.identity_match_verdict,
        metadata_edits=result.metadata_edits,
        source=source,
    )


def identity_snapshot_from_components(
    *,
    identity: ComicIssueIdentity | None,
    evidence: CoverIdentityEvidence | None,
    verdict: IdentityMatchVerdict | None = None,
    metadata_edits: list[MetadataFieldEdit] | None = None,
    source: str,
) -> dict[str, Any]:
    """Build the projection even when a failed capture has no grade result."""
    identity_payload = identity.model_dump(mode="json") if identity else None
    evidence_payload = evidence.model_dump(mode="json") if evidence else None
    has_title = bool(identity_payload and str(identity_payload.get("series_name") or "").strip())
    has_issue = bool(identity_payload and str(identity_payload.get("issue_number") or "").strip())
    if has_title and has_issue:
        status = "identified"
    elif has_title or has_issue:
        status = "partial"
    elif evidence_payload and evidence_payload.get("error"):
        status = "error"
    else:
        status = "unidentified"
    return {
        "schema_version": "capture_identity_v1",
        "status": status,
        "source": source,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "identity": identity_payload,
        "cover_identity_evidence": evidence_payload,
        "identity_match_verdict": (
            verdict.model_dump(mode="json")
            if verdict
            else None
        ),
        "metadata_edits": [item.model_dump(mode="json") for item in (metadata_edits or [])],
    }


def overlay_identity_snapshot(
    result_payload: Mapping[str, Any],
    snapshot: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Overlay backfilled identity only where an immutable result has no value."""
    result = dict(result_payload)
    if not snapshot:
        return result
    for field in IDENTITY_RESULT_FIELDS:
        value = snapshot.get(field)
        if value not in (None, [], {}) and result.get(field) in (None, [], {}):
            result[field] = value
    return result


def format_comic_title(title: Any, issue: Any = None) -> str:
    title_text = str(title or "").strip()
    issue_text = str(issue or "").strip()
    if not title_text:
        return "Unidentified comic"
    if not issue_text or title_text.casefold() == "unidentified comic":
        return title_text
    suffix = issue_text if issue_text.startswith("#") else f"#{issue_text}"
    return title_text if title_text.endswith(suffix) else f"{title_text} {suffix}"


def is_placeholder_title(value: Any) -> bool:
    text = str(value or "").strip()
    if not text or text.casefold() == "unidentified comic":
        return True
    if text.casefold().startswith(("bulk:", "capture:")):
        return True
    try:
        UUID(text)
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def title_from_identity_snapshot(snapshot: Mapping[str, Any] | None) -> str:
    identity = snapshot.get("identity") if snapshot else None
    if not isinstance(identity, Mapping):
        return "Unidentified comic"
    return format_comic_title(identity.get("series_name"), identity.get("issue_number"))
