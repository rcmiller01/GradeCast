"""Typed review snapshots; production inference payloads remain immutable."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field
from app.models.audit import AuditEventCreate, AuditSessionUpsert
from app.core.type_guards import IntNotBool


class CaptureAuditCase(AuditSessionUpsert):
    # The iOS client retains unknown case keys. Pair the version it received
    # with a new severity event when it cannot send a size marker itself.
    severity_guide: str | None = Field(None, alias="severityGuide", max_length=80, exclude_if=lambda v: v is None)
    audit_log: list[AuditEventCreate] = Field(default_factory=list, alias="auditLog", max_length=10000)


class ComicIdentityCorrection(BaseModel):
    """What the owner says a captured comic is (PUT /capture-submissions/{id}/identity)."""

    title: str = Field(min_length=1, max_length=300)
    issue_number: str = Field(default="", max_length=30)
    publisher: str | None = Field(default=None, max_length=200)
    year: IntNotBool | None = Field(default=None, ge=1800, le=2100)
    gcd_issue_id: IntNotBool | None = Field(default=None, ge=1)


class CaptureAuditSave(BaseModel):
    version: int = Field(ge=0)
    job_id: str = Field(min_length=1, max_length=36)
    mutation_id: UUID
    cases: list[CaptureAuditCase] = Field(min_length=1, max_length=5)
    selected_case_id: str | None = Field(default=None, max_length=512)
    state: Literal["in_review", "completed"] = "in_review"
    review_everything: bool = False
    # Alpha M2.2: the time the tester has been at work on this audit, as their browser counted it,
    # and which editor they were in. Both optional; an older client sends neither.
    active_seconds: int | None = Field(default=None, ge=0, le=7 * 86400)
    editor: Literal["guided", "full"] | None = None
