"""
harness.families.stain_discoloration
======================================

Code-defined family lane skeleton for the ``stain_discoloration`` defect family.

Domain summary
--------------
Stain and discoloration defects are the most visually varied of the first four
families and the most impostor-prone.  Unlike spine and corner defects, they are
**not tightly location-bound** — stains can appear anywhere on the cover.  The
dominant interpretation is abnormal tonal or color change, not physical
deformation or wear.

Detector stance
---------------
Recall-oriented.  Propose ``maybe_present`` or ``present`` when any visible
discoloration anomaly is observed.  The full impostor-challenge gauntlet handles
precision.

Challenger stance
-----------------
Precision-oriented — this is the most challenging impostor set among v1 families.
  - halftone dot patterns
  - printed cover gradients and shading
  - glare/specular reflection
  - camera white-balance shifts or color cast
  - scanner artifacts or compression banding
  - foxing-like age spots (→ foxing_aging family may be more plausible)
  - surface rub/light paper exposure better treated as wear (→ corner_edge_wear)
  - ink/writing marks better treated as writing_markings

Foxing boundary rule
--------------------
The boundary between stain_discoloration and foxing_aging is challenger-tier
judgment.  Use ``"foxing_family_more_plausible"`` as a veto reason code when
the spot cluster looks primarily age-related.

  **v1 design rule**: Do NOT over-structure morphology sub-typing in this lane.
  Free-form notes are the primary detail mechanism.  Spot-cluster/patch/smear/
  ring decisions are deferred beyond v1.

Severity rubric reference
-------------------------
Severity is driven by ``stain_discoloration_v1.yaml``, loaded at instantiation.
Key dimensions: visibility/prominence, area covered, contrast, whether
isolated/smeared/ringed/diffuse.

Notes guidance
--------------
Notes should capture:
  - Approximate location on the cover
  - General shape impression (spot cluster / patch / smear / ring / diffuse) —
    free-form, not forced into structured sub-types
  - Relative size and area affected
  - Contrast and prominence
  - Whether foxing or wear remains a plausible alternative interpretation
  - Uncertainty notes when lighting or image quality is poor

V1 design rule
--------------
No real model integration in v1 skeleton.  Stage methods are clearly marked
``[STUB]`` with ``# Real implementation would:`` guides for future replacement.
"""

from __future__ import annotations

from app.harness.families.lane_interface import (
    BaseFamilyLane,
    ChallengerInput,
    ChallengerOutput,
    DetectorInput,
    DetectorOutput,
    FamilyResultEmitterInput,
    FamilyResultEmitterOutput,
    SeverityChallengerInput,
    SeverityChallengerOutput,
    SeverityDetectorInput,
    SeverityDetectorOutput,
)


_STAIN_IMPOSTOR_PATTERNS = [
    "halftone_dot_pattern",
    "printing_halftone",               # regular dot grid in printed ink
    "printed_cover_gradient_or_shading",
    "glare_specular_reflection",
    "scanner_glare",                   # smooth highlight from scan lamp
    "camera_white_balance_shift_or_color_cast",
    "scanner_artifact_or_compression_banding",
    "uniform_toning",                  # even global yellowing/browning — age, not stain
    "foxing_like_age_spots",           # → foxing_aging if dominant
    "surface_rub_light_paper_exposure",  # → corner_edge_wear if dominant
    "ink_writing_marks",               # → writing_markings if dominant
]

# Foxing boundary veto reason code (see foxing_boundary_note in rubric)
_FOXING_BOUNDARY_VETO = "foxing_family_more_plausible"
_AGE_TONING_REVIEW = "disagreement_stain_vs_foxing"

# Clear-negative veto reasons for the three new impostor categories
_PRINTING_HALFTONE_VETO = "printing_artifact_not_defect"
_SCANNER_GLARE_VETO = "scanner_artifact_not_defect"
_UNIFORM_TONING_REVIEW = "uniform_toning_ambiguous"

_DEFAULT_RUBRIC_VERSION = "1"


class StainDiscolorationLane(BaseFamilyLane):
    """Stain and discoloration family lane — v1 stub skeleton.

    NOT location-bound — stains can appear anywhere on the cover.
    Note-oriented by design; morphology sub-typing is deferred beyond v1.

    Parameters
    ----------
    rubric_loader:
        Any object with ``load_rubric(family_bucket, version)`` → dict.
        Defaults to ``FileSystemRubricLoader`` pointed at the standard rubrics dir.
    """

    def __init__(self, rubric_loader=None) -> None:
        self._rubric_loader = rubric_loader
        self._rubric_cache: dict | None = None

    @property
    def family_bucket(self) -> str:
        return "stain_discoloration"

    # ------------------------------------------------------------------
    # Rubric access
    # ------------------------------------------------------------------

    def _get_rubric(self) -> dict:
        """Load (and cache) the stain_discoloration rubric."""
        if self._rubric_cache is None:
            loader = self._rubric_loader
            if loader is None:
                from app.harness.families.rubric_loader import FileSystemRubricLoader
                loader = FileSystemRubricLoader()
            self._rubric_cache = loader.load_rubric(
                self.family_bucket, _DEFAULT_RUBRIC_VERSION
            )
        return self._rubric_cache

    # ------------------------------------------------------------------
    # Stage 1 — Detector  [STUB]
    # ------------------------------------------------------------------

    def run_detector(self, inputs: DetectorInput) -> DetectorOutput:
        """[STUB] Propose existence of stain/discoloration.

        Real implementation would:
        - Examine the full cover image (not just a fixed ROI — not location-bound)
        - Pass to a vision model with the stain/discoloration detector prompt
        - Flag any abnormal tonal or color change against surrounding area
        - Surface note-oriented output, NOT rigid morphology sub-types (v1)
        """
        tool_bundle = inputs.get("tool_access_bundle") or {}
        stub_proposal = tool_bundle.get("_stub_existence_proposal", "not_present")
        stub_box = tool_bundle.get("_stub_localization", None)
        return {
            "existence_proposal": stub_proposal,
            "localization_proposal": stub_box,
            "confidence": 0.0 if stub_proposal == "not_present" else 0.7,
            "rationale": f"[STUB] stain_discoloration detector — proposal={stub_proposal}",
            "reason_codes": ["stub_detector"],
            "detector_artifact_ids": [],
            "detector_model_version": "stain_disc_detector_v1_stub",
        }

    # ------------------------------------------------------------------
    # Stage 3 — Challenger  [STUB]
    # ------------------------------------------------------------------

    def run_challenger(self, inputs: ChallengerInput) -> ChallengerOutput:
        """[STUB] Challenge the detector's stain/discoloration proposal.

        Most challenging impostor set among v1 family lanes.
        Real implementation would:
        - Surface all 8 impostor patterns to the challenge model
        - For foxing-like spots: test age-pattern dominance → veto with
          ``foxing_family_more_plausible`` if age-related interpretation wins
        - For unclear boundary cases: escalate to review with reason code
          ``disagreement_stain_vs_foxing`` (see rubric foxing_boundary_note)
        """
        det = inputs.get("detector_output") or {}
        proposal = det.get("existence_proposal", "not_present")

        if proposal == "not_present":
            return {
                "challenge_decision": "pass",
                "reason_codes": ["detector_not_present_nothing_to_challenge"],
                "challenge_notes": "[STUB] challenger pass-through on not_present",
                "impostor_hypothesis": None,
                "challenge_artifact_ids": [],
                "challenger_model_version": "stain_disc_challenger_v1_stub",
            }

        tool_bundle = inputs.get("tool_access_bundle") or {}
        stub_decision = tool_bundle.get("_stub_challenge_decision")
        stub_impostor = tool_bundle.get("_stub_impostor_hypothesis", None)

        # Determine decision and reason codes from impostor hypothesis
        if stub_decision is None:
            if stub_impostor in ("printing_halftone", "scanner_glare"):
                stub_decision = "fail"
            elif stub_impostor in ("uncertain_age_toning", "uniform_toning"):
                stub_decision = "escalate_to_review"
            else:
                stub_decision = "pass"

        if stub_impostor == "foxing":
            reason_codes = [_FOXING_BOUNDARY_VETO]
        elif stub_impostor == "uncertain_age_toning":
            reason_codes = [_AGE_TONING_REVIEW]
        elif stub_impostor == "printing_halftone":
            reason_codes = [_PRINTING_HALFTONE_VETO]
        elif stub_impostor == "scanner_glare":
            reason_codes = [_SCANNER_GLARE_VETO]
        elif stub_impostor == "uniform_toning":
            reason_codes = [_UNIFORM_TONING_REVIEW]
        else:
            reason_codes = ["stub_challenger"]

        return {
            "challenge_decision": stub_decision,
            "reason_codes": reason_codes,
            "challenge_notes": f"[STUB] stain_disc challenge decision={stub_decision}",
            "impostor_hypothesis": stub_impostor,
            "challenge_artifact_ids": [],
            "challenger_model_version": "stain_disc_challenger_v1_stub",
        }

    # ------------------------------------------------------------------
    # Stage 5 — Severity Detector  [STUB]
    # ------------------------------------------------------------------

    def run_severity_detector(
        self, inputs: SeverityDetectorInput
    ) -> SeverityDetectorOutput:
        """[STUB] Propose severity label for stain/discoloration.

        Real implementation would:
        - Load severity rubric from self._get_rubric()["severity_guidance"]
        - Key severity dimensions: visibility/prominence, area covered,
          contrast against surrounding surface, isolated vs widespread
        - Do NOT sub-type morphology in v1 (no spot_cluster/smear/ring fields)
        """
        rubric = self._get_rubric()
        tool_bundle = inputs.get("tool_access_bundle") or {}
        stub_label = tool_bundle.get("_stub_severity_label", "minor")
        stub_score = tool_bundle.get("_stub_severity_score", 3.0)
        return {
            "severity_label_proposal": stub_label,
            "severity_score_proposal": stub_score,
            "confidence": 0.65,
            "rationale": (
                f"[STUB] stain_disc severity  label={stub_label}  "
                f"rubric_version={rubric.get('version', '?')}"
            ),
            "reason_codes": ["stub_severity_detector"],
            "severity_artifact_ids": [],
            "severity_model_version": rubric.get("model_version_refs", {}).get(
                "severity", "stain_disc_severity_v1_stub"
            ),
        }

    # ------------------------------------------------------------------
    # Stage 6 — Severity Challenger  [STUB]
    # ------------------------------------------------------------------

    def run_severity_challenger(
        self, inputs: SeverityChallengerInput
    ) -> SeverityChallengerOutput:
        """[STUB] Validate severity detector's proposal.

        Real implementation would verify the label against rubric score-range
        bounds for stain area/contrast dimensions.
        """
        det_out = inputs.get("severity_detector_output") or {}
        return {
            "severity_decision": "confirm",
            "final_severity_label": det_out.get("severity_label_proposal"),
            "final_severity_score": det_out.get("severity_score_proposal"),
            "reason_codes": ["stub_severity_challenger"],
            "challenger_severity_label": None,
            "challenge_notes": "[STUB] severity challenger confirm pass-through",
        }

    # ------------------------------------------------------------------
    # Stage 7 — Family Result Emitter
    # ------------------------------------------------------------------

    def emit_family_result(
        self, inputs: FamilyResultEmitterInput
    ) -> FamilyResultEmitterOutput:
        """Emit stain/discoloration family result with rubric version reference."""
        base_out = super().emit_family_result(inputs)
        rubric = self._get_rubric()
        base_out["family_result_dict"]["family_scope"]["rubric_version_ref"] = (
            rubric.get("family_ruleset_version", "1.0")
        )
        return base_out
