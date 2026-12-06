"""Stub family lane for tape repairs, staple issues, and restoration activity."""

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
# Tape on a comic is always grader-reportable — the only safe veto is confirming
# the feature is original binding, not an amateur repair.
_ORIGINAL_BINDING_VETO = "original_binding_not_repair"
# Staple rust spread widens severity; stable patina is a soft review signal.
_STAPLE_PATINA_REVIEW = "stable_staple_patina_ambiguous"


class TapeRestorationLane(BaseFamilyLane):
    """Lane for tape repairs, staple detachment, and staple issues.

    Tape is always grader-significant (minimum moderate severity).
    Staple issues range from trace rust to full detachment.
    The primary challenger boundary is distinguishing original binding
    features from amateur restoration activity.
    """

    def __init__(self, rubric_loader=None) -> None:
        self._rubric_loader = rubric_loader
        self._rubric_cache: dict | None = None

    @property
    def family_bucket(self) -> str:
        return "tape_restoration"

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
        confidence = 0.0 if proposal == "not_present" else 0.76
        return {
            "existence_proposal": proposal,
            "localization_proposal": localization,
            "confidence": confidence,
            "rationale": (
                f"[STUB] {self.family_bucket} detector proposal={proposal}; "
                "favor deliberate applied-material evidence over original spine features"
            ),
            "reason_codes": ["stub_detector", "candidate_tape_or_staple_issue"],
            "detector_artifact_ids": [],
            "detector_model_version": self._get_rubric().get(
                "model_version_refs", {}
            ).get("detector", "tape_restoration_detector_v1_stub"),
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
                ).get("challenger", "tape_restoration_challenger_v1_stub"),
            }

        tool_bundle = inputs.get("tool_access_bundle") or {}
        impostor = tool_bundle.get("_stub_impostor_hypothesis")
        decision = tool_bundle.get("_stub_challenge_decision")
        if decision is None:
            # Stable staple patina (not spreading rust) is the main ambiguous case.
            decision = (
                "escalate_to_review"
                if impostor == "stable_staple_patina"
                else "pass"
            )
        reason_codes = ["stub_challenger"]
        if impostor == "original_staple_not_replaced":
            reason_codes = [_ORIGINAL_BINDING_VETO]
        elif impostor == "stable_staple_patina":
            reason_codes = [_STAPLE_PATINA_REVIEW]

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
            ).get("challenger", "tape_restoration_challenger_v1_stub"),
        }

    def run_severity_detector(
        self, inputs: SeverityDetectorInput
    ) -> SeverityDetectorOutput:
        rubric = self._get_rubric()
        tool_bundle = inputs.get("tool_access_bundle") or {}
        # Default to moderate: tape is always at least moderate.
        label = tool_bundle.get("_stub_severity_label", "moderate")
        score = tool_bundle.get("_stub_severity_score", 5.0)
        return {
            "severity_label_proposal": label,
            "severity_score_proposal": score,
            "confidence": 0.70,
            "rationale": (
                f"[STUB] {self.family_bucket} severity label={label}; "
                f"tape default=moderate, staple_rust scales by spread; "
                f"rubric_version={rubric.get('version', '?')}"
            ),
            "reason_codes": ["stub_severity_detector", "tape_moderate_minimum_rule"],
            "severity_artifact_ids": [],
            "severity_model_version": rubric.get("model_version_refs", {}).get(
                "severity", "tape_restoration_severity_v1_stub"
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
