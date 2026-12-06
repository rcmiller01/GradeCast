"""
Pipeline stage record types.

Every time a pipeline stage produces output that feeds into a trust or
grading decision, it is persisted as one of these records. The records
form an immutable evidence chain:

    ScoutRecord          (per view) — YOLO/SAHI proposals
        └── DetectorRecord       (per proposal) — M2F bouncer refinement
                └── ChallengerRecord(s)  — VLM / Gemma / clean-diff verdicts
                └── SeverityRecord       — final severity assignment
            FamilyResult         — canonical defect after all stages
        DecisionRecord           (per job) — final grade, refs all FamilyResults

Rules:
  - Records are NEVER mutated after they are written.
  - Each record carries its own ID, the job_id it belongs to, and a
    created_at ISO timestamp.
  - Refs between records use the ID string of the upstream record (e.g.
    DetectorRecord.scout_record_id).
  - Binary blobs (crop images, masks) are stored separately in the
    ArtifactStore and referenced by artifact_id strings.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from app.core.provenance import ProvenanceHeader


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id(prefix: str = "rec") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


# ---------------------------------------------------------------------------
# Artifact reference (binary blobs)
# ---------------------------------------------------------------------------


class ArtifactRef(BaseModel):
    """Reference to a persisted binary artifact (crop image, mask, etc.)."""

    artifact_id: str = Field(..., description="Unique artifact identifier")
    content_type: str = Field("image/jpeg", description="MIME type")
    uri: str = Field(..., description="Relative path or S3 key within the store")
    size_bytes: int = Field(0, ge=0)


# ---------------------------------------------------------------------------
# Base record
# ---------------------------------------------------------------------------


class StageRecord(BaseModel):
    """Base class for all pipeline stage records."""

    id: str = Field(default_factory=lambda: _new_id())
    job_id: str = Field(..., description="The grading job this record belongs to")
    created_at: str = Field(default_factory=_now_iso)
    record_type: str = Field(..., description="Discriminator — set by subclass default")


# ---------------------------------------------------------------------------
# Scout (YOLO / SAHI proposal generation)
# ---------------------------------------------------------------------------


class ScoutRecord(StageRecord):
    """Output of the proposal-generation stage for one view.

    One ScoutRecord is persisted per (job, view) immediately after YOLO/SAHI
    runs.  It records every proposal so the run is fully replayable without
    re-running the model.
    """

    record_type: str = "scout"

    # Input reference
    view: str = Field(..., description="ViewSlot value, e.g. 'front_flat'")
    image_artifact_id: str = Field(
        "", description="Ref to the (resized) source view image stored in ArtifactStore"
    )

    # Output — raw proposals (list of detection dicts, no VLM enrichment yet)
    proposals: List[Dict[str, Any]] = Field(default_factory=list)
    proposal_count: int = Field(0, ge=0)

    # Metadata
    model_version: str = ""
    inference_ms: float = 0.0
    tile_size: int = 512
    overlap: float = 0.2
    img_width: int = 0
    img_height: int = 0


# ---------------------------------------------------------------------------
# Detector (M2F bouncer per proposal)
# ---------------------------------------------------------------------------


class DetectorRecord(StageRecord):
    """Output of the M2F bouncer stage for a single YOLO proposal.

    One DetectorRecord is persisted per proposal selected for M2F inference.
    Proposals not selected for M2F (passthrough) also get a DetectorRecord
    with detected=False and priority="low" for completeness.
    """

    record_type: str = "detector"

    # Input references
    scout_record_id: str = Field(..., description="Parent ScoutRecord.id")
    proposal_index: int = Field(
        ..., ge=0, description="Index into ScoutRecord.proposals"
    )
    crop_artifact_id: str = Field(
        "", description="Ref to the extracted ROI crop stored in ArtifactStore"
    )

    # Output
    detected: bool = Field(False, description="True if M2F found a detection in this crop")
    refined_bbox: Optional[List[float]] = Field(
        None, description="M2F-refined [x, y, w, h] in absolute pixels; None = passthrough bbox"
    )
    defect_class: str = ""
    confidence: float = Field(0.0, ge=0.0, le=1.0)
    mask_rle: Optional[str] = Field(None, description="COCO RLE mask JSON string if available")
    quality_score: float = Field(0.0, ge=0.0, le=1.0, description="M2F mask quality score")
    passed_gate: bool = Field(False, description="True if quality_score >= M2F_QUALITY_THRESHOLD")

    # Routing / lane
    priority: str = Field("low", description="high / medium / low — set by bouncer policy")
    lane: str = Field(
        "default",
        description=(
            "Processing lane — class-based routing key used to select "
            "which challengers run and which VLM prompt is used"
        ),
    )

    # Metadata
    model_version: str = ""
    inference_ms: float = 0.0


# ---------------------------------------------------------------------------
# Challenger (VLM verifier, Gemma describe, clean diff)
# ---------------------------------------------------------------------------


class ChallengerRecord(StageRecord):
    """Output of one challenger run against a detector's evidence.

    Multiple ChallengerRecords can reference the same DetectorRecord
    (e.g. both a Gemma describe call and a Qwen judge call, or a VLM
    verify call and a clean-diff check).  The FamilyResult aggregates
    all their verdicts into a final decision.
    """

    record_type: str = "challenger"

    # Input reference
    detector_record_id: str = Field(..., description="Parent DetectorRecord.id")
    challenger_type: str = Field(
        ...,
        description=(
            "One of: 'vlm_verify', 'vlm_describe', 'gemma_describe', "
            "'clean_diff', 'heuristic'"
        ),
    )

    # Verdict
    verdict: str = Field(
        "uncertain",
        description="confirm / reject / uncertain / escalate",
    )
    confidence_delta: float = Field(
        0.0,
        description="Signed adjustment to detection confidence produced by this challenger",
    )

    # Evidence (typed fields only — raw VLM responses are NOT stored here)
    severity_vote: Optional[str] = Field(
        None,
        description="Challenger's severity assessment: negligible/minor/moderate/major/severe",
    )
    description: Optional[str] = Field(
        None, description="Human-readable defect description from the challenger"
    )
    likely_defect: Optional[bool] = Field(
        None, description="Challenger's binary: is this a real defect?"
    )

    # Cost / latency (for budget tracking and SLO monitoring)
    model_version: str = ""
    latency_ms: float = 0.0
    cost_usd: float = 0.0


# ---------------------------------------------------------------------------
# Severity (final severity assignment)
# ---------------------------------------------------------------------------


class SeverityRecord(StageRecord):
    """Records how severity was assigned for one detection.

    Persisted immediately after classify_severity() / VLM override logic
    runs.  Allows the rules engine to be audited and replayed with
    different threshold configs.
    """

    record_type: str = "severity"

    # Input reference
    detector_record_id: str = Field(..., description="Parent DetectorRecord.id")

    # Assignment
    severity: str = Field(..., description="negligible / minor / moderate / major / severe")
    method: str = Field(
        ..., description="heuristic / vlm / combined — how the severity was determined"
    )

    # Features used (for audit / training)
    area_pct: float = 0.0
    color_break: bool = False
    proximity_zones: List[str] = Field(default_factory=list)
    vlm_severity_input: Optional[str] = Field(
        None, description="Raw VLM severity string that was (or wasn't) applied"
    )


# ---------------------------------------------------------------------------
# FamilyResult (canonical defect record — the training data atom)
# ---------------------------------------------------------------------------


class FamilyResult(StageRecord):
    """Canonical record for one defect instance after all stages complete.

    A FamilyResult is the unit of training data export: given a set of
    FamilyResults you can reconstruct the complete evidence chain
    (proposals, crops, challenger verdicts, severity) for every defect
    that passed through the pipeline, whether accepted or rejected.

    Replay contract: given only the job's StageRecords in the ArtifactStore,
    you can reconstruct the exact DefectEvidence that was sent to the
    grading engine by loading the FamilyResult and following its refs.
    """

    record_type: str = "family_result"

    # ---- Evidence chain refs (the full decision provenance) ----
    scout_record_id: str = Field(..., description="ScoutRecord that produced the source proposal")
    proposal_index: int = Field(0, ge=0, description="Index into ScoutRecord.proposals")
    detector_record_id: str = Field(
        "", description="DetectorRecord for this proposal (empty if no M2F ran)"
    )
    challenger_record_ids: List[str] = Field(
        default_factory=list,
        description="All ChallengerRecord IDs that evaluated this detection",
    )
    severity_record_id: str = Field("", description="SeverityRecord that assigned the severity")

    # ---- Crop artifact (the visual evidence) ----
    crop_artifact_id: str = Field(
        "",
        description=(
            "ArtifactStore ID of the ROI crop image.  "
            "This is the primary training image for this defect instance."
        ),
    )

    # ---- Linking back to the live pipeline output ----
    defect_id: str = Field(
        "", description="Matches DefectEvidence.id in the PremiumGradeResult"
    )

    # ---- Final decision fields ----
    defect_type: str = ""
    view: str = ""
    final_severity: str = "minor"
    final_confidence: float = Field(0.0, ge=0.0, le=1.0)
    consensus_count: int = Field(0, ge=0, le=3)
    consensus_sources: List[str] = Field(default_factory=list)
    consensus_group_id: Optional[str] = None
    proposal_sources: List[str] = Field(default_factory=list)
    proposal_source_count: int = Field(0, ge=0)
    fused_group_size: int = Field(1, ge=1)
    accepted: bool = Field(
        True,
        description="False if this detection was rejected by all challengers or filtered by dedup",
    )

    # ---- Geometry (training label) ----
    bbox: List[float] = Field(default_factory=list, description="[x, y, w, h] absolute pixels")
    mask_rle: Optional[str] = None
    proximity_zones: List[str] = Field(default_factory=list)

    # ---- Cross-view dedup ----
    is_duplicate: bool = False
    primary_family_id: Optional[str] = Field(
        None, description="If is_duplicate, the ID of the canonical FamilyResult"
    )

    # ---- Provenance (training data audit) ----
    # Carrying provenance here means the training export loop always knows
    # which rubric/policy/models produced each label — critical for catching
    # rubric-drift in mixed-version datasets.
    provenance: Optional[ProvenanceHeader] = Field(
        None,
        description=(
            "Provenance header at the time this FamilyResult was produced. "
            "Lets the training export verify rubric and policy consistency."
        ),
    )


# ---------------------------------------------------------------------------
# DecisionRecord (final grade)
# ---------------------------------------------------------------------------


class DecisionRecord(StageRecord):
    """Final grade decision for a comic job, referencing all FamilyResults.

    One DecisionRecord per job.  Persisted after grade computation completes.
    Allows post-hoc audit: you can see exactly which defects fed into the
    grade, what their severities were, and which challengers confirmed them.
    """

    record_type: str = "decision"

    # Input refs
    family_result_ids: List[str] = Field(
        default_factory=list,
        description="All FamilyResult.id values that fed into this grade",
    )

    # Grade output
    current_grade: str = ""
    potential_grade: str = ""
    grade_confidence: float = Field(0.0, ge=0.0, le=1.0)

    # Pressing
    pressing_recommendation: str = "uncertain"
    estimated_grade_improvement: Optional[float] = None

    # Metadata (legacy individual fields — kept for backwards compat)
    policy_version: str = ""
    model_versions: Dict[str, str] = Field(default_factory=dict)
    pipeline_ms: float = 0.0
    views_processed: int = 0

    # Full provenance header — supersedes the individual policy_version /
    # model_versions fields above for new records.
    provenance: Optional[ProvenanceHeader] = Field(
        None,
        description=(
            "Full provenance header for this grade decision: schema, rubric, "
            "policy, harness commit, model refs, run ID, and timestamp."
        ),
    )
