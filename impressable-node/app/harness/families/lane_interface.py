"""
harness.families.lane_interface
================================

Shared interface and stage contract types for defect-family lane subgraphs.

All family lanes are **code-defined subgraphs** in v1 — not dynamically
registered workflows.  This module defines the plug-in contract that each
lane must satisfy so the runtime can invoke any family without knowing its
internal logic.

Stage lifecycle
---------------
For each image cluster in a job the runtime invokes a lane as follows:

  1. ``run_detector``  — propose existence (present / maybe / not_present)
  2. ``run_refiner``   — (optional) tighten geometry; must NOT create new label
  3. ``run_challenger``— veto or pass the detector proposal
  4. ``check_existence_gate`` — combine detector + challenger → existence_outcome
  5. ``run_severity_detector`` — only if existence is approved
  6. ``run_severity_challenger`` — validate/veto the severity proposal
  7. ``emit_family_result`` — produce the canonical FamilyResult record

Invariants enforced by this contract
-------------------------------------
- Detectors may only propose in-family findings.
- Challengers may veto automatic acceptance (reason codes required).
- Severity stages may NOT run unless existence_status is APPROVED or APPROVED_WITH_CAUTION.
- Refiners may tighten geometry but may NOT change the family label.
- ``emit_family_result`` output must conform to ``FamilyResult`` schema.

Design rules
------------
- Stage input/output types use TypedDict (stdlib, no pydantic) so they can be
  imported anywhere without pydantic installed.
- ``FamilyLane`` is a ``@runtime_checkable`` Protocol — lane implementations
  only need to match method signatures, no forced inheritance.
- ``BaseFamilyLane`` provides a no-op skeleton that satisfies the contract;
  real lanes override the relevant stages.
- This module must NOT import from harness.runtime, harness.persistence,
  harness.review, or harness.reporting.
"""

from __future__ import annotations

from typing import Protocol, TypedDict, runtime_checkable


# ---------------------------------------------------------------------------
# Stage 1 — Detector
# ---------------------------------------------------------------------------

class DetectorInput(TypedDict, total=False):
    """Input bundle for the detector stage."""

    job_id: str
    image_id: str
    roi_artifact_id: str
    crop_set: list[str]          # crop artifact ids
    candidate_family_id: str     # FamilyBucket value
    metadata_context: dict       # job metadata relevant to detection
    family_rubric_version: str
    tool_access_bundle: dict     # opaque tool/model access descriptors


class DetectorOutput(TypedDict, total=False):
    """Output of the detector stage."""

    existence_proposal: str       # present | maybe_present | not_present
    localization_proposal: list[float] | None   # [x_min, y_min, x_max, y_max] 0-1
    confidence: float | None
    rationale: str | None
    reason_codes: list[str]
    detector_artifact_ids: list[str]
    detector_model_version: str | None


# ---------------------------------------------------------------------------
# Stage 2 — Geometry Refiner (optional)
# ---------------------------------------------------------------------------

class RefinerInput(TypedDict, total=False):
    """Input bundle for the optional geometry refiner stage."""

    detector_output: DetectorOutput
    original_crop_ids: list[str]
    roi_artifact_id: str | None


class RefinerOutput(TypedDict, total=False):
    """Output of the geometry refiner stage.

    Refiners MAY tighten the bounding box but MUST NOT change the family
    label or flip existence_proposal.
    """

    refined_box: list[float] | None     # [x_min, y_min, x_max, y_max] 0-1
    refined_crop_ids: list[str]
    refiner_notes: str | None
    refiner_model_version: str | None


# ---------------------------------------------------------------------------
# Stage 3 — Challenger
# ---------------------------------------------------------------------------

class ChallengerInput(TypedDict, total=False):
    """Input bundle for the challenger stage."""

    detector_output: DetectorOutput
    refiner_output: RefinerOutput | None
    crop_ids: list[str]
    roi_artifact_id: str | None
    family_rubric_version: str | None
    tool_access_bundle: dict | None


class ChallengerOutput(TypedDict, total=False):
    """Output of the challenger stage."""

    challenge_decision: str        # pass | pass_with_caution | fail | escalate_to_review
    reason_codes: list[str]
    challenge_notes: str | None
    impostor_hypothesis: str | None
    challenge_artifact_ids: list[str]
    challenger_model_version: str | None


# ---------------------------------------------------------------------------
# Stage 4 — Existence Gate
# ---------------------------------------------------------------------------

class ExistenceGateResult(TypedDict, total=False):
    """Combined existence outcome from detector + challenger.

    The runtime uses this to decide whether to proceed to severity stages.
    """

    existence_status: str    # approved | approved_with_caution | rejected | ambiguous_review_required
    detector_status: str     # present | maybe_present | not_present
    challenger_status: str   # pass | pass_with_caution | fail | escalate_to_review
    trust_tier: str | None   # tier_a | tier_b | tier_c | tier_d
    existence_confidence: float | None
    reason_codes: list[str]

    # Gate decision — True only when severity stages may proceed
    severity_eligible: bool


# ---------------------------------------------------------------------------
# Stage 5 — Severity Detector (only after approved existence)
# ---------------------------------------------------------------------------

class SeverityDetectorInput(TypedDict, total=False):
    """Input bundle for the severity detector stage.

    PRECONDITION: existence_gate.severity_eligible must be True before
    this stage is invoked.  The runtime enforces this invariant.
    """

    existence_gate: ExistenceGateResult
    detector_output: DetectorOutput
    refiner_output: RefinerOutput | None
    crop_ids: list[str]
    family_rubric_version: str | None
    tool_access_bundle: dict | None


class SeverityDetectorOutput(TypedDict, total=False):
    """Output of the severity detector stage."""

    severity_label_proposal: str | None    # trace | minor | moderate | major | severe
    severity_score_proposal: float | None  # 1–10 normalised
    confidence: float | None
    rationale: str | None
    reason_codes: list[str]
    severity_artifact_ids: list[str]
    severity_model_version: str | None


# ---------------------------------------------------------------------------
# Stage 6 — Severity Challenger
# ---------------------------------------------------------------------------

class SeverityChallengerInput(TypedDict, total=False):
    """Input bundle for the severity challenger stage."""

    severity_detector_output: SeverityDetectorOutput
    existence_gate: ExistenceGateResult
    crop_ids: list[str]
    family_rubric_version: str | None


class SeverityChallengerOutput(TypedDict, total=False):
    """Output of the severity challenger stage."""

    severity_decision: str                 # confirm | downgrade | reject_severity | escalate_to_review
    final_severity_label: str | None       # resolved label after challenge
    final_severity_score: float | None     # resolved score after challenge
    reason_codes: list[str]
    challenger_severity_label: str | None  # challenger's own proposal (may differ from detector)
    challenge_notes: str | None


# ---------------------------------------------------------------------------
# Stage 7 — Family Result Emitter
# ---------------------------------------------------------------------------

class FamilyResultEmitterInput(TypedDict, total=False):
    """All stage outputs aggregated for family result emission."""

    job_id: str
    lane_id: str
    family_bucket: str
    family_ruleset_version: str
    detector_output: DetectorOutput
    refiner_output: RefinerOutput | None
    challenger_output: ChallengerOutput
    existence_gate: ExistenceGateResult
    severity_detector_output: SeverityDetectorOutput | None
    severity_challenger_output: SeverityChallengerOutput | None
    roi_artifact_id: str | None
    source_image_id: str | None
    checkpoint_id: str | None


class FamilyResultEmitterOutput(TypedDict, total=False):
    """Output of the family result emitter stage.

    ``family_result_dict`` is a plain dict conforming to the FamilyResult
    canonical schema — callers may pass it to ``FamilyResult(**family_result_dict)``.
    ``family_result`` may be populated with the actual Pydantic object when
    pydantic is available.
    """

    family_result_dict: dict
    family_result: object | None     # FamilyResult Pydantic instance when available
    emit_notes: str | None


# ---------------------------------------------------------------------------
# FamilyLane Protocol
# ---------------------------------------------------------------------------

@runtime_checkable
class FamilyLane(Protocol):
    """Shared runtime contract for all defect-family lane subgraphs.

    Implementations override the stage methods that perform real work.
    The runtime calls them in the defined sequence and enforces invariants
    (e.g. severity stages are gated on existence approval).

    Only ``run_detector``, ``run_challenger``, ``check_existence_gate``,
    and ``emit_family_result`` are required by the protocol.  The refiner
    and severity stages are optional by design (no-op defaults are provided
    in ``BaseFamilyLane``).
    """

    @property
    def family_bucket(self) -> str:
        """Return the FamilyBucket value this lane handles."""
        ...

    def run_detector(self, inputs: DetectorInput) -> DetectorOutput:
        """Propose existence (present / maybe_present / not_present)."""
        ...

    def run_challenger(self, inputs: ChallengerInput) -> ChallengerOutput:
        """Pass, caution, fail, or escalate the detector's proposal."""
        ...

    def check_existence_gate(
        self,
        detector: DetectorOutput,
        challenger: ChallengerOutput,
    ) -> ExistenceGateResult:
        """Combine detector + challenger into existence_outcome + severity_eligible."""
        ...

    def emit_family_result(
        self,
        inputs: FamilyResultEmitterInput,
    ) -> FamilyResultEmitterOutput:
        """Produce the canonical FamilyResult record from all stage outputs."""
        ...


# ---------------------------------------------------------------------------
# BaseFamilyLane — no-op skeleton
# ---------------------------------------------------------------------------

class BaseFamilyLane:
    """No-op base family lane that satisfies the FamilyLane contract.

    All stages return safe, empty-ish outputs.  Real lanes override the
    stages they care about.

    Subclass usage::

        class SpineDefectsLane(BaseFamilyLane):
            @property
            def family_bucket(self) -> str:
                return "spine_defects"

            def run_detector(self, inputs: DetectorInput) -> DetectorOutput:
                # real spine detection logic here
                ...
    """

    @property
    def family_bucket(self) -> str:  # pragma: no cover
        return "unspecified"

    def run_detector(self, inputs: DetectorInput) -> DetectorOutput:
        return {
            "existence_proposal": "not_present",
            "localization_proposal": None,
            "confidence": None,
            "rationale": "BaseFamilyLane no-op detector",
            "reason_codes": [],
            "detector_artifact_ids": [],
        }

    def run_refiner(self, inputs: RefinerInput) -> RefinerOutput:
        """Optional geometry refiner — no-op by default."""
        return {
            "refined_box": inputs.get("detector_output", {}).get("localization_proposal"),
            "refined_crop_ids": [],
            "refiner_notes": "BaseFamilyLane no-op refiner",
        }

    def run_challenger(self, inputs: ChallengerInput) -> ChallengerOutput:
        return {
            "challenge_decision": "pass",
            "reason_codes": [],
            "challenge_notes": "BaseFamilyLane no-op challenger",
            "impostor_hypothesis": None,
            "challenge_artifact_ids": [],
        }

    def check_existence_gate(
        self,
        detector: DetectorOutput,
        challenger: ChallengerOutput,
    ) -> ExistenceGateResult:
        proposal = detector.get("existence_proposal", "not_present")
        decision = challenger.get("challenge_decision", "pass")
        if proposal == "not_present" or decision == "fail":
            status = "rejected"
            tier = "tier_d"
            eligible = False
        elif decision == "escalate_to_review":
            status = "ambiguous_review_required"
            tier = "tier_c"
            eligible = False
        elif decision == "pass_with_caution" or proposal == "maybe_present":
            status = "approved_with_caution"
            tier = "tier_b"
            eligible = True
        else:
            status = "approved"
            tier = "tier_a"
            eligible = True
        return {
            "existence_status": status,
            "detector_status": proposal,
            "challenger_status": decision,
            "trust_tier": tier,
            "existence_confidence": detector.get("confidence"),
            "reason_codes": [],
            "severity_eligible": eligible,
        }

    def run_severity_detector(
        self,
        inputs: SeverityDetectorInput,
    ) -> SeverityDetectorOutput:
        """Optional severity detector — no-op by default."""
        return {
            "severity_label_proposal": None,
            "severity_score_proposal": None,
            "confidence": None,
            "reason_codes": [],
            "severity_artifact_ids": [],
            "rationale": "BaseFamilyLane no-op severity detector",
        }

    def run_severity_challenger(
        self,
        inputs: SeverityChallengerInput,
    ) -> SeverityChallengerOutput:
        """Optional severity challenger — no-op by default."""
        det_out = inputs.get("severity_detector_output", {})
        return {
            "severity_decision": "confirm",
            "final_severity_label": det_out.get("severity_label_proposal"),
            "final_severity_score": det_out.get("severity_score_proposal"),
            "reason_codes": [],
        }

    def emit_family_result(
        self,
        inputs: FamilyResultEmitterInput,
    ) -> FamilyResultEmitterOutput:
        """Build a minimal dict conforming to FamilyResult schema shape."""
        import uuid
        from datetime import datetime

        det = inputs.get("detector_output") or {}
        chal = inputs.get("challenger_output") or {}
        gate = inputs.get("existence_gate") or {}
        sev_det = inputs.get("severity_detector_output") or {}
        sev_chal = inputs.get("severity_challenger_output") or {}
        refiner = inputs.get("refiner_output") or {}

        result_dict = {
            "result_identity": {
                "family_result_id": str(uuid.uuid4()),
                "job_id": inputs.get("job_id", ""),
                "lane_id": inputs.get("lane_id", ""),
                "created_at": datetime.utcnow().isoformat(),
                "updated_at": datetime.utcnow().isoformat(),
            },
            "job_context": {
                "job_state_at_emit": "family_analysis_in_progress",
                "stage_id": "family_analysis",
                "roi_artifact_id": inputs.get("roi_artifact_id"),
                "source_image_id": inputs.get("source_image_id"),
                "checkpoint_id": inputs.get("checkpoint_id"),
            },
            "family_scope": {
                "family_bucket": inputs.get("family_bucket", self.family_bucket),
                "family_ruleset_version": inputs.get("family_ruleset_version", "1.0"),
            },
            "existence_outcome": {
                "existence_status": gate.get("existence_status", "rejected"),
                "detector_status": gate.get("detector_status", "not_present"),
                "challenger_status": gate.get("challenger_status", "pass"),
                "existence_confidence": gate.get("existence_confidence"),
                "existence_reason_codes": gate.get("reason_codes", []),
            },
            "localization": {
                "localization_status": "not_applicable",
                "normalized_box": refiner.get("refined_box")
                    or det.get("localization_proposal"),
            },
            "challenge_outcome": {
                "challenge_final_state": _map_challenge_final_state(
                    gate.get("existence_status", "rejected")
                ),
                "challenge_reason_codes": chal.get("reason_codes", []),
                "impostor_hypothesis": chal.get("impostor_hypothesis"),
            },
            "severity_outcome": {
                "severity_state": _severity_state_from_gate(gate),
                "severity_label": sev_chal.get("final_severity_label"),
                "severity_score_1_to_10": sev_chal.get("final_severity_score"),
                "severity_detector_label": sev_det.get("severity_label_proposal"),
                "severity_reason_codes": sev_chal.get("reason_codes", []),
            },
            "trust_review": {
                "trust_tier": gate.get("trust_tier", "tier_d"),
                "human_review_eligible": gate.get("existence_status") in (
                    "ambiguous_review_required",
                ),
                "review_required": gate.get("existence_status") == "ambiguous_review_required",
            },
        }
        return {
            "family_result_dict": result_dict,
            "family_result": None,
        }


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _map_challenge_final_state(existence_status: str) -> str:
    mapping = {
        "approved": "accepted_after_challenge",
        "approved_with_caution": "accepted_after_challenge",
        "rejected": "rejected_by_challenge",
        "ambiguous_review_required": "escalated_by_challenge",
    }
    return mapping.get(existence_status, "rejected_by_challenge")


def _severity_state_from_gate(gate: ExistenceGateResult) -> str:
    if gate.get("severity_eligible"):
        return "confirmed"
    return "not_run"
