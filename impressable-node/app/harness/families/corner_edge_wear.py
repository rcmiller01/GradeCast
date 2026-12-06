"""
harness.families.corner_edge_wear
===================================

Code-defined family lane skeleton for the ``corner_edge_wear`` defect family.

Domain summary
--------------
Corner and edge wear defects are strongly location-tied to the four corners and
immediate edge bands of the cover.  The dominant interpretation must be **wear**
(softening, rounding, abrasion, fray, rubbing) rather than tear, fold, or
discoloration.

Detector stance
---------------
Recall-oriented.  Propose ``maybe_present`` or ``present`` when any corner or
edge band shows softening, rounding, abrasion, fray, or rub marks.  False
negatives are worse than false positives in detection.

Challenger stance
-----------------
Precision-oriented.  Test corner/edge anchoring and dominant interpretation:
is this wear, or one of the common impostors?
  - dark border art or cover framing near the edge
  - shadow from camera angle or page curl
  - glare/specular reflection on glossy covers
  - print gradient or halftone transition near perimeter
  - scanner crop edge or background boundary
  - small tear/chip that is not primarily wear
  - broad corner crease or fold (classify as crease_fold_defects instead)
  - compression blur creating false corner softness

Severity rubric reference
-------------------------
All severity evaluation is driven by the ``corner_edge_wear_v1.yaml`` rubric,
loaded at lane instantiation.

Notes guidance
--------------
Notes should capture:
  - Affected corner or edge location (top-left, top-right, bottom-left,
    bottom-right, top-edge, side-edge, bottom-edge)
  - Type of wear: blunting / rubbing / fray / mixed
  - Number of corners or edge segments affected
  - Visual prominence and whether isolated or repeated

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


_CORNER_EDGE_IMPOSTOR_PATTERNS = [
    "dark_border_art_near_edge",
    "shadow_from_camera_or_page_curl",
    "glare_specular_glossy_cover",
    "print_gradient_halftone_near_perimeter",
    "scanner_crop_edge_boundary",
    "small_tear_chip_not_wear",
    "broad_corner_crease",
    "compression_blur_false_corner_softness",
]

_DEFAULT_RUBRIC_VERSION = "1"


class CornerEdgeWearLane(BaseFamilyLane):
    """Corner and edge wear family lane — v1 stub skeleton.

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
        return "corner_edge_wear"

    # ------------------------------------------------------------------
    # Rubric access
    # ------------------------------------------------------------------

    def _get_rubric(self) -> dict:
        """Load (and cache) the corner_edge_wear rubric."""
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
        """[STUB] Propose existence of corner/edge wear defects.

        Real implementation would:
        - Extract corner ROI crops from the full image artifact
        - Pass crops to a vision model with the corner/edge wear detector prompt
        - Interpret model output into existence_proposal + localization boxes
        """
        tool_bundle = inputs.get("tool_access_bundle") or {}
        stub_proposal = tool_bundle.get("_stub_existence_proposal", "not_present")
        stub_box = tool_bundle.get("_stub_localization", None)
        return {
            "existence_proposal": stub_proposal,
            "localization_proposal": stub_box,
            "confidence": 0.0 if stub_proposal == "not_present" else 0.7,
            "rationale": f"[STUB] corner_edge_wear detector — proposal={stub_proposal}",
            "reason_codes": ["stub_detector"],
            "detector_artifact_ids": [],
            "detector_model_version": "corner_edge_detector_v1_stub",
        }

    # ------------------------------------------------------------------
    # Stage 3 — Challenger  [STUB]
    # ------------------------------------------------------------------

    def run_challenger(self, inputs: ChallengerInput) -> ChallengerOutput:
        """[STUB] Challenge the detector's existence proposal.

        Real implementation would:
        - Re-examine corner/edge crops for impostor signatures
        - Surface the rubric impostor list to the challenge model
        - Confirm wear-not-tear dominant interpretation
        - Return detailed veto with reason code if impostor confirmed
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
                "challenger_model_version": "corner_edge_challenger_v1_stub",
            }

        tool_bundle = inputs.get("tool_access_bundle") or {}
        stub_decision = tool_bundle.get("_stub_challenge_decision", "pass")
        return {
            "challenge_decision": stub_decision,
            "reason_codes": ["stub_challenger"],
            "challenge_notes": f"[STUB] corner_edge challenge decision={stub_decision}",
            "impostor_hypothesis": None,
            "challenge_artifact_ids": [],
            "challenger_model_version": "corner_edge_challenger_v1_stub",
        }

    # ------------------------------------------------------------------
    # Stage 5 — Severity Detector  [STUB]
    # ------------------------------------------------------------------

    def run_severity_detector(
        self, inputs: SeverityDetectorInput
    ) -> SeverityDetectorOutput:
        """[STUB] Propose severity label for corner/edge wear.

        Real implementation would:
        - Load severity rubric from self._get_rubric()["severity_guidance"]
        - Pass corner/edge crops + severity rubric to a scoring model
        - Map to severity label accounting for: rounding amount, fray degree,
          number of corners affected, visual prominence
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
                f"[STUB] corner_edge severity  label={stub_label}  "
                f"rubric_version={rubric.get('version', '?')}"
            ),
            "reason_codes": ["stub_severity_detector"],
            "severity_artifact_ids": [],
            "severity_model_version": rubric.get("model_version_refs", {}).get(
                "severity", "corner_edge_severity_v1_stub"
            ),
        }

    # ------------------------------------------------------------------
    # Stage 6 — Severity Challenger  [STUB]
    # ------------------------------------------------------------------

    def run_severity_challenger(
        self, inputs: SeverityChallengerInput
    ) -> SeverityChallengerOutput:
        """[STUB] Validate the severity detector's proposal.

        Real implementation would verify the label against rubric score ranges
        for corner wear; multi-corner presence can push label upward.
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
        """Emit corner/edge wear family result with rubric version reference."""
        base_out = super().emit_family_result(inputs)
        rubric = self._get_rubric()
        base_out["family_result_dict"]["family_scope"]["rubric_version_ref"] = (
            rubric.get("family_ruleset_version", "1.0")
        )
        return base_out
