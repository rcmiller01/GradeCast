"""Stub family lane for pen, pencil, marker, and other writing marks."""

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
_PRINTED_TEXT_VETO = "printed_text_more_plausible"
_SCANNER_NOISE_REVIEW = "scanner_noise_ambiguous"


class WritingMarkingsLane(BaseFamilyLane):
    """Explicit writing-marks lane with print/scanner boundary called out."""

    def __init__(self, rubric_loader=None) -> None:
        self._rubric_loader = rubric_loader
        self._rubric_cache: dict | None = None

    @property
    def family_bucket(self) -> str:
        return "writing_markings"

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
        confidence = 0.0 if proposal == "not_present" else 0.74
        return {
            "existence_proposal": proposal,
            "localization_proposal": localization,
            "confidence": confidence,
            "rationale": (
                f"[STUB] {self.family_bucket} detector proposal={proposal}; "
                "favor deliberate overprint/annotation-like marks"
            ),
            "reason_codes": ["stub_detector", "candidate_marking"],
            "detector_artifact_ids": [],
            "detector_model_version": self._get_rubric().get(
                "model_version_refs", {}
            ).get("detector", "writing_markings_detector_v1_stub"),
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
                ).get("challenger", "writing_markings_challenger_v1_stub"),
            }

        tool_bundle = inputs.get("tool_access_bundle") or {}
        impostor = tool_bundle.get("_stub_impostor_hypothesis")
        decision = tool_bundle.get("_stub_challenge_decision")
        if decision is None:
            # Early writing activation stays conservative on scanner-noise-like marks.
            decision = (
                "escalate_to_review"
                if impostor == "scanner_color_noise"
                else "pass"
            )
        reason_codes = ["stub_challenger"]
        if impostor == "printed_cover_text_or_signature_print":
            reason_codes = [_PRINTED_TEXT_VETO]
        elif impostor == "scanner_color_noise":
            reason_codes = [_SCANNER_NOISE_REVIEW]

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
            ).get("challenger", "writing_markings_challenger_v1_stub"),
        }

    def run_severity_detector(
        self, inputs: SeverityDetectorInput
    ) -> SeverityDetectorOutput:
        rubric = self._get_rubric()
        tool_bundle = inputs.get("tool_access_bundle") or {}
        label = tool_bundle.get("_stub_severity_label", "minor")
        score = tool_bundle.get("_stub_severity_score", 3.0)
        challenge_bundle = inputs.get("tool_access_bundle") or {}
        severity_notes = ["marking_visibility_scale"]
        if challenge_bundle.get("_stub_impostor_hypothesis") == "scanner_color_noise":
            severity_notes.append("severity_conservative_until_boundary_resolved")
        return {
            "severity_label_proposal": label,
            "severity_score_proposal": score,
            "confidence": 0.66,
            "rationale": (
                f"[STUB] {self.family_bucket} severity label={label}; "
                f"rubric_version={rubric.get('version', '?')}"
            ),
            "reason_codes": ["stub_severity_detector", *severity_notes],
            "severity_artifact_ids": [],
            "severity_model_version": rubric.get("model_version_refs", {}).get(
                "severity", "writing_markings_severity_v1_stub"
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
