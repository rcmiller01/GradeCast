"""Contracts for audit-only cross-view physical-defect identity."""

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, model_validator

from app.models.audit import AuditView
from app.core.type_guards import FloatNotBool, IntNotBool


class PhysicalDefectEventType(str, Enum):
    PHYSICAL_DEFECT_CREATED = "physical_defect_created"
    OBSERVATION_LINKED = "observation_linked"
    OBSERVATION_UNLINKED = "observation_unlinked"
    INSTANCES_MERGED = "instances_merged"
    INSTANCE_SPLIT = "instance_split"
    LINK_MARKED_REVIEW = "link_marked_review"
    BOOK_SEVERITY_RESOLVED = "book_severity_resolved"


class PhysicalDefectLinkMethod(str, Enum):
    HUMAN = "human"
    SYSTEM_SINGLETON = "system_singleton"
    AUTOMATIC_SUGGESTION = "automatic_suggestion"


class PhysicalDefectMembershipState(str, Enum):
    ASSIGNED = "assigned"
    NEEDS_REVIEW = "needs_review"


class PhysicalDefectObservationCreate(BaseModel):
    """Stable identity for one already-accepted audit proposal."""

    observation_id: str = Field(..., min_length=1, max_length=100)
    audit_session_id: str = Field(..., min_length=1, max_length=512)
    proposal_id: str = Field(..., min_length=1, max_length=100)


class PhysicalDefectInstanceDefinition(BaseModel):
    """Definition for a new instance; labels remain immutable after creation."""

    physical_defect_id: str = Field(..., min_length=1, max_length=100)
    display_label: str = Field(..., min_length=1, max_length=160)
    canonical_family: str = Field(..., min_length=1, max_length=100)


class PhysicalDefectMembershipChange(BaseModel):
    observation_id: str = Field(..., min_length=1, max_length=100)
    before_physical_defect_id: Optional[str] = Field(None, max_length=100)
    after_physical_defect_id: Optional[str] = Field(None, max_length=100)
    after_state: PhysicalDefectMembershipState

    @model_validator(mode="after")
    def validate_target(self):
        if self.after_state == PhysicalDefectMembershipState.ASSIGNED:
            if not self.after_physical_defect_id:
                raise ValueError("assigned membership requires after_physical_defect_id")
        elif self.after_physical_defect_id is not None:
            raise ValueError("needs_review membership cannot have after_physical_defect_id")
        return self


class PhysicalDefectLinkEventCreate(BaseModel):
    """One append-only command that transactionally changes the identity graph."""

    event_id: str = Field(..., min_length=1, max_length=100)
    client_event_id: str = Field(..., min_length=1, max_length=100)
    physical_comic_id: str = Field(..., min_length=1, max_length=100)
    event_type: PhysicalDefectEventType
    actor_id: str = Field(..., min_length=1, max_length=100)
    created_at_client: datetime
    link_method: PhysicalDefectLinkMethod = PhysicalDefectLinkMethod.HUMAN
    reason: Optional[str] = None
    observation_definitions: List[PhysicalDefectObservationCreate] = Field(
        default_factory=list
    )
    instance_definitions: List[PhysicalDefectInstanceDefinition] = Field(
        default_factory=list
    )
    membership_changes: List[PhysicalDefectMembershipChange] = Field(
        default_factory=list
    )
    before_instance_ids: List[str] = Field(default_factory=list)
    after_instance_ids: List[str] = Field(default_factory=list)
    canonical_family_resolutions: Dict[str, str] = Field(default_factory=dict)
    policy_version: Optional[str] = Field(None, max_length=100)
    model_version: Optional[str] = Field(None, max_length=160)
    activation_threshold: Optional[FloatNotBool] = Field(None, ge=0, le=1)
    link_confidence: Optional[FloatNotBool] = Field(None, ge=0, le=1)

    @model_validator(mode="after")
    def validate_operation_shape(self):
        changed_ids = [change.observation_id for change in self.membership_changes]
        if len(changed_ids) != len(set(changed_ids)):
            raise ValueError("membership_changes must contain each observation once")
        definition_ids = [item.observation_id for item in self.observation_definitions]
        if len(definition_ids) != len(set(definition_ids)):
            raise ValueError("observation_definitions must contain unique IDs")
        instance_ids = [item.physical_defect_id for item in self.instance_definitions]
        if len(instance_ids) != len(set(instance_ids)):
            raise ValueError("instance_definitions must contain unique IDs")
        if len(self.before_instance_ids) != len(set(self.before_instance_ids)):
            raise ValueError("before_instance_ids must be unique")
        if len(self.after_instance_ids) != len(set(self.after_instance_ids)):
            raise ValueError("after_instance_ids must be unique")
        if not set(definition_ids).issubset(set(changed_ids)):
            raise ValueError("observation definitions must participate in the event")

        event_type = self.event_type
        if event_type == PhysicalDefectEventType.PHYSICAL_DEFECT_CREATED:
            if len(self.observation_definitions) != 1 or len(self.instance_definitions) != 1:
                raise ValueError("physical_defect_created requires one observation and instance")
            if len(self.membership_changes) != 1 or len(self.after_instance_ids) != 1:
                raise ValueError("physical_defect_created requires one assigned membership")
        elif event_type == PhysicalDefectEventType.LINK_MARKED_REVIEW:
            if len(self.membership_changes) != 1:
                raise ValueError("link_marked_review requires one membership change")
            if self.membership_changes[0].after_state != PhysicalDefectMembershipState.NEEDS_REVIEW:
                raise ValueError("link_marked_review must end in needs_review")
        elif event_type == PhysicalDefectEventType.OBSERVATION_LINKED:
            if len(self.membership_changes) != 1 or len(self.after_instance_ids) != 1:
                raise ValueError("observation_linked requires one membership and target instance")
            if any(
                change.after_state != PhysicalDefectMembershipState.ASSIGNED
                for change in self.membership_changes
            ):
                raise ValueError("observation_linked memberships must be assigned")
        elif event_type == PhysicalDefectEventType.OBSERVATION_UNLINKED:
            if len(self.membership_changes) != 1 or len(self.after_instance_ids) != 1:
                raise ValueError("observation_unlinked requires one new membership")
            if not self.before_instance_ids:
                raise ValueError("observation_unlinked requires the prior instance")
        elif event_type == PhysicalDefectEventType.INSTANCES_MERGED:
            if len(self.before_instance_ids) < 2 or len(self.after_instance_ids) != 1:
                raise ValueError("instances_merged requires at least two sources and one target")
            if not self.membership_changes:
                raise ValueError("instances_merged requires explicit membership changes")
        elif event_type == PhysicalDefectEventType.INSTANCE_SPLIT:
            if len(self.before_instance_ids) != 1 or len(self.after_instance_ids) < 2:
                raise ValueError("instance_split requires one source and at least two targets")
            if not self.membership_changes:
                raise ValueError("instance_split requires an explicit member partition")
        elif event_type == PhysicalDefectEventType.BOOK_SEVERITY_RESOLVED:
            if self.membership_changes or len(self.after_instance_ids) != 1:
                raise ValueError("book_severity_resolved targets exactly one unchanged instance")

        if self.link_method == PhysicalDefectLinkMethod.AUTOMATIC_SUGGESTION:
            if event_type != PhysicalDefectEventType.LINK_MARKED_REVIEW:
                raise ValueError("automatic suggestions may only create needs-review state")
        if self.link_method == PhysicalDefectLinkMethod.SYSTEM_SINGLETON:
            if event_type != PhysicalDefectEventType.PHYSICAL_DEFECT_CREATED:
                raise ValueError("system_singleton may only create a singleton")
        return self


class PhysicalDefectObservationResponse(BaseModel):
    observation_id: str
    audit_session_id: str
    proposal_id: str
    view: AuditView
    family: str
    view_severity: Optional[int] = None
    source_kind: str
    membership_state: PhysicalDefectMembershipState
    physical_defect_id: Optional[str] = None


class PhysicalDefectInstanceResponse(BaseModel):
    physical_defect_id: str
    display_label: str
    canonical_family: str
    state: str
    link_status: str
    book_severity: Optional[int] = None
    severity_basis_observation_id: Optional[str] = None
    severity_evidence_view_slots: List[AuditView] = Field(default_factory=list)
    observations: List[PhysicalDefectObservationResponse] = Field(default_factory=list)


class PhysicalDefectGraphResponse(BaseModel):
    physical_comic_id: str
    # A submission-scoped audit graph is not an admitted physical-copy cohort.
    eligible_for_calibration: Literal[False] = False
    instances: List[PhysicalDefectInstanceResponse]
    needs_review: List[PhysicalDefectObservationResponse]
    link_event_count: int


class PhysicalDefectLinkEventResponse(BaseModel):
    server_event_id: str
    created_at_server: datetime
    idempotent: bool = False
    graph: PhysicalDefectGraphResponse


class PhysicalDefectLinkEventRecord(BaseModel):
    server_event_id: str
    event_id: str
    client_event_id: str
    event_type: PhysicalDefectEventType
    actor_id: str
    authenticated_user_id: str
    client_actor_id: Optional[str] = None
    created_at_client: datetime
    created_at_server: datetime
    source_observation_ids: List[str]
    before_instance_ids: List[str]
    after_instance_ids: List[str]
    link_method: PhysicalDefectLinkMethod
    reason: Optional[str] = None
    before_state: Dict[str, Any]
    after_state: Dict[str, Any]
    request_payload: Dict[str, Any]


class PhysicalDefectLinkEventListResponse(BaseModel):
    physical_comic_id: str
    eligible_for_calibration: Literal[False] = False
    event_order: Literal["server_timestamp_then_id"] = "server_timestamp_then_id"
    # Timestamp ties/clock changes need a persisted per-comic causal sequence.
    causal_order_guaranteed: Literal[False] = False
    events: List[PhysicalDefectLinkEventRecord]


class CoverPlaneTransform(BaseModel):
    """Validated decoded-pixel to canonical-cover transform for one view."""

    status: Literal["validated", "unavailable"]
    kind: Literal["homography_v1"] = "homography_v1"
    source_space: Literal["decoded_pixel"] = "decoded_pixel"
    target_space: Literal["canonical_cover_plane"] = "canonical_cover_plane"
    matrix_3x3: Optional[List[List[FloatNotBool]]] = None
    decoded_width: IntNotBool = Field(..., gt=0)
    decoded_height: IntNotBool = Field(..., gt=0)
    canonical_width: IntNotBool = Field(..., gt=0)
    canonical_height: IntNotBool = Field(..., gt=0)
    validation_receipt_id: Optional[str] = Field(None, min_length=1, max_length=160)

    @model_validator(mode="after")
    def validate_matrix(self):
        if self.status == "unavailable":
            if self.matrix_3x3 is not None:
                raise ValueError("unavailable transform cannot carry a matrix")
            return self
        if not self.validation_receipt_id:
            raise ValueError("validated transform requires validation_receipt_id")
        matrix = self.matrix_3x3
        if matrix is None or len(matrix) != 3 or any(len(row) != 3 for row in matrix):
            raise ValueError("validated transform requires a 3x3 matrix")
        determinant = (
            matrix[0][0] * (matrix[1][1] * matrix[2][2] - matrix[1][2] * matrix[2][1])
            - matrix[0][1] * (matrix[1][0] * matrix[2][2] - matrix[1][2] * matrix[2][0])
            + matrix[0][2] * (matrix[1][0] * matrix[2][1] - matrix[1][1] * matrix[2][0])
        )
        if abs(determinant) <= 1e-12:
            raise ValueError("validated transform must be invertible")
        return self


class PhysicalLinkObservationCandidate(BaseModel):
    observation_id: str = Field(..., min_length=1, max_length=100)
    audit_session_id: str = Field(..., min_length=1, max_length=512)
    proposal_id: str = Field(..., min_length=1, max_length=100)
    view: AuditView
    family: str = Field(..., min_length=1, max_length=100)
    source_kind: Literal["automatic", "human_added"]
    bbox: List[FloatNotBool] = Field(..., min_length=4, max_length=4)
    cover_plane_transform: CoverPlaneTransform


class PhysicalLinkSuggestionRequest(BaseModel):
    physical_comic_id: str = Field(..., min_length=1, max_length=100)
    observations: List[PhysicalLinkObservationCandidate] = Field(
        ...,
        min_length=2,
        max_length=250,
    )
    scorer_version: Literal["physical_link_geometry.v1"] = "physical_link_geometry.v1"
    policy_version: str = Field(..., min_length=1, max_length=100)
    activation_threshold: FloatNotBool = Field(0.9, ge=0, le=1)
    calibration_status: Literal["unvalidated"] = "unvalidated"
    suggestions_only: Literal[True] = True

    @model_validator(mode="after")
    def validate_observation_ids(self):
        ids = [item.observation_id for item in self.observations]
        if len(ids) != len(set(ids)):
            raise ValueError("observations must have unique observation_id values")
        proposal_refs = [
            (item.audit_session_id, item.proposal_id) for item in self.observations
        ]
        if len(proposal_refs) != len(set(proposal_refs)):
            raise ValueError("observations must reference unique audit proposals")
        return self


class PhysicalLinkSuggestionReceipt(BaseModel):
    receipt_id: str
    source_observation_id: str
    target_observation_id: str
    disposition: Literal[
        "suggested",
        "below_threshold",
        "geometry_unavailable",
        "unsupported_view_pair",
        "human_confirmation_required",
        "canonical_family_resolution_required",
    ]
    eligible_for_automatic_link: bool
    eligible_for_threshold_evaluation: bool
    would_activate: bool
    score: Optional[float] = None
    activation_threshold: float
    scorer_version: str
    policy_version: str
    calibration_status: Literal["unvalidated"] = "unvalidated"
    source_geometry_receipt_id: Optional[str] = None
    target_geometry_receipt_id: Optional[str] = None
    features: Dict[str, float] = Field(default_factory=dict)
    reason: str


class PhysicalLinkSuggestionResponse(BaseModel):
    physical_comic_id: str
    suggestions_only: Literal[True] = True
    scorer_version: str
    policy_version: str
    activation_threshold: float
    calibration_status: Literal["unvalidated"] = "unvalidated"
    receipts: List[PhysicalLinkSuggestionReceipt]
