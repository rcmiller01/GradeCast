"""Deterministic constraint verifier for normalized VLM judge responses."""

from __future__ import annotations

from typing import Any, Literal, Mapping

from pydantic import BaseModel, Field

from app.harness.schemas.judge_packet import JudgePacket


CritiqueSeverity = Literal["pass", "warn", "review", "reject"]

NO_EVIDENCE_VALUES = {"", "none", "null", "n/a", "na", "unknown"}
AMBIGUOUS_TEXTURE_WORDS = {
    "artwork",
    "printed",
    "print",
    "halftone",
    "shadow",
    "glare",
    "lighting",
    "scanner",
    "scan",
    "gradient",
}
PHYSICAL_EVIDENCE_WORDS = {
    "tear",
    "torn",
    "chip",
    "missing",
    "crease",
    "fold",
    "bend",
    "stress",
    "tick",
    "spine",
    "stain",
    "tide",
    "ring",
    "spot",
    "foxing",
    "rust",
    "water",
    "rippling",
    "cockling",
    "abrasion",
    "rub",
    "wear",
    "fray",
    "rounded",
    "blunted",
    "paper",
    "adhesive",
    "tape",
    "mark",
    "writing",
    "stamp",
    "fading",
    "sun",
    "color break",
}


class JudgeCritiqueResult(BaseModel):
    """Outcome of deterministic judge-output validation."""

    passed: bool
    severity: CritiqueSeverity
    reasons: list[str] = Field(default_factory=list)
    normalized_verdict: dict[str, Any] = Field(default_factory=dict)
    force_review: bool = False
    force_reject: bool = False


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def _norm_key(value: Any) -> str:
    return _norm(value).replace("-", "_").replace(" ", "_")


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _canonical_classes(packet: JudgePacket) -> set[str]:
    raw = packet.allowed_response_schema.get("canonical_classes") or []
    return {_norm_key(item) for item in raw if _norm_key(item)}


def _family_classes(packet: JudgePacket) -> set[str]:
    raw = packet.allowed_response_schema.get("family_canonical_classes") or []
    if not raw:
        raw = packet.family_card.get("canonical_classes") or []
    return {_norm_key(item) for item in raw if _norm_key(item)}


def _allowed_subtypes(packet: JudgePacket) -> set[str]:
    raw = packet.allowed_response_schema.get("allowed_subtypes") or []
    return {_norm_key(item) for item in raw if _norm_key(item)}


def _allowed_impostors(packet: JudgePacket) -> set[str]:
    raw = packet.allowed_response_schema.get("allowed_impostor_hypotheses") or []
    return {_norm_key(item) for item in raw if _norm_key(item)}


def _allowed_deductions(packet: JudgePacket) -> set[float]:
    raw = packet.allowed_response_schema.get("deduction_points") or {}
    values: list[Any] = []
    if isinstance(raw, Mapping):
        for value in raw.values():
            if isinstance(value, list):
                values.extend(value)
            else:
                values.append(value)
    elif isinstance(raw, list):
        values.extend(raw)
    allowed = {0.0}
    for value in values:
        parsed = _as_float(value)
        if parsed is not None:
            allowed.add(parsed)
    return allowed


def _text_has_any(text: str, words: set[str]) -> bool:
    return any(word in text for word in words)


def _visual_text(judge: Mapping[str, Any]) -> str:
    return " ".join(
        _norm(judge.get(key))
        for key in ("visual_evidence", "reason")
        if _norm(judge.get(key))
    )


class JudgeCritic:
    """Validate normalized VLM judge output against its JudgePacket."""

    def critique(
        self,
        packet: JudgePacket,
        judge: Mapping[str, Any],
        *,
        detection: Mapping[str, Any] | None = None,
    ) -> JudgeCritiqueResult:
        detection = detection or {}
        verdict = _norm_key(judge.get("verdict"))
        reasons: list[str] = []
        force_review = False
        force_reject = False

        if verdict not in {"confirm", "reject", "uncertain", "abstain"}:
            reasons.append("unsupported_verdict")
            force_review = True

        canonical_classes = _canonical_classes(packet)
        family_classes = _family_classes(packet)
        corrected_raw = judge.get("corrected_class")
        if corrected_raw is None:
            corrected_raw = judge.get("raw_corrected_class")
        corrected = _norm_key(corrected_raw)
        if corrected and corrected not in {"same", "none", "null"}:
            if canonical_classes and corrected not in canonical_classes:
                reasons.append("corrected_class_not_canonical")
                force_review = True
            elif family_classes and corrected not in family_classes:
                reasons.append("corrected_class_outside_active_family")
                force_review = True

        canonical_raw = judge.get("canonical_class")
        canonical = _norm_key(canonical_raw)
        if canonical:
            if canonical_classes and canonical not in canonical_classes:
                reasons.append("canonical_class_not_canonical")
                force_review = True
            elif verdict == "confirm" and family_classes and canonical not in family_classes:
                reasons.append("canonical_class_outside_active_family")
                force_review = True

        subtype = _norm_key(judge.get("subtype"))
        allowed_subtypes = _allowed_subtypes(packet)
        if subtype and subtype not in {"none", "null", "other_uncertain"}:
            if allowed_subtypes and subtype not in allowed_subtypes:
                reasons.append("subtype_not_allowed")
                force_review = True

        impostor = _norm_key(judge.get("impostor_hypothesis"))
        allowed_impostors = _allowed_impostors(packet)
        if impostor and impostor not in {"none", "null"}:
            if allowed_impostors and impostor not in allowed_impostors:
                reasons.append("impostor_hypothesis_not_allowed")
                force_review = True

        deduction = _as_float(judge.get("deduction_points_suggested"))
        if deduction is not None and deduction not in _allowed_deductions(packet):
            reasons.append("deduction_points_not_allowed")
            force_review = True

        visual_evidence = _norm(judge.get("visual_evidence"))
        reason_text = _norm(judge.get("reason"))
        combined_text = _visual_text(judge)
        if verdict == "confirm":
            if visual_evidence in NO_EVIDENCE_VALUES and reason_text in NO_EVIDENCE_VALUES:
                reasons.append("confirmed_without_visual_evidence")
                force_review = True
            elif not _text_has_any(combined_text, PHYSICAL_EVIDENCE_WORDS):
                reasons.append("confirmed_without_physical_cue")
                force_review = True

        if verdict == "reject":
            review_reasons = judge.get("review_reasons")
            has_review_reasons = isinstance(review_reasons, list) and bool(review_reasons)
            if (
                reason_text in NO_EVIDENCE_VALUES
                and impostor in {"", "none", "null"}
                and not has_review_reasons
            ):
                reasons.append("rejected_without_reason")
                force_review = True

        source = _norm_key(detection.get("source") or packet.detector_source)
        is_proposal_only = bool(detection.get("proposal_only"))
        is_dino = "dino" in source or any("dino" in _norm_key(s) for s in packet.consensus_sources)
        proposal_class = _norm_key(
            judge.get("corrected_class") or judge.get("canonical_class") or packet.candidate_class
        )
        if (
            verdict == "confirm"
            and is_proposal_only
            and is_dino
            and proposal_class not in canonical_classes
        ):
            reasons.append("proposal_only_dino_without_canonical_class")
            force_review = True

        severity_label = _norm_key(judge.get("severity_label"))
        severity_score = _as_float(judge.get("severity_score_1_to_10"))
        major_or_severe = severity_label in {"major", "severe"} or (
            severity_score is not None and severity_score >= 7.0
        )
        if verdict == "confirm" and major_or_severe:
            if not _text_has_any(combined_text, PHYSICAL_EVIDENCE_WORDS):
                reasons.append("major_severity_without_matching_cues")
                force_review = True

        candidate_class = _norm_key(packet.candidate_class)
        effective_class = canonical or corrected or candidate_class
        if verdict == "confirm" and effective_class == "color_fading":
            if not packet.clean_reference_evidence:
                reasons.append("color_fading_without_clean_reference")
                force_review = True

        if verdict == "confirm" and effective_class in {"stain", "water_damage", "foxing"}:
            if _text_has_any(combined_text, AMBIGUOUS_TEXTURE_WORDS) and not _text_has_any(
                combined_text,
                {"tide", "ring", "irregular", "rippling", "cockling", "oxidation", "mold"},
            ):
                reasons.append("stain_water_foxing_ambiguous_texture")
                force_reject = True

        if verdict == "confirm" and effective_class == "surface_wear":
            lighting_only = _text_has_any(combined_text, {"glare", "lighting", "reflection"})
            physical_surface = _text_has_any(
                combined_text,
                {"abrasion", "rub", "scuff", "scratch", "wear", "paper"},
            )
            if lighting_only and not physical_surface:
                reasons.append("surface_wear_lighting_only")
                force_reject = True

        severity: CritiqueSeverity
        if force_reject:
            severity = "reject"
        elif force_review:
            severity = "review"
        elif reasons:
            severity = "warn"
        else:
            severity = "pass"

        return JudgeCritiqueResult(
            passed=not force_review and not force_reject and not reasons,
            severity=severity,
            reasons=reasons,
            normalized_verdict=dict(judge),
            force_review=force_review and not force_reject,
            force_reject=force_reject,
        )
