"""
harness.families.spine_defects
================================

Code-defined family lane skeleton for the ``spine_defects`` defect family.

Domain summary
--------------
Spine defects are visually prominent, strongly location-tied defects: stress marks,
ticks, reading creases, colour breaks along the spine band or immediately adjacent.
They are highly grading-relevant — a single colour-breaking tick can cap a grade.

Detector stance
---------------
Recall-oriented.  Propose ``maybe_present`` or ``present`` when any spine region
abnormality is visible; false negatives are worse than false positives in detection.

Challenger stance
-----------------
Precision-oriented.  Reject when the trigger is one of the common spine impostors:
  - printed art line / cover design boundary along spine
  - glare or specular on glossy spine band
  - scanner streaks or shadow line near spine edge
  - broad cover crease that is not spine-anchored

Severity rubric reference
-------------------------
All severity evaluation is driven by the ``spine_defects_v1.yaml`` rubric loaded
at lane instantiation.  The severity stage should NOT hard-code score mappings.

Notes guidance
--------------
Notes should capture:
  - Approximate count of ticks / marks
  - Whether colour-breaking is observed
  - Clustering or distribution (upper / middle / lower spine)
  - Whether reading crease is the dominant form

V1 design rule
--------------
No real model integration in v1 skeleton.  Stage methods are clearly marked
``[STUB]`` and return plausible placeholder data so the harness pipeline can
be exercised end-to-end without real inference.
"""

from __future__ import annotations

import os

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


# Common spine impostor patterns (used by challenger stub)
_SPINE_IMPOSTOR_PATTERNS = [
    "printed_art_line_along_spine",
    "cover_design_boundary",
    "glare_specular_spine_band",
    "scanner_streak_near_spine",
    "broad_crease_not_spine_anchored",
    "shadow_from_page_curl",
]

# Default rubric version surfaced to stages
_DEFAULT_RUBRIC_VERSION = "1"


class SpineDefectsLane(BaseFamilyLane):
    """Spine defects family lane — v1 stub skeleton.

    Instantiate with an optional ``rubric_loader`` to override the default
    ``FileSystemRubricLoader``.  If ``rubric_loader`` is not provided, the
    loader is initialised lazily on first rubric access.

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
        return "spine_defects"

    # ------------------------------------------------------------------
    # Rubric access
    # ------------------------------------------------------------------

    def _get_rubric(self) -> dict:
        """Load (and cache) the spine_defects rubric."""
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
        """[STUB] Propose existence of spine defects.

        Real implementation would:
        - Crop the spine ROI from the image artifact
        - Pass the crop to a vision model with the spine detector prompt
        - Interpret model output into existence_proposal + localization
        """
        tool_bundle = inputs.get("tool_access_bundle") or {}
        stub_proposal = tool_bundle.get("_stub_existence_proposal", "not_present")
        stub_box = tool_bundle.get("_stub_localization", None)
        return {
            "existence_proposal": stub_proposal,
            "localization_proposal": stub_box,
            "confidence": 0.0 if stub_proposal == "not_present" else 0.7,
            "rationale": f"[STUB] spine_defects detector — proposal={stub_proposal}",
            "reason_codes": ["stub_detector"],
            "detector_artifact_ids": [],
            "detector_model_version": "spine_defects_detector_v1_stub",
        }

    # ------------------------------------------------------------------
    # Stage 3 — Challenger  [STUB]
    # ------------------------------------------------------------------

    def run_challenger(self, inputs: ChallengerInput) -> ChallengerOutput:
        """[STUB] Challenge the detector's existence proposal.

        Real implementation would:
        - Re-examine the spine ROI for printing-artifact or glare signatures
        - Surface the rubric impostor list to the challenge model
        - Return a detailed veto reason if an impostor pattern is confirmed
        """
        det = inputs.get("detector_output") or {}
        proposal = det.get("existence_proposal", "not_present")

        # Stub: auto-pass when detector proposes present; auto-fail otherwise
        if proposal == "not_present":
            return {
                "challenge_decision": "pass",
                "reason_codes": ["detector_not_present_nothing_to_challenge"],
                "challenge_notes": "[STUB] challenger pass-through on not_present",
                "impostor_hypothesis": None,
                "challenge_artifact_ids": [],
                "challenger_model_version": "spine_defects_challenger_v1_stub",
            }

        tool_bundle = inputs.get("tool_access_bundle") or {}
        stub_decision = tool_bundle.get("_stub_challenge_decision", "pass")
        return {
            "challenge_decision": stub_decision,
            "reason_codes": ["stub_challenger"],
            "challenge_notes": f"[STUB] spine challege decision={stub_decision}",
            "impostor_hypothesis": None,
            "challenge_artifact_ids": [],
            "challenger_model_version": "spine_defects_challenger_v1_stub",
        }

    # ------------------------------------------------------------------
    # Stage 5 — Severity Detector  [STUB]
    # ------------------------------------------------------------------

    def run_severity_detector(
        self, inputs: SeverityDetectorInput
    ) -> SeverityDetectorOutput:
        """[STUB] Propose severity label for spine defects.

        Real implementation would:
        - Load severity rubric from self._get_rubric()["severity_guidance"]
        - Pass the spine ROI crop + severity rubric to a scoring model
        - Return label (trace/minor/moderate/major/severe) + score_1_to_10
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
                f"[STUB] spine severity  label={stub_label}  "
                f"rubric_version={rubric.get('version', '?')}"
            ),
            "reason_codes": ["stub_severity_detector"],
            "severity_artifact_ids": [],
            "severity_model_version": rubric.get("model_version_refs", {}).get(
                "severity", "spine_defects_severity_v1_stub"
            ),
        }

    # ------------------------------------------------------------------
    # Stage 6 — Severity Challenger  [STUB]
    # ------------------------------------------------------------------

    def run_severity_challenger(
        self, inputs: SeverityChallengerInput
    ) -> SeverityChallengerOutput:
        """[STUB] Validate the severity detector's proposal.

        Real implementation would compare detector label against the rubric
        score-range boundaries and veto if outside range.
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
        """Emit family result, adding spine-specific family_scope details.

        Delegates to BaseFamilyLane.emit_family_result and augments
        family_scope with the loaded rubric version reference.
        """
        base_out = super().emit_family_result(inputs)
        rubric = self._get_rubric()
        # Enrich family_scope with rubric version reference
        base_out["family_result_dict"]["family_scope"]["rubric_version_ref"] = (
            rubric.get("family_ruleset_version", "1.0")
        )
        return base_out
