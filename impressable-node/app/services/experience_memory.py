"""Append-only judge experience memory for human audit outcomes.

This service is intentionally storage-simple for the first production slice:
records are versioned Pydantic objects appended to JSONL. Audit ingestion can
write records safely without changing grading behavior, and replay/backfill
scripts can build the same record format from frozen golden exports.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.models.audit import AuditEventCreate

MEMORY_SCHEMA_VERSION = "judge_experience.v1"
DEFAULT_MEMORY_POLICY_VERSION = "experience_memory.v1"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STORE_PATH = PROJECT_ROOT / "data" / "experience_memory" / "judge_experiences.jsonl"
EXCLUDED_RETRIEVAL_SPLITS = {"val", "test", "holdout"}
SAVE_BOOK_AUTO_ACCEPT_REASON = "Save Book accepts remaining visible defect entries"


HumanAction = Literal[
    "accepted",
    "rejected",
    "deleted",
    "added",
    "moved",
    "resized",
    "relabeled",
    "review_deferred",
    "note_edited",
    "unknown",
]

MemoryOutcomeKind = Literal[
    "visual_positive",
    "visual_false_positive",
    "duplicate_or_overlap",
    "manual_addition",
    "localization_correction",
    "class_correction",
    "ambiguous_removed",
    "review_deferred",
    "unknown",
]


class ExperienceMemoryPolicy(BaseModel):
    """Runtime policy for recording and retrieving judge experiences."""

    policy_version: str = DEFAULT_MEMORY_POLICY_VERSION
    recording_enabled: bool = False
    retrieval_enabled: bool = False
    shadow_judge_enabled: bool = False
    store_path: Path = DEFAULT_STORE_PATH
    topk_success: int = 2
    topk_caution: int = 3
    topk_correction: int = 2
    min_relevance: float = 0.72
    excluded_retrieval_splits: set[str] = Field(
        default_factory=lambda: set(EXCLUDED_RETRIEVAL_SPLITS)
    )

    @classmethod
    def from_env(cls) -> "ExperienceMemoryPolicy":
        return cls(
            policy_version=_env_text(
                "PREMIUM_MEMORY_POLICY_VERSION",
                DEFAULT_MEMORY_POLICY_VERSION,
            ),
            recording_enabled=_env_bool(
                "PREMIUM_EXPERIENCE_MEMORY_RECORDING_ENABLED",
                False,
            ),
            retrieval_enabled=_env_bool(
                "PREMIUM_EXPERIENCE_MEMORY_ENABLED",
                False,
            ),
            shadow_judge_enabled=_env_bool(
                "PREMIUM_EXPERIENCE_MEMORY_SHADOW_JUDGE_ENABLED",
                False,
            ),
            store_path=Path(
                _env_text(
                    "PREMIUM_EXPERIENCE_MEMORY_STORE_PATH",
                    str(DEFAULT_STORE_PATH),
                )
            ),
            topk_success=_env_int("PREMIUM_EXPERIENCE_MEMORY_RETRIEVAL_TOPK_SUCCESS", 2),
            topk_caution=_env_int("PREMIUM_EXPERIENCE_MEMORY_RETRIEVAL_TOPK_CAUTION", 3),
            topk_correction=_env_int("PREMIUM_EXPERIENCE_MEMORY_RETRIEVAL_TOPK_CORRECTION", 2),
            min_relevance=_env_float("PREMIUM_EXPERIENCE_MEMORY_MIN_RELEVANCE", 0.72),
        )

    def retrieval_allowed_for_split(self, split_guard: str) -> bool:
        return split_guard.strip().lower() not in self.excluded_retrieval_splits


class JudgeExperienceRecord(BaseModel):
    """One append-only audited outcome for future judge retrieval/replay."""

    schema_version: str = MEMORY_SCHEMA_VERSION
    record_id: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source: Literal["human_audit", "replay", "golden_fixture"] = "human_audit"

    source_event_id: str | None = None
    source_client_event_id: str | None = None
    source_server_event_id: str | None = None

    job_id: str
    image_id: str
    image_uri: str | None = None
    clean_reference_image_uri: str | None = None
    view: str
    candidate_id: str
    family_id: str
    original_class: str | None = None
    final_class: str | None = None
    original_bbox_xywh: list[float] | None = None
    final_bbox_xywh: list[float] | None = None
    bbox_edit_delta: dict[str, float] | None = None

    vlm_verdict: str | None = None
    vlm_reason: str | None = None
    vlm_visual_evidence: str | None = None
    vlm_impostor_hypothesis: str | None = None
    vlm_confidence: float | None = None

    human_action: HumanAction = "unknown"
    human_reason: str | None = None
    outcome_kind: MemoryOutcomeKind = "unknown"
    retrieval_tags: list[str] = Field(default_factory=list)

    detector_source: str = "unknown"
    detector_confidence: float | None = None
    consensus_sources: list[str] = Field(default_factory=list)
    dino_reference_evidence: dict[str, Any] | None = None
    clean_reference_evidence: dict[str, Any] | None = None
    crop_embedding_ref: str | None = None
    crop_hash: str | None = None
    image_hash: str | None = None

    family_card_version: str = "unknown"
    prompt_policy_version: str = "unknown"
    model_version: str = "unknown"
    harness_version: str = "unknown"
    memory_policy_version: str = DEFAULT_MEMORY_POLICY_VERSION

    split_guard: Literal["train", "val", "test", "holdout", "unknown"] = "unknown"
    eligible_for_retrieval: bool = False
    eligible_for_training_export: bool = False
    human_verified: bool = True


class ExperienceMemoryStore:
    """Append-only JSONL storage for judge experience records."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else DEFAULT_STORE_PATH

    def append(self, record: JudgeExperienceRecord) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(record.model_dump_json() + "\n")

    def append_if_new(self, record: JudgeExperienceRecord) -> bool:
        if record.record_id in self.record_ids():
            return False
        self.append(record)
        return True

    def record_ids(self) -> set[str]:
        if not self.path.exists():
            return set()
        ids: set[str] = set()
        for record in self.iter_records():
            ids.add(record.record_id)
        return ids

    def iter_records(
        self,
        *,
        include_save_book_auto_accept: bool = False,
    ) -> Iterable[JudgeExperienceRecord]:
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as handle:
            for line_no, line in enumerate(handle, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    record = JudgeExperienceRecord.model_validate_json(line)
                except Exception as exc:  # noqa: BLE001
                    raise ValueError(f"Invalid experience record at {self.path}:{line_no}") from exc
                if (
                    not include_save_book_auto_accept
                    and _is_save_book_auto_accept_record(record)
                ):
                    continue
                yield record


def record_audit_event_memory(
    event: AuditEventCreate,
    *,
    storage_event_type: str | None = None,
    server_event_id: str | None = None,
    policy: ExperienceMemoryPolicy | None = None,
    store: ExperienceMemoryStore | None = None,
) -> JudgeExperienceRecord | None:
    """Write a memory record for one durable audit event when policy allows it."""

    policy = policy or ExperienceMemoryPolicy.from_env()
    if not policy.recording_enabled:
        return None
    record = experience_record_from_audit_event(
        event,
        storage_event_type=storage_event_type,
        server_event_id=server_event_id,
        policy=policy,
    )
    if record is None:
        return None
    (store or ExperienceMemoryStore(policy.store_path)).append_if_new(record)
    return record


def experience_record_from_audit_event(
    event: AuditEventCreate,
    *,
    storage_event_type: str | None = None,
    server_event_id: str | None = None,
    policy: ExperienceMemoryPolicy | None = None,
) -> JudgeExperienceRecord | None:
    if not event.proposal_id:
        return None

    policy = policy or ExperienceMemoryPolicy.from_env()
    event_type = storage_event_type or event.event_type.value
    human_verified = not (
        event_type == "proposal_accepted"
        and _text(event.reason) == SAVE_BOOK_AUTO_ACCEPT_REASON
    )
    before = event.before
    after = event.after
    action = _human_action(event_type, before=before, after=after)
    if action == "unknown":
        return None

    original_class = _state_family(before)
    final_class = None if after and after.proposal_exists is False else _state_family(after)
    family_id = final_class or original_class or "unknown"
    original_bbox = _state_bbox(before)
    final_bbox = None if after and after.proposal_exists is False else _state_bbox(after)
    source_models = event.source_models
    split_guard = _split_guard(event.rl_group_id)
    after_reviewer_note = _state_reviewer_note(after)
    before_reviewer_note = _state_reviewer_note(before)
    if "SEVERITY_SESSION_V1" in (after_reviewer_note or before_reviewer_note or ""):
        human_reason = after_reviewer_note or before_reviewer_note
    else:
        human_reason = event.reason or after_reviewer_note or before_reviewer_note
    vlm_reason = _state_vlm_notes(after) or _state_vlm_notes(before)
    outcome_kind, retrieval_tags = _outcome_semantics(
        action=action,
        family_id=family_id,
        original_class=original_class,
        final_class=final_class,
        human_reason=human_reason,
        vlm_reason=vlm_reason,
        targets=set(),
        event_type=event_type,
    )
    eligible = (
        human_verified
        and
        policy.retrieval_allowed_for_split(split_guard)
        and not (
            after is not None
            and getattr(after.duplicate_resolution, "value", after.duplicate_resolution)
            == "needs_canonical"
        )
        and action in {"accepted", "rejected", "deleted", "added", "moved", "resized", "relabeled"}
        and family_id != "unknown"
    )

    return JudgeExperienceRecord(
        record_id=_record_id(
            "audit_event",
            event.event_id,
            event.client_event_id,
            event.audit_session_id,
            event.proposal_id,
            event_type,
        ),
        created_at=event.created_at_server or datetime.now(timezone.utc),
        source="human_audit",
        source_event_id=event.event_id,
        source_client_event_id=event.client_event_id,
        source_server_event_id=server_event_id,
        job_id=event.audit_session_id,
        image_id=event.audit_session_id,
        image_uri=None,
        clean_reference_image_uri=None,
        view=event.view.value,
        candidate_id=event.proposal_id,
        family_id=family_id,
        original_class=original_class,
        final_class=final_class,
        original_bbox_xywh=original_bbox,
        final_bbox_xywh=final_bbox,
        bbox_edit_delta=_bbox_delta(original_bbox, final_bbox),
        vlm_reason=vlm_reason,
        human_action=action,
        human_reason=human_reason,
        outcome_kind=outcome_kind,
        retrieval_tags=retrieval_tags,
        detector_source=source_models.detector or "unknown",
        consensus_sources=_consensus_sources_from_models(source_models.model_dump(mode="json")),
        dino_reference_evidence=None,
        clean_reference_evidence=None,
        family_card_version="unknown",
        prompt_policy_version="unknown",
        model_version=source_models.vlm or "unknown",
        harness_version=source_models.policy_version or source_models.pipeline or "unknown",
        memory_policy_version=policy.policy_version,
        split_guard=split_guard,
        eligible_for_retrieval=eligible,
        eligible_for_training_export=eligible,
        human_verified=human_verified,
    )


def experience_records_from_audit_export(
    payload: Mapping[str, Any],
    *,
    policy: ExperienceMemoryPolicy | None = None,
) -> list[JudgeExperienceRecord]:
    policy = policy or ExperienceMemoryPolicy.from_env()
    records: list[JudgeExperienceRecord] = []
    for row in payload.get("candidates") or []:
        if not isinstance(row, Mapping):
            continue
        record = experience_record_from_export_candidate(row, policy=policy)
        if record is not None:
            records.append(record)
    return records


def experience_record_from_export_candidate(
    row: Mapping[str, Any],
    *,
    policy: ExperienceMemoryPolicy | None = None,
) -> JudgeExperienceRecord | None:
    policy = policy or ExperienceMemoryPolicy.from_env()
    candidate_id = _text(row.get("candidate_id"))
    if not candidate_id:
        return None

    original = row.get("original") if isinstance(row.get("original"), Mapping) else {}
    final = row.get("final") if isinstance(row.get("final"), Mapping) else {}
    targets = {_text(target) for target in (row.get("training_targets") or []) if _text(target)}
    action = _human_action_from_targets(targets, original=original, final=final)
    if action == "unknown":
        return None

    original_class = _text(original.get("family")) or None
    final_class = None if final.get("proposal_exists") is False else (_text(final.get("family")) or None)
    family_id = final_class or original_class or "unknown"
    split_guard = _split_guard(row.get("split_guard") or row.get("split"))
    source_models = row.get("source_models") if isinstance(row.get("source_models"), Mapping) else {}
    original_bbox = _bbox(original.get("bbox"))
    final_bbox = None if final.get("proposal_exists") is False else _bbox(final.get("bbox"))
    human_reason = _text(final.get("reviewer_note")) or _text(original.get("reviewer_note")) or None
    vlm_reason = _text(final.get("vlm_notes")) or _text(original.get("vlm_notes")) or None
    vlm_impostor = _vlm_value(original, final, "impostor_hypothesis")
    outcome_kind, retrieval_tags = _outcome_semantics(
        action=action,
        family_id=family_id,
        original_class=original_class,
        final_class=final_class,
        human_reason=human_reason,
        vlm_reason=vlm_reason,
        targets=targets,
        event_type=None,
        vlm_impostor_hypothesis=_text(vlm_impostor) or None,
    )
    eligible = (
        bool(row.get("training_export_eligible", row.get("human_verified", True)))
        and
        policy.retrieval_allowed_for_split(split_guard)
        and "duplicate_unresolved" not in targets
        and action in {"accepted", "rejected", "deleted", "added", "moved", "resized", "relabeled"}
        and family_id != "unknown"
    )

    return JudgeExperienceRecord(
        record_id=_record_id("audit_export", candidate_id, row.get("exported_at"), action),
        created_at=_datetime_or_now(row.get("exported_at")),
        source="golden_fixture",
        source_event_id=",".join(str(event_id) for event_id in (row.get("event_ids") or [])) or None,
        job_id=_text(row.get("book_key")) or _text(row.get("audit_session_id")) or "unknown",
        image_id=_text(row.get("audit_session_id")) or _text(row.get("book_key")) or "unknown",
        image_uri=_text(row.get("image_uri") or row.get("imageUrl")) or None,
        clean_reference_image_uri=_text(
            row.get("clean_reference_image_uri") or row.get("cleanReferenceImageUri")
        )
        or None,
        view=_text(row.get("view")) or "unknown",
        candidate_id=candidate_id,
        family_id=family_id,
        original_class=original_class,
        final_class=final_class,
        original_bbox_xywh=original_bbox,
        final_bbox_xywh=final_bbox,
        bbox_edit_delta=_bbox_delta(original_bbox, final_bbox),
        vlm_verdict=_vlm_value(original, final, "verdict"),
        vlm_reason=vlm_reason,
        vlm_visual_evidence=_vlm_value(original, final, "visual_evidence"),
        vlm_impostor_hypothesis=vlm_impostor,
        vlm_confidence=_float_or_none(_vlm_value(original, final, "confidence")),
        human_action=action,
        human_reason=human_reason,
        outcome_kind=outcome_kind,
        retrieval_tags=retrieval_tags,
        detector_source=_text((original.get("evidence") or {}).get("source")) or _text(source_models.get("detector")) or "unknown",
        detector_confidence=_float_or_none((original.get("evidence") or {}).get("detector_confidence")),
        consensus_sources=_consensus_sources_from_export(original, source_models),
        dino_reference_evidence=_dict_or_none(original.get("dino") or final.get("dino")),
        clean_reference_evidence=None,
        family_card_version="unknown",
        prompt_policy_version="unknown",
        model_version=_text(source_models.get("vlm")) or "unknown",
        harness_version=_text(source_models.get("policy_version")) or _text(row.get("pipeline_version")) or "unknown",
        memory_policy_version=policy.policy_version,
        split_guard=split_guard,
        eligible_for_retrieval=eligible,
        eligible_for_training_export=eligible,
        human_verified=bool(row.get("human_verified", True)),
    )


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


def _outcome_semantics(
    *,
    action: HumanAction,
    family_id: str,
    original_class: str | None,
    final_class: str | None,
    human_reason: str | None,
    vlm_reason: str | None,
    targets: set[str],
    event_type: str | None,
    vlm_impostor_hypothesis: str | None = None,
) -> tuple[MemoryOutcomeKind, list[str]]:
    """Classify the human outcome so retrieval does not overlearn deletes."""

    tags: set[str] = set()
    text = _semantic_text(
        human_reason,
        vlm_reason,
        vlm_impostor_hypothesis,
        *targets,
        event_type,
        family_id,
        original_class,
        final_class,
    )
    if _contains_any(text, DUPLICATE_TERMS):
        tags.add("duplicate_or_overlap")
        return "duplicate_or_overlap", sorted(tags)

    if action == "accepted":
        tags.add("accepted_positive")
        return "visual_positive", sorted(tags)
    if action == "added":
        tags.add("manual_positive")
        return "manual_addition", sorted(tags)
    if action == "relabeled":
        tags.add("class_correction")
        return "class_correction", sorted(tags)
    if action in {"moved", "resized"}:
        tags.add("localization_correction")
        return "localization_correction", sorted(tags)
    if action == "review_deferred":
        tags.add("review_deferred")
        return "review_deferred", sorted(tags)
    if action in {"rejected", "deleted"}:
        if _contains_any(text, FALSE_POSITIVE_TERMS) or vlm_impostor_hypothesis:
            tags.add("visual_false_positive")
            return "visual_false_positive", sorted(tags)
        if action == "rejected":
            tags.add("rejected_negative")
            return "visual_false_positive", sorted(tags)
        tags.add("ambiguous_removed")
        return "ambiguous_removed", sorted(tags)
    return "unknown", []


def _semantic_text(*values: Any) -> str:
    return " ".join(_text(value).lower().replace("_", " ") for value in values if _text(value))


def _contains_any(text: str, terms: set[str]) -> bool:
    return any(term in text for term in terms)


def _env_text(name: str, default: str) -> str:
    value = os.getenv(name)
    return value.strip() if value and value.strip() else default


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _record_id(*parts: Any) -> str:
    material = json.dumps([str(part) for part in parts], separators=(",", ":"))
    return "judgexp_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]


def _text(value: Any) -> str:
    return str(value or "").strip()


def _is_save_book_auto_accept_record(record: JudgeExperienceRecord) -> bool:
    return (
        record.human_action == "accepted"
        and _text(record.human_reason) == SAVE_BOOK_AUTO_ACCEPT_REASON
    )


def _state_family(state: Any) -> str | None:
    value = getattr(state, "family", None)
    return _text(value) or None


def _state_bbox(state: Any) -> list[float] | None:
    return _bbox(getattr(state, "bbox", None))


def _state_vlm_notes(state: Any) -> str | None:
    return _text(getattr(state, "vlm_notes", None)) or None


def _state_reviewer_note(state: Any) -> str | None:
    return _text(getattr(state, "reviewer_note", None)) or None


def _bbox(value: Any) -> list[float] | None:
    if not isinstance(value, list) or len(value) < 4:
        return None
    try:
        return [float(item) for item in value[:4]]
    except (TypeError, ValueError):
        return None


def _bbox_delta(
    before: list[float] | None,
    after: list[float] | None,
) -> dict[str, float] | None:
    if before is None or after is None or len(before) != 4 or len(after) != 4:
        return None
    return {
        "dx": round(after[0] - before[0], 4),
        "dy": round(after[1] - before[1], 4),
        "dw": round(after[2] - before[2], 4),
        "dh": round(after[3] - before[3], 4),
    }


def _human_action(event_type: str, *, before: Any, after: Any) -> HumanAction:
    if event_type == "proposal_accepted":
        return "accepted"
    if event_type == "proposal_rejected":
        return "rejected"
    if event_type == "box_deleted" or (after and after.proposal_exists is False):
        return "deleted"
    if event_type == "box_added":
        return "added"
    if event_type == "family_changed":
        return "relabeled"
    if event_type == "bbox_moved":
        return "moved"
    if event_type == "bbox_resized":
        return "resized"
    if event_type == "proposal_marked_review":
        return "review_deferred"
    if event_type in {"vlm_notes_edited", "qa_note_edited"}:
        return "note_edited"
    if before and after and before.family != after.family:
        return "relabeled"
    if before and after and before.bbox != after.bbox:
        return "resized"
    return "unknown"


def _human_action_from_targets(
    targets: set[str],
    *,
    original: Mapping[str, Any],
    final: Mapping[str, Any],
) -> HumanAction:
    if "deleted_negative" in targets:
        return "deleted"
    if "rejected_negative" in targets:
        return "rejected"
    if "rejected_duplicate" in targets or "duplicate_unresolved" in targets:
        return "rejected"
    if "manual_positive" in targets:
        return "added"
    if "classification_correction" in targets:
        return "relabeled"
    if "localization_correction" in targets:
        return "resized"
    status = _text(final.get("status"))
    if status == "accepted":
        return "accepted"
    if status == "rejected":
        return "rejected"
    if status == "needs_review":
        return "review_deferred"
    if original.get("family") != final.get("family"):
        return "relabeled"
    if original.get("bbox") != final.get("bbox"):
        return "resized"
    return "unknown"


def _split_guard(value: Any) -> Literal["train", "val", "test", "holdout", "unknown"]:
    text = _text(value).lower()
    for split in ("holdout", "test", "val", "train"):
        if split in text:
            return split  # type: ignore[return-value]
    return "unknown"


def _datetime_or_now(value: Any) -> datetime:
    text = _text(value)
    if text:
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _dict_or_none(value: Any) -> dict[str, Any] | None:
    return dict(value) if isinstance(value, Mapping) and value else None


def _vlm_value(
    original: Mapping[str, Any],
    final: Mapping[str, Any],
    key: str,
) -> Any:
    for state in (final, original):
        vlm = state.get("vlm")
        if isinstance(vlm, Mapping) and key in vlm:
            return vlm.get(key)
    return None


def _consensus_sources_from_models(source_models: Mapping[str, Any]) -> list[str]:
    values = [
        _text(source_models.get("detector")),
        _text(source_models.get("dino")),
        _text(source_models.get("vlm")),
    ]
    return sorted({value for value in values if value and value != "none"})


def _consensus_sources_from_export(
    original: Mapping[str, Any],
    source_models: Mapping[str, Any],
) -> list[str]:
    evidence = original.get("evidence") if isinstance(original.get("evidence"), Mapping) else {}
    proposal_sources = evidence.get("proposal_sources") or []
    values = [str(value) for value in proposal_sources if _text(value)]
    values.extend(_consensus_sources_from_models(source_models))
    return sorted({value for value in values if value})
