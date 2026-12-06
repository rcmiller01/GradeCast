"""Stub family lane for color fading, color breaks, and printing defects."""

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

_DEFAULT_RUBRIC_VERSION = "1"
# Intentional printing style and variant cover colorings are the hardest vetoes —
# a reviewer should confirm, not the lane.
_PRINTING_STYLE_VETO = "original_printing_effect_not_defect"
# Suspected age-related toning that might be foxing vs. color fade is a soft signal.
_TONING_VS_FADE_REVIEW = "age_toning_vs_color_fade_boundary"


class ColorPrintingDefectsLane(BaseFamilyLane):
    """Lane for color fading and color breaks along spine stress lines.

    Color assessment is inherently visual — Gemma describe is active for
    this lane in the runtime pipeline.  Impostors are primarily original
    printing effects, intentional aging art, and variant cover colorings.

    Severity is area- and visibility-based:
      trace   — minor fading across small area, not visible at arm's length
      minor   — noticeable fading, limited coverage
      moderate — significant color loss or visible color break at spine
      major   — widespread fading or large color break
      severe  — near-total color loss or full spine color break
    """

    def __init__(self, rubric_loader=None) -> None:
        self._rubric_loader = rubric_loader
        self._rubric_cache: dict | None = None

    @property
    def family_bucket(self) -> str:
        return "color_printing_defects"

    def _get_rubric(self) -> dict:
        if self._rubric_cache is None:
            loader = self._rubric_loader
            if loader is None:
                from app.harness.families.rubric_loader import FileSystemRubricLoader

                loader = FileSystemRubricLoader()
            self._rubric_cache = loader.load_rubric(
                self.family_bucket, _DEFAULT_RUBRIC_VERSION
            )
        return self._rubric_cache

    def run_detector(self, inputs: DetectorInput) -> DetectorOutput:
        tool_bundle = inputs.get("tool_access_bundle") or {}
        proposal = tool_bundle.get("_stub_existence_proposal", "not_present")
        localization = tool_bundle.get("_stub_localization")
        confidence = 0.0 if proposal == "not_present" else 0.68
        return {
            "existence_proposal": proposal,
            "localization_proposal": localization,
            "confidence": confidence,
            "rationale": (
                f"[STUB] {self.family_bucket} detector proposal={proposal}; "
                "favor clear color loss or break over printing-style variation"
            ),
            "reason_codes": ["stub_detector", "candidate_color_defect"],
            "detector_artifact_ids": [],
            "detector_model_version": self._get_rubric().get(
                "model_version_refs", {}
            ).get("detector", "color_printing_detector_v1_stub"),
        }

    def run_challenger(self, inputs: ChallengerInput) -> ChallengerOutput:
        proposal = (inputs.get("detector_output") or {}).get(
            "existence_proposal", "not_present"
        )
        if proposal == "not_present":
            return {
                "challenge_decision": "pass",
                "reason_codes": ["detector_not_present_nothing_to_challenge"],
                "challenge_notes": "[STUB] nothing to challenge",
                "impostor_hypothesis": None,
                "challenge_artifact_ids": [],
                "challenger_model_version": self._get_rubric().get(
                    "model_version_refs", {}
                ).get("challenger", "color_printing_challenger_v1_stub"),
            }

        tool_bundle = inputs.get("tool_access_bundle") or {}
        impostor = tool_bundle.get("_stub_impostor_hypothesis")
        decision = tool_bundle.get("_stub_challenge_decision")
        if decision is None:
            # Age toning vs. fade boundary is the most common ambiguous case.
            decision = (
                "escalate_to_review"
                if impostor == "age_toning_vs_fade"
                else "pass"
            )
        reason_codes = ["stub_challenger"]
        if impostor == "original_printing_effect":
            reason_codes = [_PRINTING_STYLE_VETO]
        elif impostor == "age_toning_vs_fade":
            reason_codes = [_TONING_VS_FADE_REVIEW]

        return {
            "challenge_decision": decision,
            "reason_codes": reason_codes,
            "challenge_notes": (
                f"[STUB] {self.family_bucket} challenge decision={decision}"
            ),
            "impostor_hypothesis": impostor,
            "challenge_artifact_ids": [],
            "challenger_model_version": self._get_rubric().get(
                "model_version_refs", {}
            ).get("challenger", "color_printing_challenger_v1_stub"),
        }

    def run_severity_detector(
        self, inputs: SeverityDetectorInput
    ) -> SeverityDetectorOutput:
        rubric = self._get_rubric()
        tool_bundle = inputs.get("tool_access_bundle") or {}
        label = tool_bundle.get("_stub_severity_label", "minor")
        score = tool_bundle.get("_stub_severity_score", 3.0)
        return {
            "severity_label_proposal": label,
            "severity_score_proposal": score,
            "confidence": 0.62,
            "rationale": (
                f"[STUB] {self.family_bucket} severity label={label}; "
                f"area-coverage and visibility scale; "
                f"rubric_version={rubric.get('version', '?')}"
            ),
            "reason_codes": [
                "stub_severity_detector",
                "color_area_visibility_scale",
            ],
            "severity_artifact_ids": [],
            "severity_model_version": rubric.get("model_version_refs", {}).get(
                "severity", "color_printing_severity_v1_stub"
            ),
        }

    def run_severity_challenger(
        self, inputs: SeverityChallengerInput
    ) -> SeverityChallengerOutput:
        det = inputs.get("severity_detector_output") or {}
        return {
            "severity_decision": "confirm",
            "final_severity_label": det.get("severity_label_proposal"),
            "final_severity_score": det.get("severity_score_proposal"),
            "reason_codes": ["stub_severity_challenger"],
            "challenger_severity_label": None,
            "challenge_notes": "[STUB] severity confirmed",
        }

    def emit_family_result(
        self, inputs: FamilyResultEmitterInput
    ) -> FamilyResultEmitterOutput:
        base = super().emit_family_result(inputs)
        rubric = self._get_rubric()
        base["family_result_dict"]["family_scope"]["rubric_version_ref"] = rubric.get(
            "family_ruleset_version", "1.0"
        )
        return base
