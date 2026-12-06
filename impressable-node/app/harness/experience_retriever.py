"""Deterministic retrieval over judge experience memory records."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.harness.schemas.judge_packet import JudgePacketExample
from app.services.experience_memory import (
    ExperienceMemoryPolicy,
    ExperienceMemoryStore,
    JudgeExperienceRecord,
)


SUCCESS_ACTIONS = {"accepted", "added"}
CAUTION_ACTIONS = {"rejected", "deleted"}
CORRECTION_ACTIONS = {"moved", "resized", "relabeled"}
FALSE_POSITIVE_TERMS = {
    "false positive",
    "no defect",
    "not a defect",
    "not damage",
    "non damage",
    "non-damage",
    "printed",
    "print artifact",
    "printed art",
    "cover art",
    "halftone",
    "scanner",
    "scan artifact",
    "glare",
    "shadow",
    "edge shadow",
    "crop boundary",
    "page edge",
    "book edge",
    "normal surface",
    "normal cover",
}
DUPLICATE_TERMS = {
    "duplicate",
    "overlap",
    "overlapping",
    "double box",
    "double-box",
    "already covered",
    "covered by",
    "same defect",
    "same damage",
    "merged",
    "merge",
    "suppressed",
}
CLASS_TO_FAMILY_BUCKET = {
    "spine_stress": "spine_defects",
    "spine_issue": "spine_defects",
    "corner_wear": "corner_edge_wear",
    "crease_bend": "crease_fold_defects",
    "tear_chip": "tear_chip_loss",
    "missing_piece": "tear_chip_loss",
    "stain": "stain_discoloration",
    "water_damage": "stain_discoloration",
    "foxing": "foxing_aging",
    "surface_wear": "surface_wear",
    "writing_marking": "writing_markings",
    "tape": "tape_restoration",
    "staple_detached": "tape_restoration",
    "staple_issue": "tape_restoration",
    "color_fading": "color_printing_defects",
    "detached_cover": "generic",
}


def family_bucket_for_memory_value(value: Any) -> str:
    """Return the canonical retrieval family bucket for a class or bucket key."""
    key = _key(value)
    return CLASS_TO_FAMILY_BUCKET.get(key, key or "generic")


def memory_buckets_for_baseline_verdict(verdict: Any) -> set[str]:
    """Select example buckets based on the authoritative baseline verdict."""

    key = _key(verdict)
    if key == "confirm":
        return {"caution", "correction"}
    if key in {"reject", "uncertain", "abstain"}:
        return {"success", "correction"}
    return {"success", "caution", "correction"}


@dataclass
class RetrievedJudgeExperience:
    success_examples: list[JudgePacketExample] = field(default_factory=list)
    caution_examples: list[JudgePacketExample] = field(default_factory=list)
    correction_examples: list[JudgePacketExample] = field(default_factory=list)

    def has_examples(self) -> bool:
        return bool(
            self.success_examples
            or self.caution_examples
            or self.correction_examples
        )

    def counts(self) -> dict[str, int]:
        return {
            "success": len(self.success_examples),
            "caution": len(self.caution_examples),
            "correction": len(self.correction_examples),
        }


class ExperienceMemoryRetriever:
    """Small metadata retriever for packet examples.

    MVP retrieval is deterministic and intentionally simple: family/class/action
    matches with split and current-job exclusion. Embedding similarity can be
    layered in later without changing the packet contract.
    """

    def __init__(
        self,
        store: ExperienceMemoryStore,
        policy: ExperienceMemoryPolicy,
    ) -> None:
        self.store = store
        self.policy = policy

    @classmethod
    def from_policy(cls, policy: ExperienceMemoryPolicy) -> "ExperienceMemoryRetriever":
        return cls(ExperienceMemoryStore(policy.store_path), policy)

    def retrieve(
        self,
        *,
        family_id: str,
        candidate_class: str,
        job_id: str | None = None,
        allowed_buckets: set[str] | None = None,
    ) -> RetrievedJudgeExperience:
        if not self.policy.retrieval_enabled:
            return RetrievedJudgeExperience()

        scored: list[tuple[str, float, JudgeExperienceRecord]] = []
        for record in self.store.iter_records():
            if not record.eligible_for_retrieval:
                continue
            if job_id and record.job_id == job_id:
                continue
            if not self.policy.retrieval_allowed_for_split(record.split_guard):
                continue
            bucket = _bucket(record)
            if bucket is None:
                continue
            if allowed_buckets is not None and bucket not in allowed_buckets:
                continue
            score = _relevance(record, family_id=family_id, candidate_class=candidate_class)
            if score < self.policy.min_relevance:
                continue
            scored.append((bucket, score, record))

        scored.sort(
            key=lambda item: (
                item[0],
                -item[1],
                item[2].created_at.isoformat(),
                item[2].record_id,
            )
        )

        out = RetrievedJudgeExperience()
        for bucket, score, record in scored:
            target = _target_list(out, bucket)
            if len(target) >= _cap(self.policy, bucket):
                continue
            target.append(_example(record, score))
        return out


def _bucket(record: JudgeExperienceRecord) -> str | None:
    outcome_kind = _effective_outcome_kind(record)
    if outcome_kind in {"visual_positive", "manual_addition"}:
        return "success"
    if outcome_kind == "visual_false_positive":
        return "caution"
    if outcome_kind in {"class_correction", "localization_correction"}:
        return "correction"
    return None


def _target_list(out: RetrievedJudgeExperience, bucket: str) -> list[JudgePacketExample]:
    if bucket == "success":
        return out.success_examples
    if bucket == "caution":
        return out.caution_examples
    return out.correction_examples


def _cap(policy: ExperienceMemoryPolicy, bucket: str) -> int:
    if bucket == "success":
        return max(0, policy.topk_success)
    if bucket == "caution":
        return max(0, policy.topk_caution)
    return max(0, policy.topk_correction)


def _relevance(
    record: JudgeExperienceRecord,
    *,
    family_id: str,
    candidate_class: str,
) -> float:
    score = 0.0
    query_family = _key(family_id)
    query_class = _key(candidate_class)
    record_family = _key(record.family_id)
    original_class = _key(record.original_class)
    final_class = _key(record.final_class)
    query_family_aliases = _aliases(query_family)
    query_class_aliases = _aliases(query_class)
    record_family_aliases = _aliases(record_family)
    original_aliases = _aliases(original_class)
    final_aliases = _aliases(final_class)

    if record_family_aliases & query_family_aliases:
        score += 0.45
    exact_class_match = bool(query_class and query_class in {original_class, final_class, record_family})
    if exact_class_match:
        score += 0.35
    elif query_class_aliases & (original_aliases | final_aliases | record_family_aliases):
        score += 0.12
    if final_class and original_class and final_class != original_class:
        score += 0.05
    if record.vlm_impostor_hypothesis:
        score += 0.05
    if record.human_reason or record.vlm_reason:
        score += 0.05
    return min(score, 1.0)


def _key(value: Any) -> str:
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


def _aliases(value: str) -> set[str]:
    if not value:
        return set()
    aliases = {value}
    bucket = CLASS_TO_FAMILY_BUCKET.get(value)
    if bucket:
        aliases.add(bucket)
    return aliases


def _example(record: JudgeExperienceRecord, relevance: float) -> JudgePacketExample:
    outcome_kind = _effective_outcome_kind(record)
    return JudgePacketExample(
        record_id=record.record_id,
        family_id=record.family_id,
        candidate_class=record.original_class,
        final_class=record.final_class,
        human_action=record.human_action,
        outcome_kind=outcome_kind,
        retrieval_tags=record.retrieval_tags or ([outcome_kind] if outcome_kind != "unknown" else []),
        outcome_summary=_outcome_summary(record),
        evidence_summary=record.vlm_visual_evidence or record.vlm_reason,
        correction_summary=_correction_summary(record),
        source=record.source,
        policy_version=record.memory_policy_version,
        relevance=round(relevance, 4),
    )


def _effective_outcome_kind(record: JudgeExperienceRecord) -> str:
    outcome_kind = _key(getattr(record, "outcome_kind", None))
    if outcome_kind and outcome_kind != "unknown":
        return outcome_kind

    if record.human_action in SUCCESS_ACTIONS:
        return "manual_addition" if record.human_action == "added" else "visual_positive"
    if record.human_action == "relabeled":
        return "class_correction"
    if record.human_action in {"moved", "resized"}:
        return "localization_correction"
    if record.human_action in CAUTION_ACTIONS:
        text = _semantic_text(
            record.human_reason,
            record.vlm_reason,
            record.vlm_impostor_hypothesis,
            record.family_id,
            record.original_class,
            record.final_class,
        )
        if _contains_any(text, DUPLICATE_TERMS):
            return "duplicate_or_overlap"
        if _contains_any(text, FALSE_POSITIVE_TERMS) or record.vlm_impostor_hypothesis:
            return "visual_false_positive"
        if record.human_action == "rejected":
            return "visual_false_positive"
        return "ambiguous_removed"
    return "unknown"


def _semantic_text(*values: Any) -> str:
    return " ".join(_key(value).replace("_", " ") for value in values if _key(value))


def _contains_any(text: str, terms: set[str]) -> bool:
    return any(term in text for term in terms)


def _outcome_summary(record: JudgeExperienceRecord) -> str:
    if record.human_reason:
        return record.human_reason[:240]
    if record.human_action == "accepted":
        return f"Human accepted {record.final_class or record.family_id}."
    if record.human_action in {"rejected", "deleted"}:
        return f"Human rejected/deleted {record.original_class or record.family_id}."
    if record.human_action == "relabeled":
        return f"Human relabeled {record.original_class} to {record.final_class}."
    if record.human_action in {"moved", "resized"}:
        return "Human corrected localization."
    return f"Human action: {record.human_action}."


def _correction_summary(record: JudgeExperienceRecord) -> str | None:
    parts: list[str] = []
    if record.original_class and record.final_class and record.original_class != record.final_class:
        parts.append(f"class {record.original_class}->{record.final_class}")
    if record.bbox_edit_delta:
        delta = record.bbox_edit_delta
        parts.append(
            "bbox "
            f"dx={delta.get('dx', 0):.1f},dy={delta.get('dy', 0):.1f},"
            f"dw={delta.get('dw', 0):.1f},dh={delta.get('dh', 0):.1f}"
        )
    return "; ".join(parts) or None
