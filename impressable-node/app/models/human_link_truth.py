"""Opt-in, unscored human association collection contracts."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.core.type_guards import IntNotBool

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Identifier = Annotated[str, Field(min_length=1, max_length=100)]
Role = Literal["development", "validation", "activation_holdout"]
Outcome = Literal[
    "link", "nonlink", "explicit_unlink", "merge", "split", "confirmed_singleton",
    "unresolved", "not_observable", "needs_review", "disagreement", "adjudication",
    "rejected_duplicate",
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CopyRegistration(StrictModel):
    client_event_id: Identifier
    identity_rubric_version: Identifier
    reason: str = Field(min_length=1, max_length=2000)
    confirmation: Literal["owner_confirmed_distinct_physical_copy"]


class CopyCommand(StrictModel):
    client_event_id: Identifier
    expected_sequence: IntNotBool = Field(ge=0)


class SubmissionBinding(CopyCommand):
    submission_id: Identifier
    confirmation: Literal["owner_confirmed_same_physical_copy"]
    reason: str = Field(min_length=1, max_length=2000)


class SnapshotCommand(CopyCommand):
    submission_id: Identifier


class ObservationReference(StrictModel):
    snapshot_id: Digest
    observation_id: Digest


class TruthDecision(CopyCommand):
    outcome: Outcome
    observations: list[ObservationReference] = Field(min_length=1, max_length=100)
    candidate_role: Literal["normal", "decoy"]
    rubric_version: Identifier
    state: Literal["finalized", "adjudicated"] = "finalized"
    reason: str = Field(min_length=1, max_length=2000)
    prior_event_ids: list[Identifier] = Field(default_factory=list, max_length=100)
    resolution: Literal["link", "nonlink", "confirmed_singleton", "unresolved"] | None = None
    partitions: list[list[Digest]] = Field(default_factory=list)
    blinded: Literal[True] = True

    @model_validator(mode="after")
    def shape(self):
        ids = [r.observation_id for r in self.observations]
        if len(ids) != len(set(ids)) or len(self.prior_event_ids) != len(set(self.prior_event_ids)):
            raise ValueError("observation and prior-event references must be unique")
        if self.outcome in {"link", "nonlink", "explicit_unlink", "merge", "split"} and len(ids) < 2:
            raise ValueError("relationship outcomes require at least two observations")
        if self.outcome in {"confirmed_singleton", "rejected_duplicate"} and len(ids) != 1:
            raise ValueError("singleton/duplicate outcomes require one observation")
        if self.outcome == "adjudication":
            if self.state != "adjudicated" or not self.prior_event_ids or self.resolution is None:
                raise ValueError("adjudication requires prior events and an explicit resolution")
            if self.resolution == "confirmed_singleton" and len(ids) != 1:
                raise ValueError("confirmed-singleton adjudication requires one observation")
            if self.resolution in {"link", "nonlink"} and len(ids) < 2:
                raise ValueError("relationship adjudication requires at least two observations")
        elif self.state != "finalized" or self.resolution is not None:
            raise ValueError("only adjudication may have adjudicated state or resolution")
        if self.outcome == "disagreement" and len(self.prior_event_ids) < 2:
            raise ValueError("disagreement requires at least two retained prior decisions")
        if self.outcome == "split":
            flat = [item for group in self.partitions for item in group]
            if len(self.partitions) < 2 or any(not group for group in self.partitions):
                raise ValueError("split requires at least two nonempty partitions")
            if sorted(flat) != sorted(ids):
                raise ValueError("split must partition every observation exactly once")
        elif self.partitions:
            raise ValueError("partitions are only valid for split")
        return self


class EnrollmentMember(StrictModel):
    physical_copy_id: Identifier
    expected_sequence: IntNotBool = Field(ge=1)
    role: Role


class EnrollmentFreeze(StrictModel):
    client_event_id: Identifier
    rubric_version: Identifier
    protocol_sha256: Digest
    approval: Literal["owner_approved_unscored_enrollment_only"]
    members: list[EnrollmentMember] = Field(min_length=3, max_length=500)

    @model_validator(mode="after")
    def groups(self):
        ids = [m.physical_copy_id for m in self.members]
        if len(ids) != len(set(ids)):
            raise ValueError("a physical copy may be assigned only once")
        if {m.role for m in self.members} != {"development", "validation", "activation_holdout"}:
            raise ValueError("all three enrollment roles must be explicitly assigned")
        return self


class VerifiedAcquisitionReceipt(StrictModel):
    """Only a trusted service importer may persist these; no HTTP write route."""

    schema_version: Literal["human_link_acquisition_receipt.v1"]
    issuer: Identifier
    user_id: Identifier
    submission_id: Identifier
    asset_id: Identifier
    source_snapshot_sha256: Digest
    native_sha256: Digest
    decoded_pixel_sha256: Digest
    geometry_kind: Literal["validated_cover_plane", "human_structural", "not_applicable_centerfold"]
    geometry_receipt_sha256: Digest
    geometry_policy_sha256: Digest
    acquisition_acceptance_sha256: Digest
    dataset_policy_sha256: Digest
    cross_view_exposure_review_sha256: Digest
    prior_cross_view_truth: Literal["none_before_enrollment"]
    acceptance: Literal["independently_verified"]
