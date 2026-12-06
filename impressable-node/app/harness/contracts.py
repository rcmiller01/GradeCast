"""
Harness lane contracts — typed interfaces for the FamilyLane pipeline stages.

Each stage of the premium pipeline is modelled as a ``BaseFamilyLane`` that
consumes a typed input and emits a typed output.  The three live stages are:

  DetectorLane   → emits List[DetectorOutput]
  ChallengerLane → emits ChallengerOutput   (one per DetectorOutput)
  SeverityLane   → emits SeverityDetectorOutput

All three stage outputs are eventually assembled into a ``FamilyResult`` by
the harness-native family pipeline/runtime.

``TrustTier`` is the canonical harness-side trust classification used by the
current pipeline and product surface.
"""

from __future__ import annotations

import abc
from enum import Enum
from typing import Any, Dict, Generic, List, Optional, TypeVar

from pydantic import BaseModel, Field
from typing_extensions import TypedDict

# Re-export the existing enum / model types that the harness relies on so
# that callers only need to import from this module.
from app.models.premium import (
    GeometryMetrics,
    ProximityZone,
    SeverityLevel,
    ViewSlot,
)
from app.core.provenance import ProvenanceHeader

__all__ = [
    # Enums
    "TrustTier",
    # Stage typed dicts
    "DetectorOutput",
    "ChallengerOutput",
    "SeverityDetectorOutput",
    "SeverityOutput",   # alias for SeverityDetectorOutput
    # Crop bundle
    "CropBundle",
    # Decision records
    "DecisionRecord",
    "ExistenceGateResult",
    # FamilyResult sections
    "IdentitySection",
    "LocationSection",
    "MaskSection",
    "SeveritySection",
    "GeometrySection",
    "DetectionSection",
    "ConsensusSection",
    "VLMSection",
    "GemmaSection",
    "DepthSection",
    "DiffSection",
    "FamilyResult",
    # Provenance
    "ProvenanceHeader",
    # Abstract base
    "BaseFamilyLane",
]

# ---------------------------------------------------------------------------
# TrustTier — harness-side trust classification
# ---------------------------------------------------------------------------


class TrustTier(str, Enum):
    """Confidence level assigned to a detection after multi-stage evaluation.

    Canonical trust classification for current harness-native flows.

    HIGH     → three-way consensus or VLM-confirmed strong detection
    MEDIUM   → two-way consensus or single strong detector
    LOW      → single weak source, or conflicting signals
    REJECTED → explicitly rejected by VLM or heuristics (canonical)
    """

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    REJECTED = "rejected"

    @classmethod
    def from_confidence(cls, confidence: float) -> "TrustTier":
        """Derive a TrustTier from a raw confidence score.

        Thresholds (calibrated against the 487-image D'-prime eval):
          ≥ 0.70 → HIGH
          ≥ 0.40 → MEDIUM
          ≥ 0.20 → LOW
          <  0.20 → REJECTED
        """
        if confidence >= 0.70:
            return cls.HIGH
        if confidence >= 0.40:
            return cls.MEDIUM
        if confidence >= 0.20:
            return cls.LOW
        return cls.REJECTED


# ---------------------------------------------------------------------------
# Stage typed outputs — plain dicts with a fixed key set.
# TypedDicts are used (not Pydantic) so they can be returned cheaply from
# hot-path code without validation overhead.  Validation happens at the
# FamilyResult assembly boundary.
# ---------------------------------------------------------------------------

class DetectorOutput(TypedDict):
    """Output emitted by ``DetectorLane`` for a single detection proposal.

    Corresponds to the YOLO/SAHI Stage-1 proposal before any filtering.
    """

    detection_id: str
    bbox: List[float]           # [x, y, w, h] absolute pixels (COCO format)
    confidence: float           # raw YOLO confidence 0-1
    class_name: str             # e.g. "spine_stress"
    class_id: int               # 0-15 index into YOLO_CLASS_NAMES
    source: str                 # "yolo" | "sahi_tile" | "clean_diff"
    view: str                   # ViewSlot value e.g. "front_flat"


class ChallengerOutput(TypedDict):
    """Output emitted by ``ChallengerLane`` for a single VLM judgment.

    The challenger either confirms or rejects a ``DetectorOutput``, optionally
    adjusting confidence and severity.
    """

    detection_id: str
    verdict: str                # "confirm" | "reject"
    adjusted_confidence: float  # 0-1, may differ from detector confidence
    adjusted_severity: int      # 1=minor 2=moderate 3=severe
    color_break: bool
    pressable: bool
    reason: str                 # brief natural-language explanation
    challenger_name: str        # "qwen_judge" | "gemma_describe" | "heuristic"


class SeverityDetectorOutput(TypedDict):
    """Output emitted by ``SeverityLane``.

    Derived from ``ChallengerOutput`` plus optional depth / multi-view data.
    """

    detection_id: str
    severity_level: str         # SeverityLevel value e.g. "minor"
    color_break: bool
    pressable: bool
    description: str            # human-readable defect description
    confidence: float           # combined post-adjudication confidence


# ---------------------------------------------------------------------------
# DecisionRecord — immutable record of a single routing decision
# ---------------------------------------------------------------------------


class DecisionRecord(BaseModel):
    """Audit record capturing how a detection was routed.

    Produced by the harness decision path and attached to
    FamilyResult.ConsensusSection so decisions are fully traceable.
    """

    detection_id: str
    final_decision: str = Field(description="'accept' | 'reject'")
    trust_tier: TrustTier
    reason_codes: List[str] = Field(
        default_factory=list,
        description=(
            "Ordered list of codes explaining the decision.  Codes include: "
            "three_way_consensus, two_way_consensus, single_source, "
            "vlm_confirmed, vlm_rejected, heuristic_accepted, "
            "heuristic_rejected, yolo_diff_agreement, critical_class_override."
        ),
    )
    confidence: float = Field(ge=0.0, le=1.0)
    sources: List[str] = Field(
        default_factory=list,
        description="Which pipeline sources contributed: yolo, vlm, clean_diff",
    )
    dissenting_votes: List[str] = Field(
        default_factory=list,
        description="Source names that voted against the final decision",
    )
    localization_iou: Optional[float] = Field(
        None,
        description="Mean IoU between agreeing source bboxes (None if single source)",
    )
    class_agreement: Optional[float] = Field(
        None,
        description="Fraction of sources that agreed on the defect class (None if single source)",
    )
    # Provenance reference — links this record back to the run that produced it.
    # The full ProvenanceHeader lives on the parent FamilyResult; only the run
    # ID is stored here to keep DecisionRecord compact.
    pipeline_run_id: Optional[str] = Field(
        None,
        description="UUID of the pipeline run that produced this decision (matches ProvenanceHeader.pipeline_run_id).",
    )


# ---------------------------------------------------------------------------
# ExistenceGateResult — pass/fail from the existence gate check
# ---------------------------------------------------------------------------


class ExistenceGateResult(BaseModel):
    """Result of ``check_existence_gate()`` for a single detection.

    A detection that fails the existence gate is marked VOID and excluded
    from grade computation.
    """

    detection_id: str
    passed: bool
    gate_confidence: float = Field(ge=0.0, le=1.0)
    gate_reason: str
    trust_tier: TrustTier


# ---------------------------------------------------------------------------
# FamilyResult — 11-section structured result for one defect instance
# ---------------------------------------------------------------------------
# Each section corresponds to one conceptual "stage" of evidence.  This
# structure lets the bridge incrementally populate sections as each lane
# completes, and lets downstream consumers request only the sections they need.


class IdentitySection(BaseModel):
    """Section 1 — What is this defect?"""

    id: str
    defect_type: str
    class_id: int


class LocationSection(BaseModel):
    """Section 2 — Where is this defect on the cover?"""

    view: ViewSlot
    bbox: List[float]                          # [x, y, w, h] absolute pixels
    proximity_zones: List[ProximityZone] = Field(default_factory=list)
    normalized_center: List[float] = Field(default_factory=lambda: [0.5, 0.5])


class MaskSection(BaseModel):
    """Section 3 — Instance mask details (optional, from M2F bouncer)."""

    mask_rle: Optional[str] = None             # COCO RLE string
    mask_quality_score: Optional[float] = None  # 0-1 from M2F


class SeveritySection(BaseModel):
    """Section 4 — How bad is this defect?"""

    severity: SeverityLevel = SeverityLevel.MINOR
    color_break: bool = False
    vlm_severity: Optional[str] = None        # VLM-assessed label


class GeometrySection(BaseModel):
    """Section 5 — Spatial measurements."""

    area_px: float = 0.0
    area_pct: float = 0.0
    length_px: float = 0.0
    width_px: float = 0.0
    aspect_ratio: float = 1.0
    perimeter_px: float = 0.0


class DetectionSection(BaseModel):
    """Section 6 — Raw detection provenance."""

    confidence: float = Field(ge=0.0, le=1.0)
    detection_source: Optional[str] = None    # "yolo" | "vlm" | "clean_diff" | "fused"
    is_duplicate: bool = False
    primary_view: Optional[ViewSlot] = None   # canonical view when deduplicated


class ConsensusSection(BaseModel):
    """Section 7 — Multi-source agreement data (DetectorLane + ChallengerLane)."""

    consensus_sources: List[str] = Field(default_factory=list)
    consensus_count: int = Field(default=0, ge=0, le=3)
    trust_tier: TrustTier = TrustTier.LOW
    decision_record: Optional[DecisionRecord] = None
    existence_gate: Optional[ExistenceGateResult] = None


class VLMSection(BaseModel):
    """Section 8 — VLM judge assessment (ChallengerLane output)."""

    vlm_description: Optional[str] = None
    vlm_confidence_adjustment: Optional[float] = None
    challenger_output: Optional[ChallengerOutput] = None


class GemmaSection(BaseModel):
    """Section 9 — Gemma describe enrichment (Stage 1b, class-selective)."""

    gemma_description: Optional[str] = None
    gemma_severity: Optional[int] = Field(None, ge=0, le=10)
    gemma_likely_defect: Optional[bool] = None
    gemma_location: Optional[str] = None


class DepthSection(BaseModel):
    """Section 10 — Depth / pressing assessment from angled-view comparison."""

    depth_assessment: Optional[str] = None     # "none|surface|shallow|deep|structural"
    pressing_difficulty: Optional[str] = None  # "easy|moderate|difficult|impossible"
    depth_confidence: Optional[float] = None   # 0-1
    severity_output: Optional[SeverityDetectorOutput] = None


class DiffSection(BaseModel):
    """Section 11 — Clean-cover pixel diff stats (Stage 3)."""

    diff_stats: Optional[Dict[str, float]] = None  # {mean_de, max_de, ssim}
    clean_reference_vlm: Optional[Dict[str, Any]] = None


class FamilyResult(BaseModel):
    """Complete structured result for one defect, organized into 11 sections.

    Corresponds to the pipeline's flat ``DefectEvidence``/``Finding`` but
    organises fields by conceptual lane stage so harness consumers can
    selectively process sections.

    Built incrementally as lane outputs arrive and projected through the
    harness-native runtime surface.
    """

    # 11 mandatory sections (use defaults so partial results are valid)
    identity: IdentitySection
    location: LocationSection
    mask: MaskSection = Field(default_factory=MaskSection)
    severity: SeveritySection = Field(default_factory=SeveritySection)
    geometry: GeometrySection = Field(default_factory=GeometrySection)
    detection: DetectionSection
    consensus: ConsensusSection = Field(default_factory=ConsensusSection)
    vlm: VLMSection = Field(default_factory=VLMSection)
    gemma: GemmaSection = Field(default_factory=GemmaSection)
    depth: DepthSection = Field(default_factory=DepthSection)
    diff: DiffSection = Field(default_factory=DiffSection)

    # Provenance — which schema/rubric/policy/models produced this result.
    # Optional so that partial results remain valid without it.
    provenance: Optional[ProvenanceHeader] = Field(
        None,
        description=(
            "Provenance header recording schema version, rubric hash, "
            "policy hash, harness commit, and model refs for this result."
        ),
    )


# ---------------------------------------------------------------------------
# BaseFamilyLane — abstract base for all pipeline stages
# ---------------------------------------------------------------------------

_InputT = TypeVar("_InputT")
_OutputT = TypeVar("_OutputT")


class BaseFamilyLane(abc.ABC, Generic[_InputT, _OutputT]):
    """Abstract base class for a single stage in the FamilyLane pipeline.

    Concrete subclasses (in ``scripts/pipeline/agents.py`` or the app
    services) implement ``run()`` to transform inputs to outputs.

    The three expected stage signatures are:

    .. code-block:: python

        class DetectorLane(BaseFamilyLane[ImageInput, List[DetectorOutput]]):
            async def run(self, inp: ImageInput) -> List[DetectorOutput]: ...

        class ChallengerLane(BaseFamilyLane[DetectorOutput, ChallengerOutput]):
            async def run(self, inp: DetectorOutput) -> ChallengerOutput: ...

        class SeverityLane(BaseFamilyLane[ChallengerOutput, SeverityDetectorOutput]):
            async def run(self, inp: ChallengerOutput) -> SeverityDetectorOutput: ...
    """

    @property
    @abc.abstractmethod
    def stage_name(self) -> str:
        """Human-readable identifier for this lane stage (used in telemetry)."""

    @abc.abstractmethod
    async def run(self, inp: _InputT) -> _OutputT:
        """Execute the stage on a single input item."""

    def __repr__(self) -> str:
        return f"<{type(self).__name__} stage={self.stage_name!r}>"


# ---------------------------------------------------------------------------
# CropBundle — pre-registered crop metadata passed to lane.execute()
# ---------------------------------------------------------------------------


class CropBundle(BaseModel):
    """Crop registration bundle passed to BaseFamilyLane.execute().

    Carries the view metadata and image dimensions so lanes don't need to
    inspect the raw image for basic geometry.  Additional crop keys (artifact
    IDs) can be stashed in ``extra_crops`` by the detector stage.
    """

    view: str                             # ViewSlot value e.g. "front_flat"
    image_width: int
    image_height: int
    extra_crops: Dict[str, str] = Field(default_factory=dict)


# Alias so lanes.py can import SeverityOutput alongside SeverityDetectorOutput.
SeverityOutput = SeverityDetectorOutput
