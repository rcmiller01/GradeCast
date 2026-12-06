"""
harness.schemas.judge_packet
============================

Judge packet schema — the structured, versioned contract supplied to a
family VLM judge for a single candidate crop.

Design rules
------------
- This schema is data-only and import-clean within the harness foundation.
- Runtime services build packets, but packets do not import runtime services.
- Experience-memory examples are optional and disabled by default.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.harness.schemas._version import JUDGE_PACKET_SCHEMA_VERSION


class JudgePacketExample(BaseModel):
    """Compact prior-audit example safe for prompt retrieval."""

    record_id: str
    family_id: str
    candidate_class: str | None = None
    final_class: str | None = None
    human_action: str | None = None
    outcome_kind: str | None = None
    retrieval_tags: list[str] = Field(default_factory=list)
    outcome_summary: str
    evidence_summary: str | None = None
    correction_summary: str | None = None
    source: str | None = None
    policy_version: str | None = None
    relevance: float | None = None


class JudgePacket(BaseModel):
    """Structured input contract for one family judge call."""

    packet_id: str
    packet_schema_version: str = JUDGE_PACKET_SCHEMA_VERSION

    job_id: str
    image_id: str
    view: str
    candidate_id: str
    candidate_class: str
    candidate_family_id: str

    bbox_xywh: list[float]
    bbox_norm_xyxy: list[float]
    crop_bounds_xyxy: list[float] = Field(default_factory=list)
    crop_size: list[int] = Field(default_factory=list)
    detector_confidence: float
    detector_source: str
    consensus_sources: list[str] = Field(default_factory=list)

    crop_artifact_id: str | None = None
    context_crop_artifact_id: str | None = None
    clean_reference_evidence: dict[str, Any] | None = None
    dino_reference_evidence: dict[str, Any] | None = None
    geometry_features: dict[str, Any] | None = None
    heuristic_features: dict[str, Any] | None = None
    describe_model_context: dict[str, Any] | None = None

    family_card_version: str
    family_card: dict[str, Any] = Field(default_factory=dict)

    retrieved_success_examples: list[JudgePacketExample] = Field(default_factory=list)
    retrieved_caution_examples: list[JudgePacketExample] = Field(default_factory=list)
    retrieved_correction_examples: list[JudgePacketExample] = Field(default_factory=list)

    allowed_response_schema: dict[str, Any] = Field(default_factory=dict)
    prompt_context: dict[str, Any] = Field(default_factory=dict)

    prompt_policy_version: str
    memory_policy_version: str
    memory_mode: Literal["disabled", "shadow", "active"] = "disabled"

    def prompt_example_counts(self) -> dict[str, int]:
        """Return compact example counts for telemetry and tests."""

        return {
            "success": len(self.retrieved_success_examples),
            "caution": len(self.retrieved_caution_examples),
            "correction": len(self.retrieved_correction_examples),
        }
