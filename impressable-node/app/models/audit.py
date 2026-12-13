"""Schemas for human QA audit ingestion and RL event capture."""

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator
from app.core.audit_geometry import validate_polygon, polygon_bounds

# Reuse the premium pipeline's tracked-edit ledger shape (field, original_value,
# original_source, new_value, edited_by, edited_at) rather than inventing a
# parallel one for the audit side (WO-2026-07-17-A).
from app.models.premium import MetadataFieldEdit
from app.core.type_guards import FloatNotBool, IntNotBool


class AuditStatus(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    NEEDS_REVIEW = "needs_review"


class AuditView(str, Enum):
    FRONT_FLAT = "front_flat"
    BACK_FLAT = "back_flat"
    FRONT_ANGLED = "front_angled"
    BACK_ANGLED = "back_angled"
    CENTERFOLD = "centerfold"


class OnlineState(str, Enum):
    ONLINE = "online"
    OFFLINE = "offline"


class PageColor(str, Enum):
    UNKNOWN = "unknown"
    WHITE = "white"
    OFF_WHITE_TO_WHITE = "off_white_to_white"
    OFF_WHITE = "off_white"
    CREAM_TO_OFF_WHITE = "cream_to_off_white"
    CREAM = "cream"
    LIGHT_TAN_TO_OFF_WHITE = "light_tan_to_off_white"
    LIGHT_TAN = "light_tan"
    TAN = "tan"
    BROWN = "brown"
    SLIGHTLY_BRITTLE = "slightly_brittle"
    BRITTLE = "brittle"


class AuditEventType(str, Enum):
    PROPOSAL_IMPORTED_FROM_MODEL = "proposal_imported_from_model"
    PROPOSAL_ACCEPTED = "proposal_accepted"
    PROPOSAL_REJECTED = "proposal_rejected"
    PROPOSAL_MARKED_PENDING = "proposal_marked_pending"
    PROPOSAL_MARKED_REVIEW = "proposal_marked_review"
    LEGACY_PROPOSAL_REMOVED = "proposal_removed"
    LEGACY_PROPOSAL_UPDATED = "proposal_updated"
    BBOX_MOVED = "bbox_moved"
    BBOX_RESIZED = "bbox_resized"
    BBOX_RESET = "bbox_reset"
    FAMILY_CHANGED = "family_changed"
    SEVERITY_CHANGED = "severity_changed"
    VIEW_MATCH_CHANGED = "view_match_changed"
    VLM_NOTES_EDITED = "vlm_notes_edited"
    QA_NOTE_EDITED = "qa_note_edited"
    BOX_ADDED = "box_added"
    BOX_DELETED = "box_deleted"
    DEFECT_RESET = "defect_reset"
    PAGE_COLOR_CHANGED = "page_color_changed"
    COLLECTION_SAVED = "collection_saved"
    METADATA_FIELD_EDITED = "metadata_field_edited"


class AuditEventSyncStatus(str, Enum):
    QUEUED = "queued"
    SYNCING = "syncing"
    SYNCED = "synced"
    FAILED = "failed"
    CONFLICT = "conflict"


class AuditRejectionReason(str, Enum):
    NOTHING_THERE = "nothing_there"
    ARTWORK = "artwork"
    WRONG_TYPE = "wrong_type"
    WRONG_EXTENT = "wrong_extent"
    PHOTO_ARTIFACT = "photo_artifact"
    REJECTED_DUPLICATE = "rejected_duplicate"
    OTHER = "other"


class DuplicateResolution(str, Enum):
    NEEDS_CANONICAL = "needs_canonical"
    LINKED = "linked"


def _validate_duplicate_fields(
    *,
    status: Optional[AuditStatus],
    rejection_reason: Optional[AuditRejectionReason],
    duplicate_resolution: Optional[DuplicateResolution],
    canonical_audit_session_id: Optional[str],
    canonical_proposal_id: Optional[str],
) -> None:
    canonical_fields = (canonical_audit_session_id, canonical_proposal_id)
    if rejection_reason is not None and status is not None and status != AuditStatus.REJECTED:
        raise ValueError("rejection_reason is only valid for rejected proposals")
    if rejection_reason != AuditRejectionReason.REJECTED_DUPLICATE:
        if duplicate_resolution is not None or any(canonical_fields):
            raise ValueError("duplicate linkage is only valid for rejected_duplicate")
        return
    if duplicate_resolution is None:
        raise ValueError("rejected_duplicate requires duplicate_resolution")
    if duplicate_resolution == DuplicateResolution.LINKED and not all(canonical_fields):
        raise ValueError("linked rejected_duplicate requires a canonical audit session and proposal")
    if duplicate_resolution == DuplicateResolution.NEEDS_CANONICAL and any(canonical_fields):
        raise ValueError("needs_canonical rejected_duplicate cannot carry a canonical proposal")


class AuditSourceModels(BaseModel):
    detector: str
    dino: str
    vlm: str
    policy_version: str
    pipeline: Optional[str] = None
    pipeline_action: Optional[str] = None
    detector_resolution_mode: Optional[str] = None
    audit_import_run_id: Optional[str] = None


# The existing wire key and column hold a structural answer, scoped to its family.
# Sized partial damage has its own marker so old band numbers are never reinterpreted.
StructuralState = Literal["one_staple", "detached", "detached_split", "partial_split", "through",
                          "sized_piece", "third_of_cover"]


class AuditViewMatch(BaseModel):
    """An explicit grading instruction in a capture review. Omitted or null means automatic."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    mode: Literal["same", "distinct"]
    flat_id: str | None = Field(None, alias="flatId", min_length=1, max_length=100, exclude_if=lambda x: x is None)

    @model_validator(mode="after")
    def check_target(self):
        if (self.mode == "same") != bool(self.flat_id):
            raise ValueError("Only a match to the same mark can specify a flat box")
        return self


class AuditEventState(BaseModel):
    view_match: Optional[AuditViewMatch] = None
    bbox: Optional[List[FloatNotBool]] = Field(None, min_length=4, max_length=4)
    polygon: Optional[List[tuple[FloatNotBool, FloatNotBool]]] = Field(None, min_length=3, max_length=128)
    family: Optional[str] = None
    severity_band: Optional[IntNotBool] = Field(None, ge=1, le=5)
    attachment_state: Optional[StructuralState] = None
    defect_count: Optional[IntNotBool] = Field(None, ge=1, le=50)
    color_break: Optional[bool] = None
    status: Optional[AuditStatus] = None
    vlm_notes: Optional[str] = None
    vlm_review_reasons: Optional[List[str]] = None
    reviewer_note: Optional[str] = None
    page_color: Optional[PageColor] = None
    proposal_exists: Optional[bool] = None
    rejection_reason: Optional[AuditRejectionReason] = None
    duplicate_resolution: Optional[DuplicateResolution] = None
    canonical_duplicate_audit_session_id: Optional[str] = Field(None, max_length=512)
    canonical_duplicate_proposal_id: Optional[str] = Field(None, max_length=100)
    collection_item_id: Optional[str] = None
    # Additive carrier for metadata_field_edited events (WO-2026-07-17-C).
    # Mirrors the before/after convention already used for page_color_changed
    # (page_color) and collection_saved (collection_item_id): the edited
    # AuditSessionMetadata field name/value/source ride on the same
    # AuditEventState `before`/`after` snapshots rather than a parallel
    # payload shape.
    metadata_field: Optional[str] = Field(
        None,
        description=(
            "AuditSessionMetadata field name being edited, e.g. series_title, "
            "issue_number, publisher, year, label_grade, cert_no, page_quality."
        ),
    )
    metadata_value: Optional[str] = None
    metadata_source: Optional[str] = None

    @model_serializer(mode="wrap")
    def serialize_outline(self, handler):
        data = handler(self)
        # Missing means unchanged; explicit null means reset to a rectangle.
        for key in ("attachment_state", "defect_count", "color_break", "view_match"):
            if key not in self.model_fields_set:
                data.pop(key, None)
        if "polygon" not in self.model_fields_set:
            data.pop("polygon", None)
        return data

    @model_validator(mode="after")
    def validate_outline(self):
        if self.polygon is not None:
            validate_polygon(self.polygon)
            self.bbox = polygon_bounds(self.polygon)
        return self

    @model_validator(mode="after")
    def validate_duplicate_linkage(self):
        _validate_duplicate_fields(
            status=self.status,
            rejection_reason=self.rejection_reason,
            duplicate_resolution=self.duplicate_resolution,
            canonical_audit_session_id=self.canonical_duplicate_audit_session_id,
            canonical_proposal_id=self.canonical_duplicate_proposal_id,
        )
        return self


class AuditEventDisplay(BaseModel):
    action: str
    details: str


class AuditEventCreate(BaseModel):
    event_id: str
    client_event_id: str
    client_sequence: Optional[IntNotBool] = Field(None, ge=0)
    audit_session_id: str
    collection_item_id: Optional[str] = None
    gcd_issue_id: Optional[IntNotBool] = None
    rl_group_id: Optional[str] = None
    rl_group_index: Optional[IntNotBool] = None
    rl_group_size: Optional[IntNotBool] = None
    view: AuditView
    proposal_id: Optional[str] = None
    event_type: AuditEventType
    created_at_client: datetime
    created_at_server: Optional[datetime] = None
    reviewer_id: str
    online_state: OnlineState
    source_models: AuditSourceModels
    before: Optional[AuditEventState] = None
    after: Optional[AuditEventState] = None
    reason: Optional[str] = None
    page_color: PageColor = PageColor.UNKNOWN
    display: AuditEventDisplay
    sync_status: AuditEventSyncStatus = AuditEventSyncStatus.QUEUED


class AuditEventResponse(BaseModel):
    server_event_id: str
    created_at_server: datetime
    sync_status: AuditEventSyncStatus
    idempotent: bool = False
    conflict_state: str = "none"


class AuditProposalUpsert(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    proposal_id: str = Field(..., alias="id")
    family: str
    original_family: Optional[str] = Field(None, alias="originalFamily")
    severity_band: Optional[IntNotBool] = Field(None, alias="severityBand", ge=1, le=5)
    original_severity_band: Optional[IntNotBool] = Field(
        None, alias="originalSeverityBand", ge=1, le=5
    )
    bbox: List[FloatNotBool] = Field(..., min_length=4, max_length=4)
    original_bbox: Optional[List[FloatNotBool]] = Field(None, alias="originalBbox")
    polygon: Optional[List[tuple[FloatNotBool, FloatNotBool]]] = Field(None, min_length=3, max_length=128)
    original_polygon: Optional[List[tuple[FloatNotBool, FloatNotBool]]] = Field(None, alias="originalPolygon", min_length=3, max_length=128)
    status: AuditStatus = AuditStatus.PENDING
    original_status: Optional[AuditStatus] = Field(None, alias="originalStatus")
    source: Optional[str] = None
    consensus_group_id: Optional[str] = Field(None, alias="consensusGroupId")
    proposal_sources: List[str] = Field(default_factory=list, alias="proposalSources")
    proposal_source_count: Optional[IntNotBool] = Field(None, alias="proposalSourceCount")
    fused_group_size: Optional[IntNotBool] = Field(None, alias="fusedGroupSize")
    pressability: Optional[str] = None
    color_break: Optional[bool] = Field(None, alias="colorBreak")
    # Guided audit (alpha M2.2). How many defects of this size the box holds (none = one), and for a
    # detached cover how far off it is. None of the three is a model's opinion once a person has set it.
    defect_count: Optional[IntNotBool] = Field(None, alias="defectCount", ge=1, le=50)
    attachment_state: Optional[StructuralState] = Field(None, alias="attachmentState")
    view_match: Optional[AuditViewMatch] = Field(None, alias="viewMatch")
    dino: Optional[Dict[str, Any]] = None
    vlm: Optional[Dict[str, Any]] = None
    vlm_notes: Optional[str] = Field(None, alias="vlmNotes")
    original_vlm_notes: Optional[str] = Field(None, alias="originalVlmNotes")
    vlm_review_reasons: List[str] = Field(default_factory=list, alias="vlmReviewReasons")
    original_vlm_review_reasons: List[str] = Field(
        default_factory=list,
        alias="originalVlmReviewReasons",
    )
    reviewer_note: Optional[str] = Field(None, alias="reviewerNote")
    training_excluded: bool = Field(False, alias="trainingExcluded")
    rejection_reason: Optional[AuditRejectionReason] = Field(None, alias="rejectionReason")
    duplicate_resolution: Optional[DuplicateResolution] = Field(None, alias="duplicateResolution")
    canonical_duplicate_audit_session_id: Optional[str] = Field(
        None,
        alias="canonicalDuplicateAuditSessionId",
        max_length=512,
    )
    canonical_duplicate_proposal_id: Optional[str] = Field(
        None,
        alias="canonicalDuplicateProposalId",
        max_length=100,
    )
    updated_at_client: Optional[datetime] = Field(None, alias="updatedAt")

    @model_serializer(mode="wrap")
    def serialize_outline(self, handler):
        data = handler(self)
        # Keep legacy save payloads stable when neither outline field was sent.
        for field, alias in (("polygon", "polygon"), ("original_polygon", "originalPolygon"), ("view_match", "viewMatch")):
            if field not in self.model_fields_set:
                data.pop(field, None)
                data.pop(alias, None)
        return data

    @model_validator(mode="after")
    def validate_outline(self):
        if self.polygon is not None:
            validate_polygon(self.polygon)
            self.bbox = polygon_bounds(self.polygon)
        if self.original_polygon is not None:
            validate_polygon(self.original_polygon)
            self.original_bbox = polygon_bounds(self.original_polygon)
        return self

    @model_validator(mode="after")
    def validate_duplicate_linkage(self):
        _validate_duplicate_fields(
            status=self.status,
            rejection_reason=self.rejection_reason,
            duplicate_resolution=self.duplicate_resolution,
            canonical_audit_session_id=self.canonical_duplicate_audit_session_id,
            canonical_proposal_id=self.canonical_duplicate_proposal_id,
        )
        return self


class AuditSessionMetadata(BaseModel):
    """Comic identity + slab metadata surfaced for audit-side human review.

    Additive projection of the premium pipeline's identity/slab_metadata onto
    the audit session so the PWA can display and edit it without a second
    round trip. Sourced from result.identity + result.slab_metadata at import
    time (see app.services.audit_import), and editable thereafter via
    AuditSessionUpsert.metadata / metadata_edits.
    """

    model_config = ConfigDict(populate_by_name=True)

    series_title: Optional[str] = Field(None, alias="seriesTitle")
    issue_number: Optional[str] = Field(None, alias="issueNumber")
    publisher: Optional[str] = None
    year: Optional[IntNotBool] = None
    label_grade: Optional[str] = Field(None, alias="labelGrade")
    cert_no: Optional[str] = Field(None, alias="certNo")
    page_quality: Optional[str] = Field(None, alias="pageQuality")
    identity_source: Optional[str] = Field(
        None,
        alias="identitySource",
        description="e.g. label_ocr | cover_ocr | cert_lookup | filename | human",
    )
    identity_match_verdict: Optional[str] = Field(
        None,
        alias="identityMatchVerdict",
        description="e.g. same_issue | different_issue | uncertain",
    )


class AuditSessionUpsert(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    audit_session_id: str = Field(..., alias="id")
    submission_id: Optional[str] = None
    title: Optional[str] = None
    issue: Optional[str] = None
    view: AuditView
    image_url: Optional[str] = Field(None, alias="imageUrl")
    reference_label: Optional[str] = Field(None, alias="referenceLabel")
    pipeline_version: Optional[str] = Field(None, alias="pipelineVersion")
    source_models: Optional[AuditSourceModels] = Field(None, alias="sourceModels")
    native_image_width: Optional[IntNotBool] = Field(None, alias="nativeImageWidth")
    native_image_height: Optional[IntNotBool] = Field(None, alias="nativeImageHeight")
    working_image_width: Optional[IntNotBool] = Field(None, alias="workingImageWidth")
    working_image_height: Optional[IntNotBool] = Field(None, alias="workingImageHeight")
    used_native_image: bool = Field(False, alias="usedNativeImage")
    resolution_mode: Optional[str] = Field(None, alias="resolutionMode")
    page_color: PageColor = Field(PageColor.UNKNOWN, alias="pageColor")
    created_at_client: Optional[datetime] = Field(None, alias="createdAt")
    updated_at_client: Optional[datetime] = Field(None, alias="updatedAt")
    collection_item_id: Optional[str] = Field(None, alias="collectionItemId")
    gcd_issue_id: Optional[IntNotBool] = Field(None, alias="gcdIssueId")
    rl_group_id: Optional[str] = Field(None, alias="rlGroupId")
    rl_group_index: Optional[IntNotBool] = Field(None, alias="rlGroupIndex")
    rl_group_size: Optional[IntNotBool] = Field(None, alias="rlGroupSize")
    submitted_cover_image_uri: Optional[str] = Field(
        None, alias="submittedCoverImageUri"
    )
    clean_reference_image_uri: Optional[str] = Field(
        None, alias="cleanReferenceImageUri"
    )
    reviewer_id: Optional[str] = Field(None, alias="reviewerId")
    proposals: List[AuditProposalUpsert] = Field(default_factory=list)
    metadata: Optional[AuditSessionMetadata] = None
    metadata_edits: List[MetadataFieldEdit] = Field(
        default_factory=list,
        alias="metadataEdits",
        description=(
            "Append-only ledger of tracked human edits to comic metadata "
            "fields, following the premium pipeline's record_metadata_edit "
            "convention (field, original_value, original_source, new_value, "
            "edited_by, edited_at)."
        ),
    )


class AuditSessionResponse(BaseModel):
    audit_session_id: str
    server_session_id: str
    created_at_server: datetime
    updated_at_server: datetime
    proposal_count: int
    idempotent: bool = False
    metadata: Optional[AuditSessionMetadata] = None
    metadata_edits: List[MetadataFieldEdit] = Field(default_factory=list)


class AuditImportRequest(BaseModel):
    grade_result: Dict[str, Any]
    submission_id: Optional[str] = None
    import_id: Optional[str] = None
    title: Optional[str] = None
    issue: Optional[str] = None
    collection_item_id: Optional[str] = None
    gcd_issue_id: Optional[IntNotBool] = None
    rl_group_id: Optional[str] = None
    rl_group_size: IntNotBool = Field(100, ge=1, le=10000)
    rl_group_offset: IntNotBool = Field(0, ge=0)
    reviewer_id: str = "system"
    submitted_cover_image_uris: Dict[AuditView, str] = Field(default_factory=dict)
    clean_reference_image_uris: Dict[AuditView, str] = Field(default_factory=dict)
    source_models: Optional[AuditSourceModels] = None


class AuditImportResponse(BaseModel):
    imported_sessions: int
    imported_proposals: int
    persisted: bool
    sessions: List[Dict[str, Any]]
    server_sessions: List[AuditSessionResponse] = Field(default_factory=list)


class AuditGradeLockRequest(BaseModel):
    """Lock audited proposal snapshots and calculate a new grade revision."""

    source_grade_record_id: str
    audit_session_ids: List[str] = Field(..., min_length=1)
    collection_item_id: Optional[str] = None


class AuditGradeLockResponse(BaseModel):
    """The grade revision derived from the immutable audit lock snapshot."""

    grade_record_id: str
    source_grade_record_id: str
    audit_session_ids: List[str]
    version: int
    status: str
    grading_status: str
    current_grade: str
    potential_grade: str
    grade_confidence: Optional[float]
    locked_defect_count: int
    grade_report: Dict[str, Any]


class AuditEventListResponse(BaseModel):
    audit_session_id: str
    events: List[Dict[str, Any]]
