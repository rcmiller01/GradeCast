"""Public schemas for durable mobile capture intake."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.core.type_guards import IntNotBool


CaptureSlot = Literal[
    "front_flat",
    "back_flat",
    "front_angled",
    "back_angled",
    "centerfold",
]


class CaptureSubmissionCreate(BaseModel):
    client_submission_id: str = Field(min_length=1, max_length=100)
    capture_plan: str = Field(default="raw_premium_v2", min_length=1, max_length=60)
    contract_version: str = Field(default="capture_v1", min_length=1, max_length=40)
    device_metadata: dict[str, Any] = Field(default_factory=dict)
    dataset_use_allowed: bool = False


class CaptureArchiveReceipt(BaseModel):
    submission_id: str
    asset_id: str
    client_asset_id: str
    slot: CaptureSlot
    revision: int
    byte_size: int
    sha256: str
    archived_at: datetime


class CaptureAssetView(CaptureArchiveReceipt):
    state: str
    mime_type: str
    raw_width: int
    raw_height: int
    exif_orientation: int | None = None
    download_url: str | None = None
    # Client-reported photographic provenance; archival time is server-owned.
    # Missing capture time must never be replaced with selection/upload time.
    capture_source: str = "unknown"
    captured_at: datetime | None = None
    selected_at: datetime | None = None
    uploaded_at: datetime | None = None


class CaptureJobView(BaseModel):
    job_id: str
    state: str
    attempt_count: int
    max_attempts: int


class CaptureSubmissionView(BaseModel):
    submission_id: str
    client_submission_id: str
    capture_plan: str
    contract_version: str
    state: str
    comic_id: str | None = None
    retention_state: str
    created_at: datetime
    completed_at: datetime | None = None
    protected_at: datetime | None = None
    assets: list[CaptureAssetView] = Field(default_factory=list)
    jobs: list[CaptureJobView] = Field(default_factory=list)


class AcquisitionEventFacts(BaseModel):
    """Finite, privacy-safe facts for the acquisition_event_v1 contract."""

    model_config = ConfigDict(extra="forbid")

    detector_state: Literal["AVAILABLE", "UNAVAILABLE", "CAPABILITY_FLOOR"] | None = None
    correction_id: Literal[
        "NO_BOOK", "SQUARE_ON", "ROLL_CW", "ROLL_CCW", "TILT_BOOK", "MORE_ANGLE",
        "LESS_ANGLE", "NEEDS_CALIBRATION", "CENTERFOLD_SQUARE_ON", "SHOW_GUTTER",
        "GUTTER_HIGH", "GUTTER_LOW", "OUTSIDE_TARGET", "EDGE_LOCK", "HOLD_STEADY",
        "FLOOR", "DETECTOR_UNAVAILABLE", "UNKNOWN",
    ] | None = None
    registration: Literal["UNKNOWN", "ALIGNED", "MISALIGNED"] | None = None
    frame_latency: Literal["UNKNOWN", "LT_34MS", "MS_34_66", "MS_67_133", "GE_134MS"] | None = None
    time_in_slot: Literal["LT_10S", "S_10_29", "S_30_59", "GE_60S"] | None = None
    quality_score: Literal["UNKNOWN", "LOW", "MEDIUM", "HIGH"] | None = None
    review_outcome: Literal["ACCEPTED_COMPLETE", "ACCEPTED_UNRATED"] | None = None
    retake_reason: Literal[
        "EDGE_CLIPPED", "BORDER_TOO_SMALL", "GLARE_REFLECTION", "BLUR_MOTION",
        "ORIENTATION_COMPOSITION", "OTHER_UNSPECIFIED",
    ] | None = None


class AcquisitionEventPayload(BaseModel):
    """Strict event payload: no paths, titles, hashes, or arbitrary JSON."""

    model_config = ConfigDict(extra="forbid")

    contract_version: Literal["acquisition_event_v1"]
    slot: Literal["front_flat", "back_flat", "front_angled", "back_angled", "centerfold"] | None = None
    attempt: int | None = Field(default=None, ge=1, le=100)
    facts: AcquisitionEventFacts


class CaptureEventInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1, max_length=100)
    sequence: IntNotBool = Field(ge=0)
    event_type: str = Field(min_length=1, max_length=80)
    asset_id: str | None = Field(default=None, max_length=36)
    created_at_client: datetime | None = None
    payload: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_acquisition_contract(self):
        # Existing generic lifecycle clients remain compatible.  Once a client
        # opts into acquisition_event_v1, the payload is an allowlist rather
        # than the legacy arbitrary JSON envelope.
        acquisition_types = {
            "session_started", "shutter_completed", "review_accepted", "review_rejected",
            "required_complete", "archive_receipt_verified", "archive_receipt_mismatch",
            "submission_complete_queued", "upload_retry", "upload_terminal_failure",
        }
        is_acquisition = self.event_type in acquisition_types
        has_acquisition_contract = self.payload.get("contract_version") == "acquisition_event_v1"
        if is_acquisition != has_acquisition_contract:
            raise ValueError("acquisition event type and strict contract must be paired")
        if is_acquisition:
            if self.asset_id is not None:
                raise ValueError("acquisition events cannot carry an asset id")
            if self.created_at_client is not None:
                raise ValueError("acquisition events omit client timestamps")
            payload = AcquisitionEventPayload.model_validate(self.payload)
            slot_events = {
                "shutter_completed", "review_accepted", "review_rejected",
                "archive_receipt_verified", "archive_receipt_mismatch",
            }
            if self.event_type in slot_events:
                if payload.slot is None or payload.attempt is None:
                    raise ValueError("slot acquisition event requires slot and attempt")
            elif payload.slot is not None or payload.attempt is not None:
                raise ValueError("scan-level acquisition event cannot carry slot or attempt")
            if self.event_type == "review_accepted":
                if payload.facts.review_outcome is None or payload.facts.retake_reason is not None:
                    raise ValueError("accepted review requires only review outcome")
            elif self.event_type == "review_rejected":
                if payload.facts.retake_reason is None or payload.facts.review_outcome is not None:
                    raise ValueError("rejected review requires only retake reason")
            elif payload.facts.review_outcome is not None or payload.facts.retake_reason is not None:
                raise ValueError("review facts are only allowed on review events")
        return self


class CaptureEventBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: list[CaptureEventInput] = Field(min_length=1, max_length=250)


class CaptureEventBatchReceipt(BaseModel):
    accepted_event_ids: list[str]


class CaptureCompleteResponse(BaseModel):
    submission_id: str
    state: str
    job_id: str
    manifest_sha256: str


class CaptureRetakeBeginRequest(BaseModel):
    source_job_id: str = Field(min_length=1, max_length=36)
    selected_warning_slots: list[CaptureSlot] = Field(default_factory=list, max_length=5)


class CaptureRetakeWarningAcknowledgment(BaseModel):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    policy_version: str = Field(min_length=1, max_length=100)


class CaptureRetakeCompleteRequest(BaseModel):
    plan_id: str = Field(min_length=1, max_length=36)
    plan_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    acknowledged_warnings: dict[CaptureSlot, CaptureRetakeWarningAcknowledgment] = Field(
        default_factory=dict, max_length=5
    )


class CaptureRetakeIssueView(BaseModel):
    slot: CaptureSlot
    verdict: Literal["warn", "block"]
    reasons: list[str] = Field(default_factory=list)
    asset_id: str
    sha256: str


class CaptureRetakePlanView(BaseModel):
    plan_id: str
    plan_hash: str
    status: Literal["available", "started", "completed"]
    submission_id: str
    client_submission_id: str
    source_job_id: str
    source_manifest_sha256: str
    capture_plan: str
    slot_plan: dict[str, Any]
    current_policy_version: str
    issues: list[CaptureRetakeIssueView]
    required_block_slots: list[CaptureSlot]
    warning_slots: list[CaptureSlot]
    selected_slots: list[CaptureSlot]
    kept_slots: list[CaptureSlot]
    current_assets: list[CaptureAssetView]
    child_job_id: str | None = None


class CaptureRetakePendingView(BaseModel):
    plans: list[CaptureRetakePlanView] = Field(default_factory=list)


class ReplicationReceiptInput(BaseModel):
    replica_id: str = Field(min_length=1, max_length=100)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    object_count: IntNotBool = Field(ge=1)
    total_bytes: IntNotBool = Field(ge=1)
    verified_at: datetime


class ReplicaDeletionReceiptInput(BaseModel):
    """The replica removed its copy of a deleted book (``files_removed`` may be 0: it never had one)."""

    replica_id: str = Field(min_length=1, max_length=100)
    files_removed: IntNotBool = Field(ge=0)
    verified_at: datetime


class ReplicationReceiptView(BaseModel):
    submission_id: str
    state: str
    protected_at: datetime
