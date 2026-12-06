"""
harness.families.crease_fold_defects
======================================

Code-defined family lane skeleton for the ``crease_fold_defects`` defect family.

Domain summary
--------------
Crease and fold defects capture deformation defects where a visible fold or
crease line is the primary issue — not anchored to the spine edge or a corner,
and not better explained as surface wear, staining, or spine stress.

The dominant spatial anchor is a crease line running across the cover surface.

Detector stance
---------------
Recall-oriented.  Propose ``maybe_present`` or ``present`` when any fold or
crease deformation line is visible on the cover surface.

Challenger stance
-----------------
Precision-oriented.  Test crease/fold interpretation vs common impostors:
  - print registration line misidentified as crease
  - scanner platen pressure artifact
  - staple stain line
  - intentional art design lines or panel borders
  - page curvature artifact from camera angle (false ridge)
  - glare-induced tone shift appearing as a line

Also distinguish from:
  - spine-rooted stress → classify as spine_defects
  - corner blunting without crease line → classify as corner_edge_wear

Severity rubric reference
-------------------------
Severity is driven by the ``crease_fold_defects_v1.yaml`` rubric, loaded at
instantiation.  Key severity discriminators: whether color-breaking, length
relative to cover area, intersection with title/artwork, number of creases.

Notes guidance
--------------
Notes should capture:
  - Approximate location on cover (horizontal/diagonal/vertical)
  - Whether color-breaking appears present
  - Whether single or multiple creases
  - Length relative to cover
  - Proximity to title or key artwork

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


_CREASE_FOLD_IMPOSTOR_PATTERNS = [
    "print_registration_line",
    "scanner_platen_pressure_artifact",
    "staple_stain_line",
    "intentional_art_design_line_or_panel_border",
    "page_curvature_artifact_false_ridge",
    "glare_induced_tone_shift",
]

_DEFAULT_RUBRIC_VERSION = "1"


class CreaseFoldDefectsLane(BaseFamilyLane):
    """Crease and fold defects family lane — v1 stub skeleton.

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
        return "crease_fold_defects"

    # ------------------------------------------------------------------
    # Rubric access
    # ------------------------------------------------------------------

    def _get_rubric(self) -> dict:
        """Load (and cache) the crease_fold_defects rubric."""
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
        """[STUB] Propose existence of crease/fold defects.

        Real implementation would:
        - Examine the full cover image for deformation lines or ridges
        - Pass image crops to a vision model with the crease detector prompt
        - Interpret model output, distinguishing from spine and corner regions
        """
        tool_bundle = inputs.get("tool_access_bundle") or {}
        stub_proposal = tool_bundle.get("_stub_existence_proposal", "not_present")
        stub_box = tool_bundle.get("_stub_localization", None)
        return {
            "existence_proposal": stub_proposal,
            "localization_proposal": stub_box,
            "confidence": 0.0 if stub_proposal == "not_present" else 0.7,
            "rationale": f"[STUB] crease_fold_defects detector — proposal={stub_proposal}",
            "reason_codes": ["stub_detector"],
            "detector_artifact_ids": [],
            "detector_model_version": "crease_fold_detector_v1_stub",
        }

    # ------------------------------------------------------------------
    # Stage 3 — Challenger  [STUB]
    # ------------------------------------------------------------------

    def run_challenger(self, inputs: ChallengerInput) -> ChallengerOutput:
        """[STUB] Challenge the detector's crease/fold proposal.

        Real implementation would:
        - Re-examine the proposed crease ROI for impostor signatures
        - Confirm dominant interpretation is a real physical crease, not an art line
        - Distinguish from spine-rooted stress or corner-anchored blunting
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
                "challenger_model_version": "crease_fold_challenger_v1_stub",
            }

        tool_bundle = inputs.get("tool_access_bundle") or {}
        stub_decision = tool_bundle.get("_stub_challenge_decision", "pass")
        return {
            "challenge_decision": stub_decision,
            "reason_codes": ["stub_challenger"],
            "challenge_notes": f"[STUB] crease_fold challenge decision={stub_decision}",
            "impostor_hypothesis": None,
            "challenge_artifact_ids": [],
            "challenger_model_version": "crease_fold_challenger_v1_stub",
        }

    # ------------------------------------------------------------------
    # Stage 5 — Severity Detector  [STUB]
    # ------------------------------------------------------------------

    def run_severity_detector(
        self, inputs: SeverityDetectorInput
    ) -> SeverityDetectorOutput:
        """[STUB] Propose severity label for crease/fold defects.

        Real implementation would:
        - Load severity rubric from self._get_rubric()["severity_guidance"]
        - Key discriminators: color-breaking status, crease length, count,
          whether it intersects title or key artwork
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
                f"[STUB] crease_fold severity  label={stub_label}  "
                f"rubric_version={rubric.get('version', '?')}"
            ),
            "reason_codes": ["stub_severity_detector"],
            "severity_artifact_ids": [],
            "severity_model_version": rubric.get("model_version_refs", {}).get(
                "severity", "crease_fold_severity_v1_stub"
            ),
        }

    # ------------------------------------------------------------------
    # Stage 6 — Severity Challenger  [STUB]
    # ------------------------------------------------------------------

    def run_severity_challenger(
        self, inputs: SeverityChallengerInput
    ) -> SeverityChallengerOutput:
        """[STUB] Validate severity detector's proposal.

        Real implementation would verify label against rubric ranges; a
        color-breaking crease through title area should not be rated below
        moderate regardless of length.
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
        """Emit crease/fold family result with rubric version reference."""
        base_out = super().emit_family_result(inputs)
        rubric = self._get_rubric()
        base_out["family_result_dict"]["family_scope"]["rubric_version_ref"] = (
            rubric.get("family_ruleset_version", "1.0")
        )
        return base_out
