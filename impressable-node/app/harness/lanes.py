from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set

from PIL import Image, ImageDraw


CANDIDATE_PROGRESS_CALLBACK: ContextVar[Optional[Callable[[Dict[str, Any]], None]]] = (
    ContextVar("candidate_progress_callback", default=None)
)
CANDIDATE_PROGRESS_PATH: ContextVar[Optional[Path]] = ContextVar(
    "candidate_progress_path", default=None
)

from app.core.config import settings as app_settings
from app.core import judge_policy
from app.harness.cancellation import as_call_failure
from app.harness.agents import (
    LMSTUDIO_JUDGE_JSON_SCHEMA,
    OpenRouterEvaluationTerminalError,
    VlmDescribeAgent,
    YOLO_CLASS_NAMES,
    _codex_cli_call,
    DESCRIBE_FEATURE_FAMILIES,
    _describe_location,
    describe_result_from_features,
    _lmstudio_call,
    _ollama_call,
    _openrouter_call,
    _parse_json,
    _pil_to_b64,
    openrouter_evaluation_enabled,
)
from app.harness import jev
from app.harness.crop_service import CropArtifact, CropService
from app.harness.usage_context import OpenRouterJobBudgetExceeded
from app.harness.experience_retriever import (
    ExperienceMemoryRetriever,
    RetrievedJudgeExperience,
    memory_buckets_for_baseline_verdict,
)
from app.harness.family_judge_harness import packet_telemetry, render_judge_prompt
from app.harness.family_pruning import (
    COLOR_FADING_REVIEW_POLICY_VERSION,
    COLOR_FADING_REVIEW_REASON,
    PACKET_JSON_SCHEMA,
    PACKET_SCHEMA_VERSION,
    active_packet_groups,
    annotate_family_packets,
    annotate_packet_consolidation_eligibility,
    packet_max_tokens,
    packet_prompt,
    packet_call_id,
    packet_response_has_recoverable_verdicts,
    packet_semantic_repair_prompt,
    packet_split_child_id,
    packet_text_has_recoverable_verdicts,
    requires_color_fading_human_review,
    validate_packet_response,
)
from app.harness.families.rubric_loader import FileSystemRubricLoader
from app.harness.judge_critic import JudgeCritic
from app.harness.judge_packet_builder import build_judge_packet
from app.harness.pre_vlm_heuristics import (
    annotate_pre_vlm_heuristics,
    pre_vlm_prompt_note,
)
from app.harness.schemas.enums import (
    ChallengerStatus,
    DetectorStatus,
    ExistenceStatus,
    FamilyBucket,
    JobState,
    LocalizationStatus,
    ReviewStatus,
    SeverityLabel,
    SeverityState,
    TrustTier as HarnessTrustTier,
)
from app.harness.schemas.family_result import (
    ChallengeOutcome,
    DefectDetail,
    ExistenceOutcome,
    FamilyResult,
    FamilyResultAuditRefs,
    FamilyResultEvidenceRefs,
    FamilyResultJobContext,
    FamilyScope,
    Localization,
    ResultIdentity,
    SeverityOutcome,
    TrustReview,
)
from app.models.premium import ViewSlot
from app.services.auto_accept_calibration import AuditAutoAcceptCalibrator
from app.services.experience_memory import ExperienceMemoryPolicy
from app.services.proposal_stage_ledger import (
    append_stage_ledger,
    build_candidate_disposition_rows,
    diagnostics_enabled,
)
from app.services.trust_engine import TrustAssigner, TrustTier as EngineTrustTier

logger = logging.getLogger(__name__)

EMERGENCY_MAX_JUDGE_CALLS_ENV = "PREMIUM_EMERGENCY_MAX_VLM_CALLS_PER_VIEW"
MAX_JUDGE_CALLS_ENV = "PREMIUM_MAX_VLM_CALLS_PER_VIEW"
GRADE_CAP_RESERVED_JUDGE_CALLS_ENV = "PREMIUM_GRADE_CAP_RESERVED_VLM_CALLS_PER_VIEW"
QWEN_CODEX_JUDGE_FLOW_ENV = "PREMIUM_QWEN_CODEX_JUDGE_FLOW"
JUDGE_JSON_REPAIR_RETRIES_ENV = "PREMIUM_VLM_JUDGE_JSON_REPAIR_RETRIES"
JUDGE_CONFIDENCE_THRESHOLDS_ENV = "PREMIUM_VLM_JUDGE_CONF_THRESHOLDS"
JUDGE_MIN_CONFIDENCE_ENV = "PREMIUM_VLM_JUDGE_MIN_CONFIDENCE"
APPLY_BOX_EDITS_ENV = "PREMIUM_VLM_APPLY_BOX_EDITS"
BOX_EDIT_VERIFY_ENV = "PREMIUM_VLM_VERIFY_BOX_EDITS"
CODEX_EXEC_TIMEOUT_ENV = "PREMIUM_CODEX_EXEC_TIMEOUT_SEC"
CODEX_IGNORE_USER_CONFIG_ENV = "PREMIUM_CODEX_IGNORE_USER_CONFIG"
CODEX_LOCAL_PROVIDER_ENV = "PREMIUM_CODEX_LOCAL_PROVIDER"
CODEX_WORKDIR_ENV = "PREMIUM_CODEX_WORKDIR"
LMSTUDIO_BASE_URL_ENV = "PREMIUM_LMSTUDIO_BASE_URL"
LMSTUDIO_TIMEOUT_ENV = "PREMIUM_LMSTUDIO_JUDGE_TIMEOUT_SEC"
QWEN_CODEX_PRIMARY_MEMORY_ENV = "PREMIUM_QWEN_CODEX_PRIMARY_MEMORY_ENABLED"
QWEN_CODEX_COMPACT_PROMPT_ENV = "PREMIUM_QWEN_CODEX_COMPACT_PROMPT_ENABLED"
JUDGE_EXEMPLAR_CARDS_MANIFEST_ENV = "PREMIUM_JUDGE_EXEMPLAR_CARDS_MANIFEST"
JUDGE_EXEMPLAR_CARDS_PER_CLASS_ENV = "PREMIUM_JUDGE_EXEMPLAR_CARDS_PER_CLASS"
QWEN_CODEX_CREASE_REVEAL_PANEL_ENV = "PREMIUM_QWEN_CODEX_CREASE_REVEAL_PANEL"
QWEN_CODEX_SINGLE_PRIMARY_PASS_ENV = "PREMIUM_QWEN_CODEX_SINGLE_PRIMARY_PASS"
QWEN_CODEX_PARALLEL_PRIMARY_PASSES_ENV = "PREMIUM_QWEN_CODEX_PARALLEL_PRIMARY_PASSES"
QWEN_CODEX_PRIMARY_MODEL_ROUTER_ENV = "PREMIUM_QWEN_CODEX_PRIMARY_MODEL_ROUTER_ENABLED"
QWEN_CODEX_PRIMARY_MODEL_BY_CLASS_ENV = "PREMIUM_QWEN_CODEX_PRIMARY_MODEL_BY_CLASS"
QWEN_CODEX_WRITING_MARKING_REVIEW_GUARD_ENV = "PREMIUM_QWEN_CODEX_WRITING_MARKING_REVIEW_GUARD"
QWEN_CODEX_EDGE_CONSENSUS_REVIEW_RESCUE_ENV = (
    "PREMIUM_QWEN_CODEX_EDGE_CONSENSUS_REVIEW_RESCUE"
)
QWEN_CODEX_SECOND_PASS_PROVIDER_ENV = "PREMIUM_QWEN_CODEX_SECOND_PASS_PROVIDER"
QWEN_CODEX_KIMI_SECOND_PASS_POLICY_ENV = "PREMIUM_QWEN_CODEX_KIMI_SECOND_PASS_POLICY"
QWEN_CODEX_SECOND_PASS_MODEL_ENV = "PREMIUM_QWEN_CODEX_SECOND_PASS_MODEL"
QWEN_CODEX_SECOND_PASS_BACKEND_ENV = "PREMIUM_QWEN_CODEX_SECOND_PASS_BACKEND"
QWEN_CODEX_SECOND_PASS_LOCAL_PROVIDER_ENV = "PREMIUM_QWEN_CODEX_SECOND_PASS_LOCAL_PROVIDER"
LOCAL_COUNCIL_ENABLED_ENV = "PREMIUM_LOCAL_COUNCIL_ENABLED"
LOCAL_COUNCIL_ACCEPTOR_MODEL_ENV = "PREMIUM_LOCAL_COUNCIL_ACCEPTOR_MODEL"
LOCAL_COUNCIL_REJECTOR_MODEL_ENV = "PREMIUM_LOCAL_COUNCIL_REJECTOR_MODEL"
LOCAL_COUNCIL_MAX_TOKENS_ENV = "PREMIUM_LOCAL_COUNCIL_MAX_TOKENS"
LOCAL_COUNCIL_IMAGE_DIM_ENV = "PREMIUM_LOCAL_COUNCIL_IMAGE_DIM"
QWEN_CODEX_KIMI_DISAGREEMENT_CRITIC_ENV = "PREMIUM_QWEN_CODEX_KIMI_DISAGREEMENT_CRITIC_ENABLED"
QWEN_CODEX_KIMI_DISAGREEMENT_MODEL_ENV = "PREMIUM_QWEN_CODEX_KIMI_DISAGREEMENT_MODEL"
QWEN_CODEX_KIMI_DISAGREEMENT_BACKEND_ENV = "PREMIUM_QWEN_CODEX_KIMI_DISAGREEMENT_BACKEND"
QWEN_CODEX_KIMI_CONFIRM_MODE_ENV = "PREMIUM_QWEN_CODEX_KIMI_CONFIRM_MODE"
SURFACE_WEAR_HUMAN_AUDIT_REQUIRED_ENV = "PREMIUM_SURFACE_WEAR_HUMAN_AUDIT_REQUIRED"
CANDIDATE_PROGRESS_JSONL_ENV = "PREMIUM_CANDIDATE_PROGRESS_JSONL"
CANDIDATE_PROGRESS_RESUME_ENV = "PREMIUM_CANDIDATE_PROGRESS_RESUME"
CANDIDATE_PROGRESS_PACKET_DIR_ENV = "PREMIUM_CANDIDATE_PROGRESS_PACKET_DIR"
CANDIDATE_TASK_DIR_ENV = "PREMIUM_CANDIDATE_TASK_DIR"
QWEN_CODEX_BOX_EDIT_LANE_ENV = "PREMIUM_QWEN_CODEX_BOX_EDIT_LANE_ENABLED"
QWEN_CODEX_BOX_EDIT_MODEL_ENV = "PREMIUM_QWEN_CODEX_BOX_EDIT_MODEL"
QWEN_CODEX_BOX_EDIT_BACKEND_ENV = "PREMIUM_QWEN_CODEX_BOX_EDIT_BACKEND"
QWEN_CODEX_BOX_EDIT_LOCAL_PROVIDER_ENV = "PREMIUM_QWEN_CODEX_BOX_EDIT_LOCAL_PROVIDER"
QWEN_CODEX_BOX_EDIT_MAX_TOKENS_ENV = "PREMIUM_QWEN_CODEX_BOX_EDIT_MAX_TOKENS"
QWEN_CODEX_BOX_EDIT_IMAGE_DIM_ENV = "PREMIUM_QWEN_CODEX_BOX_EDIT_IMAGE_DIM"
PRE_VLM_DUPLICATE_COMPACTOR_ENV = "PREMIUM_PRE_VLM_DUPLICATE_COMPACTOR"
TEAR_CHIP_PRE_VLM_PREFILTER_ENV = "PREMIUM_TEAR_CHIP_PRE_VLM_PREFILTER"
TEAR_CHIP_PREFILTER_EDGE_BAND_ENV = "PREMIUM_TEAR_CHIP_PREFILTER_EDGE_BAND"
TEAR_CHIP_PREFILTER_MAX_AREA_FRAC_ENV = "PREMIUM_TEAR_CHIP_PREFILTER_MAX_AREA_FRAC"
PRE_VLM_LEARNED_PRUNING_ENV = "PREMIUM_PRE_VLM_LEARNED_PRUNING"
PRE_VLM_HEURISTICS_ENV = "PREMIUM_PRE_VLM_HEURISTICS"
PRE_VLM_HEURISTIC_PROMOTED_RULES_ENV = "PREMIUM_PRE_VLM_HEURISTIC_PROMOTED_RULES"
FAMILY_PACKET_PRUNING_ENV = "PREMIUM_FAMILY_PACKET_PRUNING"
FAMILY_PACKET_MAX_MEMBERS_ENV = "PREMIUM_FAMILY_PACKET_MAX_MEMBERS"
FAMILY_PACKET_MIXED_MAX_MEMBERS_ENV = "PREMIUM_FAMILY_PACKET_MIXED_MAX_MEMBERS"
VLM_PARALLEL_LANES_ENV = "PREMIUM_VLM_PARALLEL_LANES_ENABLED"
VLM_PARALLEL_QWEN_ENV = "PREMIUM_VLM_MAX_PARALLEL_QWEN"
VLM_PARALLEL_HIGH_HIT_ENV = "PREMIUM_VLM_MAX_PARALLEL_HIGH_HIT"
VLM_PARALLEL_DEFAULT_ENV = "PREMIUM_VLM_MAX_PARALLEL_DEFAULT"
VLM_PARALLEL_RARE_ENV = "PREMIUM_VLM_MAX_PARALLEL_RARE"
VLM_PARALLEL_CRITIC_ENV = "PREMIUM_VLM_MAX_PARALLEL_CRITIC"
VLM_HIGH_HIT_LANE_CLASSES_ENV = "PREMIUM_VLM_HIGH_HIT_LANE_CLASSES"
VLM_RARE_LANE_CLASSES_ENV = "PREMIUM_VLM_RARE_LANE_CLASSES"
HIGH_IMPACT_MISSING_QA_ENV = "PREMIUM_HIGH_IMPACT_MISSING_QA_ENABLED"
HIGH_IMPACT_MISSING_QA_CLASSES_ENV = "PREMIUM_HIGH_IMPACT_MISSING_QA_CLASSES"
HUMAN_QA_LARGE_MODEL_TRIAGE_ENV = "PREMIUM_HUMAN_QA_LARGE_MODEL_TRIAGE_ENABLED"
PIPELINE_PROFILE_ENV = "PREMIUM_PIPELINE_PROFILE"
PREMIUM_JUDGE_MODEL_ENV = "PREMIUM_JUDGE_MODEL"
PREMIUM_DESCRIBE_MODEL_ENV = "PREMIUM_DESCRIBE_MODEL"
DESCRIBE_PROMPT_MODE_ENV = "PREMIUM_DESCRIBE_PROMPT"
JUDGE_DESCRIBER_CONTEXT_ENV = "PREMIUM_JUDGE_DESCRIBER_CONTEXT"
DESCRIBE_REASONING_EFFORT_ENV = "PREMIUM_DESCRIBE_REASONING_EFFORT"
DESCRIBE_FULL_REASONING_CLASSES_ENV = "PREMIUM_DESCRIBE_FULL_REASONING_CLASSES"
# Judge-model-only reasoning: an OpenRouter effort, or "off" to disable thinking.
JUDGE_REASONING_ENV = "PREMIUM_JUDGE_REASONING"
# Eval only: a candidate_progress JSONL whose saved describer findings are reused
# (matched by candidate signature) so a rerun changes the judge and nothing else.
DESCRIBE_REPLAY_PROGRESS_ENV = "PREMIUM_DESCRIBE_REPLAY_PROGRESS"
# One judge call per region: no second pass, critic, box-edit lane or reference
# comparator. Cases those calls would arbitrate are flagged for human review.
JUDGE_SINGLE_CALL_ENV = "PREMIUM_JUDGE_SINGLE_CALL"
# Jev after the describer: off | shadow (record only) | active (a clean all-"no"
# describer reply settles the region as rejected without a judge call).
JEV_ROUTER_ENV = "PREMIUM_JEV_ROUTER"
JEV_ROUTER_MAX_RISK_ENV = "PREMIUM_JEV_ROUTER_MAX_RISK"
# Jev after the judge: attach Jev's read to review cases (advisory text only).
JEV_REVIEW_READ_ENV = "PREMIUM_JEV_REVIEW_READ"
JUDGE_LOCKED_RULES_ENV = "PREMIUM_JUDGE_LOCKED_RULES"
QWEN_CODEX_FLOW_ON_VALUES = {"1", "true", "yes", "on", "active", "context_zoom", "qwen_codex"}
QWEN_CODEX_FLOW_MODE = "context_zoom_disagreement_edge_consensus"
TRUSTED_GEMINI_SONNET_PROFILE = "trusted_gemini_sonnet"
PRODUCT_LATENCY_GUARDED_PROFILE = "product_latency_guarded"
EXPERIMENTAL_LOCAL_COUNCIL_PROFILE = "experimental_local_council"
QWEN235B_SONNET_GUARDED_PROFILE = "qwen235b_sonnet_guarded"
QWEN_CODEX_EDGE_STRICT_CLASSES = {"staple_issue", "tear_chip"}
QWEN_CODEX_EDGE_CONSENSUS_REVIEW_RESCUE_CLASSES = {"staple_issue", "tear_chip"}
QWEN_CODEX_NON_EDGE_CRITIC_CLASSES = {"corner_wear", "crease_bend", "surface_wear"}
QWEN_CODEX_PHYSICAL_VERDICTS = {"confirm", "review_rebox_reclass"}
QWEN_CODEX_DEFAULT_PRIMARY_MODEL_BY_CLASS = {
    "spine_issue": "x-ai/grok-4.3",
}
QWEN_CODEX_BOX_EDIT_ACTIONS = {
    "accept_box",
    "accept_edit",
    "merge_duplicate",
    "delete_box",
    "needs_critic",
}
QWEN_CODEX_BOX_EDIT_SKIP_ACTIONS = {
    "accept_box",
    "accept_edit",
    "merge_duplicate",
    "delete_box",
}
OFF_BOOK_PATTERNS = [
    r"(?:bbox|box|target|bounding box|candidate bbox|coordinates).{0,140}"
    r"(?:scan background|white background|blank background|empty background|background-only|scan margin|scanner bed|white scan)",
    r"(?:scan background|white background|blank background|empty background|background-only|scan margin|scanner bed|white scan).{0,140}"
    r"(?:bbox|box|target|bounding box|candidate)",
    r"falls entirely (?:within|in|on).{0,80}(?:background|margin)",
    r"placed (?:entirely|almost entirely|mostly) in.{0,80}(?:background|margin)",
    r"coordinates place.{0,80}(?:background|margin)",
    r"captures only (?:scan )?background",
    r"contains only (?:clean )?(?:blank |white )?(?:scan )?background",
    r"below (?:the )?(?:physical )?(?:bottom )?edge of (?:the )?(?:comic|comic cover|cover)",
    r"not on (?:the )?cover paper",
    r"not on (?:the )?cover edge",
    r"not on (?:the )?cover\b",
    r"not part of (?:the )?(?:comic )?cover",
    r"offset into (?:the )?(?:scan )?background",
]
OFF_BOOK_RE = re.compile("|".join(OFF_BOOK_PATTERNS), re.IGNORECASE)
SEVERITY_TEXT = {1: "minor", 2: "moderate", 3: "major"}
CARD_SEVERITY_TO_INT = {
    "trace": 1,
    "minor": 1,
    "moderate": 2,
    "major": 3,
    "severe": 3,
}
CANONICAL_CLASS_NAMES = tuple(YOLO_CLASS_NAMES)
CANONICAL_CLASS_SET = set(CANONICAL_CLASS_NAMES)
CANONICAL_CLASS_LIST_TEXT = ", ".join(CANONICAL_CLASS_NAMES)
JUDGE_CLASS_FOLDS = {
    "spine_stress": "spine_issue",
    "spine_split": "spine_issue",
    "spine_tick": "spine_issue",
    "spine_ticks": "spine_issue",
    "staple_detached": "staple_issue",
}
JUDGE_CANONICAL_CLASS_NAMES = tuple(
    dict.fromkeys(
        JUDGE_CLASS_FOLDS.get(class_name, class_name)
        for class_name in YOLO_CLASS_NAMES
    )
)
JUDGE_CANONICAL_CLASS_SET = set(JUDGE_CANONICAL_CLASS_NAMES)
JUDGE_CANONICAL_CLASS_LIST_TEXT = ", ".join(JUDGE_CANONICAL_CLASS_NAMES)
JUDGE_CORRECTED_CLASS_SCHEMA_TEXT = "same|none|" + "|".join(JUDGE_CANONICAL_CLASS_NAMES)
TONAL_EXISTENCE_CLASSES = {
    "water_damage",
    "stain",
    "foxing",
    "color_fading",
    "tape",
}
TONAL_EXISTENCE_RULE = (
    "For water_damage, stain, foxing, color_fading, and tape/tape-residue candidates, "
    "chromatic or tonal evidence can be sufficient physical evidence: localized tide "
    "lines, browning/tanning, age spotting, fade gradients, adhesive residue, yellowed "
    "tape edges, or tonal discontinuities that cross paper/art boundaries. Do not "
    "require tear-like fibers, exposed backing, gloss break, or paper deformation for "
    "these tonal classes. Still reject halftone/lettering, designed shading, uniform "
    "scan or lighting color cast, glare, and marks that only follow printed artwork. "
    "For water_damage specifically, uniform edge tanning or ordinary age toning is "
    "not enough; require a tide line, deformation, or an irregular advancing front "
    "crossing printed elements."
)
WATER_DAMAGE_EXISTENCE_RULE = (
    "For water_damage, uniform edge tanning or ordinary age toning is not water "
    "damage. Confirm only when visible evidence includes at least one of: a "
    "tide-line boundary; warping, cockling, or rippling; or discoloration crossing "
    "printed elements with an irregular advancing front. Publication era adjusts "
    "the paper-age prior only and never overrides visible physical evidence."
)
GRADE_CAP_JUDGE_CLASSES = {
    "detached_cover",
    "missing_piece",
    "spine_issue",
    "tape",
    "water_damage",
    "staple_issue",
}
HIGH_HIT_LANE_DEFAULT_CLASSES = {
    "corner_wear",
    "crease_bend",
    "spine_stress",
    "surface_wear",
    "tear_chip",
}
RARE_LANE_DEFAULT_CLASSES = {
    "detached_cover",
    "missing_piece",
    "spine_issue",
    "staple_detached",
    "staple_issue",
    "tape",
    "water_damage",
}
PROTECTED_DUPLICATE_CLASSES = {
    "detached_cover",
    "missing_piece",
    "spine_issue",
    "staple_issue",
    "tape",
    "tear_chip",
    "water_damage",
}
EDGE_SENSITIVE_DUPLICATE_CLASSES = {
    "corner_wear",
    "detached_cover",
    "missing_piece",
    "staple_issue",
    "tear_chip",
}
PROTECTED_CLUSTER_ACTION = "special_inspection_required"
LOW_RISK_DUPLICATE_ROUTE = "merged_duplicate"
LOW_YIELD_DEFER_ACTION = "defer_low_yield"
TAPE_RECLASS_PROTECTION_REASON = "human_grounded_tape_reclass_protected"
CLASS_JUDGE_PRIORITY = {
    "detached_cover": 1.00,
    "missing_piece": 0.98,
    "spine_issue": 0.96,
    "staple_detached": 0.94,
    "tape": 0.92,
    "water_damage": 0.90,
    "staple_issue": 0.88,
    "tear_chip": 0.86,
    "corner_wear": 0.84,
    "spine_stress": 0.82,
    "crease_bend": 0.80,
    "stain": 0.72,
    "foxing": 0.72,
    "color_fading": 0.66,
    "writing_marking": 0.62,
    "surface_wear": 0.55,
}
KNOWLEDGE_CARD_PATH = (
    Path(__file__).resolve().parents[1]
    / "config"
    / "knowledge_cards"
    / "family_knowledge_cards_v1.json"
)
COMIC_GRADER_ROOT = Path(__file__).resolve().parents[3]
CLASS_CORRECTION_ALIASES = {
    "same": "",
    "unchanged": "",
    "none": "",
    "unknown": "",
    "false_positive": "",
    "not_a_defect": "",
    "edge_wear": "corner_wear",
    "edgewear": "corner_wear",
    "chip": "tear_chip",
    "chips": "tear_chip",
    "tear": "tear_chip",
    "spine_tick": "spine_stress",
    "spine_ticks": "spine_stress",
    "spine_split": "spine_issue",
    "marking": "writing_marking",
    "writing": "writing_marking",
    "water_stain": "water_damage",
    "tanning": "stain",
}
SEVERITY_LABEL = {
    "trace": SeverityLabel.TRACE,
    "minor": SeverityLabel.MINOR,
    "moderate": SeverityLabel.MODERATE,
    "major": SeverityLabel.MAJOR,
    "severe": SeverityLabel.SEVERE,
}
CLASS_TO_BUCKET = {
    "spine_stress": FamilyBucket.SPINE_DEFECTS,
    "spine_issue": FamilyBucket.SPINE_DEFECTS,
    "corner_wear": FamilyBucket.CORNER_EDGE_WEAR,
    "crease_bend": FamilyBucket.CREASE_FOLD_DEFECTS,
    "tear_chip": FamilyBucket.TEAR_CHIP_LOSS,
    "missing_piece": FamilyBucket.TEAR_CHIP_LOSS,
    "stain": FamilyBucket.STAIN_DISCOLORATION,
    "water_damage": FamilyBucket.STAIN_DISCOLORATION,
    "foxing": FamilyBucket.FOXING_AGING,
    "surface_wear": FamilyBucket.SURFACE_WEAR,
    "writing_marking": FamilyBucket.WRITING_MARKINGS,
    "tape": FamilyBucket.TAPE_RESTORATION,
    "staple_detached": FamilyBucket.TAPE_RESTORATION,
    "staple_issue": FamilyBucket.TAPE_RESTORATION,
    "color_fading": FamilyBucket.COLOR_PRINTING_DEFECTS,
    "detached_cover": FamilyBucket.GENERIC,
}
COMPACT_CLASS_HINTS = {
    "corner_wear": (
        "Reject blunting or rounding visible only under zoom when there is no "
        "grade-material paper damage. Confirm when the corner shows a crease line "
        "through it, fraying, layer separation, abrasion with fiber disruption, "
        "or material loss. If the bbox is clipped into blank "
        "scan/background but a clear physical corner cue touches or sits just "
        "beside the target box, use review_rebox_reclass instead of reject. "
        "Use review_rebox_reclass for genuinely ambiguous corners; reject printed "
        "art, dark border lines, shadows, and normal intact corner geometry."
    ),
    "water_damage": (
        "Uniform edge tanning or ordinary age toning is not water damage. Confirm "
        "only when visible evidence includes at least one of: a tide-line boundary; "
        "warping, cockling, or rippling; or discoloration crossing printed elements "
        "with an irregular advancing front. Publication era adjusts the paper-age "
        "prior only and never overrides visible evidence. Reject printed gradients, "
        "art shadows, halftone texture, solid color blocks, uniform scan color cast, "
        "and ordinary age-appropriate paper toning."
    ),
    "stain": (
        "Confirm localized discoloration, residue, smudge, tanning, or staining "
        "with an irregular boundary affecting paper, ink, or gloss, including "
        "light dirt or browning when it crosses printed-art boundaries. Tonal "
        "evidence can be enough; do not require tear-level paper texture cues. "
        "Reject printed art, halftone/shadow, scanner color cast, or surface "
        "abrasion; if the mark is physical rubbing, prefer surface_wear."
    ),
    "foxing": (
        "Confirm small discrete brown oxidation/mold spots, age spotting, or "
        "localized paper browning clusters. Chromatic spotting is physical "
        "evidence for foxing; do not require texture or fiber disruption. Reject "
        "halftone dots, scan noise, or printed texture."
    ),
    "writing_marking": (
        "Confirm added handwriting, pen/pencil, stamps, stickers, or non-printed "
        "marks. Reject original printed cover text or artwork."
    ),
    "spine_stress": (
        "Confirm stress ticks, color-breaking lines, or bends along the spine. "
        "Reject normal printed spine art or non-spine marks."
    ),
    "spine_issue": (
        "Confirm physical spine geometry or continuity defects: stress ticks, "
        "spine split, roll, fray, paper disruption, color-breaking lines, or "
        "damage crossing printed art along the spine edge. Use review_rebox_reclass "
        "when zoom shows a real spine cue but context is weak or the box needs "
        "adjustment. Reject normal visible staples, staple holes, printed spine "
        "art, clean page edges, gutter shadows, or ordinary binding geometry."
    ),
    "crease_bend": (
        "Confirm physical creases, folds, bends, gloss breaks, hairline surface "
        "ridges, or paper deformation, including subtle lines crossing printed "
        "letters/art. Reject only when the line is clearly a designed print edge "
        "or shadow with no paper/gloss disruption."
    ),
    "tear_chip": (
        "Confirm torn paper, chips, cuts, missing edge fragments, irregular "
        "edge nicks, or slight physical chipping/wear along the actual paper "
        "edge. Reject clean printed shapes, straight margins, or artwork."
    ),
    "surface_wear": (
        "Confirm scuffing, rubbing, scratches, ink/color loss, gloss loss, dull "
        "worn patches, or abrasion sitting on top of printed art or typography. "
        "Surface wear can be subtle and may appear as a dull rubbed patch, broken "
        "ink continuity, or local texture change. Reject normal halftone texture, "
        "title lettering, gradients, or character/art contours only when no "
        "surface disruption sits on top of them."
    ),
    "tape": (
        "Confirm visible tape, yellowed tape edges, adhesive residue, tape stain, "
        "or a tonal residue patch that sits on top of paper/ink and is not printed "
        "art. Chromatic residue can be physical evidence; do not require torn "
        "fibers. Reject glossy printed elements, publisher spine features, and "
        "ordinary art/halftone patterns."
    ),
    "staple_issue": (
        "Confirm rust, pulled staples, staple prongs, tears around staples, "
        "spine-side paper separation, torn fibers, exposed paper layers, or "
        "stress around the staple area. Visible metal is helpful but not required "
        "when torn fibers or separation are visible. Reject normal staple "
        "appearance or printed staple-like art."
    ),
    "missing_piece": (
        "Confirm actual missing paper or cover loss. Reject printed negative "
        "space, artwork, or crop boundaries."
    ),
    "color_fading": (
        "Confirm localized or directional fading, sun fading, fade gradients, "
        "washed-out ink, or tonal discontinuity that crosses art/paper boundaries, "
        "preferably supported by clean-reference mismatch. Chromatic color loss can "
        "be enough physical evidence. Reject lighting/scanner color shift, intended "
        "art gradients, variant coloring, edge-only strips, or normal aging; if "
        "ambiguous with surface wear, prefer surface_wear."
    ),
}
QWEN_JUDGE_PROMPT = (
    "Inspect this comic-cover crop for possible {defect_type}.\n"
    "Return one JSON object only, no markdown, no explanation outside JSON.\n"
    'Schema: {{"verdict":"confirm|reject","adjusted_severity":1|2|3,'
    '"adjusted_confidence":0.0-1.0,'
    '"corrected_class":"same|one canonical class|none",'
    '"confirmed":true|false,'
    '"family_id":"active family id",'
    '"canonical_class":"one canonical class",'
    '"subtype":"allowed subtype or other_uncertain",'
    '"severity_label":"trace|minor|moderate|major|severe",'
    '"severity_score_1_to_10":1-10,'
    '"severity_confidence":0.0-1.0,'
    '"severity_rationale":"short visual basis for severity level",'
    '"deduction_points_suggested":0|allowed negative point value,'
    '"pressability":"not_pressable|sometimes|pressable|unknown",'
    '"color_break":true|false|null,'
    '"paper_integrity_risk":true|false|null,'
    '"impostor_hypothesis":"allowed impostor or none",'
    '"review_recommended":true|false,'
    '"review_reasons":["short reason"],'
    '"visual_evidence":"short direct crop evidence",'
    '"box_fit":"tight|too_large|too_small|shifted|wrong_target|needs_split|uncertain",'
    '"box_edit_hint":"none|expand|shrink|shift|rebox|split|delete|uncertain",'
    '"box_edit_recommended":true|false,'
    '"corrected_bbox_xywh":[x,y,w,h]|null,'
    '"box_edit_reason":"short reason or none",'
    '"reason":"short visual reason"}}\n'
    "Detector confidence: {confidence:.2f}. Location: {location}. "
    "Reported severity: {severity}/3.\n"
    "Current bbox_xywh full-image pixels: {bbox_xywh}. "
    "Current bbox_norm_xyxy full-image normalized: {bbox_norm_xyxy}. "
    "Visible crop_bounds_xyxy full-image pixels: {crop_bounds_xyxy}; "
    "crop image size: {crop_size}.\n"
    "Allowed corrected_class values: same, none, {canonical_classes}.\n"
    "If the crop is a real physical defect but the detector chose the wrong "
    "class, confirm it and set corrected_class to the best canonical class. "
    "If the proposed class is already correct, use corrected_class=\"same\". "
    "If rejecting as non-damage, use corrected_class=\"none\".\n"
    "Localization policy: one box should represent one physical defect area. "
    "For spine issues, corner wear, tears, chips, and missing-paper loss, "
    "confirm the current box only for the local damage area it actually "
    "targets. If one box encloses multiple separate ticks, chips, tears, or "
    "corner/edge wear spots, set box_fit=\"needs_split\", "
    "box_edit_hint=\"split\", review_recommended=true, and explain why in "
    "box_edit_reason/reason.\n"
    "For box_fit and box_edit_hint, judge whether the proposed box captures "
    "the visible defect in the crop. Do not invent new damage outside the "
    "crop. Use box_edit_hint=\"delete\" when rejection is caused by the box "
    "targeting non-damage. Use \"rebox\" only when the crop contains a real "
    "defect but the proposed box is centered on the wrong visible target. "
    "When box_edit_recommended=true and verdict=confirm, set corrected_bbox_xywh "
    "to the replacement full-image [x,y,w,h] box clipped inside crop_bounds_xyxy. "
    "Use null when no coordinate edit is needed.\n"
    "When a family knowledge card is supplied, stay inside its canonical "
    "classes, allowed subtypes, allowed impostor hypotheses, severity labels, "
    "and deduction point values. Use reason as one concise audit note that "
    "names physical visual evidence; when rejecting, name the impostor.\n"
    f"Family-conditioned existence policy: {TONAL_EXISTENCE_RULE}\n"
    "Taxonomy policy: corrected_class may use only the allowed judge classes. "
    "Treat spine_stress, spine_tick, and spine_split as spine_issue; treat "
    "staple_detached as staple_issue. Do not emit the folded legacy names as "
    "corrected_class values.\n"
    "{describe_context}"
    "{class_hint}"
    "Reject when the target is best explained by artwork, print, shadow, scan "
    "artifact, capture lighting, duplicate overlap, page edge, or when no "
    "physical paper/cover damage cue is visible. Confirm visible physical "
    "damage cues even when subtle, and name the cue directly."
)


def _load_family_knowledge_card_packet() -> Dict[str, Any]:
    try:
        packet = json.loads(KNOWLEDGE_CARD_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        logger.warning("Family knowledge card file not found: %s", KNOWLEDGE_CARD_PATH)
        return {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not load family knowledge cards from %s: %s", KNOWLEDGE_CARD_PATH, exc)
        return {}

    if not isinstance(packet, dict):
        logger.warning("Family knowledge card packet is not an object: %s", KNOWLEDGE_CARD_PATH)
        return {}
    if not packet.get("locked"):
        logger.warning("Family knowledge card packet is not locked: %s", KNOWLEDGE_CARD_PATH)
    return packet


def _cards_by_family(packet: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    cards: Dict[str, Dict[str, Any]] = {}
    for raw_card in packet.get("cards") or []:
        if not isinstance(raw_card, dict):
            continue
        family_id = str(raw_card.get("family_id") or "").strip()
        if family_id:
            cards[family_id] = raw_card
    return cards


def _compact_card_values(value: Any, limit: int = 6) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        items = [f"{key}={val}" for key, val in value.items()]
    elif isinstance(value, list):
        items = [str(item) for item in value]
    else:
        items = [str(value)]
    clean_items = [item.strip() for item in items if item and item.strip()]
    if not clean_items:
        return ""
    if len(clean_items) > limit:
        clean_items = [*clean_items[:limit], f"+{len(clean_items) - limit} more"]
    return ", ".join(clean_items)


def _render_knowledge_card_context(card: Optional[Dict[str, Any]]) -> str:
    if not card:
        return ""

    constraints = card.get("vlm_response_constraints") or {}
    guidance = card.get("vlm_prompt_guidance") or {}
    lines = [
        (
            f"Family knowledge card: {card.get('family_id')} "
            f"v{card.get('card_version', '1')}"
        ),
        f"Definition: {card.get('definition', '')}",
        f"Canonical classes: {_compact_card_values(card.get('canonical_classes'), 8)}",
        f"Confirm cues: {_compact_card_values(card.get('positive_cues'), 7)}",
        f"Reject cues: {_compact_card_values(card.get('negative_cues'), 7)}",
        f"Impostors: {_compact_card_values(card.get('impostors'), 8)}",
        f"Severity axes: {_compact_card_values(card.get('severity_axes'), 7)}",
        (
            "Allowed subtypes: "
            f"{_compact_card_values(constraints.get('allowed_subtypes'), 10)}"
        ),
        (
            "Allowed impostor hypotheses: "
            f"{_compact_card_values(constraints.get('allowed_impostor_hypotheses'), 10)}"
        ),
        f"Deduction points: {_compact_card_values(card.get('deduction_points'), 8)}",
        f"Review triggers: {_compact_card_values(card.get('review_triggers'), 5)}",
    ]
    confirm_guidance = _compact_card_values(guidance.get("confirm"), 4)
    reject_guidance = _compact_card_values(guidance.get("reject"), 4)
    if confirm_guidance:
        lines.append(f"Card confirm guidance: {confirm_guidance}")
    if reject_guidance:
        lines.append(f"Card reject guidance: {reject_guidance}")
    return "\n".join(line for line in lines if line and not line.endswith(": ")) + "\n"


def _truncate_prompt_text(value: Any, limit: int = 180) -> str:
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


FAMILY_KNOWLEDGE_CARD_PACKET = _load_family_knowledge_card_packet()
FAMILY_KNOWLEDGE_CARDS = _cards_by_family(FAMILY_KNOWLEDGE_CARD_PACKET)
KNOWLEDGE_CARD_SET_ID = str(
    FAMILY_KNOWLEDGE_CARD_PACKET.get("card_set_id") or "disabled"
)
KNOWLEDGE_CARD_SCHEMA_VERSION = str(
    FAMILY_KNOWLEDGE_CARD_PACKET.get("schema_version") or ""
)


@dataclass
class ViewLaneOutcome:
    family_results: List[FamilyResult] = field(default_factory=list)
    accepted_detections: List[Dict[str, Any]] = field(default_factory=list)
    review_detections: List[Dict[str, Any]] = field(default_factory=list)
    vlm_calls: int = 0
    vlm_successes: int = 0
    vlm_failures: int = 0
    vlm_parse_failures_by_model: Dict[str, int] = field(default_factory=dict)
    vlm_terminal_parse_failures_by_model: Dict[str, int] = field(default_factory=dict)
    vlm_skipped_by_confidence_floor: int = 0
    vlm_skipped_by_call_cap: int = 0
    judge_critic_pass: int = 0
    judge_critic_warn: int = 0
    judge_critic_force_review: int = 0
    judge_critic_force_reject: int = 0
    shadow_memory_judge_calls: int = 0
    shadow_memory_judge_successes: int = 0
    shadow_memory_judge_failures: int = 0
    shadow_memory_judge_ms: float = 0.0
    vlm_ms: float = 0.0
    warnings: List[str] = field(default_factory=list)

    def absorb(self, other: "ViewLaneOutcome") -> None:
        """Combine scheduled chunks without dropping any result or counter."""
        for descriptor in fields(self):
            name = descriptor.name
            current = getattr(self, name)
            incoming = getattr(other, name)
            if isinstance(current, list):
                current.extend(incoming)
            elif isinstance(current, dict):
                for key, value in incoming.items():
                    current[key] = current.get(key, 0) + value
            else:
                setattr(self, name, current + incoming)


@dataclass
class CandidateLaneTaskResult:
    index: int
    detection: Dict[str, Any]
    progress_base: Dict[str, Any]
    family_result: FamilyResult
    enriched: Optional[Dict[str, Any]]
    review_candidate: Optional[Dict[str, Any]]
    judge: Optional[Dict[str, Any]]
    elapsed_ms: float
    completed_row: Dict[str, Any]


class _AsyncSemaphoreGroup:
    def __init__(self, semaphores: List[Optional[asyncio.Semaphore]]) -> None:
        self._semaphores = [semaphore for semaphore in semaphores if semaphore is not None]
        self._acquired: List[asyncio.Semaphore] = []

    async def __aenter__(self) -> "_AsyncSemaphoreGroup":
        for semaphore in self._semaphores:
            await semaphore.acquire()
            self._acquired.append(semaphore)
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        for semaphore in reversed(self._acquired):
            semaphore.release()
        self._acquired = []


def family_bucket_for_class(class_name: str) -> FamilyBucket:
    return CLASS_TO_BUCKET.get(class_name, FamilyBucket.GENERIC)


def _canonical_class_name(class_name: Any) -> str:
    raw = str(class_name or "").strip()
    return CLASS_CORRECTION_ALIASES.get(raw, raw)


def _judge_canonical_class_name(class_name: Any) -> str:
    canonical = _canonical_class_name(class_name)
    return JUDGE_CLASS_FOLDS.get(canonical, canonical)


def _grade_cap_class_name(class_name: Any) -> str:
    canonical = _canonical_class_name(class_name)
    if canonical == "staple_detached":
        return "staple_issue"
    return canonical


def _tonal_existence_rule_for_class(class_name: Any) -> str:
    canonical = _judge_canonical_class_name(class_name)
    if canonical == "water_damage":
        return WATER_DAMAGE_EXISTENCE_RULE
    if canonical not in TONAL_EXISTENCE_CLASSES:
        return ""
    return TONAL_EXISTENCE_RULE


def _csv_models(raw: str) -> List[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def describer_findings_prompt_block(features: Any) -> str:
    """Judge-prompt block carrying the describer's per-feature findings."""
    if not isinstance(features, list) or not features:
        return ""
    lines = []
    for index, feature in enumerate(features, start=1):
        if not isinstance(feature, dict):
            continue
        damage = str(feature.get("physical_damage") or "")
        label = (
            str(feature.get("family") or "")
            if damage != "no"
            else f"not damage ({feature.get('not_damage_kind')})"
        )
        lines.append(
            f"- feature {index}: physical_damage={damage}; {label}; "
            f"severity={feature.get('severity')}; at {feature.get('location_in_crop')}: "
            f"{feature.get('what_is_visible')}"
        )
    if not lines:
        return ""
    return (
        "Describer findings (a separate model looked at this candidate first; it can be "
        "wrong in either direction: check each feature against the pixels, and look for "
        "damage it missed):\n" + "\n".join(lines) + "\n\n"
    )


def _setting_text(*names: str, default: str = "") -> str:
    for name in names:
        raw = os.getenv(name)
        if raw is not None and raw.strip() != "":
            return raw.strip()
    for name in names:
        value = getattr(app_settings, name, None)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return default


def _load_describe_replay(path_text: str) -> Dict[str, List[Dict[str, Any]]]:
    """Map candidate signature -> saved describer features from a progress JSONL."""
    if not path_text:
        return {}
    replay: Dict[str, List[Dict[str, Any]]] = {}
    with Path(path_text).open() as handle:
        for line in handle:
            row = json.loads(line)
            if row.get("event") != "candidate_completed":
                continue
            # Confirmed regions keep their detection under accepted_detection.
            features = (row.get("review_detection") or {}).get("describe_features") or (
                row.get("accepted_detection") or {}
            ).get("describe_features")
            signature = str(row.get("candidate_signature") or "")
            if signature and features:
                replay[signature] = features
    logger.info("Describe replay loaded %d regions from %s", len(replay), path_text)
    return replay


def _float_setting(*names: str, default: float) -> float:
    raw = _setting_text(*names, default="")
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning("Invalid %s=%r; using %.2f", "/".join(names), raw, default)
        return default


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning("Invalid %s=%r; using %.2f", name, raw, default)
        return default


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("Invalid %s=%r; using %d", name, raw, default)
        return default


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _policy_bool(path: str, env_name: str, default: bool) -> bool:
    return judge_policy.resolve_bool(path, env_names=[env_name], default=default)


def _policy_text(path: str, *env_names: str, default: str = "") -> str:
    env_value = judge_policy.resolve_text(path, env_names=env_names, default="")
    if env_value:
        return env_value
    return _setting_text(*env_names, default=default)


def _policy_float(path: str, *env_names: str, default: float) -> float:
    return judge_policy.resolve_float(path, env_names=env_names, default=default)


def _cloud_model_default_backend(model: str, *, default: str = "openrouter") -> str:
    text = str(model or "").strip().lower()
    if text.endswith(":cloud") or (":" in text and "/" not in text):
        return "ollama"
    if "/" in text:
        return "openrouter"
    return default


def _threshold_map_env(name: str) -> Dict[str, float]:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return {}
    thresholds: Dict[str, float] = {}
    for part in raw.split(","):
        if "=" not in part:
            logger.warning("Ignoring malformed %s entry: %r", name, part)
            continue
        class_name, value = part.split("=", 1)
        class_name = class_name.strip()
        if not class_name:
            continue
        try:
            thresholds[class_name] = max(0.0, min(1.0, float(value.strip())))
        except ValueError:
            logger.warning("Invalid %s threshold for %s=%r", name, class_name, value)
    return thresholds


def _model_by_class_setting(raw: str, *, name: str) -> Dict[str, str]:
    raw = str(raw or "").strip()
    if not raw:
        return {}
    parsed: Dict[str, str] = {}
    entries: List[tuple[Any, Any]] = []
    if raw.startswith("{"):
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            logger.warning("Invalid %s JSON map: %s", name, exc)
            return {}
        if not isinstance(value, dict):
            logger.warning("Ignoring %s because it is not a JSON object", name)
            return {}
        entries = list(value.items())
    else:
        for part in re.split(r"[,;\n]+", raw):
            text = part.strip()
            if not text:
                continue
            if "=" not in text:
                logger.warning("Ignoring malformed %s entry: %r", name, text)
                continue
            class_name, model = text.split("=", 1)
            entries.append((class_name, model))

    for class_name, model in entries:
        normalized_class = _normalize_class_candidate(str(class_name or ""))
        model_id = str(model or "").strip()
        if not normalized_class or not model_id:
            continue
        parsed[normalized_class] = model_id
    return parsed


def _normalize_class_candidate(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    normalized = (
        value.strip()
        .lower()
        .replace("-", "_")
        .replace(" ", "_")
    )
    normalized = "_".join(part for part in normalized.split("_") if part)
    if not normalized:
        return None
    aliased = CLASS_CORRECTION_ALIASES.get(normalized, normalized)
    folded = JUDGE_CLASS_FOLDS.get(aliased, aliased)
    return folded or None


def _resolve_workspace_path(path_text: Any, *, base_path: Optional[Path] = None) -> Path:
    raw = str(path_text or "").strip()
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path
    candidates = [(COMIC_GRADER_ROOT / path).resolve()]
    if base_path is not None:
        candidates.append((base_path / path).resolve())
    candidates.append((Path.cwd() / path).resolve())
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


def _load_judge_exemplar_cards(manifest_path_text: str) -> Dict[str, List[Dict[str, Any]]]:
    if not manifest_path_text:
        return {}
    manifest_path = _resolve_workspace_path(manifest_path_text)
    try:
        lines = manifest_path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        logger.warning("Judge exemplar card manifest not found: %s", manifest_path)
        return {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read judge exemplar card manifest %s: %s", manifest_path, exc)
        return {}

    cards_by_class: Dict[str, List[Dict[str, Any]]] = {}
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            logger.warning(
                "Skipping malformed judge exemplar row %s:%d: %s",
                manifest_path,
                line_number,
                exc,
            )
            continue
        if not isinstance(row, dict):
            continue
        class_name = _normalize_class_candidate(str(row.get("truth_class") or ""))
        card_path = _resolve_workspace_path(
            row.get("card_path"),
            base_path=manifest_path.parent,
        )
        if not class_name or not card_path.exists():
            if row.get("card_path"):
                logger.warning("Skipping missing judge exemplar card image: %s", card_path)
            continue
        card_row = dict(row)
        card_row["truth_class"] = class_name
        card_row["card_path"] = str(card_path)
        cards_by_class.setdefault(class_name, []).append(card_row)

    if cards_by_class:
        logger.info(
            "Loaded judge exemplar cards from %s for classes: %s",
            manifest_path,
            ", ".join(f"{name}={len(rows)}" for name, rows in sorted(cards_by_class.items())),
        )
    return cards_by_class


def _class_id_for_name(class_name: str) -> int:
    return YOLO_CLASS_NAMES.index(class_name) if class_name in YOLO_CLASS_NAMES else -1


class FamilyLaneRuntime:
    """Coherent family-lane orchestrator for routed detector outputs."""

    def __init__(
        self,
        crop_service: CropService,
        trust_assigner: Optional[TrustAssigner] = None,
    ) -> None:
        self._crop_service = crop_service
        self._trust_assigner = trust_assigner or TrustAssigner()
        self._auto_accept_calibrator = AuditAutoAcceptCalibrator.load_default()
        self._loader = FileSystemRubricLoader()
        self._openrouter_api_key = getattr(app_settings, "OPENROUTER_API_KEY", None)
        self._vlm_provider = getattr(
            app_settings,
            "PREMIUM_VLM_PROVIDER",
            "codex",
        ).lower()
        self._ollama_base_url = getattr(
            app_settings,
            "PREMIUM_OLLAMA_BASE_URL",
            "http://localhost:11434",
        )
        self._lmstudio_base_url = _setting_text(
            LMSTUDIO_BASE_URL_ENV,
            "LMSTUDIO_BASE_URL",
            default=getattr(app_settings, "PREMIUM_LMSTUDIO_BASE_URL", "http://127.0.0.1:1234"),
        )
        self._lmstudio_timeout_sec = _int_env(
            LMSTUDIO_TIMEOUT_ENV,
            getattr(app_settings, "PREMIUM_LMSTUDIO_JUDGE_TIMEOUT_SEC", 300),
        )

        self._codex_workdir = os.getenv(
            CODEX_WORKDIR_ENV,
            str(Path(__file__).resolve().parents[3]),
        )
        self._codex_exec_timeout_sec = _int_env(CODEX_EXEC_TIMEOUT_ENV, 900)
        self._codex_ignore_user_config = _bool_env(CODEX_IGNORE_USER_CONFIG_ENV, True)
        self._codex_local_provider = (
            os.getenv(
                CODEX_LOCAL_PROVIDER_ENV,
                getattr(app_settings, "PREMIUM_CODEX_LOCAL_PROVIDER", "lmstudio"),
            )
            .strip()
            .lower()
            or "lmstudio"
        )
        if self._vlm_provider in {"ollama", "codex", "lmstudio"}:
            self._qwen_model = getattr(
                app_settings,
                "PREMIUM_OLLAMA_VLM_MODEL",
                "qwen3-vl-32b-thinking-mlx",
            )
            self._qwen_fallback_models = _csv_models(
                getattr(
                    app_settings,
                    "PREMIUM_OLLAMA_VLM_FALLBACK_MODELS",
                    "",
                )
            )
            describe_model = getattr(
                app_settings,
                "PREMIUM_OLLAMA_DESCRIBE_MODEL",
                self._qwen_model,
            )
            describe_fallback_models = _csv_models(
                getattr(
                    app_settings,
                    "PREMIUM_OLLAMA_DESCRIBE_FALLBACK_MODELS",
                    "",
                )
            )
            describe_max_tokens = _int_env(
                "PREMIUM_OLLAMA_DESCRIBE_MAX_TOKENS",
                getattr(app_settings, "PREMIUM_OLLAMA_DESCRIBE_MAX_TOKENS", 400),
            )
            self._judge_max_tokens = _int_env(
                "PREMIUM_OLLAMA_JUDGE_MAX_TOKENS",
                getattr(app_settings, "PREMIUM_OLLAMA_JUDGE_MAX_TOKENS", 1200),
            )
            if self._vlm_provider == "lmstudio":
                describe_provider = "lmstudio"
                describe_base_url = self._lmstudio_base_url
            else:
                describe_provider = "ollama"
                describe_base_url = self._ollama_base_url
        else:
            # PREMIUM_JUDGE_MODEL / PREMIUM_DESCRIBE_MODEL select the harness models
            # without touching OPENROUTER_VLM_MODEL or VLM_DESCRIBE_MODEL, which
            # other services (cover-identity OCR) also read.
            self._qwen_model = _setting_text(
                PREMIUM_JUDGE_MODEL_ENV,
                "OPENROUTER_VLM_MODEL",
                default="qwen/qwen2.5-vl-32b-instruct",
            )
            self._qwen_fallback_models = []
            describe_model = _policy_text(
                "describe.model",
                PREMIUM_DESCRIBE_MODEL_ENV,
                "VLM_DESCRIBE_MODEL",
                "GEMMA_DESCRIBE_MODEL",
                default="google/gemma-3-27b-it",
            )
            describe_fallback_models = []
            describe_max_tokens = _int_env(
                "VLM_DESCRIBE_MAX_TOKENS",
                _int_env("GEMMA_DESCRIBE_MAX_TOKENS", 250),
            )
            self._judge_max_tokens = _int_env("PREMIUM_OPENROUTER_JUDGE_MAX_TOKENS", 260)
            describe_provider = "openrouter"
            describe_base_url = self._ollama_base_url
        logger.info(
            "Resolved VLM describe agent provider=%s model=%s fallback_models=%s",
            describe_provider,
            describe_model,
            ",".join(describe_fallback_models) if describe_fallback_models else "none",
        )
        self._qwen_codex_primary_model_router_enabled = _policy_bool(
            "primary_model_routing.enabled",
            QWEN_CODEX_PRIMARY_MODEL_ROUTER_ENV,
            False,
        )
        configured_primary_model_by_class = {
            _normalize_class_candidate(name) or name: model
            for name, model in judge_policy.resolve_map(
                "primary_model_routing.model_by_class",
                env_names=[QWEN_CODEX_PRIMARY_MODEL_BY_CLASS_ENV],
            ).items()
        }
        if not configured_primary_model_by_class:
            configured_primary_model_by_class = _model_by_class_setting(
                _setting_text(QWEN_CODEX_PRIMARY_MODEL_BY_CLASS_ENV, default=""),
                name=QWEN_CODEX_PRIMARY_MODEL_BY_CLASS_ENV,
            )
        if self._qwen_codex_primary_model_router_enabled:
            self._qwen_codex_primary_model_by_class = (
                configured_primary_model_by_class
                or dict(QWEN_CODEX_DEFAULT_PRIMARY_MODEL_BY_CLASS)
            )
            if self._vlm_provider != "openrouter":
                logger.warning(
                    "%s is enabled for provider %s; primary model routing only applies to OpenRouter calls",
                    QWEN_CODEX_PRIMARY_MODEL_ROUTER_ENV,
                    self._vlm_provider,
                )
        else:
            self._qwen_codex_primary_model_by_class = configured_primary_model_by_class
        self._qwen_codex_writing_marking_review_guard = _bool_env(
            QWEN_CODEX_WRITING_MARKING_REVIEW_GUARD_ENV,
            False,
        )
        self._qwen_codex_edge_consensus_review_rescue_enabled = _policy_bool(
            "escalation.qwen_codex.edge_consensus_review_rescue",
            QWEN_CODEX_EDGE_CONSENSUS_REVIEW_RESCUE_ENV,
            False,
        )
        describe_prompt_mode = _setting_text(
            DESCRIBE_PROMPT_MODE_ENV,
            default="legacy",
        ).lower()
        if describe_prompt_mode not in {"legacy", "features"}:
            logger.warning(
                "Invalid %s=%r; using legacy",
                DESCRIBE_PROMPT_MODE_ENV,
                describe_prompt_mode,
            )
            describe_prompt_mode = "legacy"
        self._describe_agent = VlmDescribeAgent(
            describe_classes=self._describe_classes(),
            model=describe_model,
            api_key=self._openrouter_api_key,
            provider=describe_provider,
            base_url=describe_base_url,
            fallback_models=describe_fallback_models,
            max_tokens=describe_max_tokens,
            temperature=0.0 if describe_prompt_mode == "features" else 0.1,
            prompt_mode=describe_prompt_mode,
            reasoning_effort=_setting_text(DESCRIBE_REASONING_EFFORT_ENV, default="") or None,
            full_reasoning_classes={
                name.strip()
                for name in _setting_text(DESCRIBE_FULL_REASONING_CLASSES_ENV, default="").split(",")
                if name.strip()
            },
        )
        # When on, the judge prompt carries the describer's findings and the
        # describe false-positive veto stands down (the judge already weighed them).
        self._judge_describer_context = _bool_env(JUDGE_DESCRIBER_CONTEXT_ENV, False)
        self._judge_reasoning = _setting_text(JUDGE_REASONING_ENV, default="") or None
        self._judge_single_call = _bool_env(JUDGE_SINGLE_CALL_ENV, False)
        self._jev_router_mode = _setting_text(JEV_ROUTER_ENV, default="off").lower()
        self._jev_router_max_risk = _float_setting(JEV_ROUTER_MAX_RISK_ENV, default=0.4)
        self._jev_review_read = _bool_env(JEV_REVIEW_READ_ENV, False)
        self._describe_replay = _load_describe_replay(
            _setting_text(DESCRIBE_REPLAY_PROGRESS_ENV, default="")
        )
        self._judge_locked_rules = _bool_env(JUDGE_LOCKED_RULES_ENV, False)
        self._gemma = self._describe_agent
        self._describe_false_veto_confidence = _policy_float(
            "describe.false_positive_veto_confidence",
            "PREMIUM_DESCRIBE_FALSE_VETO_CONFIDENCE",
            "PREMIUM_GEMMA_FALSE_VETO_CONFIDENCE",
            default=0.85,
        )
        self._gemma_false_veto_confidence = self._describe_false_veto_confidence
        self._heuristics_mode = _setting_text(
            "ENABLE_HEURISTICS_STAGE",
            default="off",
        ).lower()
        if self._heuristics_mode not in {"off", "log", "active"}:
            logger.warning(
                "Invalid ENABLE_HEURISTICS_STAGE=%r; disabling heuristics stage",
                self._heuristics_mode,
            )
            self._heuristics_mode = "off"
        self._require_vlm_confirmation = _bool_env(
            "PREMIUM_REQUIRE_VLM_CONFIRMATION",
            True,
        )
        self._vlm_selection_strategy = os.getenv(
            "PREMIUM_VLM_SELECTION_STRATEGY",
            "diverse_by_class",
        ).strip().lower()
        self._grade_cap_reserved_judge_calls = _int_env(
            GRADE_CAP_RESERVED_JUDGE_CALLS_ENV,
            4,
        )
        self._judge_confidence_fallback = _policy_float(
            "judge_confidence.fallback_floor",
            JUDGE_MIN_CONFIDENCE_ENV,
            default=0.0,
        )
        self._judge_confidence_thresholds = judge_policy.judge_confidence_thresholds(
            JUDGE_CONFIDENCE_THRESHOLDS_ENV
        )
        if self._judge_confidence_thresholds or self._judge_confidence_fallback > 0.0:
            logger.info(
                "VLM judge confidence floors enabled fallback=%.2f thresholds=%s",
                self._judge_confidence_fallback,
                ", ".join(
                    f"{name}={value:.2f}"
                    for name, value in sorted(self._judge_confidence_thresholds.items())
                ) or "(none)",
            )
        self._knowledge_cards = FAMILY_KNOWLEDGE_CARDS
        self._judge_exemplar_cards_manifest = _setting_text(
            JUDGE_EXEMPLAR_CARDS_MANIFEST_ENV,
            default="",
        )
        self._judge_exemplar_cards_by_class = _load_judge_exemplar_cards(
            self._judge_exemplar_cards_manifest,
        )
        self._judge_exemplar_cards_per_class = max(
            0,
            _int_env(
                JUDGE_EXEMPLAR_CARDS_PER_CLASS_ENV,
                2 if self._judge_exemplar_cards_by_class else 0,
            ),
        )
        self._judge_exemplar_card_crop_cache: Dict[str, CropArtifact] = {}
        critic_enabled = _policy_text(
            "escalation.judge_critic.enabled",
            "PREMIUM_ENABLE_JUDGE_CRITIC",
            default="true",
        ).lower()
        critic_mode = _policy_text(
            "escalation.judge_critic.mode",
            "PREMIUM_JUDGE_CRITIC_MODE",
            default="observe",
        ).lower()
        if critic_enabled in {"0", "false", "no", "off"}:
            critic_mode = "off"
        if critic_mode not in {"off", "observe", "active"}:
            logger.warning(
                "Invalid PREMIUM_JUDGE_CRITIC_MODE=%r; using observe",
                critic_mode,
            )
            critic_mode = "observe"
        self._judge_critic_mode = critic_mode
        self._judge_critic = JudgeCritic()
        self._experience_memory_policy = ExperienceMemoryPolicy.from_env()
        self._experience_retriever = ExperienceMemoryRetriever.from_policy(
            self._experience_memory_policy
        )
        qwen_codex_flow = _setting_text(QWEN_CODEX_JUDGE_FLOW_ENV, default="off").lower()
        self._qwen_codex_judge_flow_enabled = qwen_codex_flow in QWEN_CODEX_FLOW_ON_VALUES
        self._qwen_codex_compact_prompt_enabled = _bool_env(QWEN_CODEX_COMPACT_PROMPT_ENV, True)
        self._pipeline_profile = _setting_text(
            PIPELINE_PROFILE_ENV,
            default=TRUSTED_GEMINI_SONNET_PROFILE,
        ).lower()
        self._qwen_codex_single_primary_pass = _policy_bool(
            "escalation.qwen_codex.single_primary_pass",
            QWEN_CODEX_SINGLE_PRIMARY_PASS_ENV,
            self._vlm_provider == "lmstudio",
        )
        self._qwen_codex_parallel_primary_passes = _bool_env(
            QWEN_CODEX_PARALLEL_PRIMARY_PASSES_ENV,
            False,
        )
        self._local_council_enabled = _bool_env(LOCAL_COUNCIL_ENABLED_ENV, False)
        default_second_pass_provider = (
            "local_council"
            if self._local_council_enabled
            else "kimi"
            if self._vlm_provider == "lmstudio"
            else "qwen"
        )
        second_pass_provider = _policy_text(
            "escalation.qwen_codex.second_pass_provider",
            QWEN_CODEX_SECOND_PASS_PROVIDER_ENV,
            default=default_second_pass_provider,
        ).lower()
        if second_pass_provider in {"cloud", "gemini", "openrouter"}:
            second_pass_provider = "kimi"
        if second_pass_provider in {"local", "council", "local-council"}:
            second_pass_provider = "local_council"
        if second_pass_provider not in {"qwen", "kimi", "local_council"}:
            logger.warning(
                "Invalid %s=%r; using qwen",
                QWEN_CODEX_SECOND_PASS_PROVIDER_ENV,
                second_pass_provider,
            )
            second_pass_provider = "qwen"
        self._qwen_codex_second_pass_provider = second_pass_provider
        if second_pass_provider == "local_council":
            self._local_council_enabled = True
        self._local_council_acceptor_model = _setting_text(
            LOCAL_COUNCIL_ACCEPTOR_MODEL_ENV,
            default="qwen/qwen3-vl-8b",
        )
        self._local_council_rejector_model = _setting_text(
            LOCAL_COUNCIL_REJECTOR_MODEL_ENV,
            default="zai-org/glm-4.6v-flash",
        )
        self._local_council_max_tokens = _int_env(
            LOCAL_COUNCIL_MAX_TOKENS_ENV,
            700,
        )
        self._local_council_image_dim = _int_env(
            LOCAL_COUNCIL_IMAGE_DIM_ENV,
            900,
        )
        default_kimi_second_pass_policy = self._default_kimi_second_pass_policy()
        kimi_second_pass_policy = _policy_text(
            "escalation.qwen_codex.second_pass_policy",
            QWEN_CODEX_KIMI_SECOND_PASS_POLICY_ENV,
            default=default_kimi_second_pass_policy,
        ).lower()
        if kimi_second_pass_policy not in {
            "off",
            "all",
            "qwen_nonconfirm",
            "qwen_reject",
            "rare_defect_verifier",
        }:
            logger.warning(
                "Invalid %s=%r; using qwen_nonconfirm",
                QWEN_CODEX_KIMI_SECOND_PASS_POLICY_ENV,
                kimi_second_pass_policy,
            )
            kimi_second_pass_policy = "qwen_nonconfirm"
        self._qwen_codex_kimi_second_pass_policy = kimi_second_pass_policy
        default_second_pass_model = (
            "anthropic/claude-sonnet-5"
            if self._pipeline_profile == QWEN235B_SONNET_GUARDED_PROFILE
            else "google/gemini-3.1-pro-preview"
        )
        self._qwen_codex_second_pass_model = _policy_text(
            "escalation.qwen_codex.second_pass_model",
            QWEN_CODEX_SECOND_PASS_MODEL_ENV,
            default=_setting_text(
                QWEN_CODEX_KIMI_DISAGREEMENT_MODEL_ENV,
                default=default_second_pass_model,
            ),
        )
        second_pass_backend = _policy_text(
            "escalation.qwen_codex.second_pass_backend",
            QWEN_CODEX_SECOND_PASS_BACKEND_ENV,
            default=_cloud_model_default_backend(self._qwen_codex_second_pass_model),
        ).lower()
        if second_pass_backend not in {"ollama", "codex", "openrouter"}:
            logger.warning(
                "Invalid %s=%r; using openrouter",
                QWEN_CODEX_SECOND_PASS_BACKEND_ENV,
                second_pass_backend,
            )
            second_pass_backend = "openrouter"
        self._qwen_codex_second_pass_backend = second_pass_backend
        self._qwen_codex_second_pass_local_provider = _setting_text(
            QWEN_CODEX_SECOND_PASS_LOCAL_PROVIDER_ENV,
            default=self._codex_local_provider,
        ).lower()
        self._qwen_codex_kimi_disagreement_critic_enabled = _policy_bool(
            "escalation.qwen_codex.disagreement_critic_enabled",
            QWEN_CODEX_KIMI_DISAGREEMENT_CRITIC_ENV,
            self._vlm_provider == "lmstudio",
        )
        self._qwen_codex_kimi_disagreement_model = _policy_text(
            "escalation.qwen_codex.disagreement_critic_model",
            QWEN_CODEX_KIMI_DISAGREEMENT_MODEL_ENV,
            default="anthropic/claude-sonnet-5",
        )
        self._qwen_codex_kimi_disagreement_backend = _policy_text(
            "escalation.qwen_codex.disagreement_critic_backend",
            QWEN_CODEX_KIMI_DISAGREEMENT_BACKEND_ENV,
            default=_cloud_model_default_backend(self._qwen_codex_kimi_disagreement_model),
        ).lower()
        if self._qwen_codex_kimi_disagreement_backend not in {"ollama", "codex", "openrouter"}:
            logger.warning(
                "Invalid %s=%r; using openrouter",
                QWEN_CODEX_KIMI_DISAGREEMENT_BACKEND_ENV,
                self._qwen_codex_kimi_disagreement_backend,
            )
            self._qwen_codex_kimi_disagreement_backend = "openrouter"
        kimi_confirm_mode = _policy_text(
            "escalation.qwen_codex.kimi_confirm_mode",
            QWEN_CODEX_KIMI_CONFIRM_MODE_ENV,
            default="review",
        ).lower()
        if kimi_confirm_mode not in {"review", "confirm"}:
            logger.warning(
                "Invalid %s=%r; using review",
                QWEN_CODEX_KIMI_CONFIRM_MODE_ENV,
                kimi_confirm_mode,
            )
            kimi_confirm_mode = "review"
        self._qwen_codex_kimi_confirm_mode = kimi_confirm_mode
        self._qwen_codex_box_edit_lane_enabled = _bool_env(
            QWEN_CODEX_BOX_EDIT_LANE_ENV,
            False,
        )
        self._qwen_codex_box_edit_model = _setting_text(
            QWEN_CODEX_BOX_EDIT_MODEL_ENV,
            default=self._qwen_codex_second_pass_model or "google/gemini-3.1-pro-preview",
        )
        box_edit_backend = _setting_text(
            QWEN_CODEX_BOX_EDIT_BACKEND_ENV,
            default=_cloud_model_default_backend(self._qwen_codex_box_edit_model),
        ).lower()
        if box_edit_backend not in {"ollama", "codex", "openrouter"}:
            logger.warning(
                "Invalid %s=%r; using openrouter",
                QWEN_CODEX_BOX_EDIT_BACKEND_ENV,
                box_edit_backend,
            )
            box_edit_backend = "openrouter"
        self._qwen_codex_box_edit_backend = box_edit_backend
        self._qwen_codex_box_edit_local_provider = _setting_text(
            QWEN_CODEX_BOX_EDIT_LOCAL_PROVIDER_ENV,
            default=self._codex_local_provider,
        ).lower()
        self._qwen_codex_box_edit_max_tokens = _int_env(
            QWEN_CODEX_BOX_EDIT_MAX_TOKENS_ENV,
            1600,
        )
        self._qwen_codex_box_edit_image_dim = _int_env(
            QWEN_CODEX_BOX_EDIT_IMAGE_DIM_ENV,
            900,
        )
        self._surface_wear_human_audit_required = _bool_env(
            SURFACE_WEAR_HUMAN_AUDIT_REQUIRED_ENV,
            True,
        )
        self._pre_vlm_duplicate_compactor_enabled = _bool_env(
            PRE_VLM_DUPLICATE_COMPACTOR_ENV,
            False,
        )
        self._tear_chip_pre_vlm_prefilter_enabled = _bool_env(
            TEAR_CHIP_PRE_VLM_PREFILTER_ENV,
            False,
        )
        self._tear_chip_prefilter_edge_band = _float_env(
            TEAR_CHIP_PREFILTER_EDGE_BAND_ENV,
            0.08,
        )
        self._tear_chip_prefilter_max_area_frac = _float_env(
            TEAR_CHIP_PREFILTER_MAX_AREA_FRAC_ENV,
            0.025,
        )
        learned_pruning_mode = _setting_text(
            PRE_VLM_LEARNED_PRUNING_ENV,
            default="off",
        ).lower()
        if learned_pruning_mode not in {"off", "observe", "active"}:
            logger.warning(
                "Invalid %s=%r; disabling learned pre-VLM pruning",
                PRE_VLM_LEARNED_PRUNING_ENV,
                learned_pruning_mode,
            )
            learned_pruning_mode = "off"
        self._pre_vlm_learned_pruning_mode = learned_pruning_mode
        heuristic_mode = _setting_text(
            PRE_VLM_HEURISTICS_ENV,
            default="observe",
        ).lower()
        if heuristic_mode not in {"off", "observe", "active"}:
            logger.warning(
                "Invalid %s=%r; using observe",
                PRE_VLM_HEURISTICS_ENV,
                heuristic_mode,
            )
            heuristic_mode = "observe"
        self._pre_vlm_heuristic_mode = heuristic_mode
        self._pre_vlm_heuristic_promoted_rules = set(
            _csv_models(
                _setting_text(PRE_VLM_HEURISTIC_PROMOTED_RULES_ENV, default="")
            )
        )
        family_packet_mode = _setting_text(
            FAMILY_PACKET_PRUNING_ENV,
            default="observe",
        ).lower()
        if family_packet_mode not in {"off", "observe", "active"}:
            logger.warning(
                "Invalid %s=%r; using observe",
                FAMILY_PACKET_PRUNING_ENV,
                family_packet_mode,
            )
            family_packet_mode = "observe"
        self._family_packet_mode = family_packet_mode
        self._family_packet_max_members = max(
            0,
            _int_env(FAMILY_PACKET_MAX_MEMBERS_ENV, 8),
        )
        self._family_packet_mixed_max_members = max(
            0,
            _int_env(
                FAMILY_PACKET_MIXED_MAX_MEMBERS_ENV,
                8,
            ),
        )
        self._vlm_parallel_lanes_enabled = _bool_env(VLM_PARALLEL_LANES_ENV, False)
        self._vlm_parallel_qwen_limit = max(1, _int_env(VLM_PARALLEL_QWEN_ENV, 1))
        self._vlm_parallel_high_hit_limit = max(
            1,
            _int_env(VLM_PARALLEL_HIGH_HIT_ENV, min(3, self._vlm_parallel_qwen_limit)),
        )
        self._vlm_parallel_default_limit = max(
            1,
            _int_env(VLM_PARALLEL_DEFAULT_ENV, min(2, self._vlm_parallel_qwen_limit)),
        )
        self._vlm_parallel_rare_limit = max(1, _int_env(VLM_PARALLEL_RARE_ENV, 1))
        self._vlm_parallel_critic_limit = max(1, _int_env(VLM_PARALLEL_CRITIC_ENV, 1))
        self._vlm_parallel_critic_semaphore: Optional[asyncio.Semaphore] = None
        self._vlm_parallel_high_hit_classes = {
            _canonical_class_name(item)
            for item in _csv_models(
                _setting_text(
                    VLM_HIGH_HIT_LANE_CLASSES_ENV,
                    default=",".join(sorted(HIGH_HIT_LANE_DEFAULT_CLASSES)),
                )
            )
        }
        self._vlm_parallel_rare_classes = {
            _canonical_class_name(item)
            for item in _csv_models(
                _setting_text(
                    VLM_RARE_LANE_CLASSES_ENV,
                    default=",".join(sorted(RARE_LANE_DEFAULT_CLASSES)),
                )
            )
        }
        self._high_impact_missing_qa_enabled = _bool_env(
            HIGH_IMPACT_MISSING_QA_ENV,
            False,
        )
        self._high_impact_missing_qa_classes = set(
            _csv_models(
                _setting_text(
                    HIGH_IMPACT_MISSING_QA_CLASSES_ENV,
                    default="water_damage,staple_issue",
                )
            )
        )
        self._human_qa_large_model_triage_enabled = _bool_env(
            HUMAN_QA_LARGE_MODEL_TRIAGE_ENV,
            False,
        )
        progress_path = os.getenv(CANDIDATE_PROGRESS_JSONL_ENV, "").strip()
        self._candidate_progress_path = (
            Path(progress_path).expanduser() if progress_path else None
        )
        packet_dir = os.getenv(CANDIDATE_PROGRESS_PACKET_DIR_ENV, "").strip()
        if packet_dir:
            self._candidate_progress_packet_dir: Optional[Path] = Path(packet_dir).expanduser()
        elif self._candidate_progress_path is not None:
            self._candidate_progress_packet_dir = self._candidate_progress_path.parent / "visual_packets"
        else:
            self._candidate_progress_packet_dir = None
        task_dir = os.getenv(CANDIDATE_TASK_DIR_ENV, "").strip()
        if task_dir:
            self._candidate_task_dir: Optional[Path] = Path(task_dir).expanduser()
        elif self._candidate_progress_path is not None:
            self._candidate_task_dir = self._candidate_progress_path.parent / "candidate_tasks"
        else:
            self._candidate_task_dir = None
        self._candidate_progress_resume_enabled = _bool_env(
            CANDIDATE_PROGRESS_RESUME_ENV,
            False,
        )
        self._judge_json_repair_retries = _int_env(JUDGE_JSON_REPAIR_RETRIES_ENV, 1)
        self._apply_vlm_box_edits = _bool_env(APPLY_BOX_EDITS_ENV, True)
        self._verify_vlm_box_edits = _bool_env(BOX_EDIT_VERIFY_ENV, True)

    @property
    def auto_accept_enabled(self) -> bool:
        return self._auto_accept_calibrator.enabled

    @property
    def auto_accept_policy_version(self) -> Optional[str]:
        return self._auto_accept_calibrator.policy_version

    @property
    def knowledge_card_set_id(self) -> str:
        return KNOWLEDGE_CARD_SET_ID

    @property
    def knowledge_card_schema_version(self) -> str:
        return KNOWLEDGE_CARD_SCHEMA_VERSION

    def _describe_classes(self) -> Set[str]:
        classes = judge_policy.resolve_list(
            "describe.classes",
            env_names=["VLM_DESCRIBE_CLASSES", "GEMMA_DESCRIBE_CLASSES"],
        )
        if classes:
            return set(classes)
        raw = _setting_text(
            "VLM_DESCRIBE_CLASSES",
            "GEMMA_DESCRIBE_CLASSES",
            default="",
        )
        return {c.strip() for c in raw.split(",") if c.strip()}

    def _default_kimi_second_pass_policy(self) -> str:
        if self._pipeline_profile == QWEN235B_SONNET_GUARDED_PROFILE:
            return "rare_defect_verifier"
        if self._pipeline_profile == PRODUCT_LATENCY_GUARDED_PROFILE:
            return "qwen_nonconfirm"
        if self._pipeline_profile in {
            TRUSTED_GEMINI_SONNET_PROFILE,
            EXPERIMENTAL_LOCAL_COUNCIL_PROFILE,
        }:
            return "all"
        return "all" if self._vlm_provider == "lmstudio" else "qwen_nonconfirm"

    def judge_call_cap_config(self) -> tuple[Optional[int], Optional[str]]:
        env_name = EMERGENCY_MAX_JUDGE_CALLS_ENV
        raw = os.getenv(env_name, "").strip()
        if not raw:
            env_name = MAX_JUDGE_CALLS_ENV
            raw = os.getenv(env_name, "").strip()
        if not raw:
            return None, None
        try:
            return max(0, int(raw)), env_name
        except ValueError:
            logger.warning(
                "Invalid %s=%r; running local VLM review uncapped",
                env_name,
                raw,
            )
            return None, None

    def judge_call_cap_per_view(self) -> Optional[int]:
        return self.judge_call_cap_config()[0]

    async def analyze_view(
        self,
        detections: List[Dict[str, Any]],
        view: ViewSlot,
        img_w: int,
        img_h: int,
        image_id: str,
        max_judge_calls: Optional[int] = None,
        staged_triage_active: bool = False,
        _scheduled_chunk: bool = False,
    ) -> ViewLaneOutcome:
        if staged_triage_active and not _scheduled_chunk:
            configured = max_judge_calls
            if configured is None:
                configured = self.judge_call_cap_per_view()
            batch_size = max(1, configured) if configured is not None else 64
            if len(detections) > batch_size:
                combined = ViewLaneOutcome()
                self._write_candidate_progress({
                    "event": "scheduled_view_started", "schema_version": "candidate_progress.v1",
                    "timestamp": self._candidate_progress_timestamp(), "image_id": image_id,
                    "view": view.value, "candidate_count": len(detections),
                    "scheduling_batch_size": batch_size,
                })
                for offset in range(0, len(detections), batch_size):
                    chunk = await self.analyze_view(
                        detections[offset:offset + batch_size], view, img_w, img_h,
                        image_id, max_judge_calls=None, staged_triage_active=True,
                        _scheduled_chunk=True,
                    )
                    combined.absorb(chunk)
                self._write_candidate_progress({
                    "event": "scheduled_view_completed", "schema_version": "candidate_progress.v1",
                    "timestamp": self._candidate_progress_timestamp(), "image_id": image_id,
                    "view": view.value, "candidate_count": len(detections),
                })
                return combined
        outcome = ViewLaneOutcome()
        self._annotate_overlap_clusters(detections, view=view)
        family_packet_plan = annotate_family_packets(
            detections,
            view=view.value,
            image_width=img_w,
            image_height=img_h,
            mode=(
                "active"
                if staged_triage_active and self._family_packet_mode != "off"
                else self._family_packet_mode
            ),
            max_members=self._family_packet_max_members,
            mixed_max_members=self._family_packet_mixed_max_members,
        )
        heuristic_plan = annotate_pre_vlm_heuristics(
            detections,
            image_width=img_w,
            image_height=img_h,
            mode="observe" if staged_triage_active else self._pre_vlm_heuristic_mode,
            promoted_rules=sorted(self._pre_vlm_heuristic_promoted_rules),
        )
        if heuristic_plan.get("active_suppressed_count") and not staged_triage_active:
            family_packet_plan = annotate_family_packets(
                detections,
                view=view.value,
                image_width=img_w,
                image_height=img_h,
                mode=self._family_packet_mode,
                max_members=self._family_packet_max_members,
                mixed_max_members=self._family_packet_mixed_max_members,
            )
        if staged_triage_active:
            # All non-deferred geometry groups enter visual review. Existing
            # confidence, heuristic, and call-cap filters cannot mark them clean.
            ranked_ids = {str(row["detection_id"]) for row in detections}
        else:
            self._annotate_pre_vlm_filters(
                detections,
                view=view,
                img_w=img_w,
                img_h=img_h,
            )
            ranked_ids = self._select_judge_ids(detections, max_calls=max_judge_calls)
        resume_by_id, resume_by_signature = self._candidate_progress_resume_records(
            image_id=image_id,
            view=view,
        )
        lane_plan = self._candidate_lane_plan(detections, ranked_ids)
        for index, detection in enumerate(detections, start=1):
            detection["_candidate_progress_index"] = index
            detection["_candidate_progress_total"] = len(detections)
        packet_groups = active_packet_groups(detections, ranked_ids)
        packet_by_member: Dict[str, tuple[str, List[Dict[str, Any]]]] = {}
        for packet_id, members in packet_groups.items():
            has_resume = any(
                str(member.get("detection_id") or "") in resume_by_id
                or self._candidate_progress_signature(member) in resume_by_signature
                for member in members
            )
            if has_resume:
                continue
            for member in members:
                packet_by_member[str(member.get("detection_id") or "")] = (
                    packet_id,
                    members,
                )
        self._write_candidate_progress(
            {
                "event": "view_started",
                "scheduled_chunk": _scheduled_chunk,
                "schema_version": "candidate_progress.v1",
                "timestamp": self._candidate_progress_timestamp(),
                "image_id": image_id,
                "view": view.value,
                "candidate_count": len(detections),
                "selected_judge_count": len(ranked_ids),
                "family_packet_plan": family_packet_plan,
                "pre_vlm_heuristic_plan": heuristic_plan,
                "resume_enabled": (
                    self._candidate_progress_resume_enabled
                    or CANDIDATE_PROGRESS_PATH.get() is not None
                ),
                "parallel_lanes_enabled": self._vlm_parallel_lanes_enabled,
                "candidate_lane_plan": lane_plan,
            }
        )

        pending_tasks: List[asyncio.Task[CandidateLaneTaskResult]] = []
        processed_packet_members: Set[str] = set()
        global_semaphore = (
            asyncio.Semaphore(self._vlm_parallel_qwen_limit)
            if self._vlm_parallel_lanes_enabled
            else None
        )
        lane_semaphores: Dict[str, asyncio.Semaphore] = {}
        if self._vlm_parallel_lanes_enabled:
            lane_names = {self._candidate_vlm_lane_name(detection) for detection in detections}
            lane_semaphores = {
                lane_name: asyncio.Semaphore(self._candidate_vlm_lane_limit(lane_name))
                for lane_name in lane_names
            }

        for index, detection in enumerate(detections, start=1):
            detection["_candidate_progress_index"] = index
            detection["_candidate_progress_total"] = len(detections)
            detection_id = str(detection.get("detection_id") or "")
            if detection_id in processed_packet_members:
                continue
            packet_entry = packet_by_member.get(detection_id)
            if packet_entry is not None:
                packet_id, packet_members = packet_entry
                packet_results = await self._run_family_packet_analysis(
                    packet_id=packet_id,
                    detections=packet_members,
                    view=view,
                    img_w=img_w,
                    img_h=img_h,
                    image_id=image_id,
                )
                for result in sorted(packet_results, key=lambda item: item.index):
                    self._record_detection_outcome(
                        outcome=outcome,
                        detection=result.detection,
                        family_result=result.family_result,
                        enriched=result.enriched,
                        review_candidate=result.review_candidate,
                        judge=result.judge,
                    )
                processed_packet_members.update(
                    str(member.get("detection_id") or "") for member in packet_members
                )
                continue
            crop = self._crop_service.get(detection["crop_key"])
            should_judge = detection["detection_id"] in ranked_ids
            progress_base = self._candidate_progress_base(
                detection=detection,
                index=index,
                total=len(detections),
                view=view,
                image_id=image_id,
                should_judge=should_judge,
            )

            resumed = self._candidate_progress_resume_payload(
                detection=detection,
                resume_by_id=resume_by_id,
                resume_by_signature=resume_by_signature,
            )
            if resumed is not None:
                family_result, enriched, review_candidate, judge = resumed
                self._record_detection_outcome(
                    outcome=outcome,
                    detection=detection,
                    family_result=family_result,
                    enriched=enriched,
                    review_candidate=review_candidate,
                    judge=judge,
                )
                self._write_candidate_progress(
                    {
                        **progress_base,
                        "event": "candidate_resumed",
                        "timestamp": self._candidate_progress_timestamp(),
                        "status": self._candidate_progress_status(enriched, review_candidate),
                        "vlm_verdict": self._qwen_codex_verdict(judge),
                        "judge_call_count": int((judge or {}).get("judge_call_count") or 0),
                    }
                )
                self._write_candidate_task_artifact(
                    {
                        **progress_base,
                        "event": "candidate_resumed",
                        "status": self._candidate_progress_status(enriched, review_candidate),
                        "vlm_verdict": self._qwen_codex_verdict(judge),
                        "judge_call_count": int((judge or {}).get("judge_call_count") or 0),
                    }
                )
                continue

            if self._vlm_parallel_lanes_enabled:
                lane_name = str(progress_base.get("vlm_lane") or "default")
                pending_tasks.append(
                    asyncio.create_task(
                        self._run_candidate_analysis_task(
                            detection=detection,
                            crop=crop,
                            progress_base=progress_base,
                            view=view,
                            img_w=img_w,
                            img_h=img_h,
                            image_id=image_id,
                            should_judge=should_judge,
                            semaphores=self._candidate_parallel_semaphores(
                                should_judge=should_judge,
                                lane_name=lane_name,
                                global_semaphore=global_semaphore,
                                lane_semaphores=lane_semaphores,
                            ),
                        )
                    )
                )
                continue

            result = await self._run_candidate_analysis_task(
                detection=detection,
                crop=crop,
                progress_base=progress_base,
                view=view,
                img_w=img_w,
                img_h=img_h,
                image_id=image_id,
                should_judge=should_judge,
            )
            self._record_detection_outcome(
                outcome=outcome,
                detection=result.detection,
                family_result=result.family_result,
                enriched=result.enriched,
                review_candidate=result.review_candidate,
                judge=result.judge,
            )

        if pending_tasks:
            gathered = await asyncio.gather(*pending_tasks, return_exceptions=True)
            first_error: Optional[BaseException] = None
            completed_results: List[CandidateLaneTaskResult] = []
            for item in gathered:
                if isinstance(item, BaseException):
                    if first_error is None:
                        first_error = item
                    continue
                completed_results.append(item)
            for result in sorted(completed_results, key=lambda item: item.index):
                self._record_detection_outcome(
                    outcome=outcome,
                    detection=result.detection,
                    family_result=result.family_result,
                    enriched=result.enriched,
                    review_candidate=result.review_candidate,
                    judge=result.judge,
                )
            if first_error is not None:
                raise first_error
        self._consolidate_family_packet_outcome(outcome)
        if diagnostics_enabled():
            append_stage_ledger(
                build_candidate_disposition_rows(
                    image_id=image_id,
                    view=view.value,
                    detections=detections,
                    accepted=outcome.accepted_detections,
                    review=outcome.review_detections,
                )
            )
        self._write_candidate_progress(
            {
                "event": "view_completed",
                "scheduled_chunk": _scheduled_chunk,
                "schema_version": "candidate_progress.v1",
                "timestamp": self._candidate_progress_timestamp(),
                "image_id": image_id,
                "view": view.value,
                "candidate_count": len(detections),
                "accepted_count": len(outcome.accepted_detections),
                "review_count": len(outcome.review_detections),
                "vlm_calls": outcome.vlm_calls,
                "vlm_successes": outcome.vlm_successes,
                "vlm_failures": outcome.vlm_failures,
                "vlm_ms": round(outcome.vlm_ms, 1),
                "parallel_lanes_enabled": self._vlm_parallel_lanes_enabled,
                "candidate_lane_plan": lane_plan,
                "duplicate_route_summary": self._duplicate_route_summary(detections),
                "family_packet_plan": family_packet_plan,
                "pre_vlm_heuristic_plan": heuristic_plan,
            }
        )
        return outcome

    def _record_detection_outcome(
        self,
        *,
        outcome: ViewLaneOutcome,
        detection: Dict[str, Any],
        family_result: FamilyResult,
        enriched: Optional[Dict[str, Any]],
        review_candidate: Optional[Dict[str, Any]],
        judge: Optional[Dict[str, Any]],
    ) -> None:
        outcome.family_results.append(family_result)
        analyzed = enriched or review_candidate or {}
        if detection.get("vlm_judge_skipped_by_confidence_floor"):
            outcome.vlm_skipped_by_confidence_floor += 1
        if detection.get("vlm_judge_skipped_by_call_cap"):
            outcome.vlm_skipped_by_call_cap += 1
        outcome.vlm_calls += max(
            0,
            int(detection.get("family_packet_failed_call_count") or 0),
        )
        judge_attempted = bool(analyzed.get("vlm_judge_attempted"))
        if judge is not None or judge_attempted:
            if judge is not None and "judge_call_count" in judge:
                outcome.vlm_calls += max(0, int(judge.get("judge_call_count") or 0))
            else:
                outcome.vlm_calls += 1
        if judge is not None:
            outcome.vlm_ms += float(judge.get("latency_ms", 0.0))
            for model, count in (judge.get("parse_failures_by_model") or {}).items():
                outcome.vlm_parse_failures_by_model[str(model)] = (
                    outcome.vlm_parse_failures_by_model.get(str(model), 0)
                    + int(count)
                )
            if str(judge.get("reason") or "").strip() == "judge_json_parse_failed":
                terminal = judge.get("parse_failures_by_model") or {
                    str(judge.get("judge_model") or "unknown"): 1
                }
                for model, count in terminal.items():
                    outcome.vlm_terminal_parse_failures_by_model[str(model)] = (
                        outcome.vlm_terminal_parse_failures_by_model.get(str(model), 0)
                        + int(count)
                    )
            # vlm_failures counts non-terminal verdicts (review_rebox_reclass,
            # uncertain), not transport/API errors; those raise before a judge
            # dict exists and land in the elif branch below.
            if str(judge.get("verdict") or "").lower() in {"confirm", "reject"}:
                outcome.vlm_successes += 1
            else:
                outcome.vlm_failures += 1
            critic_severity = str(judge.get("judge_critic_severity") or "").lower()
            if critic_severity == "pass":
                outcome.judge_critic_pass += 1
            elif critic_severity == "warn":
                outcome.judge_critic_warn += 1
            if judge.get("judge_critic_force_review"):
                outcome.judge_critic_force_review += 1
            if judge.get("judge_critic_force_reject"):
                outcome.judge_critic_force_reject += 1
            shadow_judge = judge.get("shadow_memory_judge")
            if isinstance(shadow_judge, dict):
                outcome.shadow_memory_judge_calls += 1
                outcome.shadow_memory_judge_ms += float(shadow_judge.get("latency_ms", 0.0))
                if str(shadow_judge.get("verdict") or "").lower() in {"confirm", "reject"}:
                    outcome.shadow_memory_judge_successes += 1
                else:
                    outcome.shadow_memory_judge_failures += 1
        elif judge_attempted:
            outcome.vlm_failures += 1
        if enriched is not None:
            outcome.accepted_detections.append(enriched)
        if review_candidate is not None:
            outcome.review_detections.append(review_candidate)

    def _consolidate_family_packet_outcome(self, outcome: ViewLaneOutcome) -> None:
        """Collapse only judge-confirmed continuous groups in active packet mode."""

        if self._family_packet_mode != "active":
            return
        groups: Dict[tuple[str, str], List[Dict[str, Any]]] = {}
        for detection in outcome.accepted_detections:
            if detection.get("family_packet_consolidation_eligible") is not True:
                continue
            if str(detection.get("family_packet_relationship") or "") != (
                "same_continuous_defect"
            ):
                continue
            packet_id = str(detection.get("family_packet_id") or "")
            continuous_id = str(
                detection.get("family_packet_continuous_group_id") or ""
            )
            if (
                packet_id
                and continuous_id
                and str(detection.get("final_continuous_defect_id") or "")
                == continuous_id
            ):
                groups.setdefault((packet_id, continuous_id), []).append(detection)

        merged_ids: Set[str] = set()
        for (packet_id, continuous_id), members in groups.items():
            if len(members) < 2:
                continue
            canonical_ids = {
                str(member.get("family_packet_canonical_candidate_id") or "")
                for member in members
            }
            if len(canonical_ids) != 1:
                for member in members:
                    member["family_packet_consolidation_skipped"] = (
                        "canonical_candidate_mismatch"
                    )
                continue
            canonical_id = next(iter(canonical_ids))
            canonical = next(
                (
                    member
                    for member in members
                    if str(member.get("detection_id") or "") == canonical_id
                ),
                None,
            )
            if canonical is None:
                for member in members:
                    member["family_packet_consolidation_skipped"] = (
                        "canonical_candidate_not_accepted"
                    )
                continue
            member_ids = sorted(str(member.get("detection_id") or "") for member in members)
            canonical["final_continuous_defect_member_ids"] = member_ids
            canonical["final_continuous_defect_id"] = continuous_id
            canonical["family_packet_final_report_canonical"] = True
            for member in members:
                detection_id = str(member.get("detection_id") or "")
                if detection_id == canonical_id:
                    continue
                member["vlm_merged_duplicate"] = True
                member["family_packet_final_report_merged"] = True
                member["duplicate_action"] = "family_packet_merge_duplicate"
                member["duplicate_route"] = "family_packet_merged_duplicate"
                member["duplicate_route_reason"] = "same_continuous_defect"
                member["canonical_candidate_id"] = canonical_id
                member["vlm_review_recommended"] = False
                merged_ids.add(detection_id)
                outcome.review_detections.append(member)
                self._write_candidate_progress(
                    {
                        "event": "family_packet_final_merged",
                        "schema_version": "candidate_progress.v1",
                        "timestamp": self._candidate_progress_timestamp(),
                        "family_packet_id": packet_id,
                        "final_continuous_defect_id": continuous_id,
                        "detection_id": detection_id,
                        "canonical_candidate_id": canonical_id,
                    }
                )
        if merged_ids:
            outcome.accepted_detections = [
                detection
                for detection in outcome.accepted_detections
                if str(detection.get("detection_id") or "") not in merged_ids
            ]

    async def _run_candidate_analysis_task(
        self,
        *,
        detection: Dict[str, Any],
        crop: Optional[CropArtifact],
        progress_base: Dict[str, Any],
        view: ViewSlot,
        img_w: int,
        img_h: int,
        image_id: str,
        should_judge: bool,
        semaphores: Optional[List[Optional[asyncio.Semaphore]]] = None,
    ) -> CandidateLaneTaskResult:
        self._write_candidate_progress(
            {
                **progress_base,
                "event": "candidate_started",
                "timestamp": self._candidate_progress_timestamp(),
            }
        )
        self._write_candidate_task_artifact(
            {
                **progress_base,
                "status": "started",
                "event": "candidate_started",
            }
        )
        candidate_t0 = time.perf_counter()
        try:
            async with _AsyncSemaphoreGroup(semaphores or []):
                family_result, enriched, review_candidate, judge = await self._analyze_detection(
                    detection=detection,
                    crop=crop,
                    family_bucket=family_bucket_for_class(detection["class_name"]),
                    view=view,
                    img_w=img_w,
                    img_h=img_h,
                    image_id=image_id,
                    should_judge=should_judge,
                )
        except (Exception, asyncio.CancelledError) as caught:
            # A cancellation that is not this task's own (a call dropped under the candidate)
            # is the candidate's failure; as_call_failure re-raises a real cancellation.
            exc = as_call_failure(caught, "candidate analysis")
            failure_row = {
                **progress_base,
                "event": "candidate_failed",
                "status": "failed",
                "timestamp": self._candidate_progress_timestamp(),
                "elapsed_ms": round((time.perf_counter() - candidate_t0) * 1000, 1),
                "error_type": type(caught).__name__,
                "error": str(exc),
            }
            self._write_candidate_progress(failure_row)
            self._write_candidate_task_artifact(failure_row)
            raise exc

        elapsed_ms = round((time.perf_counter() - candidate_t0) * 1000, 1)
        completed_row = self._candidate_progress_completed_row(
            base=progress_base,
            family_result=family_result,
            enriched=enriched,
            review_candidate=review_candidate,
            judge=judge,
            elapsed_ms=elapsed_ms,
        )
        self._write_candidate_progress(completed_row)
        self._write_candidate_task_artifact(
            {
                **completed_row,
                "status": completed_row.get("status", "completed"),
            }
        )
        return CandidateLaneTaskResult(
            index=int(progress_base.get("candidate_index") or 0),
            detection=detection,
            progress_base=progress_base,
            family_result=family_result,
            enriched=enriched,
            review_candidate=review_candidate,
            judge=judge,
            elapsed_ms=elapsed_ms,
            completed_row=completed_row,
        )

    async def _run_precomputed_candidate_analysis_task(
        self,
        *,
        detection: Dict[str, Any],
        crop: Optional[CropArtifact],
        progress_base: Dict[str, Any],
        view: ViewSlot,
        img_w: int,
        img_h: int,
        image_id: str,
        judge: Dict[str, Any],
    ) -> CandidateLaneTaskResult:
        self._write_candidate_progress(
            {
                **progress_base,
                "event": "candidate_started",
                "timestamp": self._candidate_progress_timestamp(),
                "family_packet_shared_call": True,
            }
        )
        candidate_t0 = time.perf_counter()
        family_result, enriched, review_candidate, applied_judge = await self._analyze_detection(
            detection=detection,
            crop=crop,
            family_bucket=family_bucket_for_class(detection["class_name"]),
            view=view,
            img_w=img_w,
            img_h=img_h,
            image_id=image_id,
            should_judge=False,
            precomputed_judge=judge,
        )
        elapsed_ms = round((time.perf_counter() - candidate_t0) * 1000, 1)
        completed_row = self._candidate_progress_completed_row(
            base=progress_base,
            family_result=family_result,
            enriched=enriched,
            review_candidate=review_candidate,
            judge=applied_judge,
            elapsed_ms=elapsed_ms,
        )
        self._write_candidate_progress(completed_row)
        self._write_candidate_task_artifact(
            {**completed_row, "status": completed_row.get("status", "completed")}
        )
        return CandidateLaneTaskResult(
            index=int(progress_base.get("candidate_index") or 0),
            detection=detection,
            progress_base=progress_base,
            family_result=family_result,
            enriched=enriched,
            review_candidate=review_candidate,
            judge=applied_judge,
            elapsed_ms=elapsed_ms,
            completed_row=completed_row,
        )

    async def _judge_family_packet(
        self,
        *,
        packet_id: str,
        detections: List[Dict[str, Any]],
        crops: List[CropArtifact],
        view: ViewSlot,
    ) -> tuple[Optional[Dict[str, Dict[str, Any]]], str, int]:
        expected_ids = [str(row.get("detection_id") or "") for row in detections]
        if len(crops) != len(detections) or not all(crops):
            return None, "packet_crop_coverage_mismatch", 0
        if self._vlm_provider == "openrouter" and not self._openrouter_api_key:
            return None, "packet_openrouter_api_key_missing", 0

        members = [
            self._judge_images(detection, crop)
            for detection, crop in zip(detections, crops)
        ]
        visual_crops = [image for images in members for image in images]
        prompt = packet_prompt(
            packet_id,
            detections,
            family_guidance=COMPACT_CLASS_HINTS,
            image_counts=[len(images) for images in members],
        )
        leader = detections[0]
        packet_token_budget = packet_max_tokens(
            len(detections),
            configured_floor=self._judge_max_tokens,
        )
        call_counter = {"count": 0}
        t0 = time.perf_counter()
        try:
            raw, parse_failures, model_used = await self._invoke_judge_vlm(
                detection=leader,
                crop=visual_crops[0],
                prompt=prompt,
                visual_crops=visual_crops,
                max_tokens=packet_token_budget,
                json_schema=PACKET_JSON_SCHEMA,
                packet_repair_prompt=prompt,
                packet_expected_ids=expected_ids,
                call_counter=call_counter,
            )
        except OpenRouterJobBudgetExceeded:
            raise
        except Exception as exc:  # fail closed to the established per-box path
            return (
                None,
                f"packet_call_failed:{type(exc).__name__}",
                max(1, int(call_counter.get("count") or 0)),
            )
        packet_call_count = max(
            1,
            int(call_counter.get("count") or 0),
            1 + sum(int(value) for value in parse_failures.values()),
        )
        payload = _parse_json(raw)
        member_rows, validation_error = validate_packet_response(
            payload,
            expected_ids,
            schema_version=PACKET_SCHEMA_VERSION,
            packet_id=packet_id,
            view=view.value,
        )
        if (
            member_rows is None
            and packet_response_has_recoverable_verdicts(payload, expected_ids)
        ):
            repair_prompt = packet_semantic_repair_prompt(
                original_prompt=prompt,
                raw_response=raw,
                validation_error=validation_error or "packet_response_invalid",
            )
            try:
                repaired_raw, repaired_parse_failures, repaired_model = (
                    await self._invoke_judge_vlm(
                        detection=leader,
                        crop=visual_crops[0],
                        prompt=repair_prompt,
                        visual_crops=[],
                        max_tokens=packet_token_budget,
                        json_schema=PACKET_JSON_SCHEMA,
                        call_counter=call_counter,
                        text_only=True,
                        allow_json_repair=False,
                    )
                )
            except OpenRouterJobBudgetExceeded:
                raise
            except Exception as exc:  # fail closed to visual split fallback
                return (
                    None,
                    f"packet_semantic_repair_failed:{type(exc).__name__}",
                    max(1, int(call_counter.get("count") or 0)),
                )
            for model, count in repaired_parse_failures.items():
                parse_failures[model] = parse_failures.get(model, 0) + int(count)
            if repaired_model:
                model_used = repaired_model
            raw = repaired_raw
            payload = _parse_json(repaired_raw)
            member_rows, validation_error = validate_packet_response(
                payload,
                expected_ids,
                schema_version=PACKET_SCHEMA_VERSION,
                packet_id=packet_id,
                view=view.value,
            )
        packet_call_count = max(
            packet_call_count,
            int(call_counter.get("count") or 0),
        )
        if member_rows is None:
            return None, validation_error or "packet_response_invalid", packet_call_count
        annotate_packet_consolidation_eligibility(member_rows, detections)

        total_latency_ms = (time.perf_counter() - t0) * 1000
        judges: Dict[str, Dict[str, Any]] = {}
        for index, detection in enumerate(detections):
            detection_id = str(detection.get("detection_id") or "")
            member = member_rows[detection_id]
            family_bucket = family_bucket_for_class(str(detection.get("class_name") or ""))
            family_card = self._knowledge_cards.get(family_bucket.value)
            context_crop = members[index][0]
            judge = self._normalize_judge_response(
                member,
                detection,
                family_card,
                total_latency_ms if index == 0 else 0.0,
                crop=context_crop,
            )
            if member.get("family_packet_excluded_reclassification"):
                judge["verdict"] = "review_rebox_reclass"
                judge["review_recommended"] = True
                judge["review_reasons"] = sorted(
                    {
                        *(
                            str(value)
                            for value in (judge.get("review_reasons") or [])
                            if value
                        ),
                        "excluded_family_reclassification_requires_review",
                    }
                )
            judge.update(
                {
                    "family_packet_id": packet_id,
                    "family_packet_schema_version": PACKET_SCHEMA_VERSION,
                    "family_packet_member_ids": expected_ids,
                    "family_packet_relationship": str(member["relationship"]),
                    "family_packet_canonical_candidate_id": str(
                        member.get("canonical_candidate_id") or ""
                    ),
                    "family_packet_continuous_group_id": str(
                        member.get("family_packet_continuous_group_id") or ""
                    ),
                    "family_packet_consolidation_eligible": bool(
                        member.get("family_packet_consolidation_eligible")
                    ),
                    "family_packet_effective_family": str(
                        member.get("effective_family") or ""
                    ),
                    "final_continuous_defect_id": str(
                        member.get("final_continuous_defect_id") or detection_id
                    ),
                    "family_packet_shared_call": True,
                    "family_packet_max_tokens": packet_token_budget,
                    "judge_packet_id": packet_id,
                    "judge_packet_schema_version": PACKET_SCHEMA_VERSION,
                    "judge_role": "cluster_packet_primary",
                    "judge_role_label": "cluster-packet-primary",
                    "judge_stage": "family_packet_primary",
                    "judge_visual_pass": "family_packet",
                    "judge_call_count": packet_call_count if index == 0 else 0,
                    "judge_calls_by_role": (
                        {"cluster_packet_primary": packet_call_count}
                        if index == 0
                        else {}
                    ),
                    "judge_timing_by_role": (
                        {"cluster_packet_primary": total_latency_ms} if index == 0 else {}
                    ),
                    "latency_ms": total_latency_ms if index == 0 else 0.0,
                    "parse_failures_by_model": parse_failures if index == 0 else {},
                    "judge_model": model_used or self._qwen_model,
                    "judge_provider": self._local_vlm_provider_label(),
                    "pipeline_profile": self._pipeline_profile,
                }
            )
            self._qwen_codex_apply_family_safety_guards(judge, detection)
            judges[detection_id] = judge
        return judges, "", packet_call_count

    async def _run_family_packet_per_box_fallback(
        self,
        *,
        detections: List[Dict[str, Any]],
        crops: List[Optional[CropArtifact]],
        view: ViewSlot,
        img_w: int,
        img_h: int,
        image_id: str,
        fallback_reason: str,
        packet_call_count: int,
    ) -> List[CandidateLaneTaskResult]:
        results: List[CandidateLaneTaskResult] = []
        for member_index, (detection, crop) in enumerate(zip(detections, crops)):
            detection["family_packet_fallback_reason"] = fallback_reason
            if member_index == 0:
                detection["family_packet_failed_call_count"] = int(
                    detection.get("family_packet_failed_call_count") or 0
                ) + max(0, packet_call_count)
            progress_base = self._candidate_progress_base(
                detection=detection,
                index=int(detection.get("_candidate_progress_index") or 0),
                total=int(detection.get("_candidate_progress_total") or len(detections)),
                view=view,
                image_id=image_id,
                should_judge=True,
            )
            results.append(
                await self._run_candidate_analysis_task(
                    detection=detection,
                    crop=crop,
                    progress_base=progress_base,
                    view=view,
                    img_w=img_w,
                    img_h=img_h,
                    image_id=image_id,
                    should_judge=True,
                )
            )
        return results

    async def _run_family_packet_analysis(
        self,
        *,
        packet_id: str,
        detections: List[Dict[str, Any]],
        view: ViewSlot,
        img_w: int,
        img_h: int,
        image_id: str,
        split_depth: int = 0,
        parent_packet_id: str = "",
    ) -> List[CandidateLaneTaskResult]:
        crops = [self._crop_service.get(str(row.get("crop_key") or "")) for row in detections]
        self._write_candidate_progress(
            {
                "event": "family_packet_started",
                "schema_version": "candidate_progress.v1",
                "timestamp": self._candidate_progress_timestamp(),
                "image_id": image_id,
                "view": view.value,
                "family_packet_id": packet_id,
                "family_packet_member_ids": [
                    str(row.get("detection_id") or "") for row in detections
                ],
                "family_packet_member_count": len(detections),
                "family_packet_parent_id": parent_packet_id,
                "family_packet_split_depth": split_depth,
            }
        )
        judges, fallback_reason, packet_call_count = await self._judge_family_packet(
            packet_id=packet_id,
            detections=detections,
            crops=[crop for crop in crops if crop is not None],
            view=view,
        )
        results: List[CandidateLaneTaskResult] = []
        call_ids = [
            packet_call_id(packet_id, depth=split_depth, ordinal=ordinal)
            for ordinal in range(1, packet_call_count + 1)
        ]
        self._write_candidate_progress(
            {
                "event": "family_packet_call_summary",
                "schema_version": "candidate_progress.v1",
                "timestamp": self._candidate_progress_timestamp(),
                "image_id": image_id,
                "view": view.value,
                "family_packet_id": packet_id,
                "family_packet_parent_id": parent_packet_id,
                "family_packet_split_depth": split_depth,
                "family_packet_call_ids": call_ids,
                "judge_call_count": packet_call_count,
                "status": "valid" if judges is not None else "failed",
                "failure_reason": fallback_reason,
            }
        )
        if judges is None:
            self._write_candidate_progress(
                {
                    "event": "family_packet_fallback",
                    "schema_version": "candidate_progress.v1",
                    "timestamp": self._candidate_progress_timestamp(),
                    "image_id": image_id,
                    "view": view.value,
                    "family_packet_id": packet_id,
                    "family_packet_parent_id": parent_packet_id,
                    "family_packet_split_depth": split_depth,
                    "family_packet_fallback_reason": fallback_reason,
                    "judge_call_count": packet_call_count,
                    "family_packet_call_ids": call_ids,
                }
            )
            if split_depth == 0 and len(detections) > 2:
                ordered = sorted(
                    zip(detections, crops),
                    key=lambda item: str(item[0].get("detection_id") or ""),
                )
                midpoint = (len(ordered) + 1) // 2
                halves = [ordered[:midpoint], ordered[midpoint:]]
                detections[0]["family_packet_failed_call_count"] = int(
                    detections[0].get("family_packet_failed_call_count") or 0
                ) + max(0, packet_call_count)
                child_rows = []
                for child_index, half in enumerate(halves, start=1):
                    half_detections = [item[0] for item in half]
                    half_crops = [item[1] for item in half]
                    child_id = packet_split_child_id(
                        packet_id,
                        depth=1,
                        child_index=child_index,
                        member_ids=[
                            str(row.get("detection_id") or "")
                            for row in half_detections
                        ],
                    )
                    child_rows.append(
                        {
                            "packet_id": child_id,
                            "member_ids": [
                                str(row.get("detection_id") or "")
                                for row in half_detections
                            ],
                        }
                    )
                    for row in half_detections:
                        row["family_packet_original_id"] = packet_id
                        row["family_packet_parent_id"] = packet_id
                        row["family_packet_split_depth"] = 1
                        row["family_packet_severed_context"] = True
                    if len(half_detections) >= 2:
                        results.extend(
                            await self._run_family_packet_analysis(
                                packet_id=child_id,
                                detections=half_detections,
                                view=view,
                                img_w=img_w,
                                img_h=img_h,
                                image_id=image_id,
                                split_depth=1,
                                parent_packet_id=packet_id,
                            )
                        )
                    else:
                        results.extend(
                            await self._run_family_packet_per_box_fallback(
                                detections=half_detections,
                                crops=half_crops,
                                view=view,
                                img_w=img_w,
                                img_h=img_h,
                                image_id=image_id,
                                fallback_reason="packet_split_singleton",
                                packet_call_count=0,
                            )
                        )
                self._write_candidate_progress(
                    {
                        "event": "family_packet_split",
                        "schema_version": "candidate_progress.v1",
                        "timestamp": self._candidate_progress_timestamp(),
                        "image_id": image_id,
                        "view": view.value,
                        "family_packet_id": packet_id,
                        "family_packet_split_depth": 1,
                        "family_packet_split_children": child_rows,
                        "family_packet_severed_context": True,
                        "family_packet_fallback_reason": fallback_reason,
                    }
                )
                return results
            return await self._run_family_packet_per_box_fallback(
                detections=detections,
                crops=crops,
                view=view,
                img_w=img_w,
                img_h=img_h,
                image_id=image_id,
                fallback_reason=fallback_reason,
                packet_call_count=packet_call_count,
            )

        for member_index, (detection, crop) in enumerate(zip(detections, crops)):
            detection_id = str(detection.get("detection_id") or "")
            judges[detection_id]["family_packet_call_ids"] = (
                call_ids if member_index == 0 else []
            )
            judges[detection_id]["family_packet_parent_id"] = parent_packet_id
            judges[detection_id]["family_packet_split_depth"] = split_depth
            progress_base = self._candidate_progress_base(
                detection=detection,
                index=int(detection.get("_candidate_progress_index") or 0),
                total=int(detection.get("_candidate_progress_total") or len(detections)),
                view=view,
                image_id=image_id,
                should_judge=True,
            )
            results.append(
                await self._run_precomputed_candidate_analysis_task(
                    detection=detection,
                    crop=crop,
                    progress_base=progress_base,
                    view=view,
                    img_w=img_w,
                    img_h=img_h,
                    image_id=image_id,
                    judge=judges[detection_id],
                )
            )
        self._write_candidate_progress(
            {
                "event": "family_packet_completed",
                "schema_version": "candidate_progress.v1",
                "timestamp": self._candidate_progress_timestamp(),
                "image_id": image_id,
                "view": view.value,
                "family_packet_id": packet_id,
                "family_packet_member_count": len(detections),
                "family_packet_parent_id": parent_packet_id,
                "family_packet_split_depth": split_depth,
                "family_packet_call_ids": call_ids,
                "judge_call_count": packet_call_count,
            }
        )
        return results

    def _candidate_progress_timestamp(self) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def _duplicate_route_summary(self, detections: List[Dict[str, Any]]) -> Dict[str, Any]:
        route_counts: Dict[str, int] = {}
        action_counts: Dict[str, int] = {}
        protected_holds = 0
        edge_holds = 0
        special_inspection = 0
        cluster_member_holds = 0
        for detection in detections:
            route = str(detection.get("duplicate_route") or "")
            if route:
                route_counts[route] = route_counts.get(route, 0) + 1
            action = str(detection.get("duplicate_action") or "")
            if action:
                action_counts[action] = action_counts.get(action, 0) + 1
            if detection.get("protected_family_cluster"):
                protected_holds += 1
            if detection.get("edge_sensitive_cluster"):
                edge_holds += 1
            if detection.get("special_inspection_required"):
                special_inspection += 1
            if detection.get("cluster_member_held"):
                cluster_member_holds += 1
        return {
            "route_counts": dict(sorted(route_counts.items())),
            "action_counts": dict(sorted(action_counts.items())),
            "merged_duplicate": route_counts.get(LOW_RISK_DUPLICATE_ROUTE, 0),
            "cluster_member_held": cluster_member_holds,
            "special_inspection_required": special_inspection,
            "protected_family_cluster": protected_holds,
            "edge_sensitive_cluster": edge_holds,
        }

    def _candidate_vlm_lane_name(self, detection: Dict[str, Any]) -> str:
        class_name = _canonical_class_name(detection.get("class_name"))
        if class_name in self._vlm_parallel_rare_classes:
            return "rare"
        if class_name in self._vlm_parallel_high_hit_classes:
            return "high_hit"
        return "default"

    def _candidate_vlm_lane_limit(self, lane_name: str) -> int:
        if lane_name == "rare":
            return self._vlm_parallel_rare_limit
        if lane_name == "high_hit":
            return self._vlm_parallel_high_hit_limit
        return self._vlm_parallel_default_limit

    def _vlm_parallel_limits_payload(self) -> Dict[str, Any]:
        return {
            "enabled": self._vlm_parallel_lanes_enabled,
            "qwen_global": self._vlm_parallel_qwen_limit,
            "high_hit": self._vlm_parallel_high_hit_limit,
            "default": self._vlm_parallel_default_limit,
            "rare": self._vlm_parallel_rare_limit,
            "critic": self._vlm_parallel_critic_limit,
        }

    def _candidate_lane_plan(
        self,
        detections: List[Dict[str, Any]],
        ranked_ids: Set[str],
    ) -> Dict[str, Any]:
        lanes: Dict[str, Dict[str, Any]] = {}
        for detection in detections:
            lane_name = self._candidate_vlm_lane_name(detection)
            lane = lanes.setdefault(
                lane_name,
                {
                    "candidate_count": 0,
                    "selected_judge_count": 0,
                    "limit": self._candidate_vlm_lane_limit(lane_name),
                    "classes": {},
                },
            )
            lane["candidate_count"] += 1
            if detection.get("detection_id") in ranked_ids:
                lane["selected_judge_count"] += 1
            class_name = _canonical_class_name(detection.get("class_name")) or "unknown"
            classes = lane["classes"]
            classes[class_name] = int(classes.get(class_name, 0)) + 1
        return {
            "schema_version": "candidate_lane_plan.v1",
            "limits": self._vlm_parallel_limits_payload(),
            "lanes": {
                lane_name: {
                    **payload,
                    "classes": dict(sorted(payload["classes"].items())),
                }
                for lane_name, payload in sorted(lanes.items())
            },
        }

    def _candidate_parallel_semaphores(
        self,
        *,
        should_judge: bool,
        lane_name: str,
        global_semaphore: Optional[asyncio.Semaphore],
        lane_semaphores: Dict[str, asyncio.Semaphore],
    ) -> List[Optional[asyncio.Semaphore]]:
        if not self._vlm_parallel_lanes_enabled or not should_judge:
            return []
        return [
            global_semaphore,
            lane_semaphores.get(lane_name),
        ]

    def _vlm_critic_semaphore(self) -> Optional[asyncio.Semaphore]:
        if not self._vlm_parallel_lanes_enabled:
            return None
        if self._vlm_parallel_critic_semaphore is None:
            self._vlm_parallel_critic_semaphore = asyncio.Semaphore(
                self._vlm_parallel_critic_limit
            )
        return self._vlm_parallel_critic_semaphore

    def _candidate_progress_base(
        self,
        *,
        detection: Dict[str, Any],
        index: int,
        total: int,
        view: ViewSlot,
        image_id: str,
        should_judge: bool,
    ) -> Dict[str, Any]:
        return {
            "schema_version": "candidate_progress.v1",
            "image_id": image_id,
            "view": view.value,
            "candidate_index": index,
            "candidate_total": total,
            "detection_id": str(detection.get("detection_id") or ""),
            "candidate_signature": self._candidate_progress_signature(detection),
            "class_name": str(detection.get("class_name") or ""),
            "detector_class_name": str(
                detection.get("detector_class_name") or detection.get("class_name") or ""
            ),
            "bbox": self._candidate_progress_bbox(detection),
            "confidence": self._candidate_progress_float(detection.get("confidence")),
            "source": str(detection.get("source") or ""),
            "consensus_sources": [
                str(source) for source in (detection.get("consensus_sources") or [])
            ],
            "should_judge": should_judge,
            "vlm_lane": self._candidate_vlm_lane_name(detection),
            "vlm_lane_limit": self._candidate_vlm_lane_limit(
                self._candidate_vlm_lane_name(detection)
            ),
            "vlm_parallel_lanes_enabled": self._vlm_parallel_lanes_enabled,
            "vlm_parallel_global_limit": self._vlm_parallel_qwen_limit,
            "vlm_parallel_critic_limit": self._vlm_parallel_critic_limit,
            "duplicate_cluster_id": str(detection.get("duplicate_cluster_id") or ""),
            "cluster_size": int(detection.get("cluster_size") or 0),
            "canonical_candidate_id": str(detection.get("canonical_candidate_id") or ""),
            "canonical_candidate_index": int(detection.get("canonical_candidate_index") or 0),
            "overlap_iou": self._candidate_progress_float(detection.get("overlap_iou")),
            "overlap_over_smaller": self._candidate_progress_float(
                detection.get("overlap_over_smaller")
            ),
            "duplicate_action": str(detection.get("duplicate_action") or ""),
            "duplicate_route": str(detection.get("duplicate_route") or ""),
            "duplicate_route_reason": str(detection.get("duplicate_route_reason") or ""),
            "cluster_class_names": self._candidate_progress_json_safe(
                detection.get("cluster_class_names") or []
            ),
            "cluster_has_mixed_classes": bool(detection.get("cluster_has_mixed_classes")),
            "protected_family_cluster": bool(detection.get("protected_family_cluster")),
            "edge_sensitive_cluster": bool(detection.get("edge_sensitive_cluster")),
            "cluster_member_held": bool(detection.get("cluster_member_held")),
            "special_inspection_required": bool(
                detection.get("special_inspection_required")
            ),
            "prejudge_filter_applied": bool(detection.get("vlm_prejudge_filtered")),
            "prejudge_filter_action": str(detection.get("vlm_prejudge_filter_action") or ""),
            "prejudge_filter_reason": str(detection.get("vlm_prejudge_filter_reason") or ""),
            "prejudge_filter_reasons": self._candidate_progress_json_safe(
                detection.get("vlm_prejudge_filter_reasons") or []
            ),
            "large_model_triage_required": bool(
                detection.get("vlm_large_model_triage_required")
            ),
            "large_model_triage_reason": str(
                detection.get("vlm_large_model_triage_reason") or ""
            ),
            "large_model_triage_reasons": self._candidate_progress_json_safe(
                detection.get("vlm_large_model_triage_reasons") or []
            ),
            "large_model_triage_policy": str(
                detection.get("vlm_large_model_triage_policy") or ""
            ),
            "large_model_triage_source_route": str(
                detection.get("vlm_large_model_triage_source_route") or ""
            ),
            "judge_confidence_floor_override": bool(
                detection.get("vlm_judge_confidence_floor_override")
            ),
            "judge_confidence_floor": self._candidate_progress_float(
                detection.get("vlm_judge_confidence_floor")
            ),
            "learned_pruning_mode": self._pre_vlm_learned_pruning_mode,
            "learned_pruning_observed_action": str(
                detection.get("learned_pruning_observed_action") or ""
            ),
            "learned_pruning_observed_reason": str(
                detection.get("learned_pruning_observed_reason") or ""
            ),
            "learned_pruning_active_allowed": bool(
                detection.get("learned_pruning_active_allowed")
            ),
            "pre_vlm_heuristic_mode": str(
                detection.get("pre_vlm_heuristic_mode") or ""
            ),
            "pre_vlm_heuristic_rule_ids": self._candidate_progress_json_safe(
                detection.get("pre_vlm_heuristic_rule_ids") or []
            ),
            "pre_vlm_heuristic_observed_actions": self._candidate_progress_json_safe(
                detection.get("pre_vlm_heuristic_observed_actions") or []
            ),
            "pre_vlm_heuristic_active_suppressed": bool(
                detection.get("pre_vlm_heuristic_active_suppressed")
            ),
            "pre_vlm_heuristic_active_rule": str(
                detection.get("pre_vlm_heuristic_active_rule") or ""
            ),
            "pre_vlm_heuristic_canonical_candidate_id": str(
                detection.get("pre_vlm_heuristic_canonical_candidate_id") or ""
            ),
            "family_packet_mode": str(detection.get("family_packet_mode") or ""),
            "family_packet_schema_version": str(
                detection.get("family_packet_schema_version") or ""
            ),
            "family_packet_id": str(detection.get("family_packet_id") or ""),
            "family_packet_member_ids": self._candidate_progress_json_safe(
                detection.get("family_packet_member_ids") or []
            ),
            "family_packet_member_count": int(
                detection.get("family_packet_member_count") or 0
            ),
            "family_packet_canonical_candidate_id": str(
                detection.get("family_packet_canonical_candidate_id") or ""
            ),
            "family_packet_families": self._candidate_progress_json_safe(
                detection.get("family_packet_families") or []
            ),
            "family_packet_cross_family": bool(
                detection.get("family_packet_cross_family")
            ),
            "family_packet_active_eligible": bool(
                detection.get("family_packet_active_eligible")
            ),
            "family_packet_consolidation_eligible": bool(
                detection.get("family_packet_consolidation_eligible")
            ),
            "family_packet_grouping_rule": str(
                detection.get("family_packet_grouping_rule") or ""
            ),
            "family_packet_routing_only": bool(
                detection.get("family_packet_routing_only")
            ),
            "family_packet_authenticated_mark_bypass": bool(
                detection.get("family_packet_authenticated_mark_bypass")
            ),
            "same_family_cluster_id": str(
                detection.get("same_family_cluster_id") or ""
            ),
            "cross_family_region_id": str(
                detection.get("cross_family_region_id") or ""
            ),
        }

    def _candidate_progress_completed_row(
        self,
        *,
        base: Dict[str, Any],
        family_result: FamilyResult,
        enriched: Optional[Dict[str, Any]],
        review_candidate: Optional[Dict[str, Any]],
        judge: Optional[Dict[str, Any]],
        elapsed_ms: float,
    ) -> Dict[str, Any]:
        analyzed = enriched or review_candidate or {}
        return {
            **base,
            "event": "candidate_completed",
            "timestamp": self._candidate_progress_timestamp(),
            "elapsed_ms": elapsed_ms,
            "status": self._candidate_progress_status(enriched, review_candidate),
            "vlm_judge_attempted": bool(analyzed.get("vlm_judge_attempted")),
            "vlm_verdict": self._qwen_codex_verdict(judge),
            "vlm_final_judge_source": str((judge or {}).get("final_judge_source") or ""),
            "vlm_arbitration_reason": str((judge or {}).get("arbitration_reason") or ""),
            "judge_role": str((judge or {}).get("judge_role") or ""),
            "judge_role_label": str((judge or {}).get("judge_role_label") or ""),
            "judge_stage": str((judge or {}).get("judge_stage") or ""),
            "judge_call_count": int((judge or {}).get("judge_call_count") or 0),
            "judge_latency_ms": self._candidate_progress_float((judge or {}).get("latency_ms")),
            "judge_timing_by_role": self._candidate_progress_json_safe(
                (judge or {}).get("judge_timing_by_role") or {}
            ),
            "judge_calls_by_role": self._candidate_progress_json_safe(
                (judge or {}).get("judge_calls_by_role") or {}
            ),
            "local_council_enabled": bool((judge or {}).get("local_council_enabled")),
            "local_council_source": str((judge or {}).get("local_council_source") or ""),
            "local_council_escalation_required": bool(
                (judge or {}).get("local_council_escalation_required")
            ),
            "local_council_escalation_reasons": self._candidate_progress_json_safe(
                (judge or {}).get("local_council_escalation_reasons") or []
            ),
            "local_council_acceptor_model": str(
                (judge or {}).get("local_council_acceptor_model") or ""
            ),
            "local_council_acceptor_verdict": str(
                (judge or {}).get("local_council_acceptor_verdict") or ""
            ),
            "local_council_rejector_model": str(
                (judge or {}).get("local_council_rejector_model") or ""
            ),
            "local_council_rejector_verdict": str(
                (judge or {}).get("local_council_rejector_verdict") or ""
            ),
            "pipeline_profile": str((judge or {}).get("pipeline_profile") or ""),
            "qwen_codex_second_pass_policy": str(
                (judge or {}).get("qwen_codex_second_pass_policy") or ""
            ),
            "qwen_codex_second_pass_route": str(
                (judge or {}).get("qwen_codex_second_pass_route") or ""
            ),
            "qwen_codex_second_pass_skipped": bool(
                (judge or {}).get("qwen_codex_second_pass_skipped")
            ),
            "qwen_codex_second_pass_skip_reason": str(
                (judge or {}).get("qwen_codex_second_pass_skip_reason") or ""
            ),
            "judge_timing": self._candidate_progress_json_safe(
                (judge or {}).get("judge_timing") or {}
            ),
            "visual_packet_paths": self._candidate_progress_json_safe(
                (judge or {}).get("visual_packet_paths") or {}
            ),
            "edit_lane_attempted": bool((judge or {}).get("edit_lane_attempted")),
            "edit_lane_model": str((judge or {}).get("edit_lane_model") or ""),
            "edit_lane_latency_ms": self._candidate_progress_float(
                (judge or {}).get("edit_lane_latency_ms")
            ),
            "edit_lane_action": str((judge or {}).get("edit_lane_action") or ""),
            "edit_lane_reason": str((judge or {}).get("edit_lane_reason") or ""),
            "edit_lane_visual_evidence": str(
                (judge or {}).get("edit_lane_visual_evidence") or ""
            ),
            "edit_lane_corrected_bbox_xywh": self._candidate_progress_json_safe(
                (judge or {}).get("edit_lane_corrected_bbox_xywh")
            ),
            "critic_skipped_by_edit_lane": bool(
                (judge or {}).get("critic_skipped_by_edit_lane")
            ),
            "critic_skip_reason": str((judge or {}).get("critic_skip_reason") or ""),
            "prejudge_filter_applied": bool(analyzed.get("vlm_prejudge_filtered")),
            "prejudge_filter_action": str(analyzed.get("vlm_prejudge_filter_action") or ""),
            "prejudge_filter_reason": str(analyzed.get("vlm_prejudge_filter_reason") or ""),
            "prejudge_filter_reasons": self._candidate_progress_json_safe(
                analyzed.get("vlm_prejudge_filter_reasons") or []
            ),
            "large_model_triage_required": bool(
                analyzed.get("vlm_large_model_triage_required")
                or base.get("large_model_triage_required")
            ),
            "large_model_triage_reason": str(
                analyzed.get("vlm_large_model_triage_reason")
                or base.get("large_model_triage_reason")
                or ""
            ),
            "large_model_triage_reasons": self._candidate_progress_json_safe(
                analyzed.get("vlm_large_model_triage_reasons")
                or base.get("large_model_triage_reasons")
                or []
            ),
            "large_model_triage_policy": str(
                analyzed.get("vlm_large_model_triage_policy")
                or base.get("large_model_triage_policy")
                or ""
            ),
            "large_model_triage_source_route": str(
                analyzed.get("vlm_large_model_triage_source_route")
                or base.get("large_model_triage_source_route")
                or ""
            ),
            "judge_confidence_floor_override": bool(
                analyzed.get("vlm_judge_confidence_floor_override")
                or base.get("judge_confidence_floor_override")
            ),
            "judge_confidence_floor": self._candidate_progress_float(
                analyzed.get("vlm_judge_confidence_floor")
                or base.get("judge_confidence_floor")
            ),
            "low_yield_deferred": bool(analyzed.get("vlm_low_yield_deferred")),
            "low_yield_defer_reason": str(
                analyzed.get("vlm_low_yield_defer_reason") or ""
            ),
            "learned_pruning_mode": self._pre_vlm_learned_pruning_mode,
            "learned_pruning_observed_action": str(
                analyzed.get("learned_pruning_observed_action")
                or base.get("learned_pruning_observed_action")
                or ""
            ),
            "learned_pruning_observed_reason": str(
                analyzed.get("learned_pruning_observed_reason")
                or base.get("learned_pruning_observed_reason")
                or ""
            ),
            "learned_pruning_active_allowed": bool(
                analyzed.get("learned_pruning_active_allowed")
                or base.get("learned_pruning_active_allowed")
            ),
            "pre_vlm_heuristic_mode": str(
                analyzed.get("pre_vlm_heuristic_mode")
                or base.get("pre_vlm_heuristic_mode")
                or ""
            ),
            "pre_vlm_heuristic_rule_ids": self._candidate_progress_json_safe(
                analyzed.get("pre_vlm_heuristic_rule_ids")
                or base.get("pre_vlm_heuristic_rule_ids")
                or []
            ),
            "pre_vlm_heuristic_observed_actions": self._candidate_progress_json_safe(
                analyzed.get("pre_vlm_heuristic_observed_actions")
                or base.get("pre_vlm_heuristic_observed_actions")
                or []
            ),
            "pre_vlm_heuristic_active_suppressed": bool(
                analyzed.get("pre_vlm_heuristic_active_suppressed")
                or base.get("pre_vlm_heuristic_active_suppressed")
            ),
            "pre_vlm_heuristic_active_rule": str(
                analyzed.get("pre_vlm_heuristic_active_rule")
                or base.get("pre_vlm_heuristic_active_rule")
                or ""
            ),
            "pre_vlm_heuristic_canonical_candidate_id": str(
                analyzed.get("pre_vlm_heuristic_canonical_candidate_id")
                or base.get("pre_vlm_heuristic_canonical_candidate_id")
                or ""
            ),
            "duplicate_route": str(
                analyzed.get("duplicate_route") or base.get("duplicate_route") or ""
            ),
            "duplicate_route_reason": str(
                analyzed.get("duplicate_route_reason") or base.get("duplicate_route_reason") or ""
            ),
            "cluster_member_held": bool(
                analyzed.get("cluster_member_held") or base.get("cluster_member_held")
            ),
            "special_inspection_required": bool(
                analyzed.get("special_inspection_required")
                or base.get("special_inspection_required")
            ),
            "family_packet_id": str(
                analyzed.get("family_packet_id") or base.get("family_packet_id") or ""
            ),
            "family_packet_relationship": str(
                analyzed.get("family_packet_relationship") or ""
            ),
            "family_packet_canonical_candidate_id": str(
                analyzed.get("family_packet_canonical_candidate_id")
                or base.get("family_packet_canonical_candidate_id")
                or ""
            ),
            "family_packet_grouping_rule": str(
                analyzed.get("family_packet_grouping_rule")
                or base.get("family_packet_grouping_rule")
                or ""
            ),
            "family_packet_routing_only": bool(
                analyzed.get("family_packet_routing_only")
                or base.get("family_packet_routing_only")
            ),
            "final_continuous_defect_id": str(
                analyzed.get("final_continuous_defect_id") or ""
            ),
            "family_packet_shared_call": bool(
                analyzed.get("family_packet_shared_call")
            ),
            "family_packet_fallback_reason": str(
                analyzed.get("family_packet_fallback_reason") or ""
            ),
            "family_packet_final_report_merged": bool(
                analyzed.get("family_packet_final_report_merged")
            ),
            "high_impact_missing_human_audit_required": bool(
                analyzed.get("vlm_high_impact_missing_human_audit_required")
            ),
            "family_result": self._candidate_progress_json_safe(family_result),
            "accepted_detection": self._candidate_progress_json_safe(enriched),
            "review_detection": self._candidate_progress_json_safe(review_candidate),
            "judge": self._candidate_progress_json_safe(judge),
        }

    def _candidate_progress_status(
        self,
        enriched: Optional[Dict[str, Any]],
        review_candidate: Optional[Dict[str, Any]],
    ) -> str:
        if enriched is not None:
            return "accepted"
        if review_candidate is not None:
            if review_candidate.get("vlm_merged_duplicate"):
                return LOW_RISK_DUPLICATE_ROUTE
            if review_candidate.get("vlm_low_yield_deferred"):
                return "low_yield_deferred"
            if review_candidate.get("vlm_prejudge_human_audit_required"):
                return "human_audit_required"
            if review_candidate.get("vlm_rejected"):
                return "rejected"
            if review_candidate.get("vlm_high_impact_missing_human_audit_required"):
                return "human_audit_required"
            if review_candidate.get("vlm_required_missing"):
                return "vlm_required_missing"
            if review_candidate.get("vlm_surface_wear_human_audit_required"):
                return "human_audit_required"
            if review_candidate.get("vlm_color_fading_human_audit_required"):
                return "human_audit_required"
            if review_candidate.get("vlm_uncertain"):
                return "review"
            return "not_accepted"
        return "family_result_only"

    def _candidate_progress_bbox(self, detection: Dict[str, Any]) -> List[float]:
        bbox = []
        for value in list(detection.get("bbox") or [])[:4]:
            number = self._candidate_progress_float(value)
            bbox.append(0.0 if number is None else round(number, 3))
        return bbox

    def _candidate_progress_float(self, value: Any) -> Optional[float]:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _candidate_progress_signature(self, detection: Dict[str, Any]) -> str:
        payload = {
            "class_name": str(detection.get("class_name") or ""),
            "bbox": self._candidate_progress_bbox(detection),
            "source": str(detection.get("source") or ""),
            "consensus_sources": sorted(
                str(source) for source in (detection.get("consensus_sources") or [])
            ),
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":"))

    def _candidate_progress_json_safe(self, value: Any) -> Any:
        if value is None:
            return None
        if hasattr(value, "model_dump"):
            return value.model_dump(mode="json")
        try:
            json.dumps(value)
        except TypeError:
            return str(value)
        return value

    def _candidate_progress_safe_filename(self, value: Any, *, fallback: str) -> str:
        text = str(value or "").strip()
        safe = "".join(ch if ch.isalnum() or ch in {"-", "_", "."} else "_" for ch in text)
        safe = "_".join(part for part in safe.split("_") if part)
        return safe[:96] or fallback

    def _persist_candidate_visual_packets(
        self,
        *,
        detection: Dict[str, Any],
        visual_packet_artifacts: Dict[str, Optional[CropArtifact]],
    ) -> Dict[str, str]:
        if self._candidate_progress_packet_dir is None:
            return {}
        detection_id = self._candidate_progress_safe_filename(
            detection.get("detection_id"),
            fallback="candidate",
        )
        class_name = self._candidate_progress_safe_filename(
            detection.get("class_name"),
            fallback="unknown_class",
        )
        try:
            self._candidate_progress_packet_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("Could not create visual packet progress dir: %s", exc)
            return {}

        paths: Dict[str, str] = {}
        for role, artifact in visual_packet_artifacts.items():
            if artifact is None:
                continue
            role_name = self._candidate_progress_safe_filename(role, fallback="packet")
            key = self._candidate_progress_safe_filename(artifact.key, fallback="artifact")
            path = self._candidate_progress_packet_dir / (
                f"{detection_id}_{class_name}_{role_name}_{key}.jpg"
            )
            try:
                if not path.exists():
                    artifact.image.convert("RGB").save(path, quality=92)
                paths[role] = str(path.resolve())
            except OSError as exc:
                logger.warning(
                    "Could not write visual packet image for %s/%s: %s",
                    detection_id,
                    role,
                    exc,
                )
        return paths

    def _write_candidate_progress(self, row: Dict[str, Any]) -> None:
        callback = CANDIDATE_PROGRESS_CALLBACK.get()
        if callback is not None:
            try:
                callback(row)
            except Exception as exc:
                logger.warning("Candidate progress callback failed: %s", exc)
        path = CANDIDATE_PROGRESS_PATH.get() or self._candidate_progress_path
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, sort_keys=True) + "\n")
                handle.flush()
                if row.get("event") in {"candidate_completed", "view_completed"}:
                    os.fsync(handle.fileno())
            if CANDIDATE_PROGRESS_PATH.get() is not None:
                path.chmod(0o600)
        except OSError as exc:
            logger.warning("Failed to write candidate progress row: %s", exc)

    def _candidate_task_artifact_path(self, row: Dict[str, Any]) -> Optional[Path]:
        if self._candidate_task_dir is None:
            return None
        image_id = self._candidate_progress_safe_filename(
            row.get("image_id"),
            fallback="unknown_image",
        )
        view = self._candidate_progress_safe_filename(row.get("view"), fallback="view")
        index = int(row.get("candidate_index") or 0)
        detection_id = self._candidate_progress_safe_filename(
            row.get("detection_id"),
            fallback=f"candidate_{index:04d}",
        )
        filename = f"{image_id}_{view}_{index:04d}_{detection_id}.json"
        return self._candidate_task_dir / filename

    def _write_candidate_task_artifact(self, row: Dict[str, Any]) -> None:
        path = self._candidate_task_artifact_path(row)
        if path is None:
            return
        safe_row = self._candidate_progress_json_safe(row)
        if not isinstance(safe_row, dict):
            safe_row = {"payload": safe_row}
        payload = {
            "schema_version": "candidate_task.v1",
            "updated_at": self._candidate_progress_timestamp(),
            **safe_row,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_suffix(path.suffix + ".tmp")
            tmp_path.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
            tmp_path.replace(path)
        except OSError as exc:
            logger.warning("Failed to write candidate task artifact %s: %s", path, exc)

    def _candidate_progress_resume_records(
        self,
        *,
        image_id: str,
        view: ViewSlot,
    ) -> tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
        path = CANDIDATE_PROGRESS_PATH.get() or self._candidate_progress_path
        resume_enabled = self._candidate_progress_resume_enabled or CANDIDATE_PROGRESS_PATH.get() is not None
        if not resume_enabled or path is None or not path.exists():
            return {}, {}
        by_id: Dict[str, Dict[str, Any]] = {}
        by_signature: Dict[str, Dict[str, Any]] = {}
        image_resume_keys = self._candidate_progress_resume_image_keys(image_id)
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            logger.warning("Failed to read candidate progress resume file: %s", exc)
            return {}, {}
        for line in lines:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            if row.get("event") != "candidate_completed":
                continue
            row_image_id = str(row.get("image_id") or "")
            if (
                image_resume_keys.isdisjoint(
                    self._candidate_progress_resume_image_keys(row_image_id)
                )
                or row.get("view") != view.value
            ):
                continue
            if not row.get("family_result"):
                continue
            detection_id = str(row.get("detection_id") or "")
            signature = str(row.get("candidate_signature") or "")
            if detection_id:
                by_id[detection_id] = row
            if signature:
                by_signature[signature] = row
        return by_id, by_signature

    def _candidate_progress_resume_image_keys(self, image_id: str) -> Set[str]:
        keys = {str(image_id or "")}
        parts = str(image_id or "").split(":")
        if parts and parts[0] == "batch-smoke" and len(parts) >= 5:
            keys.add(":".join([parts[0], *parts[2:]]))
        return {key for key in keys if key}

    def _candidate_progress_resume_payload(
        self,
        *,
        detection: Dict[str, Any],
        resume_by_id: Dict[str, Dict[str, Any]],
        resume_by_signature: Dict[str, Dict[str, Any]],
    ) -> Optional[tuple[FamilyResult, Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]]:
        detection_id = str(detection.get("detection_id") or "")
        row = resume_by_id.get(detection_id)
        if row is None:
            row = resume_by_signature.get(self._candidate_progress_signature(detection))
        if row is None:
            return None
        try:
            family_result = FamilyResult.model_validate(row["family_result"])
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Skipping candidate progress resume for %s: %s",
                detection_id or detection.get("class_name"),
                exc,
            )
            return None
        accepted = row.get("accepted_detection")
        review = row.get("review_detection")
        judge = row.get("judge")
        return (
            family_result,
            accepted if isinstance(accepted, dict) else None,
            review if isinstance(review, dict) else None,
            judge if isinstance(judge, dict) else None,
        )

    def _select_judge_ids(
        self,
        detections: List[Dict[str, Any]],
        max_calls: Optional[int] = None,
    ) -> Set[str]:
        if max_calls is None:
            max_calls = self.judge_call_cap_per_view()
        eligible = [
            detection
            for detection in detections
            if not detection.get("vlm_prejudge_filtered")
            and self._passes_judge_confidence_floor(detection)
        ]
        if max_calls is None:
            return {d["detection_id"] for d in eligible}
        else:
            max_calls = max(0, int(max_calls))
        if max_calls <= 0:
            for detection in eligible:
                if self._is_grade_cap_judge_class(detection):
                    detection["vlm_judge_priority_class"] = True
                detection["vlm_judge_skipped_by_call_cap"] = True
            return set()

        if self._family_packet_mode == "active":
            return self._select_family_packet_judge_ids(eligible, max_calls)

        ranked = sorted(
            eligible,
            key=self._judge_priority_key,
            reverse=True,
        )
        if self._vlm_selection_strategy != "diverse_by_class":
            selected = self._select_with_grade_cap_reserve(ranked, max_calls)
            self._mark_judge_selection_skips(eligible, selected)
            return {d["detection_id"] for d in selected}

        selected: List[Dict[str, Any]] = self._select_with_grade_cap_reserve(
            ranked,
            max_calls,
            reserve_only=True,
        )
        selected_ids: Set[str] = set()
        for detection in selected:
            selected_ids.add(detection["detection_id"])
        normal_selected = 0
        by_class: Dict[str, List[Dict[str, Any]]] = {}
        for detection in ranked:
            if detection["detection_id"] in selected_ids:
                continue
            by_class.setdefault(str(detection.get("class_name", "")), []).append(detection)

        class_heads = sorted(
            (group[0] for group in by_class.values() if group),
            key=self._judge_priority_key,
            reverse=True,
        )
        for detection in class_heads:
            if normal_selected >= max_calls:
                break
            selected.append(detection)
            selected_ids.add(detection["detection_id"])
            normal_selected += 1

        for detection in ranked:
            if detection["detection_id"] in selected_ids:
                continue
            if normal_selected >= max_calls:
                break
            selected.append(detection)
            selected_ids.add(detection["detection_id"])
            normal_selected += 1

        self._mark_judge_selection_skips(eligible, selected)
        return set(selected_ids)

    def _select_family_packet_judge_ids(
        self,
        eligible: List[Dict[str, Any]],
        max_units: int,
    ) -> Set[str]:
        """Apply a call cap to packet units without truncating packet members."""

        units: Dict[str, List[Dict[str, Any]]] = {}
        for detection in eligible:
            packet_id = str(detection.get("family_packet_id") or "")
            if not detection.get("family_packet_active_eligible"):
                packet_id = ""
            unit_id = packet_id or f"candidate:{detection.get('detection_id')}"
            units.setdefault(unit_id, []).append(detection)
        ranked_units = sorted(
            units.values(),
            key=lambda rows: max(self._judge_priority_key(row) for row in rows),
            reverse=True,
        )
        selected_units = ranked_units[: max(0, int(max_units))]
        selected = [row for rows in selected_units for row in rows]
        self._mark_judge_selection_skips(eligible, selected)
        return {str(row.get("detection_id") or "") for row in selected}

    def _is_grade_cap_judge_class(self, detection: Dict[str, Any]) -> bool:
        return _grade_cap_class_name(detection.get("class_name")) in GRADE_CAP_JUDGE_CLASSES

    def _judge_priority_key(self, detection: Dict[str, Any]) -> tuple[float, float, float]:
        class_name = _canonical_class_name(detection.get("class_name"))
        try:
            confidence = float(detection.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        priority = CLASS_JUDGE_PRIORITY.get(class_name, 0.40)
        uncertainty = max(0.0, 1.0 - abs(confidence - 0.5) * 2.0)
        reference_bonus = 0.05 if (
            detection.get("clean_diff_evidence")
            or detection.get("dino_reference_evidence")
        ) else 0.0
        return priority + reference_bonus, uncertainty, confidence

    def _select_with_grade_cap_reserve(
        self,
        ranked: List[Dict[str, Any]],
        max_calls: int,
        *,
        reserve_only: bool = False,
    ) -> List[Dict[str, Any]]:
        cap_candidates = [
            detection for detection in ranked if self._is_grade_cap_judge_class(detection)
        ]
        for detection in cap_candidates:
            detection["vlm_judge_priority_class"] = True

        reserve_limit = max(0, self._grade_cap_reserved_judge_calls)
        selected = cap_candidates[:reserve_limit]
        if reserve_only:
            return selected

        selected_ids = {detection["detection_id"] for detection in selected}
        normal_selected = 0
        for detection in ranked:
            if detection["detection_id"] in selected_ids:
                continue
            if normal_selected >= max_calls:
                break
            selected.append(detection)
            selected_ids.add(detection["detection_id"])
            normal_selected += 1
        return selected

    def _mark_judge_selection_skips(
        self,
        eligible: List[Dict[str, Any]],
        selected: List[Dict[str, Any]],
    ) -> None:
        selected_ids = {detection["detection_id"] for detection in selected}
        for detection in eligible:
            if detection["detection_id"] in selected_ids:
                continue
            detection["vlm_judge_skipped_by_call_cap"] = True
            detection["vlm_judge_priority_score"] = round(
                self._judge_priority_key(detection)[0],
                4,
            )

    def _judge_confidence_floor_for_class(self, class_name: str) -> float:
        return self._judge_confidence_thresholds.get(
            class_name,
            self._judge_confidence_fallback,
        )

    def _passes_judge_confidence_floor(self, detection: Dict[str, Any]) -> bool:
        class_name = str(detection.get("class_name") or "")
        floor = self._judge_confidence_floor_for_class(class_name)
        try:
            confidence = float(detection.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence < floor:
            if self._human_qa_large_model_triage_enabled and (
                detection.get("vlm_large_model_triage_required")
                or class_name in self._high_impact_missing_qa_classes
            ):
                if not detection.get("vlm_large_model_triage_required"):
                    self._mark_large_model_triage(
                        detection,
                        reason=f"{class_name}_confidence_floor_override",
                        policy="high_impact_missing.large_model_triage.v1",
                        source_route="confidence_floor",
                    )
                detection["vlm_judge_confidence_floor_override"] = True
                detection["vlm_judge_confidence_floor"] = floor
                return True
            detection["vlm_judge_skipped_by_confidence_floor"] = True
            detection["vlm_judge_confidence_floor"] = floor
            return False
        if floor > 0.0:
            detection["vlm_judge_confidence_floor"] = floor
        return True

    async def _analyze_detection(
        self,
        detection: Dict[str, Any],
        crop: Optional[CropArtifact],
        family_bucket: FamilyBucket,
        view: ViewSlot,
        img_w: int,
        img_h: int,
        image_id: str,
        should_judge: bool,
        precomputed_judge: Optional[Dict[str, Any]] = None,
    ) -> tuple[
        FamilyResult,
        Optional[Dict[str, Any]],
        Optional[Dict[str, Any]],
        Optional[Dict[str, Any]],
    ]:
        enriched = dict(detection)
        enriched.setdefault(
            "detector_class_name",
            str(detection.get("detector_class_name") or detection.get("class_name") or ""),
        )
        enriched["detector_confidence"] = detection.get("confidence", 0.0)
        enriched.setdefault("image_id", image_id)
        enriched.setdefault("job_id", image_id)
        base_sources = set(detection.get("consensus_sources") or [])
        if not base_sources:
            base_sources.add(self._detector_source(detection))
        if crop is not None:
            enriched["crop_artifact_ids"] = {"context": crop.key}
            enriched.setdefault("image_width", crop.image_width)
            enriched.setdefault("image_height", crop.image_height)
        enriched.setdefault("view_slot", str(getattr(view, "value", view) or ""))

        describe_result = None
        judge = precomputed_judge
        judge_attempted = precomputed_judge is not None
        if precomputed_judge is not None:
            enriched["vlm_judge_attempted"] = True
        heuristic_result = self._run_heuristics(
            enriched,
            crop,
            img_w=img_w,
            img_h=img_h,
        )
        if (
            self._heuristics_mode == "active"
            and heuristic_result is not None
            and getattr(heuristic_result, "should_reject", False)
        ):
            reason = str(getattr(heuristic_result, "reason", "") or "").strip()
            enriched["heuristic_rejected"] = True
            enriched["heuristic_active_rejected"] = True
            enriched["vlm_description"] = (
                f"Heuristic rejected {detection['class_name']}: {reason}"
                if reason
                else f"Heuristic rejected {detection['class_name']}"
            )
        elif judge is None and should_judge and crop is not None:
            judge_attempted = True
            enriched["vlm_judge_attempted"] = True
            describe_crop = (
                self._judge_visual_crop(enriched, "judge_context_crop_key", crop)
                if self._describe_agent.prompt_mode == "features"
                else crop
            )
            angled_crop = self._optional_judge_visual_crop(enriched, "judge_angled_crop_key")
            replay_features = self._describe_replay.get(
                self._candidate_progress_signature(detection)
            )
            if replay_features:
                enriched["describe_replayed"] = True
                describe_result = describe_result_from_features(
                    replay_features,
                    detection["class_name"],
                    0.0,
                )
            else:
                describe_result = await self._describe_agent.describe(
                    describe_crop,
                    detection["class_name"],
                    view_slot=view,
                    extra_crops=[angled_crop] if angled_crop is not None else None,
                )
            if describe_result and getattr(describe_result, "success", False):
                judge = await self._jev_route_describer_no(
                    enriched, detection, describe_result, view
                )
                enriched["describe_prompt_mode"] = getattr(describe_result, "prompt_mode", "legacy")
                if getattr(describe_result, "features", None):
                    enriched["describe_features"] = list(describe_result.features)
                enriched["describe_description"] = describe_result.description
                enriched["describe_severity"] = describe_result.severity_estimate
                enriched["describe_likely_defect"] = describe_result.likely_defect
                enriched["describe_location"] = describe_result.location_in_crop
                enriched["describe_suggested_class"] = getattr(
                    describe_result,
                    "suggested_class",
                    None,
                )
                enriched["gemma_description"] = describe_result.description
                enriched["gemma_severity"] = describe_result.severity_estimate
                enriched["gemma_likely_defect"] = describe_result.likely_defect
                enriched["gemma_location"] = describe_result.location_in_crop
                enriched["gemma_suggested_class"] = getattr(
                    describe_result,
                    "suggested_class",
                    None,
                )
            if judge is None:
                judge = await self._judge_detection(enriched, crop, describe_result, view_slot=view)

        if judge is not None:
            for field_name in (
                "family_packet_id",
                "family_packet_schema_version",
                "family_packet_member_ids",
                "family_packet_relationship",
                "family_packet_canonical_candidate_id",
                "family_packet_continuous_group_id",
                "family_packet_consolidation_eligible",
                "family_packet_effective_family",
                "family_packet_call_ids",
                "family_packet_parent_id",
                "family_packet_split_depth",
                "final_continuous_defect_id",
                "family_packet_shared_call",
            ):
                if field_name in judge:
                    enriched[field_name] = judge[field_name]
            enriched["vlm_description"] = judge["reason"]
            enriched["vlm_verdict"] = judge["verdict"]
            enriched["vlm_severity"] = SEVERITY_TEXT[judge["adjusted_severity"]]
            enriched["vlm_confidence_adjustment"] = (
                judge["adjusted_confidence"] - detection["confidence"]
            )
            enriched["vlm_adjusted_confidence"] = judge["adjusted_confidence"]
            enriched["confidence"] = judge["adjusted_confidence"]
            for field_name in (
                "family_id",
                "canonical_class",
                "subtype",
                "severity_label",
                "severity_score_1_to_10",
                "severity_confidence",
                "severity_rationale",
                "deduction_points_suggested",
                "pressability",
                "color_break",
                "paper_integrity_risk",
                "impostor_hypothesis",
                "review_recommended",
                "review_reasons",
                "visual_evidence",
                "box_fit",
                "box_edit_hint",
                "box_edit_recommended",
                "corrected_bbox_xywh",
                "box_edit_reason",
            ):
                value = judge.get(field_name)
                if value is not None:
                    enriched[f"vlm_{field_name}"] = value
            for field_name in (
                "judge_role",
                "judge_role_label",
                "judge_stage",
                "judge_model",
                "judge_provider",
                "judge_packet_id",
                "judge_packet_schema_version",
                "judge_prompt_policy_version",
                "judge_memory_policy_version",
                "judge_family_card_version",
                "judge_memory_mode",
                "judge_memory_example_counts",
                "judge_call_count",
                "judge_visual_pass",
                "judge_timing",
                "judge_timing_by_role",
                "judge_calls_by_role",
                "pipeline_profile",
                "qwen_codex_flow",
                "qwen_codex_primary_memory_enabled",
                "qwen_codex_primary_memory_example_counts",
                "qwen_codex_primary_model_router_enabled",
                "qwen_codex_primary_model_router_provider",
                "qwen_codex_primary_model_router_class",
                "qwen_codex_primary_model_router_default_model",
                "qwen_codex_primary_model_router_selected_model",
                "qwen_codex_primary_model_router_model_used",
                "qwen_codex_primary_model_router_routed",
                "qwen_codex_primary_model_router_default_fallback_used",
                "qwen_codex_primary_model_router_map",
                "qwen_codex_writing_marking_review_guard_enabled",
                "qwen_codex_writing_marking_review_guard_applied",
                "qwen_codex_writing_marking_review_guard_original_verdict",
                "qwen_codex_edge_consensus_review_rescue_enabled",
                "qwen_codex_edge_consensus_review_rescue_applied",
                "qwen_codex_edge_consensus_review_rescue_original_verdict",
                "qwen_codex_exemplar_cards_enabled",
                "qwen_codex_exemplar_cards_manifest",
                "qwen_codex_exemplar_cards_per_class",
                "qwen_codex_exemplar_card_count",
                "qwen_codex_exemplar_pair_ids",
                "qwen_codex_run_hygiene_flags",
                "qwen_codex_critic_failure_review",
                "qwen_codex_cloud_critic_used",
                "qwen_codex_cloud_critic_role",
                "qwen_codex_cloud_critic_label",
                "qwen_codex_cloud_critic_model",
                "qwen_codex_cloud_critic_provider",
                "qwen_codex_cloud_critic_confirm_downgraded",
                "qwen_codex_second_pass_role",
                "qwen_codex_second_pass_label",
                "qwen_codex_second_pass_provider",
                "qwen_codex_second_pass_model",
                "qwen_codex_second_pass_backend",
                "qwen_codex_second_pass_policy",
                "qwen_codex_second_pass_route",
                "qwen_codex_second_pass_skipped",
                "qwen_codex_second_pass_skip_reason",
                "local_council_enabled",
                "local_council_source",
                "local_council_escalation_required",
                "local_council_escalation_reasons",
                "local_council_acceptor_model",
                "local_council_acceptor_verdict",
                "local_council_acceptor_visual_evidence",
                "local_council_acceptor_reason",
                "local_council_rejector_model",
                "local_council_rejector_verdict",
                "local_council_rejector_visual_evidence",
                "local_council_rejector_reason",
                "final_judge_source",
                "arbitration_reason",
                "edge_consensus_required",
                "edge_consensus_met",
                "context_verdict",
                "context_visual_evidence",
                "context_reason",
                "zoom_verdict",
                "zoom_visual_evidence",
                "zoom_reason",
                "critic_verdict",
                "critic_visual_evidence",
                "critic_reason",
                "critic_model",
                "critic_provider",
                "reference_verdict",
                "reference_visual_evidence",
                "reference_reason",
                "reference_comparator_available",
                "visual_packet_ids",
                "visual_packet_paths",
                "edit_lane_attempted",
                "edit_lane_model",
                "edit_lane_provider",
                "edit_lane_latency_ms",
                "edit_lane_action",
                "edit_lane_reason",
                "edit_lane_visual_evidence",
                "edit_lane_corrected_bbox_xywh",
                "critic_skipped_by_edit_lane",
                "critic_skip_reason",
                "duplicate_cluster_id",
                "cluster_size",
                "canonical_candidate_id",
                "canonical_candidate_index",
                "overlap_iou",
                "overlap_over_smaller",
                "duplicate_action",
                "judge_critic_passed",
                "judge_critic_severity",
                "judge_critic_reasons",
                "judge_critic_force_review",
                "judge_critic_force_reject",
                "judge_critic_mode",
                "shadow_memory_judge",
                "shadow_memory_judge_packet_id",
                "shadow_memory_judge_verdict",
                "shadow_memory_judge_confidence",
                "shadow_memory_judge_reason",
                "shadow_memory_judge_critic_severity",
                "shadow_memory_judge_delta",
                "shadow_memory_judge_agrees",
                "shadow_memory_retrieved_example_counts",
                "shadow_memory_allowed_buckets",
            ):
                value = judge.get(field_name)
                if value is not None:
                    enriched[f"vlm_{field_name}"] = value
            visual_packet_ids = judge.get("visual_packet_ids")
            if isinstance(visual_packet_ids, dict):
                crop_ids = dict(enriched.get("crop_artifact_ids") or {})
                for name, artifact_id in visual_packet_ids.items():
                    if artifact_id:
                        crop_ids[f"judge_{name}"] = str(artifact_id)
                enriched["crop_artifact_ids"] = crop_ids
            if judge["verdict"] == "confirm":
                corrected_class = self._validated_corrected_class(
                    judge.get("corrected_class"),
                    str(enriched.get("class_name", "")),
                )
                if corrected_class:
                    self._apply_class_correction(enriched, corrected_class, judge)
                await self._maybe_apply_box_correction(
                    enriched,
                    judge,
                    crop,
                    img_w=img_w,
                    img_h=img_h,
                )
                self._mark_verified_proposal(enriched, judge)
                enriched["consensus_sources"] = sorted(base_sources | {"vlm"})
                enriched["consensus_count"] = len(enriched["consensus_sources"])
            elif judge["verdict"] == "reject":
                enriched["consensus_sources"] = sorted(base_sources)
                enriched["consensus_count"] = len(enriched["consensus_sources"])
                enriched["vlm_rejected"] = True
            else:
                corrected_class = self._validated_corrected_class(
                    judge.get("corrected_class"),
                    str(enriched.get("class_name", "")),
                )
                if corrected_class and self._should_ignore_tape_reclass(
                    str(enriched.get("class_name") or ""),
                    corrected_class,
                ):
                    self._record_ignored_class_correction(
                        enriched,
                        corrected_class,
                        judge,
                        reason=TAPE_RECLASS_PROTECTION_REASON,
                    )
                effective_class = self._validated_corrected_class(
                    judge.get("single_call_effective_class"),
                    str(enriched.get("class_name", "")),
                )
                if effective_class:
                    self._apply_class_correction(enriched, effective_class, judge)
                enriched["consensus_sources"] = sorted(base_sources)
                enriched["consensus_count"] = len(enriched["consensus_sources"])
                enriched["vlm_uncertain"] = True
        else:
            enriched["consensus_sources"] = sorted(base_sources)
            enriched["consensus_count"] = len(enriched["consensus_sources"])

        if enriched.get("vlm_prejudge_filtered") and not should_judge and judge is None:
            self._apply_prejudge_filter_outcome(enriched)

        judge_verdict = str((judge or {}).get("verdict") or "").lower()
        has_judge_verdict = judge_verdict in {"confirm", "reject", "review_rebox_reclass"}
        if (
            self._require_vlm_confirmation
            and not has_judge_verdict
            and not enriched.get("heuristic_rejected")
            and not enriched.get("vlm_rejected")
            and not enriched.get("vlm_merged_duplicate")
            and not enriched.get("vlm_low_yield_deferred")
        ):
            enriched["vlm_required_missing"] = True
            if judge_attempted:
                failure_reason = str((judge or {}).get("reason") or "").strip()
                enriched["vlm_description"] = "VLM confirmation required but the judge produced no verdict"
                if failure_reason:
                    enriched["vlm_description"] += f": {failure_reason}"
            elif crop is None and should_judge:
                enriched["vlm_description"] = (
                    "VLM confirmation required but the proposal crop was unavailable"
                )
            else:
                enriched["vlm_description"] = (
                    "VLM confirmation required but not run for this proposal"
                )
        if enriched.get("vlm_required_missing"):
            self._apply_high_impact_missing_qa_policy(enriched)
        if requires_color_fading_human_review(enriched):
            enriched["vlm_color_fading_human_audit_required"] = True
            enriched["vlm_color_fading_review_policy_version"] = (
                COLOR_FADING_REVIEW_POLICY_VERSION
            )
            enriched["vlm_color_fading_judge_verdict_audit_only"] = (
                judge_verdict or None
            )
            enriched["vlm_color_fading_automated_grade_excluded"] = True
            enriched["vlm_review_recommended"] = True
            raw_review_reasons = enriched.get("vlm_review_reasons")
            review_reasons = (
                list(raw_review_reasons)
                if isinstance(raw_review_reasons, list)
                else ([str(raw_review_reasons)] if raw_review_reasons else [])
            )
            if COLOR_FADING_REVIEW_REASON not in review_reasons:
                review_reasons.append(COLOR_FADING_REVIEW_REASON)
            enriched["vlm_review_reasons"] = review_reasons
            existing = str(enriched.get("vlm_description") or "").strip()
            suffix = (
                "Color-fading proposals require human QA; the judge verdict is "
                "retained for audit but excluded from automated grading."
            )
            enriched["vlm_description"] = f"{existing} {suffix}".strip()
        if (
            self._surface_wear_human_audit_required
            and str(enriched.get("class_name") or "") == "surface_wear"
            and judge_verdict in QWEN_CODEX_PHYSICAL_VERDICTS
            and not enriched.get("vlm_rejected")
        ):
            enriched["vlm_surface_wear_human_audit_required"] = True
            enriched["vlm_review_recommended"] = True
            review_reasons = enriched.get("vlm_review_reasons")
            if not isinstance(review_reasons, list):
                review_reasons = []
            enriched["vlm_review_reasons"] = [
                *review_reasons,
                "surface_wear_human_audit_required",
            ]
            existing = str(enriched.get("vlm_description") or "").strip()
            suffix = (
                "Surface-wear proposals require human QA until the class has "
                "enough audited positives/negatives for stronger automation."
            )
            enriched["vlm_description"] = f"{existing} {suffix}".strip()

        decision = self._trust_assigner.assign(
            enriched,
            detection_id=detection["detection_id"],
        )
        auto_accept_evaluation = self._auto_accept_calibrator.apply(enriched, decision)
        if auto_accept_evaluation.accepted:
            logger.info(
                "Audit calibration auto-accepted %s conf=%.3f floor=%.3f rate=%s n=%d",
                enriched.get("class_name"),
                auto_accept_evaluation.confidence,
                auto_accept_evaluation.min_confidence,
                auto_accept_evaluation.accept_rate,
                auto_accept_evaluation.labeled_samples,
            )
        effective_family_bucket = family_bucket_for_class(
            str(enriched.get("class_name", ""))
        )
        family_result = self._build_family_result(
            detection=enriched,
            decision=decision,
            family_bucket=effective_family_bucket,
            crop=crop,
            view=view,
            img_w=img_w,
            img_h=img_h,
            image_id=image_id,
            judge=judge,
        )
        if enriched.get("vlm_required_missing"):
            return family_result, None, enriched, judge
        if enriched.get("vlm_low_yield_deferred"):
            return family_result, None, enriched, judge
        if enriched.get("vlm_qwen_codex_cloud_critic_confirm_downgraded"):
            return family_result, None, enriched, judge
        if enriched.get("vlm_color_fading_human_audit_required"):
            return family_result, None, enriched, judge
        if enriched.get("vlm_surface_wear_human_audit_required"):
            return family_result, None, enriched, judge
        if enriched.get("vlm_merged_duplicate"):
            return family_result, None, enriched, judge
        if enriched.get("heuristic_rejected"):
            return family_result, None, enriched, judge
        if enriched.get("vlm_rejected"):
            return family_result, None, enriched, judge
        if not decision.accepted:
            return family_result, None, enriched, judge
        return family_result, enriched, None, judge

    def _family_result_reason_codes(
        self,
        decision: Any,
        detection: Dict[str, Any],
    ) -> List[str]:
        reason_codes = [code.value for code in decision.reason_codes]
        for reason in detection.get("vlm_judge_critic_reasons") or []:
            reason_text = str(reason or "").strip()
            if reason_text:
                reason_codes.append(f"judge_critic:{reason_text}")
        if detection.get("vlm_judge_critic_force_review"):
            reason_codes.append("judge_critic_force_review")
        if detection.get("vlm_judge_critic_force_reject"):
            reason_codes.append("judge_critic_force_reject")
        if detection.get("vlm_surface_wear_human_audit_required"):
            reason_codes.append("surface_wear_human_audit_required")
        if detection.get("vlm_color_fading_human_audit_required"):
            reason_codes.append(COLOR_FADING_REVIEW_REASON)
        if detection.get("vlm_merged_duplicate"):
            reason_codes.append(LOW_RISK_DUPLICATE_ROUTE)
        if detection.get("vlm_low_yield_deferred"):
            reason = str(detection.get("vlm_low_yield_defer_reason") or "").strip()
            reason_codes.append(
                f"{LOW_YIELD_DEFER_ACTION}:{reason}" if reason else LOW_YIELD_DEFER_ACTION
            )
        if detection.get("vlm_large_model_triage_required"):
            reason = str(detection.get("vlm_large_model_triage_reason") or "").strip()
            reason_codes.append(
                f"large_model_triage:{reason}" if reason else "large_model_triage"
            )
        if detection.get("vlm_prejudge_human_audit_required"):
            reason = str(detection.get("duplicate_route_reason") or "").strip()
            if reason:
                reason_codes.append(f"prejudge_human_audit_required:{reason}")
        return reason_codes

    def _detector_source(self, detection: Dict[str, Any]) -> str:
        return str(detection.get("source") or "detector")

    def _run_heuristics(
        self,
        detection: Dict[str, Any],
        crop: Optional[CropArtifact],
        img_w: int,
        img_h: int,
    ) -> Optional[Any]:
        if self._heuristics_mode not in {"log", "active"} or crop is None:
            return None

        x, y, w, h = detection["bbox"]
        normalized_box = [
            max(0.0, min(1.0, x / max(img_w, 1))),
            max(0.0, min(1.0, y / max(img_h, 1))),
            max(0.0, min(1.0, (x + w) / max(img_w, 1))),
            max(0.0, min(1.0, (y + h) / max(img_h, 1))),
        ]

        try:
            from app.services.heuristics_engine import heuristics_engine

            result = heuristics_engine.analyze(
                crop=crop.image,
                defect_class=str(detection.get("class_name") or ""),
                mask_rle=detection.get("mask_rle"),
                yolo_confidence=float(detection.get("confidence", 0.0)),
                bbox_normalized_xyxy=normalized_box,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Family lane heuristics failed for %s: %s",
                detection.get("class_name"),
                exc,
            )
            return None

        decision = getattr(result, "decision", "")
        decision_value = getattr(decision, "value", decision)
        detection["heuristic_decision"] = str(decision_value)
        detection["heuristic_class_match"] = float(
            getattr(result, "class_match_score", 0.0)
        )
        detection["heuristic_severity_signal"] = float(
            getattr(result, "severity_signal", 0.0)
        )
        detection["heuristic_features"] = dict(getattr(result, "features", {}) or {})
        detection["heuristic_reason"] = str(getattr(result, "reason", "") or "")
        detection["heuristic_analyzer"] = str(
            getattr(result, "analyzer_name", "") or ""
        )
        return result

    def _validated_corrected_class(
        self,
        raw_value: Any,
        current_class: str,
    ) -> Optional[str]:
        corrected = _normalize_class_candidate(raw_value)
        current_judge_class = _judge_canonical_class_name(current_class)
        if not corrected:
            return None
        if corrected == current_judge_class:
            if current_judge_class != current_class:
                return current_judge_class
            return None
        if corrected not in JUDGE_CANONICAL_CLASS_SET:
            logger.info(
                "Ignoring non-canonical VLM corrected_class=%r for %s",
                raw_value,
                current_class,
            )
            return None
        return corrected

    def _apply_class_correction(
        self,
        detection: Dict[str, Any],
        corrected_class: str,
        judge: Dict[str, Any],
    ) -> None:
        original_class = str(detection.get("class_name") or "")
        if corrected_class == original_class:
            return
        if self._should_ignore_tape_reclass(original_class, corrected_class):
            self._record_ignored_class_correction(
                detection,
                corrected_class,
                judge,
                reason=TAPE_RECLASS_PROTECTION_REASON,
            )
            return

        original_class_id = detection.get("class_id")
        detection.setdefault("original_class_name", original_class)
        detection.setdefault("original_class_id", original_class_id)
        detection.setdefault("detector_class_name", original_class)
        detection["vlm_corrected_from"] = original_class
        detection["vlm_corrected_class"] = corrected_class
        detection["vlm_class_correction_reason"] = str(judge.get("reason", ""))
        detection["class_name"] = corrected_class
        detection["class_id"] = _class_id_for_name(corrected_class)

        prefix = f"VLM corrected class from {original_class} to {corrected_class}."
        existing_description = str(detection.get("vlm_description") or "").strip()
        detection["vlm_description"] = (
            f"{prefix} {existing_description}" if existing_description else prefix
        )

    def _should_ignore_tape_reclass(
        self,
        original_class: str,
        corrected_class: str,
    ) -> bool:
        return original_class == "tape" and corrected_class != "tape"

    def _record_ignored_class_correction(
        self,
        detection: Dict[str, Any],
        corrected_class: str,
        judge: Dict[str, Any],
        *,
        reason: str,
    ) -> None:
        original_class = str(detection.get("class_name") or "")
        detection["vlm_class_correction_ignored"] = True
        detection["vlm_ignored_corrected_from"] = original_class
        detection["vlm_ignored_corrected_class"] = corrected_class
        detection["vlm_ignored_class_correction_reason"] = str(judge.get("reason", ""))
        detection["vlm_rejected_model_claim"] = corrected_class
        detection["vlm_reclass_protection_reason"] = reason
        review_reasons = list(detection.get("vlm_review_reasons") or [])
        if reason not in review_reasons:
            review_reasons.append(reason)
        detection["vlm_review_reasons"] = review_reasons

        prefix = (
            f"VLM attempted to reclass {original_class} to {corrected_class}; "
            f"ignored by {reason}."
        )
        existing_description = str(detection.get("vlm_description") or "").strip()
        detection["vlm_description"] = (
            f"{prefix} {existing_description}" if existing_description else prefix
        )

    def _normalize_corrected_bbox(
        self,
        raw_value: Any,
        *,
        img_w: int,
        img_h: int,
        crop: Optional[CropArtifact] = None,
    ) -> Optional[List[float]]:
        if raw_value in (None, "", "none", "null"):
            return None
        if isinstance(raw_value, str):
            try:
                raw_value = json.loads(raw_value)
            except json.JSONDecodeError:
                raw_value = [
                    part.strip()
                    for part in raw_value.split(",")
                    if part.strip()
                ]
        if not isinstance(raw_value, (list, tuple)) or len(raw_value) < 4:
            return None
        try:
            x, y, w, h = [float(value) for value in raw_value[:4]]
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(value) for value in (x, y, w, h)):
            return None
        if w <= 1.0 or h <= 1.0:
            return None

        if crop is not None and crop.crop_xyxy:
            cx1, cy1, cx2, cy2 = [float(value) for value in crop.crop_xyxy[:4]]
            x = max(cx1, min(x, cx2 - 1.0))
            y = max(cy1, min(y, cy2 - 1.0))
            w = max(1.0, min(w, cx2 - x))
            h = max(1.0, min(h, cy2 - y))
        else:
            img_w = max(int(img_w), 1)
            img_h = max(int(img_h), 1)
            x = max(0.0, min(x, float(img_w) - 1.0))
            y = max(0.0, min(y, float(img_h) - 1.0))
            w = max(1.0, min(w, float(img_w) - x))
            h = max(1.0, min(h, float(img_h) - y))

        return [round(x, 2), round(y, 2), round(w, 2), round(h, 2)]

    def _bbox_edit_metrics(
        self,
        original: List[float],
        corrected: List[float],
    ) -> Dict[str, float]:
        ox, oy, ow, oh = [float(value) for value in original[:4]]
        cx, cy, cw, ch = [float(value) for value in corrected[:4]]
        ox2, oy2 = ox + ow, oy + oh
        cx2, cy2 = cx + cw, cy + ch
        ix1, iy1 = max(ox, cx), max(oy, cy)
        ix2, iy2 = min(ox2, cx2), min(oy2, cy2)
        inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
        original_area = max(ow, 1.0) * max(oh, 1.0)
        corrected_area = max(cw, 1.0) * max(ch, 1.0)
        union = max(original_area + corrected_area - inter, 1.0)
        original_center = (ox + ow / 2.0, oy + oh / 2.0)
        corrected_center = (cx + cw / 2.0, cy + ch / 2.0)
        center_shift = math.hypot(
            corrected_center[0] - original_center[0],
            corrected_center[1] - original_center[1],
        )
        return {
            "iou": round(inter / union, 4),
            "area_ratio": round(corrected_area / max(original_area, 1.0), 4),
            "center_shift_px": round(center_shift, 2),
        }

    def _box_edit_requires_verification(
        self,
        *,
        hint: str,
        original: List[float],
        metrics: Dict[str, float],
    ) -> bool:
        if hint in {"rebox", "shift"}:
            return True
        if hint in {"expand", "shrink"}:
            max_small_shift = max(12.0, 0.35 * max(float(original[2]), float(original[3]), 1.0))
            return not (
                metrics["iou"] >= 0.65
                and 0.5 <= metrics["area_ratio"] <= 2.0
                and metrics["center_shift_px"] <= max_small_shift
            )
        return True

    def _box_verification_crop(
        self,
        parent: CropArtifact,
        corrected_bbox: List[float],
    ) -> CropArtifact:
        px1, py1, _px2, _py2 = [float(value) for value in parent.crop_xyxy[:4]]
        x, y, w, h = [float(value) for value in corrected_bbox[:4]]
        rel_x = x - px1
        rel_y = y - py1
        pad_x = max(w * 0.30, 32.0)
        pad_y = max(h * 0.30, 32.0)
        crop_w, crop_h = parent.image.size
        x1 = max(0, int(rel_x - pad_x))
        y1 = max(0, int(rel_y - pad_y))
        x2 = min(crop_w, int(rel_x + w + pad_x))
        y2 = min(crop_h, int(rel_y + h + pad_y))
        if x2 <= x1 or y2 <= y1:
            return parent
        image = parent.image.crop((x1, y1, x2, y2))
        return CropArtifact(
            key=f"{parent.key}_vlm_box_verify",
            image=image,
            image_width=parent.image_width,
            image_height=parent.image_height,
            crop_xyxy=[px1 + x1, py1 + y1, px1 + x2, py1 + y2],
            context_ratio=0.30,
            view=parent.view,
        )

    async def _verify_box_correction(
        self,
        detection: Dict[str, Any],
        parent_crop: CropArtifact,
        corrected_bbox: List[float],
        judge: Dict[str, Any],
    ) -> Dict[str, Any]:
        verify_crop = self._box_verification_crop(parent_crop, corrected_bbox)
        verify_detection = dict(detection)
        verify_detection["bbox"] = corrected_bbox
        verify_detection["crop_key"] = verify_crop.key
        prompt = (
            "Verify this corrected comic-cover defect box.\n"
            "Return one JSON object only: "
            '{"verdict":"confirm|reject","adjusted_confidence":0.0-1.0,'
            '"reason":"short visual reason"}\n'
            f"Defect class: {verify_detection.get('class_name')}.\n"
            f"Corrected bbox_xywh full-image pixels: {corrected_bbox}.\n"
            f"Previous judge reason: {judge.get('reason', '')}\n"
            "The image crop is centered around the corrected box. Confirm only "
            "if this corrected box contains the visible physical defect and is "
            "a better localization than the original proposal; otherwise reject."
        )
        t0 = time.perf_counter()
        try:
            raw, parse_failures_by_model, model_used = await self._invoke_judge_vlm(
                detection=verify_detection,
                crop=verify_crop,
                prompt=prompt,
            )
        except Exception as exc:
            if self._vlm_provider == "openrouter" and openrouter_evaluation_enabled():
                if isinstance(exc, OpenRouterEvaluationTerminalError):
                    raise
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation box verification call failed",
                    stage="bbox_verification",
                    model=str(detection.get("vlm_model_used") or self._qwen_model),
                    kind="api_or_contract_error",
                ) from exc
            return {
                "verified": False,
                "reason": f"box_edit_verification_error:{exc}",
                "latency_ms": (time.perf_counter() - t0) * 1000,
            }
        parsed = _parse_json(raw)
        if parsed is None:
            if self._vlm_provider == "openrouter" and openrouter_evaluation_enabled():
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation box verification returned unrecovered JSON",
                    stage="bbox_verification",
                    model=str(model_used or self._qwen_model),
                    kind="json_parse_failed",
                )
            return {
                "verified": False,
                "reason": "box_edit_verification_parse_failed",
                "latency_ms": (time.perf_counter() - t0) * 1000,
                "parse_failures_by_model": parse_failures_by_model,
                "model_used": model_used,
            }
        verdict = self._verdict_from_judge_response(parsed)
        return {
            "verified": verdict == "confirm",
            "verdict": verdict,
            "confidence": self._confidence_from_judge_response(
                parsed,
                verify_detection,
                verdict,
            ),
            "reason": self._reason_from_judge_response(parsed, verify_detection, verdict),
            "latency_ms": (time.perf_counter() - t0) * 1000,
            "parse_failures_by_model": parse_failures_by_model,
            "model_used": model_used,
        }

    def _apply_validated_box_correction(
        self,
        detection: Dict[str, Any],
        corrected_bbox: List[float],
        *,
        metrics: Dict[str, float],
        source: str,
        reason: str,
        verified: bool,
    ) -> None:
        original = [float(value) for value in detection.get("bbox", [])[:4]]
        detection["vlm_original_bbox"] = original
        detection["bbox"] = list(corrected_bbox)
        detection["bbox_space"] = "image_xywh"
        detection["bbox_source_format"] = "xywh"
        detection["vlm_bbox_edit_applied"] = True
        detection["vlm_bbox_edit_source"] = source
        detection["vlm_bbox_edit_verified"] = verified
        detection["vlm_bbox_edit_iou"] = metrics["iou"]
        detection["vlm_bbox_edit_area_ratio"] = metrics["area_ratio"]
        detection["vlm_bbox_edit_center_shift_px"] = metrics["center_shift_px"]
        if reason:
            detection["vlm_bbox_edit_verification_reason"] = reason
        edit_reason = str(detection.get("vlm_box_edit_reason") or reason or "").strip()
        if edit_reason:
            prefix = f"VLM adjusted bbox: {edit_reason}."
            existing_description = str(detection.get("vlm_description") or "").strip()
            detection["vlm_description"] = (
                f"{prefix} {existing_description}" if existing_description else prefix
            )

    async def _maybe_apply_box_correction(
        self,
        detection: Dict[str, Any],
        judge: Dict[str, Any],
        crop: Optional[CropArtifact],
        *,
        img_w: int,
        img_h: int,
    ) -> None:
        corrected = judge.get("corrected_bbox_xywh")
        if not corrected:
            return
        detection["vlm_corrected_bbox_xywh"] = list(corrected)
        detection["vlm_corrected_bbox"] = list(corrected)

        if not self._apply_vlm_box_edits:
            detection["vlm_bbox_edit_applied"] = False
            detection["vlm_bbox_edit_ignored_reason"] = "box_edit_policy_disabled"
            return

        hint = str(judge.get("box_edit_hint") or "").strip().lower()
        if hint in {"", "none", "delete", "split", "uncertain"}:
            detection["vlm_bbox_edit_applied"] = False
            detection["vlm_bbox_edit_ignored_reason"] = f"box_edit_hint:{hint or 'none'}"
            return
        if judge.get("box_edit_recommended") is False:
            detection["vlm_bbox_edit_applied"] = False
            detection["vlm_bbox_edit_ignored_reason"] = "box_edit_not_recommended"
            return

        original = [float(value) for value in detection.get("bbox", [])[:4]]
        if len(original) != 4:
            detection["vlm_bbox_edit_applied"] = False
            detection["vlm_bbox_edit_ignored_reason"] = "missing_original_bbox"
            return

        corrected = self._normalize_corrected_bbox(
            corrected,
            img_w=img_w,
            img_h=img_h,
            crop=crop,
        )
        if not corrected:
            detection["vlm_bbox_edit_applied"] = False
            detection["vlm_bbox_edit_ignored_reason"] = "invalid_corrected_bbox"
            return
        detection["vlm_corrected_bbox_xywh"] = list(corrected)
        detection["vlm_corrected_bbox"] = list(corrected)
        metrics = self._bbox_edit_metrics(original, corrected)
        detection["vlm_bbox_edit_iou"] = metrics["iou"]
        detection["vlm_bbox_edit_area_ratio"] = metrics["area_ratio"]
        detection["vlm_bbox_edit_center_shift_px"] = metrics["center_shift_px"]
        if metrics["area_ratio"] < 0.05 or metrics["area_ratio"] > 20.0:
            detection["vlm_bbox_edit_applied"] = False
            detection["vlm_bbox_edit_ignored_reason"] = "box_edit_area_ratio_out_of_range"
            return

        needs_verification = self._box_edit_requires_verification(
            hint=hint,
            original=original,
            metrics=metrics,
        )
        if not needs_verification:
            self._apply_validated_box_correction(
                detection,
                corrected,
                metrics=metrics,
                source="family_judge_inline",
                reason=str(judge.get("box_edit_reason") or ""),
                verified=False,
            )
            return

        detection["vlm_bbox_edit_verification_required"] = True
        if not self._verify_vlm_box_edits or crop is None:
            detection["vlm_bbox_edit_applied"] = False
            detection["vlm_bbox_edit_ignored_reason"] = (
                "box_edit_verification_disabled"
                if not self._verify_vlm_box_edits
                else "box_edit_verification_crop_missing"
            )
            return

        verification = await self._verify_box_correction(
            detection,
            crop,
            corrected,
            judge,
        )
        detection["vlm_bbox_edit_verification"] = verification
        if not verification.get("verified"):
            detection["vlm_bbox_edit_applied"] = False
            detection["vlm_bbox_edit_ignored_reason"] = str(
                verification.get("reason") or "box_edit_verification_rejected"
            )
            return

        self._apply_validated_box_correction(
            detection,
            corrected,
            metrics=metrics,
            source="family_judge_verified",
            reason=str(verification.get("reason") or judge.get("box_edit_reason") or ""),
            verified=True,
        )

    def _mark_verified_proposal(
        self,
        detection: Dict[str, Any],
        judge: Dict[str, Any],
    ) -> None:
        if not detection.get("proposal_only"):
            return
        class_name = str(detection.get("class_name") or "").strip()
        if class_name not in CANONICAL_CLASS_SET:
            return
        detection["proposal_verified"] = True
        detection["proposal_verified_by"] = "vlm"
        detection["proposal_verified_class"] = class_name
        raw_corrected_class = judge.get("raw_corrected_class", judge.get("corrected_class"))
        if raw_corrected_class is not None:
            detection["proposal_verification_class_source"] = str(raw_corrected_class)

    def _severity_from_judge_response(self, parsed: Dict[str, Any]) -> int:
        raw_adjusted = parsed.get("adjusted_severity")
        if raw_adjusted is not None:
            try:
                return max(1, min(3, int(raw_adjusted)))
            except (TypeError, ValueError):
                pass

        label = str(parsed.get("severity_label") or "").strip().lower()
        if label in CARD_SEVERITY_TO_INT:
            return CARD_SEVERITY_TO_INT[label]

        raw_score = parsed.get("severity_score_1_to_10", parsed.get("severity_score"))
        if raw_score is not None:
            try:
                score = float(raw_score)
            except (TypeError, ValueError):
                score = 5.0
            if score <= 4.0:
                return 1
            if score <= 6.0:
                return 2
            return 3

        return 2

    def _verdict_from_judge_response(self, parsed: Dict[str, Any]) -> str:
        raw_verdict = str(parsed.get("verdict") or "").strip().lower()
        if raw_verdict in {"confirm", "confirmed", "accept", "accepted", "true"}:
            return "confirm"
        if raw_verdict in {"reject", "rejected", "deny", "false", "not_defect"}:
            return "reject"
        if raw_verdict in {"review_rebox_reclass", "rebox", "reclass", "needs_rebox", "needs_reclass"}:
            return "review_rebox_reclass"
        if raw_verdict in {"uncertain", "review", "needs_review", "abstain"}:
            return "uncertain"

        raw_confirmed = parsed.get("confirmed")
        if isinstance(raw_confirmed, bool):
            return "confirm" if raw_confirmed else "reject"
        if isinstance(raw_confirmed, str):
            return "confirm" if raw_confirmed.strip().lower() in {"1", "true", "yes"} else "reject"

        return "uncertain"

    def _confidence_from_judge_response(
        self,
        parsed: Dict[str, Any],
        detection: Dict[str, Any],
        verdict: str,
    ) -> float:
        raw_confidence = parsed.get("adjusted_confidence", parsed.get("confidence"))
        if raw_confidence is None:
            base = float(detection.get("confidence", 0.0))
            return min(base, 0.25) if verdict == "reject" else base
        try:
            confidence = float(raw_confidence)
        except (TypeError, ValueError):
            confidence = float(detection.get("confidence", 0.0))
        return max(0.0, min(1.0, confidence))

    def _reason_from_judge_response(
        self,
        parsed: Dict[str, Any],
        detection: Dict[str, Any],
        verdict: str,
    ) -> str:
        reason = str(parsed.get("reason") or "").strip()
        visual_evidence = str(parsed.get("visual_evidence") or "").strip()
        subtype = str(parsed.get("subtype") or "").strip()
        impostor = str(parsed.get("impostor_hypothesis") or "").strip()
        review_reasons = parsed.get("review_reasons")
        box_fit = str(parsed.get("box_fit") or "").strip()
        box_edit_reason = str(parsed.get("box_edit_reason") or "").strip()

        parts: List[str] = []
        if reason:
            parts.append(reason)
        if visual_evidence and visual_evidence.lower() not in reason.lower():
            parts.append(visual_evidence)
        if subtype and subtype not in {"none", "null", "other_uncertain"}:
            parts.append(f"subtype={subtype}")
        if verdict == "reject" and impostor and impostor not in {"none", "null"}:
            parts.append(f"impostor={impostor}")
        if isinstance(review_reasons, list):
            compact_reasons = _compact_card_values(review_reasons, 3)
            if compact_reasons:
                parts.append(f"review={compact_reasons}")
        if box_fit and box_fit not in {"none", "null", "tight"}:
            parts.append(f"box_fit={box_fit}")
        if box_edit_reason and box_edit_reason.lower() not in reason.lower():
            parts.append(f"box_edit={box_edit_reason}")

        if not parts:
            class_name = detection.get("class_name", "defect")
            return (
                f"VLM confirmed physical evidence for {class_name}."
                if verdict == "confirm"
                else f"VLM rejected {class_name} as non-damage."
            )
        return "; ".join(parts)[:600]

    def _normalize_judge_response(
        self,
        parsed: Dict[str, Any],
        detection: Dict[str, Any],
        family_card: Optional[Dict[str, Any]],
        latency_ms: float,
        crop: Optional[CropArtifact] = None,
    ) -> Dict[str, Any]:
        verdict = self._verdict_from_judge_response(parsed)
        raw_corrected_class = parsed.get("corrected_class")
        if raw_corrected_class is None:
            raw_corrected_class = parsed.get("canonical_class")
        raw_canonical_class = parsed.get("canonical_class")
        canonical_class = _normalize_class_candidate(raw_canonical_class)
        if canonical_class not in JUDGE_CANONICAL_CLASS_SET:
            raw_canonical_text = str(raw_canonical_class or "").strip().lower()
            canonical_class = (
                None
                if raw_canonical_text in {"", "same", "none", "null"}
                else raw_canonical_class
            )
        current_class = str(detection.get("class_name", ""))
        raw_corrected_bbox = (
            parsed.get("corrected_bbox_xywh")
            if parsed.get("corrected_bbox_xywh") is not None
            else parsed.get("corrected_bbox")
        )
        if raw_corrected_bbox is None:
            raw_corrected_bbox = parsed.get("bbox_xywh")
        corrected_class = self._validated_corrected_class(
            raw_corrected_class,
            current_class,
        )
        folded_current_class = _judge_canonical_class_name(current_class)
        if (
            verdict == "confirm"
            and corrected_class is None
            and folded_current_class
            and folded_current_class != current_class
        ):
            corrected_class = folded_current_class

        judge = {
            "verdict": verdict,
            "adjusted_confidence": self._confidence_from_judge_response(
                parsed,
                detection,
                verdict,
            ),
            "adjusted_severity": self._severity_from_judge_response(parsed),
            "corrected_class": corrected_class,
            "raw_corrected_class": raw_corrected_class,
            "family_id": parsed.get("family_id") or (family_card or {}).get("family_id"),
            "canonical_class": canonical_class,
            "raw_canonical_class": raw_canonical_class,
            "subtype": parsed.get("subtype"),
            "severity_label": parsed.get("severity_label"),
            "severity_score_1_to_10": parsed.get("severity_score_1_to_10"),
            "severity_confidence": parsed.get("severity_confidence"),
            "severity_rationale": parsed.get("severity_rationale"),
            "deduction_points_suggested": parsed.get("deduction_points_suggested"),
            "pressability": parsed.get("pressability"),
            "color_break": parsed.get("color_break"),
            "paper_integrity_risk": parsed.get("paper_integrity_risk"),
            "impostor_hypothesis": parsed.get("impostor_hypothesis"),
            "review_recommended": parsed.get("review_recommended"),
            "review_reasons": parsed.get("review_reasons"),
            "visual_evidence": parsed.get("visual_evidence"),
            "box_fit": parsed.get("box_fit"),
            "box_edit_hint": parsed.get("box_edit_hint"),
            "box_edit_recommended": parsed.get("box_edit_recommended"),
            "corrected_bbox_xywh": self._normalize_corrected_bbox(
                raw_corrected_bbox,
                img_w=int(crop.image_width if crop is not None else detection.get("image_width", 0) or 0),
                img_h=int(crop.image_height if crop is not None else detection.get("image_height", 0) or 0),
                crop=crop,
            ),
            "box_edit_reason": parsed.get("box_edit_reason"),
            "confirmed": verdict == "confirm",
            "reason": self._reason_from_judge_response(parsed, detection, verdict),
            "latency_ms": latency_ms,
        }
        return judge

    def _qwen_codex_primary_router_class(self, detection: Dict[str, Any]) -> str:
        return _normalize_class_candidate(detection.get("class_name")) or "unknown"

    def _qwen_codex_primary_router_model_for_detection(
        self,
        detection: Dict[str, Any],
    ) -> Optional[str]:
        if (
            not self._qwen_codex_primary_model_router_enabled
            or self._vlm_provider != "openrouter"
        ):
            return None
        class_name = self._qwen_codex_primary_router_class(detection)
        return self._qwen_codex_primary_model_by_class.get(class_name)

    def _qwen_codex_primary_model_candidates(
        self,
        detection: Dict[str, Any],
    ) -> List[str]:
        default_model = str(self._qwen_model or "").strip()
        routed_model = self._qwen_codex_primary_router_model_for_detection(detection)
        models: List[str] = []
        if routed_model:
            models.append(routed_model)
        if default_model and default_model not in models:
            models.append(default_model)
        for model in self._qwen_fallback_models:
            model_id = str(model or "").strip()
            if model_id and model_id not in models:
                models.append(model_id)
        return models

    def _qwen_codex_primary_model_router_telemetry(
        self,
        detection: Dict[str, Any],
        *,
        model_used: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not self._qwen_codex_primary_model_router_enabled:
            return {}
        class_name = self._qwen_codex_primary_router_class(detection)
        routed_model = self._qwen_codex_primary_router_model_for_detection(detection)
        selected_model = routed_model or str(self._qwen_model or "").strip()
        fields: Dict[str, Any] = {
            "qwen_codex_primary_model_router_enabled": True,
            "qwen_codex_primary_model_router_provider": self._vlm_provider,
            "qwen_codex_primary_model_router_class": class_name,
            "qwen_codex_primary_model_router_default_model": str(self._qwen_model or "").strip(),
            "qwen_codex_primary_model_router_selected_model": selected_model,
            "qwen_codex_primary_model_router_routed": bool(routed_model),
            "qwen_codex_primary_model_router_map": dict(
                self._qwen_codex_primary_model_by_class
            ),
        }
        if model_used:
            fields["qwen_codex_primary_model_router_model_used"] = model_used
            fields["qwen_codex_primary_model_router_default_fallback_used"] = bool(
                routed_model
                and model_used == fields["qwen_codex_primary_model_router_default_model"]
                and routed_model != model_used
            )
        return fields

    async def _invoke_judge_vlm(
        self,
        *,
        detection: Dict[str, Any],
        crop: CropArtifact,
        prompt: str,
        visual_crops: Optional[List[CropArtifact]] = None,
        max_tokens: Optional[int] = None,
        json_schema: Optional[Dict[str, Any]] = None,
        packet_repair_prompt: Optional[str] = None,
        packet_expected_ids: Optional[List[str]] = None,
        call_counter: Optional[Dict[str, int]] = None,
        text_only: bool = False,
        allow_json_repair: bool = True,
    ) -> tuple[str, Dict[str, int], Optional[str]]:
        parse_failures_by_model: Dict[str, int] = {}
        model_used: Optional[str] = None
        visual_crops = [] if text_only else (visual_crops or [crop])
        judge_max_tokens = max(1, int(max_tokens or self._judge_max_tokens))
        judge_json_schema = json_schema or LMSTUDIO_JUDGE_JSON_SCHEMA
        repair_retries = (
            max(0, self._judge_json_repair_retries) if allow_json_repair else 0
        )
        if packet_repair_prompt is not None:
            repair_retries = min(1, repair_retries)

        def packet_text_repair_allowed(raw_response: str) -> bool:
            return bool(
                packet_repair_prompt is None
                or not packet_expected_ids
                or packet_text_has_recoverable_verdicts(
                    raw_response,
                    packet_expected_ids,
                )
            )

        def note_call() -> None:
            if call_counter is not None:
                call_counter["count"] = int(call_counter.get("count") or 0) + 1

        def text_repair_prompt(raw_response: str) -> str:
            if packet_repair_prompt is None:
                return self._judge_json_text_repair_prompt(raw_response, detection)
            clipped = str(raw_response or "").strip()[:6000]
            return (
                "Repair the malformed packet response into exactly one valid JSON "
                "object. Validator error: packet_json_parse_failed. Preserve every "
                "candidate verdict and visual claim. Preserve relationships unless a "
                "relationship/canonical link is structurally impossible under the "
                "contract; correct only that link. Do not invent visual claims or "
                "candidate IDs.\nOriginal packet contract:\n"
                f"{packet_repair_prompt}\nMalformed response:\n{clipped}"
            )

        def visual_repair_prompt() -> str:
            if packet_repair_prompt is None:
                return self._judge_json_repair_prompt(detection)
            return (
                "The previous packet response was invalid. Re-inspect every attached "
                "candidate and return exactly one valid JSON object satisfying this "
                f"contract:\n{packet_repair_prompt}"
            )
        if self._vlm_provider == "codex":
            raw = ""
            last_error: Optional[Exception] = None
            images = [visual_crop.image for visual_crop in visual_crops]
            for model in [self._qwen_model, *self._qwen_fallback_models]:
                try:
                    note_call()
                    raw = await _codex_cli_call(
                        model=model,
                        user_text=prompt,
                        images=images,
                        cwd=self._codex_workdir,
                        timeout_sec=self._codex_exec_timeout_sec,
                        local_provider=self._codex_local_provider,
                        ignore_user_config=self._codex_ignore_user_config,
                    )
                except Exception as exc:
                    last_error = exc
                    logger.warning(
                        "Family lane Codex judge model %s failed for %s: %s",
                        model,
                        detection["class_name"],
                        exc,
                    )
                    continue
                if _parse_json(raw) is not None:
                    model_used = model
                    break
                parse_failures_by_model[model] = parse_failures_by_model.get(model, 0) + 1
                for repair_attempt in range(repair_retries):
                    repaired_raw = ""
                    if raw.strip() and packet_text_repair_allowed(raw):
                        logger.warning(
                            "Family lane Codex judge model %s returned unparseable JSON for %s; retrying text JSON repair %d/%d",
                            model,
                            detection["class_name"],
                            repair_attempt + 1,
                            max(0, self._judge_json_repair_retries),
                        )
                        try:
                            note_call()
                            repaired_raw = await _codex_cli_call(
                                model=model,
                                user_text=text_repair_prompt(raw),
                                images=[],
                                cwd=self._codex_workdir,
                                timeout_sec=self._codex_exec_timeout_sec,
                                local_provider=self._codex_local_provider,
                                ignore_user_config=self._codex_ignore_user_config,
                            )
                        except Exception as exc:
                            last_error = exc
                            logger.warning(
                                "Family lane Codex text JSON repair model %s failed for %s: %s",
                                model,
                                detection["class_name"],
                                exc,
                            )
                            repaired_raw = ""
                        if _parse_json(repaired_raw) is not None:
                            raw = repaired_raw
                            model_used = model
                            break

                    if packet_repair_prompt is not None:
                        break
                    parse_failures_by_model[model] = parse_failures_by_model.get(model, 0) + 1
                    logger.warning(
                        "Family lane Codex JSON repair failed for %s with model %s; retrying visual answer",
                        detection["class_name"],
                        model,
                    )
                    try:
                        note_call()
                        raw = await _codex_cli_call(
                            model=model,
                            user_text=visual_repair_prompt(),
                            images=images,
                            cwd=self._codex_workdir,
                            timeout_sec=self._codex_exec_timeout_sec,
                            local_provider=self._codex_local_provider,
                            ignore_user_config=self._codex_ignore_user_config,
                        )
                    except Exception as exc:
                        last_error = exc
                        logger.warning(
                            "Family lane Codex JSON repair model %s failed for %s: %s",
                            model,
                            detection["class_name"],
                            exc,
                        )
                        break
                    if _parse_json(raw) is not None:
                        model_used = model
                        break
                    parse_failures_by_model[model] = parse_failures_by_model.get(model, 0) + 1
                if model_used:
                    break
                logger.warning(
                    "Family lane Codex judge model %s returned unparseable/empty JSON for %s",
                    model,
                    detection["class_name"],
                )
            else:
                if last_error is not None:
                    raise last_error
            return raw, parse_failures_by_model, model_used

        if self._vlm_provider == "lmstudio":
            raw = ""
            last_error: Optional[Exception] = None
            image_b64s = [_pil_to_b64(visual_crop.image) for visual_crop in visual_crops]
            for model in [self._qwen_model, *self._qwen_fallback_models]:
                try:
                    note_call()
                    raw = await _lmstudio_call(
                        base_url=self._lmstudio_base_url,
                        model=model,
                        system="Return exactly one valid JSON object. No markdown. No prose.",
                        user_text=prompt,
                        image_b64="",
                        image_b64s=image_b64s,
                        max_tokens=judge_max_tokens,
                        temperature=0.1,
                        json_schema=judge_json_schema,
                        timeout_sec=float(self._lmstudio_timeout_sec),
                    )
                except Exception as exc:
                    last_error = exc
                    logger.warning(
                        "Family lane LM Studio judge model %s failed for %s: %s",
                        model,
                        detection["class_name"],
                        exc,
                    )
                    continue
                if _parse_json(raw) is not None:
                    model_used = model
                    break
                parse_failures_by_model[model] = parse_failures_by_model.get(model, 0) + 1
                for repair_attempt in range(repair_retries):
                    repaired_raw = ""
                    if raw.strip() and packet_text_repair_allowed(raw):
                        logger.warning(
                            "Family lane LM Studio judge model %s returned unparseable JSON for %s; retrying text JSON repair %d/%d",
                            model,
                            detection["class_name"],
                            repair_attempt + 1,
                            max(0, self._judge_json_repair_retries),
                        )
                        try:
                            note_call()
                            repaired_raw = await _lmstudio_call(
                                base_url=self._lmstudio_base_url,
                                model=model,
                                system="Repair malformed JSON. Return exactly one valid JSON object. No markdown. No prose.",
                                user_text=text_repair_prompt(raw),
                                image_b64="",
                                max_tokens=min(max(judge_max_tokens, 600), 1000),
                                temperature=0.0,
                                json_schema=judge_json_schema,
                                timeout_sec=float(self._lmstudio_timeout_sec),
                            )
                        except Exception as exc:
                            last_error = exc
                            logger.warning(
                                "Family lane LM Studio text JSON repair model %s failed for %s: %s",
                                model,
                                detection["class_name"],
                                exc,
                            )
                            repaired_raw = ""
                        if _parse_json(repaired_raw) is not None:
                            raw = repaired_raw
                            model_used = model
                            break

                    if packet_repair_prompt is not None:
                        break
                    parse_failures_by_model[model] = parse_failures_by_model.get(model, 0) + 1
                    logger.warning(
                        "Family lane LM Studio JSON repair failed for %s with model %s; retrying visual answer",
                        detection["class_name"],
                        model,
                    )
                    try:
                        note_call()
                        raw = await _lmstudio_call(
                            base_url=self._lmstudio_base_url,
                            model=model,
                            system="Return exactly one valid JSON object. No markdown. No prose.",
                            user_text=visual_repair_prompt(),
                            image_b64="",
                            image_b64s=image_b64s,
                            max_tokens=judge_max_tokens,
                            temperature=0.0,
                            json_schema=judge_json_schema,
                            timeout_sec=float(self._lmstudio_timeout_sec),
                        )
                    except Exception as exc:
                        last_error = exc
                        logger.warning(
                            "Family lane LM Studio JSON repair model %s failed for %s: %s",
                            model,
                            detection["class_name"],
                            exc,
                        )
                        break
                    if _parse_json(raw) is not None:
                        model_used = model
                        break
                    parse_failures_by_model[model] = parse_failures_by_model.get(model, 0) + 1
                if model_used:
                    break
                logger.warning(
                    "Family lane LM Studio judge model %s returned unparseable/empty JSON for %s",
                    model,
                    detection["class_name"],
                )
            else:
                if last_error is not None:
                    raise last_error
            return raw, parse_failures_by_model, model_used

        if self._vlm_provider == "ollama":
            raw = ""
            last_error: Optional[Exception] = None
            image_b64s = [_pil_to_b64(visual_crop.image) for visual_crop in visual_crops]
            for model in [self._qwen_model, *self._qwen_fallback_models]:
                try:
                    note_call()
                    raw = await _ollama_call(
                        base_url=self._ollama_base_url,
                        model=model,
                        system="Return the JSON object immediately. Do not think step by step.",
                        user_text=prompt,
                        image_b64="",
                        image_b64s=image_b64s,
                        max_tokens=judge_max_tokens,
                        temperature=0.1,
                    )
                except Exception as exc:
                    last_error = exc
                    logger.warning(
                        "Family lane judge model %s failed for %s: %s",
                        model,
                        detection["class_name"],
                        exc,
                    )
                    continue
                if _parse_json(raw) is not None:
                    model_used = model
                    break
                parse_failures_by_model[model] = parse_failures_by_model.get(model, 0) + 1
                for repair_attempt in range(repair_retries):
                    repaired_raw = ""
                    if raw.strip() and packet_text_repair_allowed(raw):
                        logger.warning(
                            "Family lane judge model %s returned unparseable JSON for %s; retrying text JSON repair %d/%d",
                            model,
                            detection["class_name"],
                            repair_attempt + 1,
                            max(0, self._judge_json_repair_retries),
                        )
                        try:
                            note_call()
                            repaired_raw = await _ollama_call(
                                base_url=self._ollama_base_url,
                                model=model,
                                system="Repair malformed JSON. Return exactly one valid JSON object. No markdown. No prose.",
                                user_text=text_repair_prompt(raw),
                                image_b64="",
                                max_tokens=min(max(judge_max_tokens, 600), 1000),
                                temperature=0.0,
                                json_format=False,
                            )
                        except Exception as exc:
                            last_error = exc
                            logger.warning(
                                "Family lane judge text JSON repair model %s failed for %s: %s",
                                model,
                                detection["class_name"],
                                exc,
                            )
                            repaired_raw = ""
                        if _parse_json(repaired_raw) is not None:
                            raw = repaired_raw
                            model_used = model
                            break

                    if packet_repair_prompt is not None:
                        break
                    parse_failures_by_model[model] = parse_failures_by_model.get(model, 0) + 1
                    logger.warning(
                        "Family lane judge JSON repair failed for %s with model %s; retrying visual JSON answer without Ollama JSON format",
                        detection["class_name"],
                        model,
                    )
                    try:
                        note_call()
                        raw = await _ollama_call(
                            base_url=self._ollama_base_url,
                            model=model,
                            system="Return exactly one valid JSON object. No markdown. No prose.",
                            user_text=visual_repair_prompt(),
                            image_b64="",
                            image_b64s=image_b64s,
                            max_tokens=judge_max_tokens,
                            temperature=0.0,
                            json_format=False,
                        )
                    except Exception as exc:
                        last_error = exc
                        logger.warning(
                            "Family lane judge JSON repair model %s failed for %s: %s",
                            model,
                            detection["class_name"],
                            exc,
                        )
                        break
                    if _parse_json(raw) is not None:
                        model_used = model
                        break
                    parse_failures_by_model[model] = parse_failures_by_model.get(model, 0) + 1
                if model_used:
                    break
                logger.warning(
                    "Family lane judge model %s returned unparseable/empty JSON for %s",
                    model,
                    detection["class_name"],
                )
            else:
                if last_error is not None:
                    raise last_error
            return raw, parse_failures_by_model, model_used

        raw = ""
        last_error: Optional[Exception] = None
        image_b64s = [_pil_to_b64(visual_crop.image) for visual_crop in visual_crops]

        def judge_reasoning(model: str) -> Optional[str]:
            return self._judge_reasoning if model == self._qwen_model else None

        for model in self._qwen_codex_primary_model_candidates(detection):
            try:
                note_call()
                raw = await _openrouter_call(
                    api_key=self._openrouter_api_key,
                    model=model,
                    system="Return the JSON object immediately. Do not think step by step.",
                    user_text=prompt,
                    image_b64="",
                    image_b64s=image_b64s,
                    max_tokens=judge_max_tokens,
                    temperature=0.1,
                    reasoning_effort=judge_reasoning(model),
                )
            except OpenRouterJobBudgetExceeded:
                raise
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "Family lane OpenRouter judge model %s failed for %s: %s",
                    model,
                    detection["class_name"],
                    exc,
                )
                continue
            if _parse_json(raw) is not None:
                return raw, parse_failures_by_model, model
            parse_failures_by_model[model] = parse_failures_by_model.get(model, 0) + 1
            for repair_attempt in range(repair_retries):
                repaired_raw = ""
                if raw.strip() and packet_text_repair_allowed(raw):
                    logger.warning(
                        "Family lane OpenRouter judge model %s returned unparseable JSON for %s; retrying text JSON repair %d/%d",
                        model,
                        detection["class_name"],
                        repair_attempt + 1,
                        max(0, self._judge_json_repair_retries),
                    )
                    try:
                        note_call()
                        repaired_raw = await _openrouter_call(
                            api_key=self._openrouter_api_key,
                            model=model,
                            system="Repair malformed JSON. Return exactly one valid JSON object. No markdown. No prose.",
                            user_text=text_repair_prompt(raw),
                            image_b64="",
                            max_tokens=min(max(judge_max_tokens, 600), 1000),
                            temperature=0.0,
                        )
                    except OpenRouterJobBudgetExceeded:
                        raise
                    except Exception as exc:
                        last_error = exc
                        logger.warning(
                            "Family lane OpenRouter text JSON repair model %s failed for %s: %s",
                            model,
                            detection["class_name"],
                            exc,
                        )
                        repaired_raw = ""
                    if _parse_json(repaired_raw) is not None:
                        return repaired_raw, parse_failures_by_model, model

                if packet_repair_prompt is not None:
                    break
                parse_failures_by_model[model] = parse_failures_by_model.get(model, 0) + 1
                logger.warning(
                    "Family lane OpenRouter JSON repair failed for %s with model %s; retrying visual answer",
                    detection["class_name"],
                    model,
                )
                try:
                    note_call()
                    raw = await _openrouter_call(
                        api_key=self._openrouter_api_key,
                        model=model,
                        system="Return exactly one valid JSON object. No markdown. No prose.",
                        user_text=visual_repair_prompt(),
                        image_b64="",
                        image_b64s=image_b64s,
                        max_tokens=judge_max_tokens,
                        temperature=0.0,
                        reasoning_effort=judge_reasoning(model),
                    )
                except OpenRouterJobBudgetExceeded:
                    raise
                except Exception as exc:
                    last_error = exc
                    logger.warning(
                        "Family lane OpenRouter JSON repair model %s failed for %s: %s",
                        model,
                        detection["class_name"],
                        exc,
                    )
                    break
                if _parse_json(raw) is not None:
                    return raw, parse_failures_by_model, model
                parse_failures_by_model[model] = parse_failures_by_model.get(model, 0) + 1
            logger.warning(
                "Family lane OpenRouter judge model %s returned unparseable/empty JSON for %s",
                model,
                detection["class_name"],
            )
        if last_error is not None and not raw:
            raise last_error
        return raw, parse_failures_by_model, None

    def _judge_json_text_repair_prompt(self, raw_response: str, detection: Dict[str, Any]) -> str:
        class_name = str(detection.get("class_name") or "unknown")
        clipped = str(raw_response or "").strip()
        if len(clipped) > 6000:
            clipped = clipped[:6000]
        return (
            "Convert the malformed model response below into one valid JSON object. "
            "Preserve the same verdict, confidence, severity, corrected class, evidence, and reason when present. "
            "Do not add new visual claims. If the response is ambiguous but implies no physical damage, use verdict=reject. "
            "If it is ambiguous but implies visible physical damage, use verdict=confirm. "
            "Return only JSON with no markdown and no trailing commas.\n"
            f"Candidate class: {class_name}\n"
            "Required shape:\n"
            '{"verdict":"confirm|reject|review_rebox_reclass|uncertain",'
            '"adjusted_severity":1,'
            '"adjusted_confidence":0.0,'
            '"corrected_class":"same|none|one canonical class",'
            '"visual_evidence":"specific visible physical cue or impostor",'
            '"reason":"concise reason"}\n'
            "Malformed response:\n"
            f"{clipped}"
        )

    def _judge_json_repair_prompt(self, detection: Dict[str, Any]) -> str:
        class_name = str(detection.get("class_name") or "unknown")
        bbox = detection.get("bbox") or []
        return (
            "Your previous response for this comic-cover defect candidate was not valid JSON. "
            "Re-inspect the attached image and return exactly one valid JSON object, with no markdown, "
            "no explanation outside JSON, and no trailing commas.\n"
            f"Candidate class: {class_name}\n"
            f"Current bbox_xywh full-image pixels: {bbox}\n"
            "Required JSON keys:\n"
            '{"verdict":"confirm|reject|review_rebox_reclass|uncertain",'
            '"adjusted_severity":1,'
            '"adjusted_confidence":0.0,'
            '"corrected_class":"same|none|one canonical class",'
            '"visual_evidence":"specific visible physical cue or impostor",'
            '"reason":"concise reason"}\n'
            "Use confirm only for visible physical comic damage. Use reject for printed art, glare, "
            "page edge, scan artifact, duplicate/overlap, or no visible physical damage. Use "
            "review_rebox_reclass when physical damage is visible but the box or class needs correction."
        )

    def _qwen_codex_compact_memory_text(
        self,
        active_memory: Optional[RetrievedJudgeExperience],
        *,
        candidate_class: str,
        item_index: int = 1,
    ) -> str:
        lines = [f"Item {item_index}: candidate_class={candidate_class}"]
        groups = [
            ("success", "accepted positive examples", active_memory.success_examples if active_memory else []),
            ("caution", "false-positive caution examples", active_memory.caution_examples if active_memory else []),
            ("correction", "correction examples", active_memory.correction_examples if active_memory else []),
        ]
        for bucket, title, examples in groups:
            if not examples:
                lines.append(f"- {title}: none")
                continue
            lines.append(f"- {title}:")
            for example in examples:
                final_class = example.final_class if example.final_class is not None else "None"
                outcome_kind = str(example.outcome_kind or "").strip().lower()
                correction = (
                    f"; correction={_truncate_prompt_text(example.correction_summary, 120)}"
                    if example.correction_summary
                    else ""
                )
                if outcome_kind == "visual_false_positive":
                    lines.append(
                        "  * "
                        f"outcome_kind={example.outcome_kind}; "
                        f"class={example.candidate_class}->{final_class}; "
                        f"human_outcome={_truncate_prompt_text(example.outcome_summary)}; "
                        f"rejected_model_claim={_truncate_prompt_text(example.evidence_summary or 'no model visual claim')}"
                        f"{correction}"
                    )
                else:
                    lines.append(
                        "  * "
                        f"outcome_kind={example.outcome_kind}; "
                        f"class={example.candidate_class}->{final_class}; "
                        f"human_outcome={_truncate_prompt_text(example.outcome_summary)}; "
                        f"visual_evidence={_truncate_prompt_text(example.evidence_summary or 'no model visual claim')}"
                        f"{correction}"
                    )
        return "\n".join(lines)

    def _qwen_codex_compact_reviewer_prompt(
        self,
        *,
        packet: Any,
        active_memory: Optional[RetrievedJudgeExperience],
        visual_pass: str,
    ) -> str:
        pass_label = "context-first" if visual_pass == "context" else "zoom/enhanced"
        pass_rule = (
            "- Context pass: use the full-cover/surrounding context to reject printed art, logos, typography, clean page edges, and scan artifacts.\n"
            if visual_pass == "context"
            else "- Zoom pass: be recall-oriented inside the red/yellow box. For tear_chip or staple_issue, confirm plausible material loss, exposed white backing, torn fibers, edge nicks, staple stress, or cover separation when visible in the original/enhanced crop; context and arbitration will reject print artifacts later.\n"
        )
        candidate_class = str(packet.candidate_class)
        crease_reveal_enabled = (
            os.getenv(QWEN_CODEX_CREASE_REVEAL_PANEL_ENV, "").strip().lower()
            in QWEN_CODEX_FLOW_ON_VALUES
        )
        crease_reveal_sheet_text = (
            ", and for crease_bend zoom sheets a crease-reveal panel"
            if crease_reveal_enabled
            else ""
        )
        crease_reveal_rule = (
            "- Crease-reveal panels are contrast/high-pass aids only; confirm a crease only when "
            "the original/enhanced crop also supports a physical line, gloss break, ridge, or paper deformation.\n"
            if crease_reveal_enabled
            else ""
        )
        class_rules = {
            "corner_wear": (
                "- corner_wear: real wear can be subtle browning, rounding, blunting, "
                "paper softening, fray, or handling wear at a cover corner. Do not "
                "require a missing chunk when the original crop shows physical corner wear.\n"
            ),
            "crease_bend": (
                "- crease_bend: in title or lettering areas, do not reject solely because "
                "the box overlaps typography. Look for gloss break, paper deformation, or "
                "a crease line crossing/on top of the printed layer; reject lines that are "
                "only designed letter edges.\n"
            ),
            "staple_issue": (
                "- staple_issue: near the spine/staple side, staple prongs, torn fibers, "
                "paper-layer separation, rust staining, or cover separation are physical "
                "evidence even when printed ad text is nearby.\n"
            ),
            "surface_wear": (
                "- surface_wear: real wear can be scuffing, rubbing, scratches, "
                "ink/color loss, gloss loss, dull worn patches, or abrasions sitting "
                "on top of the printed image. Reject normal halftone texture, title "
                "lettering, gradients, or character/art contours when no physical "
                "surface disruption is visible.\n"
            ),
            "tear_chip": (
                "- tear_chip: exposed white backing, torn fibers, irregular edge nicks, "
                "slight physical chipping/wear, or missing material can sit next to "
                "printed banners or boxes. A tiny edge nick can count even without a "
                "large missing chunk; distinguish physical layer breaks from clean "
                "printed design edges.\n"
            ),
        }
        class_rule = class_rules.get(candidate_class, "")
        tonal_rule = _tonal_existence_rule_for_class(candidate_class)
        memory = self._qwen_codex_compact_memory_text(
            active_memory,
            candidate_class=candidate_class,
        )
        return (
            "You are reviewing one comic defect reviewer sheet. The attached image is one "
            f"{pass_label} candidate sheet and includes cover context, a red/yellow bbox "
            "overlay, an enlarged target crop, and where present an enhanced target crop"
            f"{crease_reveal_sheet_text}.\n\n"
            "Important rules:\n"
            "- Do an evidence-first pass: name visible physical paper/cover cues before deciding.\n"
            "- Treat memory as advisory, not authoritative. Pixels win.\n"
            f"{pass_rule}"
            f"{class_rule}"
            f"{('- ' + tonal_rule + chr(10)) if tonal_rule else ''}"
            f"{crease_reveal_rule}"
            "- Do not collapse a real physical defect into reject just because the box/class is imperfect. "
            'Use "review_rebox_reclass" when physical damage is visible but the class or box should be corrected.\n'
            "- When confirming or sending to review_rebox_reclass, estimate severity from visible extent/depth/material impact, not model confidence.\n"
            "- Reject only when the target is printed art, lighting, normal page edge, scan artifact, duplicate/overlap, or no physical damage is visible.\n"
            "- Do not call tools. Use only the attached image and the memory notes below.\n\n"
            "Batch item indexes: 1\n\n"
            "Advisory memory:\n"
            f"{memory}\n\n"
            "Return only valid JSON, no markdown. Shape:\n"
            "{\n"
            '  "items": [\n'
            "    {\n"
            '      "index": 1,\n'
            '      "candidate_class": "...",\n'
            '      "verdict": "confirm|reject|review_rebox_reclass",\n'
            f'      "corrected_class": "{JUDGE_CORRECTED_CLASS_SCHEMA_TEXT}",\n'
            '      "severity_label": "trace|minor|moderate|major|severe",\n'
            '      "severity_score_1_to_10": 1,\n'
            '      "severity_confidence": 0.0,\n'
            '      "severity_rationale": "visual basis for severity estimate",\n'
            '      "visual_evidence": "specific visible physical cue or impostor",\n'
            '      "box_or_class_issue": "none or concise correction",\n'
            '      "memory_effect": "helped|ignored|caution|mixed"\n'
            "    }\n"
            "  ],\n"
            '  "summary": "one sentence"\n'
            "}"
        )

    def _locked_judge_rules(self, detection: Dict[str, Any]) -> str:
        """Boundary rules and family definitions locked on owner labels (2026-09-24)."""
        if not self._judge_locked_rules:
            return ""
        lines = [
            "- Printed artist or creator signatures, credits, and cover lettering are printed "
            "art, not writing_marking, even when they look hand-drawn.",
            "- missing_piece means cover paper is absent: the table, backing, or an interior page "
            "shows where cover paper should be. A jagged printed shape or a dark printed area is "
            "not missing paper.",
        ]
        view = str(detection.get("view_slot") or detection.get("view") or "")
        bbox = detection.get("bbox") or []
        width, height = detection.get("image_width"), detection.get("image_height")
        if "flat" in view and len(bbox) == 4 and width and height:
            if "spine" in _describe_location(list(bbox), int(width), int(height), view_slot=view):
                lines.append(
                    "- This area is on the spine edge. If a staple is here, check the staple and "
                    "the paper around it for rust, pulling, bulging, puckering, or tearing."
                )
        lines.append("- Families (use these meanings when naming corrected_class):")
        lines.extend(f"  - {name}: {meaning}" for name, meaning in DESCRIBE_FEATURE_FAMILIES.items())
        return "\n".join(lines) + "\n"

    def _qwen_codex_compact_combined_primary_prompt(
        self,
        *,
        detection: Dict[str, Any],
        active_memory: Optional[RetrievedJudgeExperience],
        exemplar_rows: Optional[List[Dict[str, Any]]] = None,
        paired: bool = True,
        has_angled: Optional[bool] = None,
    ) -> str:
        class_name = str(detection.get("class_name") or "")
        class_rule = COMPACT_CLASS_HINTS.get(class_name, "")
        tonal_rule = _tonal_existence_rule_for_class(class_name)
        memory = self._qwen_codex_compact_memory_text(
            active_memory,
            candidate_class=class_name,
        )
        exemplar_rows = exemplar_rows or []
        exemplar_image_lines = ""
        exemplar_rules = ""
        if has_angled is None:
            has_angled = self._optional_judge_visual_crop(detection, "judge_angled_crop_key") is not None
        primary_count = 2 if paired else 1
        first_exemplar = primary_count + int(has_angled) + 1
        angled_image_line = (
            f"- Image {primary_count + 1} is the same area from an angled photo of the same cover; it shows surface "
            "relief (creases, dents, spine roll). A defect visible in both photos is one defect.\n"
            if has_angled else ""
        )
        if paired:
            image_roles = (
                "- Image 1 is the context-first sheet: full-cover context, surrounding crop, target crop, and enhancement.\n"
                "- Image 2 is the zoom/enhanced sheet: local target detail for subtle physical cues.\n"
            )
            locate = "First locate the red/yellow target box in both images."
        else:
            image_roles = "- Image 1 is a local crop around the candidate. No full-cover or enhanced view is supplied.\n"
            locate = "Use the candidate in the local crop. Do not infer details outside it."
        if exemplar_rows:
            lines = []
            for offset, row in enumerate(exemplar_rows, start=first_exemplar):
                pair_id = _truncate_prompt_text(row.get("pair_id") or f"exemplar_{offset}", 80)
                cue_text = _truncate_prompt_text(row.get("cue_text") or "", 220)
                lines.append(
                    f"- Image {offset} is advisory exemplar card {pair_id}: {cue_text}"
                )
            exemplar_image_lines = "\n".join(lines) + "\n"
            image_range = (
                f"Image {first_exemplar}"
                if len(exemplar_rows) == 1
                else f"Images {first_exemplar}-{len(exemplar_rows) + first_exemplar - 1}"
            )
            exemplar_rules = (
                f"- {image_range} are class-matched contrastive exemplars: real damage on the left/middle versus a printed/no-defect impostor on the right. "
                "Use them only to calibrate real physical cues versus printed lookalikes.\n"
                "- Do not judge the exemplar cards themselves and do not cite exemplar-card pixels as candidate evidence. "
                f"The candidate being graded is only in Images 1-{first_exemplar - 1}.\n"
            )
        describer_block = (
            describer_findings_prompt_block(detection.get("describe_features"))
            if self._judge_describer_context
            else ""
        )
        return (
            "You are a comic book condition-grading visual judge reviewing one defect candidate.\n\n"
            "Images:\n"
            f"{image_roles}"
            f"{angled_image_line}\n"
            f"{exemplar_image_lines}"
            "Candidate:\n"
            "- index: 1\n"
            f"- candidate_class: {class_name}\n"
            f"- bbox_xywh_image: {detection.get('bbox') or []}\n\n"
            f"{describer_block}"
            "Important rules:\n"
            f"- {locate} Judge only that candidate.\n"
            "- Use Image 1 to reject printed art, logos, typography, scan borders, glare, clean page edges, and location mistakes.\n"
            f"- Use Image {primary_count} for recall of subtle paper/cover cues: fray, exposed backing, abrasion, gloss break, crease deformation, edge nicks, staple stress, or material loss.\n"
            "- This first pass should be recall-aware: do not require dramatic damage. Tiny fray, rounding, staple stress, rubbed ink, gloss break, or a faint crease can be real when grounded by context.\n"
            "- When confirming or sending to review_rebox_reclass, estimate severity from visible extent/depth/material impact, not just detector confidence.\n"
            "- Confirm only when visible physical damage is grounded in original pixels, excluding enhancement noise.\n"
            "- If the target box is partly clipped into blank scan/background or slightly mislocalized but a physical cue touches or sits immediately beside the box on the comic cover, use review_rebox_reclass and explain the needed box/class correction. Do not hard-reject a visible physical cue just because the bbox is imperfect.\n"
            "- If the box and the immediate adjacent cover area contain only clean blank background, printed design, smooth margin, or scan frame with no physical cue, reject.\n"
            "- Treat memory as advisory, not authoritative. Pixels win.\n"
            f"{exemplar_rules}"
            f"{('- ' + class_rule + chr(10)) if class_rule else ''}"
            f"{('- ' + tonal_rule + chr(10)) if tonal_rule else ''}"
            "- Use review_rebox_reclass when physical damage is visible but the class or box should be corrected.\n"
            "- Reject only when the target is printed art, lighting, normal page edge, scan artifact, duplicate/overlap, or no physical damage is visible.\n"
            f"{self._locked_judge_rules(detection)}"
            "- Do not call tools. Use only the attached images and the memory notes below.\n\n"
            "Advisory memory:\n"
            f"{memory}\n\n"
            "Return only valid JSON, no markdown. Shape:\n"
            "{\n"
            '  "index": 1,\n'
            f'  "candidate_class": "{class_name}",\n'
            '  "verdict": "confirm|reject|review_rebox_reclass",\n'
            f'  "corrected_class": "{JUDGE_CORRECTED_CLASS_SCHEMA_TEXT}",\n'
            '  "severity_label": "trace|minor|moderate|major|severe",\n'
            '  "severity_score_1_to_10": 1,\n'
            '  "severity_confidence": 0.0,\n'
            '  "severity_rationale": "visual basis for severity estimate",\n'
            '  "visual_evidence": "specific visible physical cue or impostor",\n'
            '  "context_crosscheck": "how image 1 affected the decision",\n'
            '  "zoom_crosscheck": "how image 2 affected the decision",\n'
            '  "box_or_class_issue": "none or concise correction",\n'
            '  "memory_effect": "helped|ignored|caution|mixed"\n'
            "}"
        )

    def _qwen_codex_kimi_context_second_pass_prompt(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
    ) -> str:
        class_name = str(detection.get("class_name") or "")
        class_rule = COMPACT_CLASS_HINTS.get(class_name, "")
        tonal_rule = _tonal_existence_rule_for_class(class_name)
        second_pass_route = self._qwen_codex_second_pass_route(detection)
        route_rule = (
            "- This call is the Gemini rare-defect verifier lane. Focus on low-frequency or high-impact defects that Qwen can miss or overtrust; do not act as the final Sonnet critic.\n"
            if second_pass_route == "rare_defect_verifier"
            else ""
        )
        reference_available = bool(detection.get("clean_reference_comparator_available"))
        reference_reason = str(detection.get("clean_reference_comparator_reason") or "").strip()
        image_3_line = (
            "- Image 3 is the scan-vs-clean-reference comparator sheet for the same candidate.\n"
            if reference_available
            else ""
        )
        reference_rule = (
            "- Use Image 3 to reject printed cover art, designed edge shapes, normal paper boundaries, and marks that are also present in the clean/reference cover; confirm only when the submitted scan has extra physical disruption absent from the reference.\n"
            if reference_available
            else (
                f"- Clean-reference comparator unavailable: {reference_reason}. Do not infer reference evidence.\n"
                if reference_reason
                else ""
            )
        )
        return (
            "You are an independent second-pass comic grading critic auditing Qwen's first visual judgment.\n"
            "Treat Qwen's output as a claim to test, not as a trusted answer or vote to follow.\n\n"
            "Images:\n"
            "- Image 1 is the Qwen context-first reviewer sheet: full-cover context, surrounding crop, target crop, and enhancement.\n"
            "- Image 2 is the zoom/enhanced reviewer sheet for the same boxed candidate.\n\n"
            f"{image_3_line}"
            "Candidate:\n"
            "- index: 1\n"
            f"- candidate_class: {class_name}\n"
            f"- bbox_xywh_image: {detection.get('bbox') or []}\n\n"
            "Qwen first-pass claim to audit:\n"
            f"- verdict: {self._qwen_codex_verdict(context_judge)}\n"
            f"- evidence: {_truncate_prompt_text(self._judge_evidence(context_judge), 260)}\n"
            f"- reason: {_truncate_prompt_text(self._judge_reason(context_judge), 260)}\n\n"
            "Rules:\n"
            "- Decide independently from the images. Qwen can be wrong on both rejects and confirms.\n"
            "- First locate the red/yellow target box in both images. Judge the boxed candidate and any immediately adjacent correction area, not another cover region.\n"
            "- Use Image 1 to reject printed art, typography, logos, scan borders, glare, clean page edges, and target-location mistakes.\n"
            "- Use Image 2 to recover subtle physical cues: fray, exposed backing, abrasion, gloss break, crease deformation, edge nicks, staple stress, or material loss.\n"
            f"{route_rule}"
            f"{reference_rule}"
            "- If Qwen confirmed, actively test whether its named cue is only print/art/shadow/page edge/scan frame/enhancement noise.\n"
            "- If Qwen rejected, actively search for subtle real physical damage it may have missed.\n"
            "- Do not merely agree with Qwen. Your verdict may match or contradict Qwen, but it must be grounded in visible evidence you can name.\n"
            "- Confirm only when physical damage is visible and grounded by context, not enhancement noise alone.\n"
            "- For confirmed or review_rebox_reclass defects, estimate severity from visible extent/depth/material impact, not model confidence.\n"
            f"{('- ' + class_rule + chr(10)) if class_rule else ''}"
            f"{('- ' + tonal_rule + chr(10)) if tonal_rule else ''}"
            "- Use review_rebox_reclass when physical damage is visible but the class or box should be corrected.\n"
            "- Reject when the target is best explained by printed art, lighting, normal page edge, scan artifact, duplicate/overlap, or no physical damage.\n\n"
            "Return only valid JSON, no markdown. Shape:\n"
            "{\n"
            '  "index": 1,\n'
            f'  "candidate_class": "{class_name}",\n'
            '  "verdict": "confirm|reject|review_rebox_reclass",\n'
            f'  "corrected_class": "{JUDGE_CORRECTED_CLASS_SCHEMA_TEXT}",\n'
            '  "severity_label": "trace|minor|moderate|major|severe",\n'
            '  "severity_score_1_to_10": 1,\n'
            '  "severity_confidence": 0.0,\n'
            '  "severity_rationale": "visual basis for severity estimate",\n'
            '  "visual_evidence": "specific visible physical cue or impostor",\n'
            '  "context_crosscheck": "how image 1 and Qwen context evidence affected the decision",\n'
            '  "zoom_crosscheck": "what image 2 proves or fails to prove",\n'
            '  "why_not_alternative": "why the opposite verdict is weaker",\n'
            '  "box_or_class_issue": "none or concise correction"\n'
            "}"
        )

    def _qwen_codex_compact_critic_prompt(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        multi_image: bool,
        frame_edge_review: bool = False,
        agreement_review_mode: str = "",
    ) -> str:
        class_name = str(detection.get("class_name") or "")
        tonal_rule = _tonal_existence_rule_for_class(class_name)
        image_rule = (
            "Image 1 is the context-first reviewer sheet. Image 2 is the zoom/enhanced reviewer sheet for the same candidate."
            if multi_image
            else "The attached image contains the context-first reviewer sheet on the left and the zoom/enhanced reviewer sheet on the right for the same candidate."
        )
        shared_rules = [
            image_rule,
            "The two earlier passes may disagree. Treat their notes as weak hints, not truth.",
            "First locate the red/yellow target box in both images. Judge the boxed candidate, not some other cover region.",
            "Confirm only when a visible physical paper/cover defect is supported by original context, not only by enhancement noise.",
            "Reject printed art, lettering, normal page/scan border, glare, design contours, and clean page edges.",
            'Use "review_rebox_reclass" when physical damage is visible but the class or bbox is not quite right.',
        ]
        skeptical_rules = [
            "Be conservative on zoom-only bright/white marks, repeated print texture, compression blocks, and edge shadows.",
            "If the only evidence is a sharpened high-contrast artifact that disappears in context, reject.",
            "When a target sits on cover text or a printed logo, require a physical discontinuity that cuts across the print.",
        ]
        if frame_edge_review:
            skeptical_rules.append(
                "Frame-edge audit: this corner_wear candidate touches the scan image frame. Reject if the claimed wear is only photo background, scan border, normal page boundary, or generic rounded outer silhouette. Use review_rebox_reclass when physical corner wear is visible on the adjacent comic cover but the target box is clipped or mislocalized. Confirm only if localized paper fiber loss, blunting, or abrasion is visible on the comic cover itself inside the target box."
            )
        if agreement_review_mode == "recall_reject_agreement":
            skeptical_rules.append(
                "Agreement recall audit: both earlier passes rejected, but upstream proposal sources still support this candidate. Search for subtle physical damage that crosses printed art or an edge: crease deformation, gloss break, exposed backing, torn fibers, irregular material loss, or tiny physical edge chipping/wear. Confirm only with a specific physical cue; otherwise keep reject."
            )
            if class_name == "crease_bend":
                skeptical_rules.append(
                    "Title-area crease audit: a real crease may run through typography rather than follow the letter shape. Look for a continuous deformation, gloss break, shadow/ridge, or color disruption crossing printed letters; reject only if the line is exactly a designed letter edge with no surface deformation."
                )
            elif class_name == "surface_wear":
                skeptical_rules.append(
                    "Surface-wear recall audit: upstream and human-QA history support this candidate, but both passes rejected it as printed art. Look for scuffing, rubbed ink, abrasion, color/gloss loss, or dull worn patches sitting on top of the printed image. Reject decorative borders, halftone texture, title lettering, and normal printed shading when no physical surface disruption is visible."
                )
            elif class_name == "tear_chip":
                skeptical_rules.append(
                    "Tear/chip edge recall audit: upstream and human-QA history support this candidate on the actual cover edge, but both passes rejected it as a clean margin or printed border. Tiny edge damage counts: slight chipping, edge nicks, frayed/worn paper edge, or a small irregular notch in the cover paper can be physical wear even without a large missing chunk or obvious exposed backing. Reject clean straight margins, printed panel borders, and designed dark/white bands when the paper edge itself is smooth."
                )
        elif agreement_review_mode == "skeptical_confirm_agreement":
            skeptical_rules.append(
                "Agreement skeptic audit: both earlier passes confirmed, but this target is high-risk printed art, edge, staple-anchor, or class ambiguity. Reject if the mark is typography, halftone texture, logo shape, ink boundary, or normal production art. Use review_rebox_reclass if physical damage is present but the proposed class or bbox is questionable. Confirm only if the named class is visibly supported."
            )
        balanced_rule = (
            "Minor damage counts if it is physically grounded: tiny corner fray, rubbed ink, staple stress, edge nick, gloss break, or subtle crease can be real."
        )
        class_rules = {
            "corner_wear": (
                "corner_wear: confirm actual rounding, frayed fibers, abrasion, "
                "paper softening, or corner color loss; reject a merely clean "
                "printed corner or scan border. At an exterior cover corner, a "
                "zoom-confirmed blunted tip or paper fray can be real even when "
                "full-cover context only looks like a normal page edge; require "
                "original-crop physical cues, not enhanced-only noise."
            ),
            "crease_bend": (
                "crease_bend: confirm a deformation/gloss break/fold line that "
                "crosses artwork or paper; reject printed art lines and designed "
                "typography edges. If the crop contains real edge/corner/spine wear "
                "but no clear crease line, use review_rebox_reclass rather than confirm."
            ),
            "staple_issue": (
                "staple_issue: confirm staple-zone tears, pulls, rust staining, "
                "edge split, cover separation, or stress at the spine/staple area; "
                "a visible metal prong is helpful but not required. If the zoom sheet "
                "shows a staple prong, torn fibers, exposed paper layers, or material "
                "loss at the actual spine/staple side, do not reject only because printed "
                "ad text or typography is nearby. If the damage is generic spine-edge "
                "separation with no visible staple site, use review_rebox_reclass."
            ),
            "surface_wear": (
                "surface_wear: confirm scuffing/rubbing/scratches/ink loss sitting "
                "on top of art; reject normal printed texture or character/art contours. "
                "If the target box lands on printed lines but adjacent surface wear is "
                "visible next to the box, use review_rebox_reclass for a bbox correction."
            ),
            "tear_chip": (
                "tear_chip: confirm irregular missing material, torn fibers, exposed "
                "white backing, an edge nick, or slight physical chipping/wear along "
                "the actual paper edge; reject clean printed price boxes and designed "
                "white shapes. If context shows exposed backing, physical layer break, "
                "or tiny edge chipping at a printed banner/margin edge, explicitly "
                "decide whether the paper edge is material damage or only clean printed "
                "design."
            ),
        }
        rules = [*shared_rules, *skeptical_rules, balanced_rule]
        if class_name in class_rules:
            rules.append(class_rules[class_name])
        if tonal_rule:
            rules.append(tonal_rule)
        return (
            "You are the second-pass comic grading critic and final visual arbiter for this candidate.\n"
            "Your job is to resolve the earlier pass outputs against the attached evidence, not merely average votes.\n"
            "Prefer the pass whose specific visual claim survives the context and zoom sheets.\n\n"
            "Candidate:\n"
            "- index: 1\n"
            f"- candidate_class: {class_name}\n"
            f"- bbox_xywh_image: {detection.get('bbox') or []}\n\n"
            "Prior context-first pass:\n"
            f"- verdict: {self._qwen_codex_verdict(context_judge)}\n"
            f"- evidence: {_truncate_prompt_text(self._judge_evidence(context_judge), 240)}\n\n"
            "Prior zoom/enhanced pass:\n"
            f"- verdict: {self._qwen_codex_verdict(zoom_judge)}\n"
            f"- evidence: {_truncate_prompt_text(self._judge_evidence(zoom_judge), 240)}\n\n"
            "Rules:\n"
            + "\n".join(f"- {rule}" for rule in rules)
            + "\n\n"
            "Return only valid JSON, no markdown. Shape:\n"
            "{\n"
            '  "index": 1,\n'
            f'  "candidate_class": "{class_name}",\n'
            '  "verdict": "confirm|reject|review_rebox_reclass",\n'
            f'  "corrected_class": "{JUDGE_CORRECTED_CLASS_SCHEMA_TEXT}",\n'
            '  "visual_evidence": "specific visible physical cue or impostor",\n'
            '  "context_crosscheck": "how image 1 affected the decision",\n'
            '  "zoom_crosscheck": "how image 2 affected the decision",\n'
            '  "why_not_alternative": "why the other pass was likely wrong or incomplete"\n'
            "}"
        )

    def _qwen_codex_compact_reference_prompt(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
        multi_image: bool,
    ) -> str:
        class_name = str(detection.get("class_name") or "")
        image_rule = (
            "Image 1 is the context-first reviewer sheet. Image 2 is the zoom/enhanced reviewer sheet. Image 3 is the scan-vs-clean-reference comparator sheet."
            if multi_image
            else "The attached image is the scan-vs-clean-reference comparator sheet for the same candidate."
        )
        return (
            "You are the clean-reference comparator for a comic grading judge.\n\n"
            "Candidate:\n"
            "- index: 1\n"
            f"- candidate_class: {class_name}\n"
            f"- bbox_xywh_image: {detection.get('bbox') or []}\n"
            f"- clean_reference_path: {detection.get('clean_reference_path') or ''}\n\n"
            "Prior context-first pass:\n"
            f"- verdict: {self._qwen_codex_verdict(context_judge)}\n"
            f"- evidence: {_truncate_prompt_text(self._judge_evidence(context_judge), 220)}\n\n"
            "Prior zoom/enhanced pass:\n"
            f"- verdict: {self._qwen_codex_verdict(zoom_judge)}\n"
            f"- evidence: {_truncate_prompt_text(self._judge_evidence(zoom_judge), 220)}\n\n"
            "Prior disagreement critic:\n"
            f"- verdict: {self._qwen_codex_verdict(critic_judge)}\n"
            f"- evidence: {_truncate_prompt_text(self._judge_evidence(critic_judge), 220)}\n\n"
            "Rules:\n"
            f"- {image_rule}\n"
            "- Use the reference comparator only if it appears to be the same issue/cover and roughly aligned. If it is a wrong cover or badly misaligned, return uncertain.\n"
            "- Confirm when the submitted scan shows physical material loss, fray, tear, chip, stain, abrasion, or edge deformation absent from the clean/reference cover.\n"
            "- Reject when the alleged defect, white shape, edge contour, logo, lettering, or paper boundary is also present in the clean/reference cover art.\n"
            "- For corner_wear, reject if the same corner shape/edge texture appears normal in the clean reference; confirm only if the submitted scan has additional fray, rounding, or fiber disruption.\n"
            "- For tear_chip, reject clean printed price boxes and designed white margins; confirm only if the scan has irregular missing material/exposed backing absent from the reference.\n"
            "- Treat enhancement artifacts and scan background differences as weak evidence.\n\n"
            "Return only valid JSON, no markdown. Shape:\n"
            "{\n"
            '  "index": 1,\n'
            f'  "candidate_class": "{class_name}",\n'
            '  "verdict": "confirm|reject|review_rebox_reclass|uncertain",\n'
            f'  "corrected_class": "{JUDGE_CORRECTED_CLASS_SCHEMA_TEXT}",\n'
            '  "visual_evidence": "specific scan-vs-reference cue or mismatch reason",\n'
            '  "reference_crosscheck": "what the clean/reference cover proves or fails to prove",\n'
            '  "context_crosscheck": "how image 1 affected the decision",\n'
            '  "zoom_crosscheck": "how image 2 affected the decision",\n'
            '  "why_not_alternative": "why the other verdict was likely wrong or incomplete"\n'
            "}"
        )

    def _unwrap_qwen_codex_compact_response(self, parsed: Dict[str, Any]) -> Dict[str, Any]:
        items = parsed.get("items")
        if isinstance(items, list) and items:
            first = items[0]
            if isinstance(first, dict):
                out = dict(first)
                if parsed.get("summary") and not out.get("reason"):
                    out["reason"] = str(parsed.get("summary"))
                if out.get("box_or_class_issue") and not out.get("box_edit_reason"):
                    out["box_edit_reason"] = out.get("box_or_class_issue")
                if out.get("verdict") == "review_rebox_reclass" and not out.get("review_recommended"):
                    out["review_recommended"] = True
                return out
        return parsed

    def _unwrap_qwen_codex_compact_critic_response(self, parsed: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(parsed)
        if out.get("why_not_alternative") and not out.get("reason"):
            out["reason"] = str(out.get("why_not_alternative"))
        if out.get("reference_crosscheck") and not out.get("reason"):
            out["reason"] = str(out.get("reference_crosscheck"))
        if out.get("context_crosscheck") or out.get("zoom_crosscheck"):
            reasons = []
            if out.get("context_crosscheck"):
                reasons.append(f"context={out.get('context_crosscheck')}")
            if out.get("zoom_crosscheck"):
                reasons.append(f"zoom={out.get('zoom_crosscheck')}")
            if out.get("reference_crosscheck"):
                reasons.append(f"reference={out.get('reference_crosscheck')}")
            out.setdefault("review_reasons", reasons)
        return out

    async def _judge_detection(
        self,
        detection: Dict[str, Any],
        crop: CropArtifact,
        describe_result: Optional[Any],
        view_slot: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        if self._qwen_codex_judge_flow_enabled:
            return await self._judge_detection_qwen_codex(
                detection,
                crop,
                describe_result,
                view_slot=view_slot,
            )
        return await self._judge_detection_single(
            detection,
            crop,
            describe_result,
            view_slot=view_slot,
            visual_pass="single",
            run_shadow_memory=True,
        )

    async def _judge_detection_single(
        self,
        detection: Dict[str, Any],
        crop: CropArtifact,
        describe_result: Optional[Any],
        view_slot: Optional[str] = None,
        *,
        visual_pass: str = "single",
        prompt_note: str = "",
        run_shadow_memory: bool = True,
        visual_crops: Optional[List[CropArtifact]] = None,
        active_memory: Optional[RetrievedJudgeExperience] = None,
        compact_prompt: bool = False,
        prompt_override: str = "",
        compact_critic_prompt: bool = False,
    ) -> Optional[Dict[str, Any]]:
        if self._vlm_provider == "openrouter" and not self._openrouter_api_key:
            if openrouter_evaluation_enabled():
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation API key is missing",
                    stage=self._judge_stage_for_visual_pass(visual_pass),
                    model=self._qwen_model,
                    kind="missing_api_key",
                )
            return None

        packet_detection = dict(detection)
        packet_detection["crop_key"] = crop.key
        location = _describe_location(
            packet_detection["bbox"],
            crop.image_width,
            crop.image_height,
            view_slot=view_slot,
        )

        is_back = view_slot is not None and "back" in str(view_slot).lower()
        cover_ctx = (
            "Cover side: back (spine is on the RIGHT edge)\n"
            if is_back
            else "Cover side: front (spine is on the LEFT edge)\n"
        )

        family_bucket = family_bucket_for_class(str(packet_detection.get("class_name", "")))
        family_card = self._knowledge_cards.get(family_bucket.value)
        knowledge_card_context = _render_knowledge_card_context(family_card)
        raw_hint = COMPACT_CLASS_HINTS.get(packet_detection["class_name"], "")
        if knowledge_card_context:
            class_hint = f"{cover_ctx}{knowledge_card_context}"
        elif raw_hint:
            class_hint = f"{cover_ctx}{raw_hint}\n"
        else:
            class_hint = cover_ctx
        heuristic_note = pre_vlm_prompt_note(packet_detection)
        if heuristic_note:
            class_hint = f"{class_hint}{heuristic_note}\n"
        if prompt_note:
            class_hint = f"{class_hint}{prompt_note.strip()}\n"

        view_label = (
            view_slot.value
            if hasattr(view_slot, "value")
            else str(view_slot or crop.view.value)
        )
        memory_mode = "active" if active_memory is not None and active_memory.has_examples() else "disabled"
        packet = build_judge_packet(
            detection=packet_detection,
            crop=crop,
            family_id=family_bucket.value,
            family_card=family_card,
            view_slot=view_label,
            location_text=location,
            cover_context=cover_ctx,
            knowledge_card_context=knowledge_card_context,
            class_hint=class_hint,
            canonical_classes=JUDGE_CANONICAL_CLASS_NAMES,
            describe_result=describe_result,
            image_id=str(packet_detection.get("image_id") or "unknown_image"),
            job_id=str(packet_detection.get("job_id") or packet_detection.get("image_id") or "unknown_job"),
            success_examples=[
                example.model_dump(mode="json")
                for example in (active_memory.success_examples if active_memory else [])
            ],
            caution_examples=[
                example.model_dump(mode="json")
                for example in (active_memory.caution_examples if active_memory else [])
            ],
            correction_examples=[
                example.model_dump(mode="json")
                for example in (active_memory.correction_examples if active_memory else [])
            ],
            memory_mode=memory_mode,
        )
        telemetry = packet_telemetry(packet)
        telemetry["judge_visual_pass"] = visual_pass
        telemetry["judge_call_count"] = 1
        telemetry["judge_role"] = "local_vlm"
        telemetry["judge_role_label"] = "local-vlm"
        telemetry["judge_stage"] = self._judge_stage_for_visual_pass(visual_pass)
        telemetry.update(self._qwen_codex_primary_model_router_telemetry(packet_detection))
        if prompt_override:
            prompt = prompt_override
        elif compact_prompt and self._qwen_codex_compact_prompt_enabled:
            prompt = self._qwen_codex_compact_reviewer_prompt(
                packet=packet,
                active_memory=active_memory,
                visual_pass=visual_pass,
            )
        else:
            prompt = render_judge_prompt(
                packet,
                prompt_template=QWEN_JUDGE_PROMPT,
                canonical_classes_text=JUDGE_CANONICAL_CLASS_LIST_TEXT,
            )

        t0 = time.perf_counter()
        try:
            raw, parse_failures_by_model, model_used = await self._invoke_judge_vlm(
                detection=packet_detection,
                crop=crop,
                prompt=prompt,
                visual_crops=visual_crops,
            )
            if model_used:
                detection["vlm_model_used"] = model_used
                telemetry.update(
                    self._qwen_codex_primary_model_router_telemetry(
                        packet_detection,
                        model_used=model_used,
                    )
                )
        except Exception as exc:
            if self._vlm_provider == "openrouter" and openrouter_evaluation_enabled():
                if isinstance(exc, OpenRouterEvaluationTerminalError):
                    raise
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation judge call failed",
                    stage=self._judge_stage_for_visual_pass(visual_pass),
                    model=str(detection.get("vlm_model_used") or self._qwen_model),
                    kind="api_or_contract_error",
                ) from exc
            logger.warning("Family lane judge failed for %s: %s", packet_detection["class_name"], exc)
            return {
                "verdict": "abstain",
                "adjusted_confidence": packet_detection["confidence"],
                "adjusted_severity": 2,
                "reason": f"api_error:{exc}",
                "latency_ms": (time.perf_counter() - t0) * 1000,
                **telemetry,
            }

        parsed = _parse_json(raw)
        if parsed is None:
            if not parse_failures_by_model:
                model_name = str(detection.get("vlm_model_used") or self._qwen_model or self._vlm_provider)
                parse_failures_by_model[model_name] = 1
            if self._vlm_provider == "openrouter" and openrouter_evaluation_enabled():
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation judge returned unrecovered JSON",
                    stage=self._judge_stage_for_visual_pass(visual_pass),
                    model=str(model_used or self._qwen_model),
                    kind="json_parse_failed",
                )
            return self._apply_describe_false_positive_veto({
                "verdict": "uncertain",
                "adjusted_confidence": packet_detection["confidence"],
                "adjusted_severity": 2,
                "reason": "judge_json_parse_failed",
                "latency_ms": (time.perf_counter() - t0) * 1000,
                "parse_failures_by_model": parse_failures_by_model,
                **telemetry,
            }, describe_result)
        if compact_critic_prompt and self._qwen_codex_compact_prompt_enabled:
            parsed = self._unwrap_qwen_codex_compact_critic_response(parsed)
        elif compact_prompt and self._qwen_codex_compact_prompt_enabled:
            parsed = self._unwrap_qwen_codex_compact_response(parsed)

        judge = self._normalize_judge_response(
            parsed,
            packet_detection,
            family_card,
            (time.perf_counter() - t0) * 1000,
            crop=crop,
        )
        judge.update(telemetry)
        if model_used:
            judge["judge_model"] = model_used
        judge.setdefault("judge_model", self._qwen_model)
        judge.setdefault("judge_provider", self._local_vlm_provider_label())
        if parse_failures_by_model:
            judge["parse_failures_by_model"] = parse_failures_by_model
        judge = self._apply_describe_false_positive_veto(judge, describe_result)
        judge = self._apply_judge_critic(judge, packet, packet_detection)
        if run_shadow_memory:
            shadow = await self._run_shadow_memory_judge(
                detection=packet_detection,
                crop=crop,
                describe_result=describe_result,
                view_label=view_label,
                location=location,
                cover_ctx=cover_ctx,
                knowledge_card_context=knowledge_card_context,
                class_hint=class_hint,
                family_bucket=family_bucket,
                family_card=family_card,
                baseline_verdict=judge.get("verdict"),
            )
            if shadow is not None:
                shadow_judge = shadow.get("shadow_memory_judge")
                if isinstance(shadow_judge, dict):
                    shadow["shadow_memory_judge_delta"] = self._shadow_memory_judge_delta(
                        judge,
                        shadow_judge,
                    )
                    shadow["shadow_memory_judge_agrees"] = bool(
                        shadow["shadow_memory_judge_delta"].get("verdict_agrees")
                    )
                judge.update(shadow)
        return judge

    def _judge_stage_for_visual_pass(self, visual_pass: str) -> str:
        pass_name = str(visual_pass or "").lower()
        if "reference" in pass_name:
            return "reference"
        if "critic" in pass_name or "skeptical" in pass_name or "recall" in pass_name:
            return "critic"
        if "second_pass" in pass_name:
            return "second_pass"
        if pass_name in {"context", "zoom", "combined_primary", "combined_primary_mirror", "single"}:
            return "primary"
        return "judge"

    def _local_vlm_provider_label(self) -> str:
        if self._vlm_provider == "codex":
            return f"codex:{self._codex_local_provider}"
        return self._vlm_provider

    def _judge_timing_role(self, judge: Dict[str, Any], default_pass: str) -> str:
        explicit_role = str(judge.get("judge_role") or "").strip()
        if explicit_role:
            return explicit_role

        visual_pass = str(judge.get("judge_visual_pass") or default_pass or "").lower()
        if (
            judge.get("qwen_codex_cloud_critic_used")
            or "cloud_critic" in visual_pass
            or (
                visual_pass.startswith("kimi_")
                and ("critic" in visual_pass or "recall" in visual_pass or "skeptical" in visual_pass)
            )
        ):
            return "cloud_critic"
        if (
            judge.get("qwen_codex_second_pass_role")
            or judge.get("qwen_codex_second_pass_provider")
            or "cloud_vlm" in visual_pass
            or visual_pass == "kimi_context_second_pass"
        ):
            return "cloud_vlm"
        return "local_vlm"

    def _judge_timing_provider(self, judge: Dict[str, Any], role: str) -> str:
        provider = str(judge.get("judge_provider") or "").strip()
        if provider:
            return provider
        if role == "cloud_critic":
            return str(judge.get("qwen_codex_cloud_critic_provider") or "").strip()
        if role == "cloud_vlm":
            return str(judge.get("qwen_codex_second_pass_backend") or "").strip()
        return self._local_vlm_provider_label()

    def _judge_timing_model(self, judge: Dict[str, Any], role: str) -> str:
        model = str(judge.get("judge_model") or "").strip()
        if model:
            return model
        if role == "cloud_critic":
            return str(judge.get("qwen_codex_cloud_critic_model") or "").strip()
        if role == "cloud_vlm":
            return str(judge.get("qwen_codex_second_pass_model") or "").strip()
        return str(self._qwen_model or "").strip()

    def _judge_timing_call_count(self, judge: Dict[str, Any]) -> int:
        if "judge_call_count" not in judge:
            return 1
        try:
            return max(0, int(judge.get("judge_call_count") or 0))
        except (TypeError, ValueError):
            return 0

    def _judge_timing_latency_ms(self, judge: Dict[str, Any]) -> float:
        try:
            return max(0.0, float(judge.get("latency_ms") or 0.0))
        except (TypeError, ValueError):
            return 0.0

    def _judge_timing_summary(
        self,
        judge_passes: List[tuple[str, Optional[Dict[str, Any]]]],
    ) -> Dict[str, Any]:
        by_role: Dict[str, float] = {}
        calls_by_role: Dict[str, int] = {}
        pass_rows: List[Dict[str, Any]] = []
        total_ms = 0.0
        total_calls = 0
        for default_pass, judge in judge_passes:
            if not isinstance(judge, dict):
                continue
            role = self._judge_timing_role(judge, default_pass)
            role_label = str(judge.get("judge_role_label") or role.replace("_", "-"))
            pass_name = str(judge.get("judge_visual_pass") or default_pass)
            stage = str(judge.get("judge_stage") or self._judge_stage_for_visual_pass(pass_name))
            latency_ms = self._judge_timing_latency_ms(judge)
            call_count = self._judge_timing_call_count(judge)
            total_ms += latency_ms
            total_calls += call_count
            by_role[role] = by_role.get(role, 0.0) + latency_ms
            calls_by_role[role] = calls_by_role.get(role, 0) + call_count
            pass_rows.append(
                {
                    "pass": pass_name,
                    "default_pass": default_pass,
                    "role": role,
                    "role_label": role_label,
                    "stage": stage,
                    "provider": self._judge_timing_provider(judge, role),
                    "model": self._judge_timing_model(judge, role),
                    "latency_ms": round(latency_ms, 1),
                    "call_count": call_count,
                }
            )
        return {
            "schema_version": "judge_timing.v1",
            "total_ms": round(total_ms, 1),
            "total_calls": total_calls,
            "by_role": {role: round(ms, 1) for role, ms in sorted(by_role.items())},
            "calls_by_role": dict(sorted(calls_by_role.items())),
            "passes": pass_rows,
        }

    def _qwen_codex_exemplar_card_rows(self, class_name: Any) -> List[Dict[str, Any]]:
        if self._judge_exemplar_cards_per_class <= 0:
            return []
        normalized = _normalize_class_candidate(str(class_name or ""))
        if not normalized:
            return []
        rows = self._judge_exemplar_cards_by_class.get(normalized) or []
        return rows[: self._judge_exemplar_cards_per_class]

    def _qwen_codex_exemplar_card_crop(
        self,
        row: Dict[str, Any],
        view: ViewSlot,
    ) -> Optional[CropArtifact]:
        card_path = str(row.get("card_path") or "").strip()
        if not card_path:
            return None
        cached = self._judge_exemplar_card_crop_cache.get(card_path)
        if cached is not None:
            return cached
        try:
            image = Image.open(card_path).convert("RGB")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not load judge exemplar card %s: %s", card_path, exc)
            return None
        artifact = self._crop_service.register_image(
            image,
            view,
            image_width=image.width,
            image_height=image.height,
            crop_xyxy=[0.0, 0.0, float(image.width), float(image.height)],
        )
        self._judge_exemplar_card_crop_cache[card_path] = artifact
        return artifact

    def _qwen_codex_exemplar_card_packet(
        self,
        class_name: Any,
        view: ViewSlot,
    ) -> tuple[List[Dict[str, Any]], List[CropArtifact]]:
        rows: List[Dict[str, Any]] = []
        crops: List[CropArtifact] = []
        for row in self._qwen_codex_exemplar_card_rows(class_name):
            crop = self._qwen_codex_exemplar_card_crop(row, view)
            if crop is None:
                continue
            rows.append(row)
            crops.append(crop)
        return rows, crops

    async def _judge_detection_qwen_codex(
        self,
        detection: Dict[str, Any],
        crop: CropArtifact,
        describe_result: Optional[Any],
        view_slot: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        images = self._judge_images(detection, crop)
        paired = len(images) == 2
        context_crop, zoom_crop = images[0], images[-1]
        use_single = self._qwen_codex_single_primary_pass or not paired
        packet = dict(zip(("context", "zoom") if paired else ("local",), images))
        angled_crop = self._optional_judge_visual_crop(detection, "judge_angled_crop_key")
        if use_single and angled_crop is not None and not any(
            self._same_judge_image(angled_crop, image) for image in images
        ):
            packet["angled"] = angled_crop
        primary_memory = self._qwen_codex_primary_memory(detection)
        exemplar_rows: List[Dict[str, Any]] = []
        exemplar_crops: List[CropArtifact] = []
        if self._qwen_codex_single_primary_pass and self._qwen_codex_compact_prompt_enabled:
            exemplar_rows, exemplar_crops = self._qwen_codex_exemplar_card_packet(
                detection.get("class_name"),
                context_crop.view,
            )
        context_note = (
            "Visual packet role: context-first reviewer sheet. Use the full-cover "
            "view to reject printed artwork, scan borders, glare, and location "
            "mistakes before relying on the local crop. Do an evidence-first pass: "
            "minor corner rounding, paper-fiber exposure, browning, fraying, edge "
            "softening, creasing, abrasion, or paper loss can be real physical "
            "damage when it is grounded in the target box. Treat any prior human "
            "examples as advisory, not as a substitute for the visible evidence."
        )
        zoom_note = (
            "Visual packet role: zoom/enhanced reviewer sheet. Use this pass for "
            "recall of subtle physical cues, but do not confirm enhancement noise "
            "unless it remains physically plausible in cover context. Do not "
            "collapse a real physical defect into reject just because it is "
            "subtle; reject only when the target is printed art, lighting, page "
            "edge, scan artifact, duplicate, or no physical damage is visible."
        )
        single_primary_judge: Optional[Dict[str, Any]] = None
        second_pass_skip_reason = ""
        if use_single:
            combined_prompt = (
                self._qwen_codex_compact_combined_primary_prompt(
                    detection=detection,
                    active_memory=primary_memory,
                    exemplar_rows=exemplar_rows,
                    paired=paired,
                    has_angled="angled" in packet,
                )
                if self._qwen_codex_compact_prompt_enabled or not paired
                else ""
            )
            combined_note = (
                "Visual packet role: combined context+zoom primary reviewer. "
                "Use the context sheet to reject printed art and scan artifacts, "
                "then use the zoom sheet to recover subtle physical damage. Return "
                "one balanced decision with context and zoom crosschecks."
                if paired else "Image 1 is a local crop around the candidate."
            )
            single_primary_judge = await self._judge_detection_single(
                detection,
                context_crop,
                describe_result,
                view_slot=view_slot,
                visual_pass="combined_primary",
                prompt_note=combined_note,
                run_shadow_memory=False,
                active_memory=primary_memory,
                visual_crops=[*packet.values(), *exemplar_crops],
                prompt_override=combined_prompt,
                compact_critic_prompt=bool(combined_prompt),
            )
            if isinstance(single_primary_judge, dict) and exemplar_rows:
                single_primary_judge["qwen_codex_exemplar_cards_enabled"] = True
                single_primary_judge["qwen_codex_exemplar_cards_manifest"] = (
                    self._judge_exemplar_cards_manifest
                )
                single_primary_judge["qwen_codex_exemplar_cards_per_class"] = (
                    self._judge_exemplar_cards_per_class
                )
                single_primary_judge["qwen_codex_exemplar_card_count"] = len(exemplar_rows)
                single_primary_judge["qwen_codex_exemplar_pair_ids"] = [
                    str(row.get("pair_id") or "") for row in exemplar_rows
                ]
            context_judge = single_primary_judge
            zoom_judge = None
            should_run_second_pass = (
                paired and not self._judge_single_call
                and self._qwen_codex_should_run_kimi_second_pass(
                    detection,
                    single_primary_judge,
                )
            )
            if self._qwen_codex_second_pass_provider == "local_council":
                if should_run_second_pass:
                    zoom_judge = await self._judge_detection_local_council_second_pass(
                        detection=detection,
                        context_crop=context_crop,
                        zoom_crop=zoom_crop,
                        context_judge=single_primary_judge,
                    )
                else:
                    second_pass_skip_reason = self._qwen_codex_second_pass_skip_reason(
                        detection,
                        single_primary_judge,
                    )
            elif self._qwen_codex_second_pass_provider == "kimi":
                if should_run_second_pass:
                    zoom_judge = await self._judge_detection_kimi_context_second_pass(
                        detection=detection,
                        context_crop=context_crop,
                        zoom_crop=zoom_crop,
                        context_judge=single_primary_judge,
                    )
                else:
                    second_pass_skip_reason = self._qwen_codex_second_pass_skip_reason(
                        detection,
                        single_primary_judge,
                    )
            if zoom_judge is None:
                second_pass_route = self._qwen_codex_second_pass_route(detection)
                zoom_judge = (
                    {
                        **single_primary_judge,
                        "latency_ms": 0.0,
                        "judge_call_count": 0,
                        "judge_visual_pass": "combined_primary_mirror",
                        "qwen_codex_single_primary_mirror": True,
                        "qwen_codex_second_pass_policy": self._qwen_codex_kimi_second_pass_policy,
                        "qwen_codex_second_pass_route": second_pass_route,
                        "qwen_codex_second_pass_skipped": bool(second_pass_skip_reason),
                        "qwen_codex_second_pass_skip_reason": second_pass_skip_reason,
                    }
                    if isinstance(single_primary_judge, dict)
                    else None
                )
        elif self._qwen_codex_parallel_primary_passes:
            context_judge, zoom_judge = await asyncio.gather(
                self._judge_detection_single(
                    detection,
                    context_crop,
                    describe_result,
                    view_slot=view_slot,
                    visual_pass="context",
                    prompt_note=context_note,
                    run_shadow_memory=False,
                    active_memory=primary_memory,
                    compact_prompt=True,
                ),
                self._judge_detection_single(
                    detection,
                    zoom_crop,
                    describe_result,
                    view_slot=view_slot,
                    visual_pass="zoom",
                    prompt_note=zoom_note,
                    run_shadow_memory=False,
                    active_memory=primary_memory,
                    compact_prompt=True,
                ),
            )
        else:
            context_judge = await self._judge_detection_single(
                detection,
                context_crop,
                describe_result,
                view_slot=view_slot,
                visual_pass="context",
                prompt_note=context_note,
                run_shadow_memory=False,
                active_memory=primary_memory,
                compact_prompt=True,
            )
            if self._qwen_codex_second_pass_provider == "local_council":
                zoom_judge = await self._judge_detection_local_council_second_pass(
                    detection=detection,
                    context_crop=context_crop,
                    zoom_crop=zoom_crop,
                    context_judge=context_judge,
                )
            elif self._qwen_codex_second_pass_provider == "kimi":
                zoom_judge = await self._judge_detection_kimi_context_second_pass(
                    detection=detection,
                    context_crop=context_crop,
                    zoom_crop=zoom_crop,
                    context_judge=context_judge,
                )
            else:
                zoom_judge = None
            if zoom_judge is None:
                zoom_judge = await self._judge_detection_single(
                    detection,
                    zoom_crop,
                    describe_result,
                    view_slot=view_slot,
                    visual_pass="zoom",
                    prompt_note=zoom_note,
                    run_shadow_memory=False,
                    active_memory=primary_memory,
                    compact_prompt=True,
                )
        if context_judge is None and zoom_judge is None:
            return None

        critic_judge: Optional[Dict[str, Any]] = None
        reference_judge: Optional[Dict[str, Any]] = None
        critic_crop: Optional[CropArtifact] = None
        reference_crop = self._optional_judge_visual_crop(detection, "judge_reference_crop_key")
        context_bucket = self._qwen_codex_verdict_bucket(context_judge)
        zoom_bucket = self._qwen_codex_verdict_bucket(zoom_judge)
        corner_image_corner_guard_required = self._qwen_codex_corner_image_corner_guard_required(
            detection=detection,
            image_width=context_crop.image_width,
            image_height=context_crop.image_height,
        )
        corner_image_corner_review_required = self._qwen_codex_corner_image_corner_review_required(
            detection=detection,
            image_width=context_crop.image_width,
            image_height=context_crop.image_height,
        )
        corner_frame_review_required = self._qwen_codex_corner_frame_review_required(
            detection=detection,
            context_judge=context_judge,
            zoom_judge=zoom_judge,
            image_width=context_crop.image_width,
            image_height=context_crop.image_height,
        )
        agreement_review_mode = self._qwen_codex_agreement_review_mode(
            detection=detection,
            context_judge=context_judge,
            zoom_judge=zoom_judge,
            image_width=context_crop.image_width,
            image_height=context_crop.image_height,
        )
        local_council_escalation_required = bool(
            isinstance(zoom_judge, dict)
            and zoom_judge.get("local_council_escalation_required")
        )
        box_edit_requested = self._qwen_codex_judge_requests_box_edit(
            context_judge
        ) or self._qwen_codex_judge_requests_box_edit(zoom_judge)
        should_run_critic = (
            context_bucket != zoom_bucket
            or corner_frame_review_required
            or corner_image_corner_review_required
            or bool(agreement_review_mode)
            or local_council_escalation_required
            or box_edit_requested
        )
        edit_lane_judge: Optional[Dict[str, Any]] = None
        single_call_review_triggers: List[str] = []
        if self._judge_single_call or not paired:
            if box_edit_requested:
                single_call_review_triggers.append("box_edit_requested")
            if corner_frame_review_required or corner_image_corner_review_required:
                single_call_review_triggers.append("corner_frame_review")
            should_run_critic = False
        edit_lane_route_reasons = (
            []
            if self._judge_single_call or not paired
            else self._qwen_codex_box_edit_route_reasons(
                detection=detection,
                context_judge=context_judge,
                zoom_judge=zoom_judge,
                should_run_critic=should_run_critic,
            )
        )
        if edit_lane_route_reasons:
            edit_lane_judge = await self._judge_detection_box_edit_lane(
                detection=detection,
                context_crop=context_crop,
                zoom_crop=zoom_crop,
                context_judge=context_judge,
                zoom_judge=zoom_judge,
                route_reasons=edit_lane_route_reasons,
            )
            if self._qwen_codex_box_edit_skip_allowed(
                detection=detection,
                edit_judge=edit_lane_judge,
                context_judge=context_judge,
                zoom_judge=zoom_judge,
            ):
                critic_judge = edit_lane_judge
                should_run_critic = False
        if should_run_critic and (
            not corner_image_corner_guard_required or corner_image_corner_review_required
        ):
            use_codex_multi_image = self._vlm_provider in {"codex", "lmstudio"}
            frame_edge_review = corner_frame_review_required or corner_image_corner_review_required
            if context_bucket != zoom_bucket or agreement_review_mode or local_council_escalation_required:
                critic_judge = await self._judge_detection_kimi_disagreement_critic(
                    detection=detection,
                    context_crop=context_crop,
                    zoom_crop=zoom_crop,
                    context_judge=context_judge,
                    zoom_judge=zoom_judge,
                    frame_edge_review=frame_edge_review,
                    agreement_review_mode=agreement_review_mode,
                )
            if critic_judge is None:
                if not use_codex_multi_image:
                    critic_crop = self._build_disagreement_critic_crop(context_crop, zoom_crop)
                critic_note = self._qwen_codex_critic_prompt_note(
                    detection=detection,
                    context_judge=context_judge,
                    zoom_judge=zoom_judge,
                    multi_image=use_codex_multi_image,
                    frame_edge_review=frame_edge_review,
                    agreement_review_mode=agreement_review_mode,
                )
                compact_critic_prompt = (
                    self._qwen_codex_compact_critic_prompt(
                        detection=detection,
                        context_judge=context_judge,
                        zoom_judge=zoom_judge,
                        multi_image=use_codex_multi_image,
                        frame_edge_review=frame_edge_review,
                        agreement_review_mode=agreement_review_mode,
                    )
                    if self._qwen_codex_compact_prompt_enabled
                    else ""
                )
                critic_judge = await self._judge_detection_single(
                    detection,
                    critic_crop or context_crop,
                    describe_result,
                    view_slot=view_slot,
                    visual_pass="disagreement_critic",
                    prompt_note=critic_note,
                    run_shadow_memory=False,
                    visual_crops=[context_crop, zoom_crop] if use_codex_multi_image else None,
                    prompt_override=compact_critic_prompt,
                    compact_critic_prompt=bool(compact_critic_prompt),
                )
            if reference_crop is not None and context_bucket != zoom_bucket:
                compact_reference_prompt = (
                    self._qwen_codex_compact_reference_prompt(
                        detection=detection,
                        context_judge=context_judge,
                        zoom_judge=zoom_judge,
                        critic_judge=critic_judge,
                        multi_image=use_codex_multi_image,
                    )
                    if self._qwen_codex_compact_prompt_enabled
                    else ""
                )
                reference_note = (
                    "Visual packet role: clean-reference comparator. Use the submitted "
                    "scan versus clean/reference cover to resolve context/zoom disagreement. "
                    "Reject if the alleged mark is normal printed art or edge shape also "
                    "present in the reference; confirm if physical damage is absent from "
                    "the reference and visible in the submitted scan."
                )
                reference_judge = await self._judge_detection_single(
                    detection,
                    reference_crop,
                    describe_result,
                    view_slot=view_slot,
                    visual_pass="reference_comparator",
                    prompt_note=reference_note,
                    run_shadow_memory=False,
                    visual_crops=[context_crop, zoom_crop, reference_crop] if use_codex_multi_image else None,
                    prompt_override=compact_reference_prompt,
                    compact_critic_prompt=bool(compact_reference_prompt),
                )

        final = self._arbitrate_qwen_codex_judges(
            detection=detection,
            context_judge=context_judge,
            zoom_judge=zoom_judge,
            critic_judge=critic_judge,
            reference_judge=reference_judge,
            image_width=context_crop.image_width,
            image_height=context_crop.image_height,
            visual_packet_ids={
                **{role: image.key for role, image in packet.items()},
                **({"reference": reference_crop.key} if reference_crop is not None else {}),
                **({"critic": critic_crop.key} if critic_crop is not None else {}),
                **(
                    {
                        "critic_context_image": context_crop.key,
                        "critic_zoom_image": zoom_crop.key,
                    }
                    if critic_judge is not None and critic_crop is None
                    else {}
                ),
                **(
                    {
                        "reference_context_image": context_crop.key,
                        "reference_zoom_image": zoom_crop.key,
                        "reference_comparator_image": reference_crop.key,
                    }
                    if reference_judge is not None and reference_crop is not None
                    else {}
                ),
            },
        )
        if isinstance(zoom_judge, dict) and zoom_judge.get("local_council_enabled"):
            for key in (
                "local_council_enabled",
                "local_council_source",
                "local_council_escalation_required",
                "local_council_escalation_reasons",
                "local_council_acceptor_model",
                "local_council_acceptor_verdict",
                "local_council_acceptor_visual_evidence",
                "local_council_acceptor_reason",
                "local_council_rejector_model",
                "local_council_rejector_verdict",
                "local_council_rejector_visual_evidence",
                "local_council_rejector_reason",
                "local_council_acceptor_judge",
                "local_council_rejector_judge",
            ):
                if key in zoom_judge:
                    final[key] = zoom_judge[key]
        if isinstance(edit_lane_judge, dict):
            for key in (
                "edit_lane_attempted",
                "edit_lane_model",
                "edit_lane_provider",
                "edit_lane_latency_ms",
                "edit_lane_action",
                "edit_lane_reason",
                "edit_lane_visual_evidence",
                "edit_lane_corrected_bbox_xywh",
                "edit_lane_route_reasons",
                "critic_skipped_by_edit_lane",
                "critic_skip_reason",
                "duplicate_cluster_id",
                "cluster_size",
                "canonical_candidate_id",
                "canonical_candidate_index",
                "overlap_iou",
                "overlap_over_smaller",
                "duplicate_action",
            ):
                if key in edit_lane_judge:
                    final[key] = edit_lane_judge[key]
        visual_packet_paths = self._persist_candidate_visual_packets(
            detection=detection,
            visual_packet_artifacts={
                **packet,
                **({"reference": reference_crop} if reference_crop is not None else {}),
                **({"critic": critic_crop} if critic_crop is not None else {}),
                **(
                    {
                        "critic_context_image": context_crop,
                        "critic_zoom_image": zoom_crop,
                    }
                    if critic_judge is not None and critic_crop is None
                    else {}
                ),
                **(
                    {
                        "reference_context_image": context_crop,
                        "reference_zoom_image": zoom_crop,
                        "reference_comparator_image": reference_crop,
                    }
                    if reference_judge is not None and reference_crop is not None
                    else {}
                ),
            },
        )
        if visual_packet_paths:
            final["visual_packet_paths"] = visual_packet_paths
        final["qwen_codex_primary_memory_enabled"] = bool(primary_memory)
        final["qwen_codex_primary_memory_example_counts"] = (
            primary_memory.counts()
            if primary_memory is not None
            else {"success": 0, "caution": 0, "correction": 0}
        )
        # The compatibility mirror only feeds the existing family guards. It
        # issued no request and supplies no independent evidence or failures.
        mirrored = bool((zoom_judge or {}).get("qwen_codex_single_primary_mirror"))
        if mirrored:
            for key in ("zoom_verdict", "zoom_visual_evidence", "zoom_reason"):
                final.pop(key, None)
            if final["final_judge_source"] == "context_zoom_agreement":
                final["final_judge_source"] = "single_primary"
                final["edge_consensus_met"] = False
                final["arbitration_reason"] = "One judge reviewed the supplied images in a single call."
        final["parse_failures_by_model"] = self._merge_parse_failures(
            context_judge,
            None if mirrored else zoom_judge,
            critic_judge,
            reference_judge,
        )
        timing_passes: List[tuple[str, Optional[Dict[str, Any]]]] = [
            ("context", context_judge),
            ("zoom", None if mirrored else zoom_judge),
        ]
        if edit_lane_judge is not None and critic_judge is not edit_lane_judge:
            timing_passes.append(("edit_lane", edit_lane_judge))
        timing_passes.extend(
            [
                (
                    "edit_lane"
                    if edit_lane_judge is not None and critic_judge is edit_lane_judge
                    else "critic",
                    critic_judge,
                ),
                ("reference", reference_judge),
            ]
        )
        judge_timing = self._judge_timing_summary(
            timing_passes
        )
        final["judge_timing"] = judge_timing
        final["judge_timing_by_role"] = judge_timing["by_role"]
        final["judge_calls_by_role"] = judge_timing["calls_by_role"]
        final["latency_ms"] = judge_timing["total_ms"]
        final["judge_call_count"] = judge_timing["total_calls"]
        final["pipeline_profile"] = self._pipeline_profile
        final["qwen_codex_second_pass_policy"] = self._qwen_codex_kimi_second_pass_policy
        final["qwen_codex_second_pass_route"] = self._qwen_codex_second_pass_route(detection)
        if second_pass_skip_reason:
            final["qwen_codex_second_pass_skipped"] = True
            final["qwen_codex_second_pass_skip_reason"] = second_pass_skip_reason
            final["qwen_codex_second_pass_provider"] = self._qwen_codex_second_pass_provider
            final["qwen_codex_second_pass_model"] = self._qwen_codex_second_pass_model
            final["qwen_codex_second_pass_backend"] = self._qwen_codex_second_pass_backend
        final.setdefault("judge_role", self._judge_timing_role(final, "final"))
        final.setdefault("judge_role_label", str(final["judge_role"]).replace("_", "-"))
        final.setdefault("judge_stage", "final")
        if use_single and isinstance(single_primary_judge, dict):
            final["qwen_codex_single_primary_pass"] = True
            final["single_primary_verdict"] = self._qwen_codex_verdict(single_primary_judge)
            final["single_primary_visual_evidence"] = self._judge_evidence(single_primary_judge)
            for key in (
                "qwen_codex_exemplar_cards_enabled",
                "qwen_codex_exemplar_cards_manifest",
                "qwen_codex_exemplar_cards_per_class",
                "qwen_codex_exemplar_card_count",
                "qwen_codex_exemplar_pair_ids",
                "qwen_codex_primary_model_router_enabled",
                "qwen_codex_primary_model_router_provider",
                "qwen_codex_primary_model_router_class",
                "qwen_codex_primary_model_router_default_model",
                "qwen_codex_primary_model_router_selected_model",
                "qwen_codex_primary_model_router_model_used",
                "qwen_codex_primary_model_router_routed",
                "qwen_codex_primary_model_router_default_fallback_used",
                "qwen_codex_primary_model_router_map",
            ):
                if key in single_primary_judge:
                    final[key] = single_primary_judge[key]
        if isinstance(zoom_judge, dict) and zoom_judge.get("qwen_codex_second_pass_provider"):
            final["qwen_codex_second_pass_provider"] = zoom_judge.get("qwen_codex_second_pass_provider")
            final["qwen_codex_second_pass_model"] = zoom_judge.get("qwen_codex_second_pass_model")
            final["qwen_codex_second_pass_backend"] = zoom_judge.get("qwen_codex_second_pass_backend")
            final["qwen_codex_second_pass_role"] = zoom_judge.get("qwen_codex_second_pass_role")
            final["qwen_codex_second_pass_label"] = zoom_judge.get("qwen_codex_second_pass_label")
            final["qwen_codex_second_pass_route"] = (
                zoom_judge.get("qwen_codex_second_pass_route")
                or final["qwen_codex_second_pass_route"]
            )

        self._qwen_codex_apply_family_safety_guards(final, detection)

        if self._judge_single_call or not paired:
            final = self._single_call_review(
                final,
                detection=detection,
                describe_result=describe_result,
                triggers=single_call_review_triggers,
            )
            if self._jev_review_read and final.get("verdict") == "review_rebox_reclass":
                final = await self._attach_jev_read(
                    final, detection=detection, describe_result=describe_result, view_slot=view_slot
                )
            return final

        shadow = await self._run_shadow_memory_for_final_qwen_codex(
            detection=detection,
            crop=context_crop,
            describe_result=describe_result,
            view_slot=view_slot,
            baseline_judge=final,
        )
        if shadow is not None:
            final.update(shadow)
        return final

    async def _jev_route_describer_no(
        self,
        enriched: Dict[str, Any],
        detection: Dict[str, Any],
        describe_result: Any,
        view: Any,
    ) -> Optional[Dict[str, Any]]:
        """Jev check of an all-"no" describer reply; a settled reject replaces the judge."""
        features = list(getattr(describe_result, "features", None) or [])
        if self._jev_router_mode not in {"shadow", "active"} or not jev.describer_all_no(features):
            return None
        routed = await jev.route_describer_no(
            features=features,
            proposed_class=str(detection.get("class_name") or ""),
            view=str(getattr(view, "value", view) or ""),
            max_risk=self._jev_router_max_risk,
        )
        routed["mode"] = self._jev_router_mode
        enriched["jev_router"] = routed
        if self._jev_router_mode != "active" or not routed.get("settle"):
            return None
        summary = "; ".join(
            str(f.get("what_is_visible") or "") for f in features if f.get("what_is_visible")
        )
        reason = (
            f"Describer found no damage and Jev confirmed the reading is clean "
            f"(risk {routed['risk']:.2f} < {self._jev_router_max_risk:.2f}): {summary}"
        )[:600]
        return {
            "verdict": "reject",
            "confirmed": False,
            "adjusted_confidence": min(float(detection.get("confidence") or 0.0), 0.1),
            "adjusted_severity": 1,
            "visual_evidence": summary[:400],
            "reason": reason,
            "final_judge_source": "jev_describer_router",
            "arbitration_reason": "describer all-no, settled by Jev router",
            "judge_call_count": 0,
            "judge_model": "",
            "jev_router": routed,
        }

    async def _attach_jev_read(
        self,
        final: Dict[str, Any],
        *,
        detection: Dict[str, Any],
        describe_result: Optional[Any],
        view_slot: Optional[Any],
    ) -> Dict[str, Any]:
        """Add Jev's read of a review case. Advisory only: the verdict is unchanged."""
        read = await jev.read_review_case(
            features=list(getattr(describe_result, "features", None) or []),
            proposed_class=str(detection.get("class_name") or ""),
            view=str(getattr(view_slot, "value", view_slot) or ""),
            judge_verdict=str(final.get("verdict") or ""),
            judge_class=str(final.get("corrected_class") or final.get("canonical_class") or ""),
            judge_evidence=str(final.get("visual_evidence") or final.get("reason") or "")[:600],
            review_reasons=[str(r) for r in final.get("single_call_review_reasons") or []],
        )
        out = dict(final)
        out["jev_read"] = read
        text = read.get("text") or ""
        out["review_reasons"] = [*(out.get("review_reasons") or []), text]
        # The audit notes are built from reason, so the read has to ride on it too.
        out["reason"] = f"{str(out.get('reason') or '').strip()} [{text}]".strip()
        return out

    def _single_call_missing_piece_class(
        self,
        final: Dict[str, Any],
        *,
        detection: Dict[str, Any],
        features: Sequence[Mapping[str, Any]],
        bucket: str,
    ) -> Optional[str]:
        """Family a missing_piece proposal should carry instead, or None to keep it.

        missing_piece stays only when the describer and the judge both call it
        missing paper. Otherwise the judge's re-typed family applies, or, when the
        judge kept missing_piece alone, the describer's damage family. The region
        then joins that family, where the within-family merge can fold it into the
        defect it duplicates; nothing is merged across families.
        """
        class_name = str(detection.get("class_name") or "")
        if class_name != "missing_piece" or bucket != "physical":
            return None
        judge_class = self._validated_corrected_class(final.get("corrected_class"), class_name)
        if judge_class and judge_class != "missing_piece":
            return judge_class
        damaged = [
            _normalize_class_candidate(f.get("family"))
            for f in features
            if str(f.get("physical_damage") or "") == "yes"
        ]
        if "missing_piece" in damaged:
            return None
        for family in damaged:
            retyped = self._validated_corrected_class(family, class_name)
            if retyped and retyped != "missing_piece":
                return retyped
        return None

    def _single_call_review(
        self,
        final: Dict[str, Any],
        *,
        detection: Dict[str, Any],
        describe_result: Optional[Any],
        triggers: List[str],
    ) -> Dict[str, Any]:
        """Route what a follow-up call would have arbitrated to human review.

        The describer disagrees when every feature says no damage but the judge
        found some, or any feature says damage but the judge rejected. An
        "uncertain" feature takes neither side.
        """
        reasons = list(triggers)
        bucket = self._qwen_codex_verdict_bucket(final)
        features = list(getattr(describe_result, "features", None) or [])
        damage = [str(f.get("physical_damage") or "") for f in features]
        if bucket == "physical" and damage and all(value == "no" for value in damage):
            reasons.append("describer_found_no_damage")
        if bucket == "reject" and "yes" in damage:
            reasons.append("describer_found_damage")
        effective_class = self._single_call_missing_piece_class(
            final, detection=detection, features=features, bucket=bucket
        )
        if effective_class:
            reasons.append("missing_piece_retyped")
        elif bucket == "physical" and self._is_rare_defect_verifier_candidate(detection):
            reasons.append("rare_family")
        out = dict(final)
        if effective_class:
            out["single_call_effective_class"] = effective_class
        out["single_call_review_reasons"] = reasons
        if reasons:
            out["verdict"] = "review_rebox_reclass"
            out["confirmed"] = False
            out["review_recommended"] = True
            out["review_reasons"] = [
                *(out.get("review_reasons") or []),
                *(f"single_call={reason}" for reason in reasons),
            ]
        return out

    def _qwen_codex_primary_memory(
        self,
        detection: Dict[str, Any],
    ) -> Optional[RetrievedJudgeExperience]:
        policy = self._experience_memory_policy
        if not policy.retrieval_enabled or not _bool_env(QWEN_CODEX_PRIMARY_MEMORY_ENV, True):
            return None

        family_bucket = family_bucket_for_class(str(detection.get("class_name") or ""))
        retrieved = self._experience_retriever.retrieve(
            family_id=family_bucket.value,
            candidate_class=str(detection.get("class_name") or ""),
            job_id=str(detection.get("job_id") or detection.get("image_id") or ""),
            allowed_buckets={"success", "caution", "correction"},
        )
        return retrieved if retrieved.has_examples() else None

    def _qwen_codex_should_run_kimi_second_pass(
        self,
        detection: Dict[str, Any],
        qwen_judge: Optional[Dict[str, Any]],
    ) -> bool:
        policy = self._qwen_codex_kimi_second_pass_policy
        if policy == "off":
            return False
        if policy == "all":
            return True
        bucket = self._qwen_codex_verdict_bucket(qwen_judge)
        if policy == "qwen_nonconfirm":
            return bucket != "physical"
        if policy == "qwen_reject":
            return bucket == "reject"
        if policy == "rare_defect_verifier":
            return self._is_rare_defect_verifier_candidate(detection)
        return False

    def _qwen_codex_second_pass_skip_reason(
        self,
        detection: Dict[str, Any],
        qwen_judge: Optional[Dict[str, Any]],
    ) -> str:
        policy = self._qwen_codex_kimi_second_pass_policy
        if policy == "off":
            return "policy_off"
        bucket = self._qwen_codex_verdict_bucket(qwen_judge)
        if policy == "qwen_nonconfirm" and bucket == "physical":
            return "policy_qwen_nonconfirm_primary_physical"
        if policy == "qwen_reject" and bucket != "reject":
            return f"policy_qwen_reject_primary_{bucket or 'unknown'}"
        if policy == "rare_defect_verifier" and not self._is_rare_defect_verifier_candidate(detection):
            class_name = _canonical_class_name(detection.get("class_name")) or "unknown"
            return f"policy_rare_defect_verifier_non_rare_{class_name}"
        return ""

    def _is_rare_defect_verifier_candidate(self, detection: Dict[str, Any]) -> bool:
        class_name = _canonical_class_name(detection.get("class_name"))
        return bool(class_name and class_name in self._vlm_parallel_rare_classes)

    def _qwen_codex_second_pass_route(self, detection: Dict[str, Any]) -> str:
        policy = self._qwen_codex_kimi_second_pass_policy
        if policy == "rare_defect_verifier":
            return "rare_defect_verifier" if self._is_rare_defect_verifier_candidate(detection) else ""
        return policy

    def _bbox_xyxy_from_detection(
        self,
        detection: Dict[str, Any],
    ) -> Optional[tuple[float, float, float, float]]:
        raw = detection.get("bbox") or []
        if not isinstance(raw, (list, tuple)) or len(raw) < 4:
            return None
        try:
            x, y, w, h = [float(value) for value in raw[:4]]
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(value) for value in (x, y, w, h)) or w <= 0 or h <= 0:
            return None
        return x, y, x + w, y + h

    def _bbox_area(self, box: tuple[float, float, float, float]) -> float:
        return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])

    def _bbox_overlap_metrics(
        self,
        first: tuple[float, float, float, float],
        second: tuple[float, float, float, float],
    ) -> tuple[float, float]:
        width = max(0.0, min(first[2], second[2]) - max(first[0], second[0]))
        height = max(0.0, min(first[3], second[3]) - max(first[1], second[1]))
        inter = width * height
        first_area = self._bbox_area(first)
        second_area = self._bbox_area(second)
        union = first_area + second_area - inter
        smaller = min(first_area, second_area)
        iou = inter / union if union > 0 else 0.0
        over_smaller = inter / smaller if smaller > 0 else 0.0
        return iou, over_smaller

    def _annotate_overlap_clusters(
        self,
        detections: List[Dict[str, Any]],
        *,
        view: ViewSlot,
        iou_threshold: float = 0.50,
        ios_threshold: float = 0.80,
    ) -> None:
        by_bucket: Dict[str, List[tuple[int, Dict[str, Any], tuple[float, float, float, float]]]] = {}
        for index, detection in enumerate(detections, start=1):
            box = self._bbox_xyxy_from_detection(detection)
            if box is None:
                continue
            class_name = str(detection.get("class_name") or "")
            bucket = family_bucket_for_class(class_name).value
            by_bucket.setdefault(bucket, []).append((index, detection, box))

        cluster_number = 0
        for bucket, items in by_bucket.items():
            if len(items) < 2:
                continue
            parent = list(range(len(items)))

            def find(item_index: int) -> int:
                while parent[item_index] != item_index:
                    parent[item_index] = parent[parent[item_index]]
                    item_index = parent[item_index]
                return item_index

            def union(left: int, right: int) -> None:
                left_root = find(left)
                right_root = find(right)
                if left_root != right_root:
                    parent[right_root] = left_root

            for left in range(len(items)):
                for right in range(left + 1, len(items)):
                    iou, over_smaller = self._bbox_overlap_metrics(items[left][2], items[right][2])
                    if iou >= iou_threshold or over_smaller >= ios_threshold:
                        union(left, right)

            groups: Dict[int, List[tuple[int, Dict[str, Any], tuple[float, float, float, float]]]] = {}
            for item_index, item in enumerate(items):
                groups.setdefault(find(item_index), []).append(item)

            for group in groups.values():
                if len(group) < 2:
                    continue
                cluster_number += 1
                canonical = max(
                    group,
                    key=lambda item: (
                        float(item[1].get("confidence") or 0.0),
                        self._bbox_area(item[2]),
                        -item[0],
                    ),
                )
                cluster_id = f"{view.value}:{bucket}:{cluster_number}"
                canonical_index, canonical_detection, canonical_box = canonical
                cluster_class_names = sorted(
                    {
                        _judge_canonical_class_name(item_detection.get("class_name"))
                        for _item_index, item_detection, _item_box in group
                    }
                )
                cluster_x1 = min(item_box[0] for _item_index, _item_detection, item_box in group)
                cluster_y1 = min(item_box[1] for _item_index, _item_detection, item_box in group)
                cluster_x2 = max(item_box[2] for _item_index, _item_detection, item_box in group)
                cluster_y2 = max(item_box[3] for _item_index, _item_detection, item_box in group)
                cluster_bbox_xywh = [
                    round(cluster_x1, 2),
                    round(cluster_y1, 2),
                    round(max(0.0, cluster_x2 - cluster_x1), 2),
                    round(max(0.0, cluster_y2 - cluster_y1), 2),
                ]
                for index, detection, box in group:
                    if detection is canonical_detection and len(group) > 1:
                        peer_metrics = [
                            self._bbox_overlap_metrics(box, peer_box)
                            for peer_index, _peer_detection, peer_box in group
                            if peer_index != index
                        ]
                        iou, over_smaller = max(
                            peer_metrics,
                            key=lambda pair: (pair[1], pair[0]),
                        )
                    else:
                        iou, over_smaller = self._bbox_overlap_metrics(box, canonical_box)
                    detection["duplicate_cluster_id"] = cluster_id
                    detection["cluster_size"] = len(group)
                    detection["canonical_candidate_id"] = str(
                        canonical_detection.get("detection_id") or ""
                    )
                    detection["canonical_candidate_index"] = canonical_index
                    detection["overlap_iou"] = round(iou, 4)
                    detection["overlap_over_smaller"] = round(over_smaller, 4)
                    detection["cluster_class_names"] = cluster_class_names
                    detection["cluster_has_mixed_classes"] = len(cluster_class_names) > 1
                    detection["cluster_bbox_xywh"] = cluster_bbox_xywh
                    detection.setdefault("duplicate_action", "")

    def _annotate_pre_vlm_filters(
        self,
        detections: List[Dict[str, Any]],
        *,
        view: ViewSlot,
        img_w: int,
        img_h: int,
    ) -> None:
        for detection in detections:
            if detection.get("pre_vlm_heuristic_active_suppressed"):
                heuristic_rule = str(
                    detection.get("pre_vlm_heuristic_active_rule") or ""
                )
                heuristic_canonical = str(
                    detection.get("pre_vlm_heuristic_canonical_candidate_id") or ""
                )
                if heuristic_canonical:
                    detection["canonical_candidate_id"] = heuristic_canonical
                    detection["duplicate_action"] = "merged_duplicate"
                    detection["duplicate_route"] = LOW_RISK_DUPLICATE_ROUTE
                    detection["duplicate_route_reason"] = heuristic_rule
                    action = "merge_duplicate"
                else:
                    action = "reject_impossible_geometry"
                self._mark_prejudge_filtered(
                    detection,
                    action=action,
                    reason=heuristic_rule,
                    policy="pre_vlm_heuristics.v1",
                )
                continue
            packet_handles_duplicate = bool(
                self._family_packet_mode == "active"
                and detection.get("family_packet_active_eligible")
            )
            if (
                self._pre_vlm_duplicate_compactor_enabled
                and not packet_handles_duplicate
                and self._is_noncanonical_duplicate(detection)
            ):
                protected_reason = self._protected_duplicate_cluster_reason(
                    detection,
                    img_w=img_w,
                    img_h=img_h,
                )
                if protected_reason:
                    if self._human_qa_large_model_triage_enabled:
                        self._mark_large_model_triage(
                            detection,
                            reason=protected_reason,
                            policy=(
                                "pre_vlm_duplicate_compactor.protected_family."
                                "large_model_triage.v1"
                            ),
                            source_route=PROTECTED_CLUSTER_ACTION,
                        )
                    else:
                        self._mark_prejudge_filtered(
                            detection,
                            action=PROTECTED_CLUSTER_ACTION,
                            reason=protected_reason,
                            policy="pre_vlm_duplicate_compactor.protected_family.v1",
                        )
                    detection["duplicate_action"] = "cluster_member_held"
                    detection["duplicate_route"] = PROTECTED_CLUSTER_ACTION
                    detection["duplicate_route_reason"] = protected_reason
                    detection["cluster_member_held"] = True
                    detection["special_inspection_required"] = True
                    class_name = _judge_canonical_class_name(detection.get("class_name"))
                    if (
                        class_name in PROTECTED_DUPLICATE_CLASSES
                        or protected_reason == "protected_family_duplicate_cluster"
                    ):
                        detection["protected_family_cluster"] = True
                    if (
                        self._is_edge_sensitive_duplicate(detection, img_w=img_w, img_h=img_h)
                        or protected_reason == "edge_sensitive_duplicate_cluster"
                    ):
                        detection["edge_sensitive_cluster"] = True
                    continue

                self._mark_prejudge_filtered(
                    detection,
                    action="merge_duplicate",
                    reason="same_view_duplicate_compactor",
                    policy="pre_vlm_duplicate_compactor.v1",
                )
                detection["duplicate_action"] = "merged_duplicate"
                detection["duplicate_route"] = LOW_RISK_DUPLICATE_ROUTE
                detection["duplicate_route_reason"] = "same_view_duplicate_compactor"
                continue

            tear_reason = self._tear_chip_pre_vlm_prefilter_reason(
                detection,
                img_w=img_w,
                img_h=img_h,
            )
            if tear_reason:
                if self._human_qa_large_model_triage_enabled:
                    self._mark_large_model_triage(
                        detection,
                        reason=tear_reason,
                        policy="tear_chip_pre_vlm_prefilter.large_model_triage.v1",
                        source_route="tear_chip_pre_vlm_prefilter",
                    )
                else:
                    self._mark_prejudge_filtered(
                        detection,
                        action="hold_for_human_qa",
                        reason=tear_reason,
                        policy="tear_chip_pre_vlm_prefilter.v1",
                    )
                    continue

            (
                learned_action,
                learned_reason,
                learned_active_allowed,
            ) = self._learned_pre_vlm_pruning_action(detection)
            if learned_action:
                detection["learned_pruning_observed_action"] = learned_action
                detection["learned_pruning_observed_reason"] = learned_reason
                detection["learned_pruning_active_allowed"] = learned_active_allowed
                if (
                    self._pre_vlm_learned_pruning_mode == "active"
                    and learned_active_allowed
                ):
                    active_action = (
                        LOW_YIELD_DEFER_ACTION
                        if (
                            learned_action == "hold_for_human_qa"
                            and learned_reason.startswith("learned_low_yield_")
                        )
                        else learned_action
                    )
                    self._mark_prejudge_filtered(
                        detection,
                        action=active_action,
                        reason=learned_reason,
                        policy="learned_pre_vlm_pruning.v1",
                    )

    def _protected_duplicate_cluster_reason(
        self,
        detection: Dict[str, Any],
        *,
        img_w: int,
        img_h: int,
    ) -> str:
        if bool(detection.get("cluster_has_mixed_classes")):
            return "mixed_class_duplicate_cluster"
        class_name = _judge_canonical_class_name(detection.get("class_name"))
        if class_name in PROTECTED_DUPLICATE_CLASSES:
            return "protected_family_duplicate_cluster"
        if self._is_edge_sensitive_duplicate(detection, img_w=img_w, img_h=img_h):
            return "edge_sensitive_duplicate_cluster"
        return ""

    def _is_edge_sensitive_duplicate(
        self,
        detection: Dict[str, Any],
        *,
        img_w: int,
        img_h: int,
    ) -> bool:
        class_name = _judge_canonical_class_name(detection.get("class_name"))
        if class_name not in EDGE_SENSITIVE_DUPLICATE_CLASSES:
            return False
        box = self._bbox_xyxy_from_detection(detection)
        if box is None:
            return True
        image_w = max(int(img_w), 1)
        image_h = max(int(img_h), 1)
        x1, y1, x2, y2 = box
        edge_band = 0.04
        near_edge = (
            x1 <= image_w * edge_band
            or y1 <= image_h * edge_band
            or x2 >= image_w * (1.0 - edge_band)
            or y2 >= image_h * (1.0 - edge_band)
        )
        touches_frame = (
            x1 <= 1.0
            or y1 <= 1.0
            or x2 >= image_w - 1.0
            or y2 >= image_h - 1.0
        )
        near_corner = (
            (x1 <= image_w * edge_band and y1 <= image_h * edge_band)
            or (x2 >= image_w * (1.0 - edge_band) and y1 <= image_h * edge_band)
            or (x1 <= image_w * edge_band and y2 >= image_h * (1.0 - edge_band))
            or (
                x2 >= image_w * (1.0 - edge_band)
                and y2 >= image_h * (1.0 - edge_band)
            )
        )
        return near_edge or touches_frame or near_corner

    def _is_noncanonical_duplicate(self, detection: Dict[str, Any]) -> bool:
        cluster_id = str(detection.get("duplicate_cluster_id") or "")
        if not cluster_id:
            return False
        canonical_id = str(detection.get("canonical_candidate_id") or "")
        detection_id = str(detection.get("detection_id") or "")
        if canonical_id and detection_id and canonical_id == detection_id:
            return False
        try:
            canonical_index = int(detection.get("canonical_candidate_index") or 0)
            current_index = int(detection.get("_candidate_progress_index") or 0)
        except (TypeError, ValueError):
            canonical_index = 0
            current_index = 0
        if canonical_index and current_index and canonical_index == current_index:
            return False
        return True

    def _mark_prejudge_filtered(
        self,
        detection: Dict[str, Any],
        *,
        action: str,
        reason: str,
        policy: str,
    ) -> None:
        reasons = list(detection.get("vlm_prejudge_filter_reasons") or [])
        if reason not in reasons:
            reasons.append(reason)
        detection["vlm_prejudge_filtered"] = True
        detection["vlm_prejudge_filter_action"] = action
        detection["vlm_prejudge_filter_reason"] = reason
        detection["vlm_prejudge_filter_reasons"] = reasons
        detection["vlm_prejudge_filter_policy"] = policy
        detection["vlm_judge_skipped_by_prejudge_filter"] = True

    def _mark_large_model_triage(
        self,
        detection: Dict[str, Any],
        *,
        reason: str,
        policy: str,
        source_route: str,
    ) -> None:
        reasons = list(detection.get("vlm_large_model_triage_reasons") or [])
        if reason and reason not in reasons:
            reasons.append(reason)
        detection["vlm_large_model_triage_required"] = True
        detection["vlm_large_model_triage_reason"] = reason
        detection["vlm_large_model_triage_reasons"] = reasons
        detection["vlm_large_model_triage_policy"] = policy
        detection["vlm_large_model_triage_source_route"] = source_route

    def _tear_chip_pre_vlm_prefilter_reason(
        self,
        detection: Dict[str, Any],
        *,
        img_w: int,
        img_h: int,
    ) -> str:
        if not self._tear_chip_pre_vlm_prefilter_enabled:
            return ""
        if str(detection.get("class_name") or "") != "tear_chip":
            return ""
        sources = {str(source) for source in (detection.get("consensus_sources") or []) if source}
        if sources & {"clean_diff", "dino_reference_delta", "manual", "human"}:
            return ""
        if len(sources) >= 2:
            return ""
        box = self._bbox_xyxy_from_detection(detection)
        if box is None:
            return "tear_chip_invalid_geometry"
        image_w = max(int(img_w), 1)
        image_h = max(int(img_h), 1)
        x1, y1, x2, y2 = box
        width_frac = max(0.0, x2 - x1) / image_w
        height_frac = max(0.0, y2 - y1) / image_h
        area_frac = width_frac * height_frac
        edge_band = max(0.0, min(0.25, self._tear_chip_prefilter_edge_band))
        near_edge = (
            x1 <= image_w * edge_band
            or y1 <= image_h * edge_band
            or x2 >= image_w * (1.0 - edge_band)
            or y2 >= image_h * (1.0 - edge_band)
        )
        if not near_edge:
            return "tear_chip_not_near_cover_edge"
        if area_frac > max(0.0, self._tear_chip_prefilter_max_area_frac):
            return "tear_chip_box_too_large_for_single_source"
        return ""

    def _learned_pre_vlm_pruning_action(
        self,
        detection: Dict[str, Any],
    ) -> tuple[str, str, bool]:
        if self._pre_vlm_learned_pruning_mode == "off":
            return "", "", False
        class_name = _canonical_class_name(detection.get("class_name"))
        source = str(detection.get("source") or "").strip().lower()
        confidence = self._candidate_progress_float(detection.get("confidence")) or 0.0
        consensus_count = self._proposal_consensus_count(detection)
        is_single_source = consensus_count <= 1
        if class_name == "tear_chip" and source in {"rfdetr", "fused", "yolo"}:
            if is_single_source and confidence < 0.40:
                return (
                    "hold_for_human_qa",
                    "learned_low_yield_tear_chip_single_source_lt040",
                    False,
                )
        if class_name == "spine_stress" and source == "yolo":
            if is_single_source and 0.40 <= confidence < 0.70:
                return (
                    "hold_for_human_qa",
                    "learned_low_yield_spine_stress_yolo_single_040_069",
                    True,
                )
        if (
            class_name in {"crease_bend", "corner_wear", "spine_stress"}
            and source == "clean_diff"
            and is_single_source
            and confidence >= 0.90
        ):
            return (
                "hold_for_human_qa",
                "learned_low_yield_clean_diff_structural_single_gte090",
                False,
            )
        return "", "", False

    def _proposal_consensus_count(self, detection: Dict[str, Any]) -> int:
        for key in ("consensus_count", "proposal_source_count"):
            value = detection.get(key)
            try:
                count = int(value)
            except (TypeError, ValueError):
                continue
            if count > 0:
                return count
        sources = detection.get("consensus_sources")
        if isinstance(sources, list):
            return len([source for source in sources if source])
        if isinstance(sources, set):
            return len([source for source in sources if source])
        return 1

    def _apply_prejudge_filter_outcome(self, enriched: Dict[str, Any]) -> None:
        action = str(enriched.get("vlm_prejudge_filter_action") or "")
        reason = str(enriched.get("vlm_prejudge_filter_reason") or "")
        review_reasons = list(enriched.get("vlm_review_reasons") or [])
        if reason and reason not in review_reasons:
            review_reasons.append(reason)
        enriched["vlm_review_reasons"] = review_reasons
        if action == "merge_duplicate":
            canonical = str(enriched.get("canonical_candidate_id") or "").strip()
            enriched["vlm_merged_duplicate"] = True
            enriched["vlm_review_recommended"] = True
            enriched["vlm_description"] = (
                "Pre-VLM duplicate compactor merged this redundant same-view "
                f"candidate into canonical candidate {canonical or 'unknown'}."
            )
            return
        if action == LOW_YIELD_DEFER_ACTION:
            enriched["vlm_low_yield_deferred"] = True
            enriched["vlm_low_yield_defer_reason"] = reason
            enriched["vlm_review_recommended"] = False
            detail = reason.replace("_", " ") if reason else "low-yield learned rule"
            enriched["vlm_description"] = (
                "Pre-VLM learned pruning deferred this low-yield candidate "
                f"without human QA: {detail}."
            )
            return
        if action == "reject_impossible_geometry":
            enriched["vlm_rejected"] = True
            enriched["vlm_review_recommended"] = False
            enriched["vlm_description"] = (
                "Pre-VLM geometry safety rejected a proposal that cannot intersect "
                "the evaluated image."
            )
            return
        if action == PROTECTED_CLUSTER_ACTION:
            enriched["vlm_prejudge_human_audit_required"] = True
            enriched["vlm_review_recommended"] = True
            enriched["cluster_member_held"] = True
            enriched["special_inspection_required"] = True
            enriched.setdefault("duplicate_action", "cluster_member_held")
            enriched.setdefault("duplicate_route", PROTECTED_CLUSTER_ACTION)
            enriched.setdefault("duplicate_route_reason", reason)
            detail = reason.replace("_", " ") if reason else "protected cluster"
            enriched["vlm_description"] = (
                "Pre-VLM duplicate compactor held this cluster member for "
                f"special inspection: {detail}."
            )
            return
        if action == "hold_for_human_qa":
            enriched["vlm_prejudge_human_audit_required"] = True
            enriched["vlm_review_recommended"] = True
            detail = reason.replace("_", " ") if reason else "pre-VLM filter"
            enriched["vlm_description"] = (
                f"Pre-VLM filter held this candidate for human QA: {detail}."
            )

    def _apply_high_impact_missing_qa_policy(self, enriched: Dict[str, Any]) -> None:
        if not self._high_impact_missing_qa_enabled:
            return
        class_name = str(enriched.get("class_name") or "")
        if class_name not in self._high_impact_missing_qa_classes:
            return
        enriched["vlm_high_impact_missing_human_audit_required"] = True
        enriched["vlm_review_recommended"] = True
        reason = f"{class_name}_class_specific_evidence_required"
        review_reasons = list(enriched.get("vlm_review_reasons") or [])
        if reason not in review_reasons:
            review_reasons.append(reason)
        enriched["vlm_review_reasons"] = review_reasons
        guidance = {
            "water_damage": (
                "Water-damage candidates need broad discoloration/tide-line or "
                "rippling evidence before they can affect grade."
            ),
            "staple_issue": (
                "Staple candidates need staple/centerfold or edge consensus before "
                "they can affect grade."
            ),
        }.get(
            class_name,
            "High-impact candidates need class-specific evidence before they can affect grade.",
        )
        existing = str(enriched.get("vlm_description") or "").strip()
        enriched["vlm_description"] = f"{existing} {guidance}".strip()

    def _qwen_codex_box_edit_judge_text(self, judge: Optional[Dict[str, Any]]) -> str:
        if not isinstance(judge, dict):
            return ""
        parts = []
        for key in (
            "reason",
            "visual_evidence",
            "context_reason",
            "zoom_reason",
            "critic_reason",
            "arbitration_reason",
            "box_edit_reason",
            "box_or_class_issue",
        ):
            value = str(judge.get(key) or "").strip()
            if value:
                parts.append(value)
        return " | ".join(parts)

    def _qwen_codex_judge_requests_box_edit(
        self,
        judge: Optional[Dict[str, Any]],
    ) -> bool:
        if not isinstance(judge, dict):
            return False
        if self._qwen_codex_verdict(judge) == "review_rebox_reclass":
            return True
        for key in (
            "box_edit_recommended",
            "box_edit_hint",
            "box_edit_reason",
            "corrected_bbox_xywh",
        ):
            value = judge.get(key)
            if value not in (None, False, "", [], "none"):
                return True
        return False

    def _qwen_codex_box_edit_route_reasons(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        should_run_critic: bool,
    ) -> List[str]:
        if not self._qwen_codex_box_edit_lane_enabled or not should_run_critic:
            return []

        reasons: List[str] = []
        if detection.get("duplicate_cluster_id"):
            reasons.append("overlap_cluster")
        if self._qwen_codex_judge_requests_box_edit(
            context_judge
        ) or self._qwen_codex_judge_requests_box_edit(zoom_judge):
            reasons.append("review_or_rebox")
        judge_text = " | ".join(
            filter(
                None,
                [
                    self._qwen_codex_box_edit_judge_text(context_judge),
                    self._qwen_codex_box_edit_judge_text(zoom_judge),
                ],
            )
        )
        if judge_text and OFF_BOOK_RE.search(judge_text):
            reasons.append("off_book_language")
        if any(
            (judge or {}).get("corrected_bbox_xywh")
            for judge in (context_judge, zoom_judge)
            if isinstance(judge, dict)
        ):
            reasons.append("corrected_bbox_xywh")
        return list(dict.fromkeys(reasons))

    def _compact_box_edit_judge(
        self,
        judge: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        if not isinstance(judge, dict):
            return {"verdict": "missing"}
        return {
            "verdict": self._qwen_codex_verdict(judge),
            "visual_evidence": str(judge.get("visual_evidence") or "")[:500],
            "reason": str(judge.get("reason") or "")[:700],
            "box_edit_hint": judge.get("box_edit_hint"),
            "box_edit_recommended": judge.get("box_edit_recommended"),
            "box_edit_reason": judge.get("box_edit_reason"),
            "corrected_bbox_xywh": judge.get("corrected_bbox_xywh"),
            "adjusted_confidence": judge.get("adjusted_confidence"),
            "judge_role": judge.get("judge_role"),
            "judge_model": judge.get("judge_model"),
        }

    def _qwen_codex_box_edit_prompt(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        route_reasons: List[str],
    ) -> str:
        class_name = str(detection.get("class_name") or "")
        packet = {
            "task_kind": "singleton_pre_critic",
            "route_reasons": route_reasons,
            "candidate": {
                "candidate_index": detection.get("_candidate_progress_index"),
                "detection_id": detection.get("detection_id"),
                "class_name": class_name,
                "bbox_xywh": detection.get("bbox"),
                "confidence": detection.get("confidence"),
                "source": detection.get("source"),
                "consensus_sources": detection.get("consensus_sources") or [],
            },
            "duplicate_cluster": {
                "duplicate_cluster_id": detection.get("duplicate_cluster_id"),
                "cluster_size": detection.get("cluster_size"),
                "canonical_candidate_id": detection.get("canonical_candidate_id"),
                "canonical_candidate_index": detection.get("canonical_candidate_index"),
                "overlap_iou": detection.get("overlap_iou"),
                "overlap_over_smaller": detection.get("overlap_over_smaller"),
            },
            "prior_context_pass": self._compact_box_edit_judge(context_judge),
            "prior_zoom_or_second_pass": self._compact_box_edit_judge(zoom_judge),
        }
        return (
            "ROLE: You are a fast geometry editor for a production comic grading pipeline.\n"
            "You are NOT the final semantic critic. Your job is to reduce Sonnet critic "
            "burden by making box-quality decisions for candidates already routed as "
            "geometry problems: overlapping boxes, boxes shifted off the book, or rows "
            "previously marked review_rebox_reclass.\n\n"
            "Use the attached images in order: Image 1 is the context reviewer sheet and "
            "Image 2 is the zoom/enhanced or second-pass sheet for the same candidate.\n\n"
            "Actions:\n"
            "- accept_box: the existing box captures the visible physical defect and can skip Sonnet.\n"
            "- accept_edit: physical defect is visible, but the box should be shifted/resized; "
            "return corrected_bbox_xywh in original image coordinates.\n"
            "- merge_duplicate: this candidate is redundant with the canonical candidate named in duplicate_cluster.\n"
            "- delete_box: the target box is background, printed art, empty margin, scan frame, or no physical defect.\n"
            "- needs_critic: use only when geometry is not the main problem and semantic class/existence "
            "disagreement still needs Sonnet.\n\n"
            "Prefer accept_edit/merge_duplicate/delete_box over needs_critic when the visual issue is "
            "primarily box placement, scan-background placement, or overlap. Do not invent new defects "
            "outside the provided candidate.\n\n"
            "Return exactly one JSON object, no markdown:\n"
            "{\n"
            '  "action": "accept_box|accept_edit|merge_duplicate|delete_box|needs_critic",\n'
            '  "accepted_for_grading": false,\n'
            '  "corrected_bbox_xywh": [0, 0, 0, 0] | null,\n'
            '  "canonical_candidate_index": 0 | null,\n'
            '  "confidence": 0.0,\n'
            '  "visual_evidence": "brief visible evidence",\n'
            '  "reason": "brief geometry reason"\n'
            "}\n\n"
            f"PACKET:\n{json.dumps(packet, indent=2, sort_keys=True)}"
        )

    async def _judge_detection_box_edit_lane(
        self,
        *,
        detection: Dict[str, Any],
        context_crop: CropArtifact,
        zoom_crop: CropArtifact,
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        route_reasons: List[str],
    ) -> Optional[Dict[str, Any]]:
        if not route_reasons:
            return None
        model = self._qwen_codex_box_edit_model
        if not model:
            return None
        if self._qwen_codex_box_edit_backend == "openrouter" and not self._openrouter_api_key:
            return None

        prompt = self._qwen_codex_box_edit_prompt(
            detection=detection,
            context_judge=context_judge,
            zoom_judge=zoom_judge,
            route_reasons=route_reasons,
        )
        t0 = time.perf_counter()
        try:
            if self._qwen_codex_box_edit_backend == "openrouter":
                raw = await _openrouter_call(
                    api_key=self._openrouter_api_key or "",
                    model=model,
                    system="Return exactly one valid JSON object. No markdown. No prose.",
                    user_text=prompt,
                    image_b64="",
                    image_b64s=[
                        _pil_to_b64(context_crop.image, max_dim=self._qwen_codex_box_edit_image_dim),
                        _pil_to_b64(zoom_crop.image, max_dim=self._qwen_codex_box_edit_image_dim),
                    ],
                    max_tokens=self._qwen_codex_box_edit_max_tokens,
                    temperature=0.0,
                )
            elif self._qwen_codex_box_edit_backend == "codex":
                raw = await _codex_cli_call(
                    model=model,
                    user_text=prompt,
                    images=[context_crop.image, zoom_crop.image],
                    cwd=self._codex_workdir,
                    timeout_sec=self._codex_exec_timeout_sec,
                    local_provider=self._qwen_codex_box_edit_local_provider,
                    ignore_user_config=self._codex_ignore_user_config,
                )
            else:
                raw = await _ollama_call(
                    base_url=self._ollama_base_url,
                    model=model,
                    system="Return exactly one valid JSON object. No markdown. No prose.",
                    user_text=prompt,
                    image_b64="",
                    image_b64s=[
                        _pil_to_b64(context_crop.image, max_dim=self._qwen_codex_box_edit_image_dim),
                        _pil_to_b64(zoom_crop.image, max_dim=self._qwen_codex_box_edit_image_dim),
                    ],
                    max_tokens=self._qwen_codex_box_edit_max_tokens,
                    temperature=0.0,
                    json_format=True,
                )
        except OpenRouterJobBudgetExceeded:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("Box-edit lane failed for %s: %s", detection.get("class_name"), exc)
            return None

        latency_ms = (time.perf_counter() - t0) * 1000
        parsed = _parse_json(raw)
        if not isinstance(parsed, dict):
            logger.warning("Box-edit lane returned unparseable JSON for %s", detection.get("class_name"))
            return None
        return self._qwen_codex_box_edit_judge_from_decision(
            detection=detection,
            parsed=parsed,
            context_crop=context_crop,
            context_judge=context_judge,
            zoom_judge=zoom_judge,
            route_reasons=route_reasons,
            latency_ms=latency_ms,
        )

    def _qwen_codex_box_edit_judge_from_decision(
        self,
        *,
        detection: Dict[str, Any],
        parsed: Dict[str, Any],
        context_crop: CropArtifact,
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        route_reasons: List[str],
        latency_ms: float,
    ) -> Dict[str, Any]:
        action = str(parsed.get("action") or "").strip().lower()
        if action not in QWEN_CODEX_BOX_EDIT_ACTIONS:
            action = "needs_critic"
        corrected_bbox = self._normalize_corrected_bbox(
            parsed.get("corrected_bbox_xywh"),
            img_w=int(context_crop.image_width),
            img_h=int(context_crop.image_height),
            crop=None,
        )
        if action == "accept_edit" and corrected_bbox is None:
            action = "needs_critic"
        confidence = self._confidence_from_judge_response(
            parsed,
            detection,
            "reject" if action in {"delete_box", "merge_duplicate"} else "confirm",
        )
        reason = str(parsed.get("reason") or "").strip()
        visual_evidence = str(parsed.get("visual_evidence") or "").strip()
        base = {
            "edit_lane_attempted": True,
            "edit_lane_model": self._qwen_codex_box_edit_model,
            "edit_lane_provider": self._qwen_codex_box_edit_backend,
            "edit_lane_latency_ms": round(latency_ms, 1),
            "edit_lane_action": action,
            "edit_lane_reason": reason,
            "edit_lane_visual_evidence": visual_evidence,
            "edit_lane_corrected_bbox_xywh": corrected_bbox,
            "edit_lane_route_reasons": route_reasons,
            "duplicate_cluster_id": detection.get("duplicate_cluster_id"),
            "cluster_size": detection.get("cluster_size"),
            "canonical_candidate_id": detection.get("canonical_candidate_id"),
            "canonical_candidate_index": detection.get("canonical_candidate_index"),
            "overlap_iou": detection.get("overlap_iou"),
            "overlap_over_smaller": detection.get("overlap_over_smaller"),
            "judge_visual_pass": "box_edit_lane",
            "judge_role": "edit_lane",
            "judge_role_label": "edit-lane",
            "judge_stage": "pre_critic",
            "judge_call_count": 1,
            "judge_provider": self._qwen_codex_box_edit_backend,
            "judge_model": self._qwen_codex_box_edit_model,
            "latency_ms": round(latency_ms, 1),
        }
        if action == "needs_critic":
            return {
                **base,
                "verdict": "uncertain",
                "adjusted_confidence": float(detection.get("confidence") or 0.0),
                "adjusted_severity": 2,
                "confirmed": False,
                "reason": reason or "Box-edit lane requested semantic critic.",
                "visual_evidence": visual_evidence,
                "critic_skipped_by_edit_lane": False,
                "critic_skip_reason": "",
            }
        if action == "delete_box":
            detection["duplicate_action"] = "delete_box"
            return {
                **base,
                "verdict": "reject",
                "adjusted_confidence": min(confidence, 0.25),
                "adjusted_severity": 1,
                "corrected_class": None,
                "raw_corrected_class": "none",
                "confirmed": False,
                "reason": reason or "Box-edit lane deleted target as background, print, or no defect.",
                "visual_evidence": visual_evidence or "Box-edit lane found no physical defect in target.",
                "critic_skipped_by_edit_lane": True,
                "critic_skip_reason": "box_edit_delete_box",
                "duplicate_action": "delete_box",
            }
        if action == "merge_duplicate":
            detection["duplicate_action"] = "merge_duplicate"
            return {
                **base,
                "verdict": "reject",
                "adjusted_confidence": min(confidence, 0.25),
                "adjusted_severity": 1,
                "corrected_class": None,
                "raw_corrected_class": "none",
                "confirmed": False,
                "reason": reason or "Box-edit lane merged this redundant overlap candidate.",
                "visual_evidence": visual_evidence or "Candidate duplicates canonical overlap cluster member.",
                "critic_skipped_by_edit_lane": True,
                "critic_skip_reason": "box_edit_merge_duplicate",
                "duplicate_action": "merge_duplicate",
            }

        physical_judge = (
            zoom_judge
            if self._qwen_codex_verdict_bucket(zoom_judge) == "physical"
            else context_judge
            if self._qwen_codex_verdict_bucket(context_judge) == "physical"
            else {}
        )
        severity = int((physical_judge or {}).get("adjusted_severity") or 2)
        adjusted_confidence = max(
            confidence,
            float((physical_judge or {}).get("adjusted_confidence") or 0.0),
            float(detection.get("confidence") or 0.0),
        )
        judge = {
            **base,
            "verdict": "confirm",
            "adjusted_confidence": min(1.0, adjusted_confidence),
            "adjusted_severity": max(1, min(3, severity)),
            "corrected_class": (physical_judge or {}).get("corrected_class"),
            "raw_corrected_class": (physical_judge or {}).get("raw_corrected_class", "same"),
            "canonical_class": (physical_judge or {}).get("canonical_class"),
            "family_id": (physical_judge or {}).get("family_id"),
            "confirmed": True,
            "visual_evidence": visual_evidence
            or str((physical_judge or {}).get("visual_evidence") or ""),
            "reason": reason
            or str((physical_judge or {}).get("reason") or "Box-edit lane accepted geometry."),
            "critic_skipped_by_edit_lane": True,
            "critic_skip_reason": f"box_edit_{action}",
        }
        if action == "accept_edit":
            judge["box_edit_hint"] = "rebox"
            judge["box_edit_recommended"] = True
            judge["box_edit_reason"] = reason or "Box-edit lane accepted corrected bbox."
            judge["corrected_bbox_xywh"] = corrected_bbox
        return judge

    def _qwen_codex_box_edit_skip_allowed(
        self,
        *,
        detection: Dict[str, Any],
        edit_judge: Optional[Dict[str, Any]],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
    ) -> bool:
        if not isinstance(edit_judge, dict):
            return False
        action = str(edit_judge.get("edit_lane_action") or "").strip().lower()
        if action not in QWEN_CODEX_BOX_EDIT_SKIP_ACTIONS:
            return False
        class_name = str(detection.get("class_name") or "")
        if action in {"delete_box", "merge_duplicate"}:
            return True
        if class_name not in QWEN_CODEX_EDGE_STRICT_CLASSES:
            return True
        return (
            self._qwen_codex_verdict_bucket(context_judge) == "physical"
            and self._qwen_codex_verdict_bucket(zoom_judge) == "physical"
        )

    @staticmethod
    def _same_judge_image(first: CropArtifact, second: CropArtifact) -> bool:
        if first.key == second.key or first.content_sha256() == second.content_sha256():
            return True
        # Equal-size canvases can still differ by less than the JPEG quantizer.
        return first.image.size == second.image.size and _pil_to_b64(first.image) == _pil_to_b64(second.image)

    def _judge_images(
        self, detection: Dict[str, Any], crop: CropArtifact,
    ) -> List[CropArtifact]:
        """A complete pair, or one accurately described local image."""
        context = self._optional_judge_visual_crop(detection, "judge_context_crop_key")
        zoom = self._optional_judge_visual_crop(detection, "judge_zoom_crop_key")
        if context is None or zoom is None:
            return [crop]
        for image, role in ((context, "context"), (zoom, "zoom")):
            expected = detection.get(f"vlm_packet_sha256_{role}")
            if (image.view != crop.view or self._same_judge_image(image, crop)
                    or (expected and image.content_sha256() != expected)):
                return [crop]
        return [crop] if self._same_judge_image(context, zoom) else [context, zoom]

    def _judge_visual_crop(
        self,
        detection: Dict[str, Any],
        key_name: str,
        fallback: CropArtifact,
    ) -> CropArtifact:
        key = str(detection.get(key_name) or "").strip()
        if key:
            crop = self._crop_service.get(key)
            if crop is not None:
                return crop
        return fallback

    def _optional_judge_visual_crop(
        self,
        detection: Dict[str, Any],
        key_name: str,
    ) -> Optional[CropArtifact]:
        key = str(detection.get(key_name) or "").strip()
        if not key:
            return None
        return self._crop_service.get(key)

    def _build_disagreement_critic_crop(
        self,
        context_crop: CropArtifact,
        zoom_crop: CropArtifact,
    ) -> CropArtifact:
        pad = 24
        title_h = 32
        left = context_crop.image.convert("RGB")
        right = zoom_crop.image.convert("RGB")
        max_h = 760
        if left.height > max_h:
            scale = max_h / left.height
            left = left.resize((max(1, int(left.width * scale)), max_h), Image.Resampling.LANCZOS)
        if right.height > max_h:
            scale = max_h / right.height
            right = right.resize((max(1, int(right.width * scale)), max_h), Image.Resampling.LANCZOS)
        sheet = Image.new(
            "RGB",
            (left.width + right.width + pad * 3, max(left.height, right.height) + pad * 2 + title_h),
            (248, 248, 246),
        )
        sheet.paste(left, (pad, pad + title_h))
        sheet.paste(right, (left.width + pad * 2, pad + title_h))
        draw = ImageDraw.Draw(sheet)
        draw.text((pad, 8), "CONTEXT PASS", fill=(20, 20, 20))
        draw.text((left.width + pad * 2, 8), "ZOOM PASS", fill=(20, 20, 20))
        return self._crop_service.register_image(
            sheet,
            context_crop.view,
            image_width=context_crop.image_width,
            image_height=context_crop.image_height,
            crop_xyxy=[0.0, 0.0, float(context_crop.image_width), float(context_crop.image_height)],
        )

    def _qwen_codex_local_council_prompt(
        self,
        *,
        role: str,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
    ) -> str:
        class_name = str(detection.get("class_name") or "")
        candidate = {
            "candidate_index": detection.get("_candidate_progress_index"),
            "detection_id": detection.get("detection_id"),
            "class_name": class_name,
            "bbox_xywh": detection.get("bbox"),
            "confidence": detection.get("confidence"),
            "source": detection.get("source"),
            "consensus_sources": detection.get("consensus_sources") or [],
            "qwen32_primary": {
                "verdict": self._qwen_codex_verdict(context_judge),
                "visual_evidence": self._judge_evidence(context_judge),
                "reason": self._judge_reason(context_judge),
            },
        }
        shared = (
            "Use the attached images in order: Image 1 is the context reviewer sheet "
            "and Image 2 is the zoom/enhanced reviewer sheet for the same marked candidate. "
            "Judge only the marked candidate box. Return exactly one JSON object, no markdown, "
            "with keys verdict, visual_evidence, reason, adjusted_confidence, "
            "adjusted_severity, severity_label, severity_score_1_to_10, "
            "severity_confidence, severity_rationale, and corrected_class. Keep string values concise. Use "
            "an empty string for corrected_class when no correction is needed. Valid "
            "verdicts are confirm, reject, and review_rebox_reclass. Use "
            "review_rebox_reclass when physical damage is visible but the class or bbox "
            "needs correction."
        )
        if role == "acceptor":
            role_text = (
                "ROLE: high-recall local acceptor. Your job is to find credible physical "
                "defect evidence so subtle true positives are not lost during corpus gathering. "
                "Confirm if the target shows plausible physical paper or cover damage grounded "
                "in context and zoom: paper fiber damage, color/gloss break, corner blunting, "
                "spine stress, staple-area tearing, edge nick/chip, abrasion, stain/water/tape "
                "evidence, or writing. Reject only when there is no credible physical defect."
            )
        else:
            role_text = (
                "ROLE: skeptical local rejector. Your job is to try to disprove the candidate. "
                "Reject printed art, typography, halftone or production texture, scan frame, "
                "white/blank background, normal page edge, glare, enhancement noise, and boxes "
                "that miss the book. Confirm only when physical damage remains visible after "
                "those alternatives are ruled out. Use review_rebox_reclass when a real defect "
                "is nearby but the proposed box/class is wrong."
            )
        tonal_rule = _tonal_existence_rule_for_class(class_name)
        if tonal_rule:
            class_note = f"Tonal-family existence policy: {tonal_rule}"
        elif class_name in {
            "tear_chip",
            "staple_issue",
            "corner_wear",
            "missing_piece",
            "detached_cover",
        }:
            class_note = (
                "Edge-family caution: for tear_chip, staple_issue, corner_wear, missing_piece, "
                "and detached_cover, require actual paper/cover material evidence on the book, "
                "not just a clean silhouette or scan margin."
            )
        else:
            class_note = "Surface/crease caution: reject normal printed line art unless the mark disrupts paper, ink, or gloss."
        return (
            f"{role_text}\n\n{shared}\n\n{class_note}\n\n"
            f"CANDIDATE:\n{json.dumps(candidate, indent=2, sort_keys=True)}"
        )

    async def _judge_detection_local_council_role(
        self,
        *,
        role: str,
        model: str,
        detection: Dict[str, Any],
        context_crop: CropArtifact,
        zoom_crop: CropArtifact,
        context_judge: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        prompt = self._qwen_codex_local_council_prompt(
            role=role,
            detection=detection,
            context_judge=context_judge,
        )
        t0 = time.perf_counter()
        try:
            raw = await _lmstudio_call(
                base_url=self._lmstudio_base_url,
                model=model,
                system="Return exactly one valid JSON object. No markdown. No prose.",
                user_text=prompt,
                image_b64="",
                image_b64s=[
                    _pil_to_b64(context_crop.image, max_dim=self._local_council_image_dim),
                    _pil_to_b64(zoom_crop.image, max_dim=self._local_council_image_dim),
                ],
                max_tokens=self._local_council_max_tokens,
                temperature=0.1,
                json_schema=LMSTUDIO_JUDGE_JSON_SCHEMA,
                timeout_sec=float(self._lmstudio_timeout_sec),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Local council %s model %s failed for %s: %s", role, model, detection.get("class_name"), exc)
            return {
                "verdict": "abstain",
                "adjusted_confidence": detection.get("confidence", 0.0),
                "adjusted_severity": 2,
                "reason": f"local_council_{role}_api_error:{exc}",
                "latency_ms": (time.perf_counter() - t0) * 1000,
                "judge_visual_pass": f"local_council_{role}",
                "judge_role": f"local_{role}",
                "judge_role_label": f"local-{role}",
                "judge_stage": "second_pass",
                "judge_provider": "lmstudio",
                "judge_model": model,
                "judge_call_count": 1,
            }

        parsed = _parse_json(raw)
        parse_failures_by_model: Dict[str, int] = {}
        if parsed is None:
            parse_failures_by_model[model] = parse_failures_by_model.get(model, 0) + 1
            for repair_attempt in range(max(0, self._judge_json_repair_retries)):
                if not str(raw or "").strip():
                    break
                logger.warning(
                    "Local council %s model %s returned unparseable JSON for %s; retrying text JSON repair %d/%d",
                    role,
                    model,
                    detection.get("class_name"),
                    repair_attempt + 1,
                    max(0, self._judge_json_repair_retries),
                )
                try:
                    repaired_raw = await _lmstudio_call(
                        base_url=self._lmstudio_base_url,
                        model=model,
                        system="Repair malformed JSON. Return exactly one valid JSON object. No markdown. No prose.",
                        user_text=self._judge_json_text_repair_prompt(raw, detection),
                        image_b64="",
                        max_tokens=min(max(self._local_council_max_tokens, 600), 1000),
                        temperature=0.0,
                        json_schema=LMSTUDIO_JUDGE_JSON_SCHEMA,
                        timeout_sec=float(self._lmstudio_timeout_sec),
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Local council %s JSON repair model %s failed for %s: %s",
                        role,
                        model,
                        detection.get("class_name"),
                        exc,
                    )
                    repaired_raw = ""
                parsed = _parse_json(repaired_raw)
                if parsed is not None:
                    raw = repaired_raw
                    break
                parse_failures_by_model[model] = parse_failures_by_model.get(model, 0) + 1
        if parsed is None:
            return {
                "verdict": "uncertain",
                "adjusted_confidence": detection.get("confidence", 0.0),
                "adjusted_severity": 2,
                "reason": f"local_council_{role}_json_parse_failed",
                "visual_evidence": raw[:500],
                "latency_ms": (time.perf_counter() - t0) * 1000,
                "parse_failures_by_model": parse_failures_by_model or {model: 1},
                "judge_visual_pass": f"local_council_{role}",
                "judge_role": f"local_{role}",
                "judge_role_label": f"local-{role}",
                "judge_stage": "second_pass",
                "judge_provider": "lmstudio",
                "judge_model": model,
                "judge_call_count": 1,
            }

        family_bucket = family_bucket_for_class(str(detection.get("class_name", "")))
        family_card = self._knowledge_cards.get(family_bucket.value)
        judge = self._normalize_judge_response(
            parsed,
            detection,
            family_card,
            (time.perf_counter() - t0) * 1000,
            crop=context_crop,
        )
        judge.update(
            {
                "judge_visual_pass": f"local_council_{role}",
                "judge_role": f"local_{role}",
                "judge_role_label": f"local-{role}",
                "judge_stage": "second_pass",
                "judge_provider": "lmstudio",
                "judge_model": model,
                "judge_call_count": 1,
            }
        )
        if parse_failures_by_model:
            judge["parse_failures_by_model"] = parse_failures_by_model
        return judge

    def _resolve_local_council_judges(
        self,
        *,
        detection: Dict[str, Any],
        acceptor_judge: Dict[str, Any],
        rejector_judge: Dict[str, Any],
        wall_latency_ms: float,
    ) -> Dict[str, Any]:
        acceptor_verdict = self._qwen_codex_verdict(acceptor_judge)
        rejector_verdict = self._qwen_codex_verdict(rejector_judge)
        acceptor_bucket = self._qwen_codex_verdict_bucket(acceptor_judge)
        rejector_bucket = self._qwen_codex_verdict_bucket(rejector_judge)
        escalation_required = False
        escalation_reasons: List[str] = []

        if acceptor_verdict == "review_rebox_reclass" or rejector_verdict == "review_rebox_reclass":
            chosen = dict(
                acceptor_judge
                if acceptor_verdict == "review_rebox_reclass"
                else rejector_judge
            )
            chosen["verdict"] = "review_rebox_reclass"
            source = "local_council_rebox"
            escalation_required = True
            escalation_reasons.append("local_council_rebox_or_reclass")
        elif acceptor_bucket == "physical" and rejector_bucket == "physical":
            chosen = dict(acceptor_judge)
            chosen["verdict"] = "confirm"
            source = "local_council_accept_consensus"
        elif acceptor_bucket == "reject" and rejector_bucket == "reject":
            chosen = dict(rejector_judge)
            chosen["verdict"] = "reject"
            source = "local_council_reject_consensus"
        elif acceptor_bucket == "physical" and rejector_bucket == "reject":
            chosen = dict(acceptor_judge)
            chosen["verdict"] = "review_rebox_reclass"
            source = "local_council_accept_reject_disagreement"
            escalation_required = True
            escalation_reasons.append("acceptor_confirm_rejector_reject")
        elif acceptor_bucket == "reject" and rejector_bucket == "physical":
            chosen = dict(rejector_judge)
            chosen["verdict"] = "review_rebox_reclass"
            source = "local_council_accept_reject_disagreement"
            escalation_required = True
            escalation_reasons.append("acceptor_reject_rejector_confirm")
        else:
            chosen = self._first_qwen_codex_non_missing(acceptor_judge, rejector_judge)
            if self._qwen_codex_verdict_bucket(chosen) == "missing":
                chosen["verdict"] = "review_rebox_reclass"
            source = "local_council_uncertain"
            escalation_required = True
            escalation_reasons.append("local_council_missing_or_uncertain")

        chosen.update(
            {
                "latency_ms": wall_latency_ms,
                "judge_visual_pass": "local_council_second_pass",
                "judge_role": "local_council",
                "judge_role_label": "local-council",
                "judge_stage": "second_pass",
                "judge_provider": "lmstudio",
                "judge_model": (
                    f"{self._local_council_acceptor_model}+{self._local_council_rejector_model}"
                ),
                "judge_call_count": 2,
                "local_council_enabled": True,
                "local_council_source": source,
                "local_council_escalation_required": escalation_required,
                "local_council_escalation_reasons": escalation_reasons,
                "local_council_acceptor_model": self._local_council_acceptor_model,
                "local_council_acceptor_verdict": acceptor_verdict,
                "local_council_acceptor_visual_evidence": self._judge_evidence(acceptor_judge),
                "local_council_acceptor_reason": self._judge_reason(acceptor_judge),
                "local_council_rejector_model": self._local_council_rejector_model,
                "local_council_rejector_verdict": rejector_verdict,
                "local_council_rejector_visual_evidence": self._judge_evidence(rejector_judge),
                "local_council_rejector_reason": self._judge_reason(rejector_judge),
                "local_council_acceptor_judge": acceptor_judge,
                "local_council_rejector_judge": rejector_judge,
                "qwen_codex_second_pass_provider": "local_council",
                "qwen_codex_second_pass_role": "local_council",
                "qwen_codex_second_pass_label": "local-council",
                "qwen_codex_second_pass_model": (
                    f"{self._local_council_acceptor_model}+{self._local_council_rejector_model}"
                ),
                "qwen_codex_second_pass_backend": "lmstudio",
            }
        )
        merged_failures = self._merge_parse_failures(acceptor_judge, rejector_judge)
        if merged_failures:
            chosen["parse_failures_by_model"] = merged_failures
        existing_reason = str(chosen.get("reason") or "").strip()
        chosen["reason"] = (
            f"Local council {source}: acceptor={acceptor_verdict or 'missing'}; "
            f"rejector={rejector_verdict or 'missing'}. {existing_reason}"
        ).strip()
        return chosen

    async def _judge_detection_local_council_second_pass(
        self,
        *,
        detection: Dict[str, Any],
        context_crop: CropArtifact,
        zoom_crop: CropArtifact,
        context_judge: Optional[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        if not self._local_council_enabled:
            return None
        if not self._local_council_acceptor_model or not self._local_council_rejector_model:
            return None
        t0 = time.perf_counter()
        acceptor_judge, rejector_judge = await asyncio.gather(
            self._judge_detection_local_council_role(
                role="acceptor",
                model=self._local_council_acceptor_model,
                detection=detection,
                context_crop=context_crop,
                zoom_crop=zoom_crop,
                context_judge=context_judge,
            ),
            self._judge_detection_local_council_role(
                role="rejector",
                model=self._local_council_rejector_model,
                detection=detection,
                context_crop=context_crop,
                zoom_crop=zoom_crop,
                context_judge=context_judge,
            ),
        )
        return self._resolve_local_council_judges(
            detection=detection,
            acceptor_judge=acceptor_judge,
            rejector_judge=rejector_judge,
            wall_latency_ms=(time.perf_counter() - t0) * 1000,
        )

    async def _judge_detection_kimi_context_second_pass(
        self,
        *,
        detection: Dict[str, Any],
        context_crop: CropArtifact,
        zoom_crop: CropArtifact,
        context_judge: Optional[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        model = self._qwen_codex_second_pass_model
        if not model:
            return None
        second_pass_route = self._qwen_codex_second_pass_route(detection)
        prompt = self._qwen_codex_kimi_context_second_pass_prompt(
            detection=detection,
            context_judge=context_judge,
        )
        t0 = time.perf_counter()
        try:
            if self._qwen_codex_second_pass_backend == "codex":
                raw = await _codex_cli_call(
                    model=model,
                    user_text=prompt,
                    images=[context_crop.image, zoom_crop.image],
                    cwd=self._codex_workdir,
                    timeout_sec=self._codex_exec_timeout_sec,
                    local_provider=self._qwen_codex_second_pass_local_provider,
                    ignore_user_config=self._codex_ignore_user_config,
                )
            elif self._qwen_codex_second_pass_backend == "openrouter":
                raw = await _openrouter_call(
                    api_key=self._openrouter_api_key or "",
                    model=model,
                    system="Return exactly one valid JSON object. No markdown. No prose.",
                    user_text=prompt,
                    image_b64="",
                    image_b64s=[
                        _pil_to_b64(context_crop.image),
                        _pil_to_b64(zoom_crop.image),
                    ],
                    max_tokens=_int_env("PREMIUM_OPENROUTER_SECOND_PASS_MAX_TOKENS", 3000),
                    temperature=0.0,
                )
            else:
                raw = await _ollama_call(
                    base_url=self._ollama_base_url,
                    model=model,
                    system="Return exactly one valid JSON object. No markdown. No prose.",
                    user_text=prompt,
                    image_b64="",
                    image_b64s=[
                        _pil_to_b64(context_crop.image),
                        _pil_to_b64(zoom_crop.image),
                    ],
                    max_tokens=min(max(self._judge_max_tokens, 700), 1200),
                    temperature=0.1,
                    json_format=True,
                )
        except OpenRouterJobBudgetExceeded:
            raise
        except Exception as exc:
            if (
                self._qwen_codex_second_pass_backend == "openrouter"
                and openrouter_evaluation_enabled()
            ):
                if isinstance(exc, OpenRouterEvaluationTerminalError):
                    raise
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation second-pass call failed",
                    stage="second_pass",
                    model=model,
                    kind="api_or_contract_error",
                ) from exc
            logger.warning("Cloud context second pass failed for %s: %s", detection.get("class_name"), exc)
            return None

        parsed = _parse_json(raw)
        if parsed is None:
            if (
                self._qwen_codex_second_pass_backend == "openrouter"
                and openrouter_evaluation_enabled()
            ):
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation second pass returned unrecovered JSON",
                    stage="second_pass",
                    model=model,
                    kind="json_parse_failed",
                )
            logger.warning(
                "Cloud context second pass returned unparseable JSON for %s",
                detection.get("class_name"),
            )
            return None
        if self._qwen_codex_compact_prompt_enabled:
            parsed = self._unwrap_qwen_codex_compact_critic_response(parsed)

        family_bucket = family_bucket_for_class(str(detection.get("class_name", "")))
        family_card = self._knowledge_cards.get(family_bucket.value)
        judge = self._normalize_judge_response(
            parsed,
            detection,
            family_card,
            (time.perf_counter() - t0) * 1000,
            crop=context_crop,
        )
        judge.update(
            {
                "judge_visual_pass": "cloud_vlm_context_second_pass",
                "judge_role": "cloud_vlm",
                "judge_role_label": "cloud-vlm",
                "judge_stage": "second_pass",
                "judge_call_count": 1,
                "judge_provider": (
                    f"codex:{self._qwen_codex_second_pass_local_provider}"
                    if self._qwen_codex_second_pass_backend == "codex"
                    else self._qwen_codex_second_pass_backend
                ),
                "judge_model": model,
                "qwen_codex_second_pass_provider": "kimi",
                "qwen_codex_second_pass_role": "cloud_vlm",
                "qwen_codex_second_pass_label": "cloud-vlm",
                "qwen_codex_second_pass_model": model,
                "qwen_codex_second_pass_backend": self._qwen_codex_second_pass_backend,
                "qwen_codex_second_pass_policy": self._qwen_codex_kimi_second_pass_policy,
                "qwen_codex_second_pass_route": second_pass_route,
            }
        )
        return judge

    async def _judge_detection_kimi_disagreement_critic(
        self,
        *,
        detection: Dict[str, Any],
        context_crop: CropArtifact,
        zoom_crop: CropArtifact,
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        frame_edge_review: bool = False,
        agreement_review_mode: str = "",
    ) -> Optional[Dict[str, Any]]:
        if not self._qwen_codex_kimi_disagreement_critic_enabled:
            return None
        if not self._qwen_codex_kimi_disagreement_model:
            return None

        prompt = self._qwen_codex_compact_critic_prompt(
            detection=detection,
            context_judge=context_judge,
            zoom_judge=zoom_judge,
            multi_image=True,
            frame_edge_review=frame_edge_review,
            agreement_review_mode=agreement_review_mode,
        )
        if agreement_review_mode == "recall_reject_agreement":
            cloud_role = (
                "Cloud escalation critic: both Qwen primary passes rejected, but upstream "
                "proposal support says this candidate deserves one recall audit. Use the two "
                "attached production packets and the prior Qwen context/zoom notes. You are "
                "checking for overlooked physical damage, not replacing Qwen's primary role."
            )
        elif agreement_review_mode == "skeptical_confirm_agreement":
            cloud_role = (
                "Cloud escalation critic: both Qwen primary passes confirmed, but this candidate "
                "has printed-art risk. Use the two attached production packets and the prior "
                "Qwen context/zoom notes to check whether the apparent mark is only print."
            )
        else:
            cloud_role = (
                "Cloud escalation critic: use the two attached production packets and the prior "
                "Qwen context/zoom notes. You are resolving disagreement, not replacing Qwen's "
                "two primary passes."
            )
        prompt = (
            f"{cloud_role} Be especially careful about printed art, clean page edges, "
            "scan-frame/background, and enhancement noise.\n\n"
            f"{prompt}"
        )
        t0 = time.perf_counter()
        model = self._qwen_codex_kimi_disagreement_model
        async with _AsyncSemaphoreGroup([self._vlm_critic_semaphore()]):
            try:
                if self._qwen_codex_kimi_disagreement_backend == "openrouter":
                    raw = await _openrouter_call(
                        api_key=self._openrouter_api_key or "",
                        model=model,
                        system="Return exactly one valid JSON object. No markdown. No prose.",
                        user_text=prompt,
                        image_b64="",
                        image_b64s=[
                            _pil_to_b64(context_crop.image),
                            _pil_to_b64(zoom_crop.image),
                        ],
                        max_tokens=_int_env("PREMIUM_OPENROUTER_SKEPTIC_MAX_TOKENS", 1200),
                        temperature=0.0,
                    )
                elif self._qwen_codex_kimi_disagreement_backend == "codex":
                    raw = await _codex_cli_call(
                        model=model,
                        user_text=prompt,
                        images=[context_crop.image, zoom_crop.image],
                        cwd=self._codex_workdir,
                        timeout_sec=self._codex_exec_timeout_sec,
                        local_provider=self._qwen_codex_second_pass_local_provider,
                        ignore_user_config=self._codex_ignore_user_config,
                    )
                else:
                    raw = await _ollama_call(
                        base_url=self._ollama_base_url,
                        model=model,
                        system="Return exactly one valid JSON object. No markdown. No prose.",
                        user_text=prompt,
                        image_b64="",
                        image_b64s=[
                            _pil_to_b64(context_crop.image),
                            _pil_to_b64(zoom_crop.image),
                        ],
                        max_tokens=min(max(self._judge_max_tokens, 700), 1200),
                        temperature=0.1,
                        json_format=True,
                    )
            except OpenRouterJobBudgetExceeded:
                raise
            except Exception as exc:
                if (
                    self._qwen_codex_kimi_disagreement_backend == "openrouter"
                    and openrouter_evaluation_enabled()
                ):
                    if isinstance(exc, OpenRouterEvaluationTerminalError):
                        raise
                    raise OpenRouterEvaluationTerminalError(
                        "OpenRouter evaluation critic call failed",
                        stage="critic",
                        model=model,
                        kind="api_or_contract_error",
                    ) from exc
                logger.warning("Cloud disagreement critic failed for %s: %s", detection.get("class_name"), exc)
                return None

        parsed = _parse_json(raw)
        if parsed is None:
            if (
                self._qwen_codex_kimi_disagreement_backend == "openrouter"
                and openrouter_evaluation_enabled()
            ):
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation critic returned unrecovered JSON",
                    stage="critic",
                    model=model,
                    kind="json_parse_failed",
                )
            logger.warning(
                "Cloud disagreement critic returned unparseable JSON for %s",
                detection.get("class_name"),
            )
            return None
        if self._qwen_codex_compact_prompt_enabled:
            parsed = self._unwrap_qwen_codex_compact_critic_response(parsed)

        family_bucket = family_bucket_for_class(str(detection.get("class_name", "")))
        family_card = self._knowledge_cards.get(family_bucket.value)
        judge = self._normalize_judge_response(
            parsed,
            detection,
            family_card,
            (time.perf_counter() - t0) * 1000,
            crop=context_crop,
        )
        confirm_downgraded = False
        if (
            self._qwen_codex_kimi_confirm_mode == "review"
            and self._qwen_codex_verdict(judge) == "confirm"
        ):
            confirm_downgraded = True
            judge["verdict"] = "review_rebox_reclass"
            judge["confirmed"] = False
            judge["review_recommended"] = True
            review_reasons = judge.get("review_reasons")
            if not isinstance(review_reasons, list):
                review_reasons = []
            judge["review_reasons"] = [
                *review_reasons,
                "cloud_critic_confirm_requires_qwen_or_human_review",
                "kimi_cloud_critic_confirm_requires_qwen_or_human_review",
            ]
            existing_reason = str(judge.get("reason") or "").strip()
            judge["reason"] = (
                "Cloud critic saw possible physical damage; routed to review "
                "instead of auto-confirming from a non-primary visual judge. "
                f"{existing_reason}"
            ).strip()

        judge.update(
            {
                "judge_visual_pass": (
                    "cloud_critic_agreement_recall"
                    if agreement_review_mode == "recall_reject_agreement"
                    else "cloud_critic_agreement_skeptical"
                    if agreement_review_mode == "skeptical_confirm_agreement"
                    else "cloud_critic_disagreement"
                ),
                "judge_role": "cloud_critic",
                "judge_role_label": "cloud-critic",
                "judge_stage": "critic",
                "judge_call_count": 1,
                "judge_provider": "ollama_cloud",
                "judge_model": model,
                "qwen_codex_cloud_critic_used": True,
                "qwen_codex_cloud_critic_role": "cloud_critic",
                "qwen_codex_cloud_critic_label": "cloud-critic",
                "qwen_codex_cloud_critic_model": model,
                "qwen_codex_cloud_critic_provider": self._qwen_codex_kimi_disagreement_backend,
                "qwen_codex_cloud_critic_confirm_downgraded": confirm_downgraded,
            }
        )
        return judge

    def _qwen_codex_critic_prompt_note(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        multi_image: bool = False,
        frame_edge_review: bool = False,
        agreement_review_mode: str = "",
    ) -> str:
        class_name = str(detection.get("class_name") or "")
        edge_note = (
            "For staple_issue and tear_chip, do not accept zoom-only edge or staple "
            "damage unless this critic finds visible physical damage that survives "
            "the context cross-check."
            if class_name in QWEN_CODEX_EDGE_STRICT_CLASSES
            else "For corner_wear, crease_bend, and surface_wear, resolve the conflict skeptically but allow subtle physical damage when context supports it."
        )
        if frame_edge_review:
            edge_note += (
                " Frame-edge audit: this corner_wear target touches the scan image frame. "
                "Reject scan borders, photo background, normal page boundary, and generic "
                "outer-corner silhouette; confirm only if the cover itself shows localized "
                "paper fiber loss, blunting, abrasion, or material damage inside the target box. "
                "Use review_rebox_reclass if physical corner wear is visible on the nearby cover "
                "corner but the bbox is clipped into the scan frame or needs reboxing."
            )
        if agreement_review_mode == "recall_reject_agreement":
            edge_note += (
                " Agreement recall audit: context and zoom both rejected, but upstream proposal "
                "consensus says this candidate deserves a final physical-damage check. Confirm "
                "only with a specific crease/gloss break, exposed backing, torn fibers, irregular "
                "material loss, or tiny physical edge chipping/wear; otherwise reject."
            )
        elif agreement_review_mode == "skeptical_confirm_agreement":
            edge_note += (
                " Agreement skeptic audit: context and zoom both confirmed a surface_wear candidate "
                "near printed lettering/art. Reject typography, halftone texture, logo shapes, ink "
                "boundaries, and normal production art unless physical disruption sits on top of print."
            )
        role = (
            "agreement recall critic"
            if agreement_review_mode == "recall_reject_agreement"
            else "agreement skeptic critic"
            if agreement_review_mode == "skeptical_confirm_agreement"
            else "frame-edge critic"
            if frame_edge_review
            else "disagreement critic"
        )
        image_note = (
            f"Visual packet role: {role}. Image 1 is the context-first "
            "reviewer sheet. Image 2 is the zoom/enhanced reviewer sheet for the "
            "same candidate. Treat prior pass outputs as fallible hints, then "
            "return the final JSON verdict for the candidate.\n"
            if multi_image
            else f"Visual packet role: {role}. The image contains the "
            "context-first packet on the left and the zoom/enhanced packet on the "
            "right for the same candidate. Treat prior pass outputs as fallible "
            "hints, then return the final JSON verdict for the candidate.\n"
        )
        return (
            image_note +
            f"Context pass verdict={self._qwen_codex_verdict(context_judge)}; "
            f"evidence={self._judge_evidence(context_judge)}\n"
            f"Zoom pass verdict={self._qwen_codex_verdict(zoom_judge)}; "
            f"evidence={self._judge_evidence(zoom_judge)}\n"
            f"{edge_note}"
        )

    def _arbitrate_qwen_codex_judges(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
        reference_judge: Optional[Dict[str, Any]],
        image_width: int,
        image_height: int,
        visual_packet_ids: Dict[str, str],
    ) -> Dict[str, Any]:
        class_name = str(detection.get("class_name") or "")
        context_bucket = self._qwen_codex_verdict_bucket(context_judge)
        zoom_bucket = self._qwen_codex_verdict_bucket(zoom_judge)
        reference_bucket = self._qwen_codex_verdict_bucket(reference_judge)
        edge_required = class_name in QWEN_CODEX_EDGE_STRICT_CLASSES
        proposal_edge_met = (
            self._qwen_codex_proposal_edge_consensus_met(
                detection=detection,
                class_name=class_name,
                context_judge=context_judge,
                zoom_judge=zoom_judge,
                critic_judge=critic_judge,
            )
            if edge_required
            else False
        )
        agreement_review_mode = self._qwen_codex_agreement_review_mode(
            detection=detection,
            context_judge=context_judge,
            zoom_judge=zoom_judge,
            image_width=image_width,
            image_height=image_height,
            allow_hygiene_skip=self._qwen_codex_verdict_bucket(critic_judge) == "missing",
        )
        run_hygiene_flags = self._qwen_codex_reject_agreement_hygiene_flags(
            detection=detection,
            context_judge=context_judge,
            zoom_judge=zoom_judge,
            image_width=image_width,
            image_height=image_height,
        )
        cloud_critic_used = bool(
            isinstance(critic_judge, dict)
            and critic_judge.get("qwen_codex_cloud_critic_used")
        )
        cloud_critic_model = (
            str((critic_judge or {}).get("qwen_codex_cloud_critic_model") or "")
            if isinstance(critic_judge, dict)
            else ""
        )
        cloud_critic_provider = (
            str((critic_judge or {}).get("qwen_codex_cloud_critic_provider") or "")
            if isinstance(critic_judge, dict)
            else ""
        )
        cloud_critic_role = (
            str((critic_judge or {}).get("qwen_codex_cloud_critic_role") or "")
            if isinstance(critic_judge, dict)
            else ""
        )
        cloud_critic_label = (
            str((critic_judge or {}).get("qwen_codex_cloud_critic_label") or "")
            if isinstance(critic_judge, dict)
            else ""
        )
        cloud_critic_confirm_downgraded = bool(
            isinstance(critic_judge, dict)
            and critic_judge.get("qwen_codex_cloud_critic_confirm_downgraded")
        )
        edge_met = False

        if self._qwen_codex_corner_image_corner_guard_required(
            detection=detection,
            image_width=image_width,
            image_height=image_height,
        ):
            if (
                self._qwen_codex_corner_image_corner_review_required(
                    detection=detection,
                    image_width=image_width,
                    image_height=image_height,
                )
                and self._qwen_codex_verdict_bucket(critic_judge) == "physical"
            ):
                chosen = dict(critic_judge or {})
                chosen["verdict"] = "review_rebox_reclass"
                chosen["box_or_class_issue"] = (
                    chosen.get("box_or_class_issue")
                    or "corner_wear bbox is clipped against the scan image frame; rebox to the cover corner"
                )
                source = "corner_image_frame_rebox_critic"
                reason = (
                    "frame-clipped corner wear routed to rebox review after critic found "
                    "physical cover-corner damage adjacent to the clipped bbox"
                )
                edge_met = True
            else:
                chosen = critic_judge or zoom_judge or context_judge or {}
                source = "corner_image_frame_guard"
                reason = (
                    "corner wear rejected because the bbox is clipped against the scan image corner; "
                    "this geometry is unreliable for distinguishing cover damage from the photo/frame boundary"
                )
                chosen = self._force_qwen_codex_reject(chosen, reason)
                edge_met = False
        elif self._qwen_codex_surface_wear_title_band_guard_required(
            detection=detection,
            image_height=image_height,
        ):
            if self._qwen_codex_surface_wear_title_band_review_required(
                detection=detection,
                context_judge=context_judge,
                zoom_judge=zoom_judge,
                critic_judge=critic_judge,
                image_height=image_height,
            ):
                chosen = dict(critic_judge or zoom_judge or context_judge or {})
                chosen["verdict"] = "review_rebox_reclass"
                chosen["box_or_class_issue"] = (
                    chosen.get("box_or_class_issue")
                    or "top-band surface_wear has physical abrasion cues but remains printed-art sensitive"
                )
                source = "surface_title_band_review"
                reason = (
                    "surface wear top-band candidate routed to review because context and zoom "
                    "both saw concrete abrasion while the critic was uncertain rather than reject-only"
                )
            else:
                chosen = critic_judge or zoom_judge or context_judge or {}
                source = "surface_title_band_guard"
                reason = (
                    "surface wear rejected because the bbox is a tiny top-band/title-area mark "
                    "with insufficient non-VLM consensus for physical abrasion"
                )
                chosen = self._force_qwen_codex_reject(chosen, reason)
            edge_met = False
        elif self._qwen_codex_crease_top_label_guard_required(
            detection=detection,
            context_judge=context_judge,
            image_width=image_width,
            image_height=image_height,
        ):
            chosen = critic_judge or zoom_judge or context_judge or {}
            source = "crease_top_label_guard"
            reason = (
                "crease bend rejected because the bbox sits in a top/spine label or logo area "
                "that context identified as printed art rather than physical deformation"
            )
            chosen = self._force_qwen_codex_reject(chosen, reason)
            edge_met = False
        elif context_bucket == zoom_bucket:
            if (
                context_bucket == "physical"
                and self._qwen_codex_corner_frame_review_required(
                    detection=detection,
                    context_judge=context_judge,
                    zoom_judge=zoom_judge,
                    image_width=image_width,
                    image_height=image_height,
                )
            ):
                if self._qwen_codex_verdict_bucket(critic_judge) == "physical":
                    chosen = critic_judge or {}
                    source = "corner_frame_critic"
                    reason = "frame-touching corner wear accepted only after critic confirmed cover-local damage"
                    edge_met = True
                else:
                    chosen = critic_judge or zoom_judge or context_judge or {}
                    source = "corner_frame_guard"
                    reason = (
                        "corner wear rejected because the candidate touches the scan image frame "
                        "and the mandatory frame-edge critic did not confirm cover-local damage"
                    )
                    chosen = self._force_qwen_codex_reject(chosen, reason)
                    edge_met = False
            elif (
                context_bucket == "physical"
                and self._qwen_codex_crease_rebox_reclass_required(
                    detection=detection,
                    context_judge=context_judge,
                    zoom_judge=zoom_judge,
                )
            ):
                chosen = dict(
                    zoom_judge
                    if self._qwen_codex_verdict(zoom_judge) == "review_rebox_reclass"
                    else context_judge
                    if self._qwen_codex_verdict(context_judge) == "review_rebox_reclass"
                    else zoom_judge
                    or context_judge
                    or {}
                )
                chosen["verdict"] = "review_rebox_reclass"
                chosen["box_or_class_issue"] = (
                    chosen.get("box_or_class_issue")
                    or "physical damage appears present, but evidence does not support crease_bend as the class"
                )
                source = "crease_rebox_reclass_guard"
                reason = "crease bend routed to rebox/reclass review because physical evidence points to non-crease damage"
                edge_met = False
            elif agreement_review_mode == "recall_reject_agreement":
                if self._qwen_codex_agreement_recall_accept_allowed(
                    detection=detection,
                    class_name=class_name,
                    critic_judge=critic_judge,
                    image_width=image_width,
                    image_height=image_height,
                ):
                    chosen = critic_judge or {}
                    source = "agreement_recall_critic"
                    reason = "recall critic overturned context/zoom reject agreement using physical evidence and proposal consensus"
                    edge_met = edge_required
                else:
                    chosen = critic_judge or context_judge or zoom_judge or {}
                    source = "agreement_recall_critic"
                    reason = "recall critic did not find enough physical evidence to overturn context/zoom reject agreement"
                    chosen = self._force_qwen_codex_reject(chosen, reason)
                    edge_met = False
            elif agreement_review_mode == "skeptical_confirm_agreement":
                if self._qwen_codex_verdict_bucket(critic_judge) == "reject":
                    chosen = critic_judge or {}
                    source = "agreement_skeptical_critic"
                    reason = "skeptical agreement critic rejected printed-art surface-wear risk"
                    edge_met = False
                elif self._qwen_codex_verdict_bucket(critic_judge) == "physical":
                    chosen = critic_judge or {}
                    source = "agreement_skeptical_critic"
                    reason = "skeptical agreement critic confirmed physical surface wear despite printed-art risk"
                    edge_met = True
                else:
                    chosen = context_judge or zoom_judge or {}
                    source = "context_zoom_agreement"
                    reason = f"context and zoom agreed on {context_bucket}; skeptical critic unavailable"
                    edge_met = context_bucket == "physical"
            else:
                chosen = context_judge or zoom_judge or {}
                source = "context_zoom_agreement"
                reason = f"context and zoom agreed on {context_bucket}"
                edge_met = context_bucket == "physical"
        elif reference_bucket == "reject" and not (edge_required and proposal_edge_met):
            chosen = reference_judge or {}
            source = "reference_comparator"
            reason = "clean-reference comparator rejected the candidate during context/zoom disagreement"
            edge_met = False
        elif reference_bucket == "physical" and self._qwen_codex_reference_confirm_override_allowed(
            detection=detection,
            class_name=class_name,
            context_judge=context_judge,
            zoom_judge=zoom_judge,
            critic_judge=critic_judge,
            reference_judge=reference_judge,
            image_width=image_width,
            image_height=image_height,
        ):
            chosen = reference_judge or {}
            source = "reference_comparator"
            reason = "clean-reference comparator confirmed physical damage with local judge corroboration"
            edge_met = edge_required
        elif self._qwen_codex_critic_failure_review_required(
            context_judge=context_judge,
            zoom_judge=zoom_judge,
            critic_judge=critic_judge,
        ):
            chosen = self._qwen_codex_critic_failure_review_judge(
                detection=detection,
                context_judge=context_judge,
                zoom_judge=zoom_judge,
                critic_judge=critic_judge,
            )
            source = "critic_failure_review"
            reason = (
                "critic unavailable during context/zoom disagreement; routed to retry/escalation "
                "instead of treating either primary pass as final visual evidence"
            )
            edge_met = False
        elif edge_required:
            physical_votes = sum(
                1
                for judge in (context_judge, zoom_judge, critic_judge)
                if self._qwen_codex_verdict_bucket(judge) == "physical"
            )
            critic_edge_met = (
                physical_votes >= 2
                and self._qwen_codex_verdict_bucket(critic_judge) == "physical"
                and (context_bucket == "physical" or proposal_edge_met)
            )
            staple_zoom_rescue_met = self._qwen_codex_staple_zoom_structural_rescue_met(
                detection=detection,
                class_name=class_name,
                zoom_judge=zoom_judge,
                critic_judge=critic_judge,
                image_width=image_width,
            )
            tear_context_rescue_met = self._qwen_codex_tear_chip_context_material_rescue_met(
                detection=detection,
                class_name=class_name,
                context_judge=context_judge,
                zoom_judge=zoom_judge,
                critic_judge=critic_judge,
                image_width=image_width,
                image_height=image_height,
            )
            edge_met = (
                critic_edge_met
                or proposal_edge_met
                or staple_zoom_rescue_met
                or tear_context_rescue_met
            )
            if edge_met:
                chosen = (
                    (critic_judge if critic_edge_met else None)
                    or (context_judge if tear_context_rescue_met else None)
                    or zoom_judge
                    or critic_judge
                    or context_judge
                    or {}
                )
                source = "edge_consensus"
                if staple_zoom_rescue_met:
                    reason = (
                        "staple_issue accepted from staple-specific zoom structural evidence "
                        "at the spine/staple side plus upstream proposal consensus"
                    )
                elif tear_context_rescue_met:
                    reason = (
                        "tear_chip accepted from context material-loss evidence plus at least "
                        "three non-VLM proposal sources"
                    )
                elif proposal_edge_met:
                    reason = "edge class accepted after zoom/critic physical evidence plus upstream proposal consensus"
                else:
                    reason = "edge class accepted only after zoom/context plus critic physical consensus"
            elif self._qwen_codex_edge_consensus_review_rescue_required(
                detection=detection,
                class_name=class_name,
                zoom_judge=zoom_judge,
                critic_judge=critic_judge,
            ):
                chosen = self._qwen_codex_edge_consensus_review_rescue_judge(
                    detection=detection,
                    zoom_judge=zoom_judge,
                    critic_judge=critic_judge,
                )
                source = "edge_consensus_review_rescue"
                reason = (
                    "edge class routed to review because zoom found physical evidence "
                    "and the critic requested rebox/reclass instead of a hard reject"
                )
                edge_met = False
            else:
                chosen = critic_judge or context_judge or zoom_judge or {}
                source = "edge_consensus"
                reason = "edge class rejected because zoom-only or critic-disputed damage lacked consensus"
                chosen = self._force_qwen_codex_reject(chosen, reason)
        else:
            if self._qwen_codex_corner_context_micro_wear_met(
                detection=detection,
                context_judge=context_judge,
                zoom_judge=zoom_judge,
                critic_judge=critic_judge,
                image_width=image_width,
                image_height=image_height,
            ):
                chosen = context_judge or {}
                source = "corner_context_micro_wear"
                reason = (
                    "corner wear accepted because context found physical rounding/fray "
                    "on an interior cover corner rather than an image-frame border"
                )
            elif self._qwen_codex_corner_zoom_micro_wear_met(
                detection=detection,
                context_judge=context_judge,
                zoom_judge=zoom_judge,
                critic_judge=critic_judge,
                image_width=image_width,
                image_height=image_height,
            ):
                chosen = zoom_judge or {}
                source = "corner_zoom_micro_wear"
                reason = (
                    "corner wear accepted because zoom found subtle rounding/browning/fray "
                    "on a cover corner while image-frame guards stayed clear"
                )
            elif self._qwen_codex_crease_edge_zoom_recall_met(
                detection=detection,
                zoom_judge=zoom_judge,
                critic_judge=critic_judge,
                image_width=image_width,
                image_height=image_height,
            ):
                chosen = zoom_judge or {}
                source = "crease_edge_zoom_recall"
                reason = (
                    "crease bend accepted because zoom found physical paper deformation "
                    "on a lower/outer cover edge with upstream proposal consensus"
                )
            elif self._qwen_codex_surface_scratch_recall_met(
                detection=detection,
                context_judge=context_judge,
                zoom_judge=zoom_judge,
                critic_judge=critic_judge,
                image_width=image_width,
                image_height=image_height,
            ):
                chosen = (
                    context_judge
                    if self._qwen_codex_verdict_bucket(context_judge) == "physical"
                    else zoom_judge
                    or {}
                )
                source = "surface_scratch_recall"
                reason = (
                    "surface wear accepted because a primary pass found physical scratch/abrasion "
                    "cues with upstream proposal consensus despite a skeptical critic"
                )
            elif (
                class_name == "corner_wear"
                and self._qwen_codex_has_valid_bbox(detection)
                and self._qwen_codex_bbox_touches_image_frame(detection, image_width, image_height)
                and zoom_bucket != "physical"
            ):
                chosen = zoom_judge or critic_judge or context_judge or {}
                source = "corner_frame_guard"
                reason = (
                    "corner wear rejected because the candidate touches the scan image frame "
                    "and the zoom pass did not confirm physical damage"
                )
                chosen = self._force_qwen_codex_reject(chosen, reason)
            elif self._qwen_codex_verdict_bucket(critic_judge) != "missing":
                chosen = critic_judge or {}
                source = "skeptical_non_edge"
                reason = "disagreement critic resolved non-edge context/zoom conflict"
            else:
                chosen = self._first_qwen_codex_non_missing(context_judge, zoom_judge, critic_judge)
                source = "fallback_context"
                reason = "critic unavailable or unparseable; fell back to first parseable context/zoom pass"

        final = dict(chosen)
        final.update(
            {
                "qwen_codex_flow": QWEN_CODEX_FLOW_MODE,
                "qwen_codex_run_hygiene_flags": run_hygiene_flags,
                "qwen_codex_critic_failure_review": source == "critic_failure_review",
                "qwen_codex_cloud_critic_used": cloud_critic_used,
                "qwen_codex_cloud_critic_role": cloud_critic_role,
                "qwen_codex_cloud_critic_label": cloud_critic_label,
                "qwen_codex_cloud_critic_model": cloud_critic_model,
                "qwen_codex_cloud_critic_provider": cloud_critic_provider,
                "qwen_codex_cloud_critic_confirm_downgraded": cloud_critic_confirm_downgraded,
                "judge_visual_pass": "final",
                "final_judge_source": source,
                "arbitration_reason": reason,
                "edge_consensus_required": edge_required,
                "edge_consensus_met": edge_met,
                "context_verdict": self._qwen_codex_verdict(context_judge),
                "context_visual_evidence": self._judge_evidence(context_judge),
                "context_reason": self._judge_reason(context_judge),
                "zoom_verdict": self._qwen_codex_verdict(zoom_judge),
                "zoom_visual_evidence": self._judge_evidence(zoom_judge),
                "zoom_reason": self._judge_reason(zoom_judge),
                "critic_verdict": self._qwen_codex_verdict(critic_judge),
                "critic_visual_evidence": self._judge_evidence(critic_judge),
                "critic_reason": self._judge_reason(critic_judge),
                "critic_model": (
                    str((critic_judge or {}).get("judge_model") or "")
                    if isinstance(critic_judge, dict)
                    else ""
                ),
                "critic_provider": (
                    str((critic_judge or {}).get("judge_provider") or "")
                    if isinstance(critic_judge, dict)
                    else ""
                ),
                "reference_verdict": self._qwen_codex_verdict(reference_judge),
                "reference_visual_evidence": self._judge_evidence(reference_judge),
                "reference_reason": self._judge_reason(reference_judge),
                "reference_comparator_available": bool(reference_judge),
                "visual_packet_ids": visual_packet_ids,
            }
        )
        return final

    def _qwen_codex_corner_context_micro_wear_met(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
        image_width: int,
        image_height: int,
    ) -> bool:
        if str(detection.get("class_name") or "") != "corner_wear":
            return False
        if self._qwen_codex_verdict_bucket(context_judge) != "physical":
            return False
        if self._qwen_codex_verdict_bucket(zoom_judge) == "physical":
            return False
        if self._qwen_codex_verdict_bucket(critic_judge) == "physical":
            return False
        if self._qwen_codex_bbox_touches_image_frame(detection, image_width, image_height):
            return False
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(context_judge),
                self._judge_reason(context_judge),
            )
        )
        physical_terms = (
            "rounding",
            "rounded",
            "blunted",
            "fray",
            "fraying",
            "frayed",
            "paper fiber",
            "paper fibers",
            "fiber exposure",
            "edge softening",
            "corner wear",
            "physical damage",
        )
        return any(term in evidence_text for term in physical_terms)

    def _qwen_codex_corner_zoom_micro_wear_met(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
        image_width: int,
        image_height: int,
    ) -> bool:
        if str(detection.get("class_name") or "") != "corner_wear":
            return False
        if self._qwen_codex_verdict_bucket(zoom_judge) != "physical":
            return False
        if self._qwen_codex_verdict_bucket(critic_judge) == "physical":
            return False
        if self._qwen_codex_bbox_touches_image_frame(detection, image_width, image_height):
            return False
        if self._qwen_codex_non_vlm_consensus_count(detection) < 2:
            return False
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(zoom_judge),
                self._judge_reason(zoom_judge),
            )
        )
        physical_terms = (
            "rounding",
            "rounded",
            "blunted",
            "fray",
            "fraying",
            "frayed",
            "paper fiber",
            "paper fibers",
            "fiber exposure",
            "edge softening",
            "paper softening",
            "corner wear",
            "corner tip",
            "edge wear",
            "handling wear",
            "natural aging",
            "browning",
            "discoloration",
        )
        return any(term in evidence_text for term in physical_terms)

    def _qwen_codex_crease_edge_zoom_recall_met(
        self,
        *,
        detection: Dict[str, Any],
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
        image_width: int,
        image_height: int,
    ) -> bool:
        if str(detection.get("class_name") or "") != "crease_bend":
            return False
        if self._qwen_codex_verdict_bucket(zoom_judge) != "physical":
            return False
        if self._qwen_codex_verdict_bucket(critic_judge) != "reject":
            return False
        if self._qwen_codex_non_vlm_consensus_count(detection) < 2:
            return False
        try:
            x, y, w, h = [float(value) for value in list((detection.get("bbox") or [])[:4])]
            img_w = float(image_width)
            img_h = float(image_height)
        except (TypeError, ValueError):
            return False
        if img_w <= 0 or img_h <= 0 or w <= 0 or h <= 0:
            return False
        near_outer_side = x <= img_w * 0.16 or x + w >= img_w * 0.84
        near_bottom = y + h >= img_h * 0.86
        if not (near_bottom and near_outer_side):
            return False
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(zoom_judge),
                self._judge_reason(zoom_judge),
            )
        )
        deformation_terms = (
            "gloss break",
            "paper deformation",
            "deformation",
            "subtle fold",
            "fold",
            "crease",
            "edge curvature",
            "cover corner",
            "cover edge",
        )
        return any(term in evidence_text for term in deformation_terms)

    def _qwen_codex_surface_scratch_recall_met(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
        image_width: int,
        image_height: int,
    ) -> bool:
        if str(detection.get("class_name") or "") != "surface_wear":
            return False
        if self._qwen_codex_verdict_bucket(critic_judge) != "reject":
            return False
        if self._qwen_codex_non_vlm_consensus_count(detection) < 2:
            return False

        context_physical = self._qwen_codex_verdict_bucket(context_judge) == "physical"
        zoom_physical = self._qwen_codex_verdict_bucket(zoom_judge) == "physical"
        if not (context_physical or zoom_physical):
            return False
        if self._qwen_codex_surface_art_critic_veto(
            context_judge=context_judge,
            critic_judge=critic_judge,
        ):
            return False

        primary_judge = context_judge if context_physical else zoom_judge
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(primary_judge),
                self._judge_reason(primary_judge),
            )
        )
        scratch_terms = (
            "scratch",
            "scratches",
            "scratch/abrasion",
            "abrasion",
            "abrasions",
            "abrasion patterns",
            "visible abrasions",
            "white abrasion",
            "white abrasions",
            "cover surface",
            "cover's surface",
            "edge wear",
            "cover edge",
            "physical damage to cover edge",
            "thinned and irregular texture",
        )
        if not any(term in evidence_text for term in scratch_terms):
            return False

        if context_physical and self._qwen_codex_bbox_near_spine_side(detection, image_width):
            return True
        if zoom_physical and not self._qwen_codex_surface_wear_title_band_guard_required(
            detection=detection,
            image_height=image_height,
        ):
            return (
                "scratch" in evidence_text
                or "abrasion" in evidence_text
                or "abrasions" in evidence_text
                or "cover surface" in evidence_text
                or "cover's surface" in evidence_text
                or "white abrasion" in evidence_text
            )
        return False

    def _qwen_codex_surface_art_critic_veto(
        self,
        *,
        context_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
    ) -> bool:
        if self._qwen_codex_verdict_bucket(critic_judge) != "reject":
            return False
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(context_judge),
                self._judge_reason(context_judge),
                self._judge_evidence(critic_judge),
                self._judge_reason(critic_judge),
            )
        )
        print_art_terms = (
            "character's uniform",
            "characters uniform",
            "uniform",
            "costume",
            "printed artwork lines",
            "printed art lines",
            "art pattern",
        )
        critic_denial_terms = (
            "no physical abrasion",
            "no physical damage",
            "no physical wear",
            "no physical surface",
            "no texture break",
            "no material loss",
            "print artifact",
            "printed art",
            "printed artwork",
        )
        return any(term in evidence_text for term in print_art_terms) and any(
            term in evidence_text for term in critic_denial_terms
        )

    def _qwen_codex_crease_rebox_reclass_required(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
    ) -> bool:
        if str(detection.get("class_name") or "") != "crease_bend":
            return False
        if not (
            self._qwen_codex_verdict(context_judge) == "review_rebox_reclass"
            or self._qwen_codex_verdict(zoom_judge) == "review_rebox_reclass"
        ):
            return False
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(context_judge),
                self._judge_reason(context_judge),
                self._judge_evidence(zoom_judge),
                self._judge_reason(zoom_judge),
                str((context_judge or {}).get("box_or_class_issue") or ""),
                str((zoom_judge or {}).get("box_or_class_issue") or ""),
            )
        )
        non_crease_terms = (
            "surface damage",
            "surface wear",
            "edge wear",
            "corner wear",
            "physical edge wear",
            "no distinct crease",
            "no crease line",
            "not a crease",
            "not crease",
            "class should be",
            "corrected_class",
        )
        return any(term in evidence_text for term in non_crease_terms)

    def _qwen_codex_bbox_touches_image_frame(
        self,
        detection: Dict[str, Any],
        image_width: int,
        image_height: int,
    ) -> bool:
        try:
            raw_bbox = list((detection.get("bbox") or [])[:4])
            if len(raw_bbox) != 4:
                return True
            x, y, w, h = [float(value) for value in raw_bbox]
            img_w = float(image_width)
            img_h = float(image_height)
        except (TypeError, ValueError):
            return True
        if img_w <= 0 or img_h <= 0:
            return True
        margin = max(2.0, min(img_w, img_h) * 0.003)
        return x <= margin or y <= margin or x + w >= img_w - margin or y + h >= img_h - margin

    def _qwen_codex_has_valid_bbox(self, detection: Dict[str, Any]) -> bool:
        try:
            raw_bbox = list((detection.get("bbox") or [])[:4])
            if len(raw_bbox) != 4:
                return False
            _x, _y, w, h = [float(value) for value in raw_bbox]
        except (TypeError, ValueError):
            return False
        return w > 0 and h > 0

    def _qwen_codex_bbox_touches_image_corner(
        self,
        detection: Dict[str, Any],
        image_width: int,
        image_height: int,
    ) -> bool:
        try:
            raw_bbox = list((detection.get("bbox") or [])[:4])
            if len(raw_bbox) != 4:
                return False
            x, y, w, h = [float(value) for value in raw_bbox]
            img_w = float(image_width)
            img_h = float(image_height)
        except (TypeError, ValueError):
            return False
        if img_w <= 0 or img_h <= 0 or w <= 0 or h <= 0:
            return False
        margin = max(2.0, min(img_w, img_h) * 0.003)
        touches_left = x <= margin
        touches_top = y <= margin
        touches_right = x + w >= img_w - margin
        touches_bottom = y + h >= img_h - margin
        return (
            (touches_left and touches_top)
            or (touches_left and touches_bottom)
            or (touches_right and touches_top)
            or (touches_right and touches_bottom)
        )

    def _qwen_codex_corner_image_corner_guard_required(
        self,
        *,
        detection: Dict[str, Any],
        image_width: int,
        image_height: int,
    ) -> bool:
        return (
            str(detection.get("class_name") or "") == "corner_wear"
            and self._qwen_codex_has_valid_bbox(detection)
            and self._qwen_codex_bbox_touches_image_corner(detection, image_width, image_height)
        )

    def _qwen_codex_corner_image_corner_review_required(
        self,
        *,
        detection: Dict[str, Any],
        image_width: int,
        image_height: int,
    ) -> bool:
        if not self._qwen_codex_corner_image_corner_guard_required(
            detection=detection,
            image_width=image_width,
            image_height=image_height,
        ):
            return False
        sources = {str(source).lower() for source in (detection.get("consensus_sources") or [])}
        if "human_added" not in sources:
            return False
        return self._qwen_codex_non_vlm_consensus_count(detection) >= 2

    def _qwen_codex_corner_frame_review_required(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        image_width: int,
        image_height: int,
    ) -> bool:
        if str(detection.get("class_name") or "") != "corner_wear":
            return False
        if not self._qwen_codex_has_valid_bbox(detection):
            return False
        if not self._qwen_codex_bbox_touches_image_frame(detection, image_width, image_height):
            return False
        if self._qwen_codex_bbox_touches_image_corner(detection, image_width, image_height):
            return False
        return (
            self._qwen_codex_verdict_bucket(context_judge) == "physical"
            or self._qwen_codex_verdict_bucket(zoom_judge) == "physical"
        )

    def _qwen_codex_agreement_review_mode(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        image_width: int,
        image_height: int,
        allow_hygiene_skip: bool = True,
    ) -> str:
        class_name = str(detection.get("class_name") or "")
        context_bucket = self._qwen_codex_verdict_bucket(context_judge)
        zoom_bucket = self._qwen_codex_verdict_bucket(zoom_judge)
        if context_bucket != zoom_bucket:
            return ""
        if context_bucket == "reject":
            if (
                class_name == "crease_bend"
                and self._qwen_codex_non_vlm_consensus_count(detection) >= 2
                and (
                    self._qwen_codex_tall_crease_candidate(detection, image_height)
                    or self._qwen_codex_lower_outer_crease_candidate(
                        detection=detection,
                        image_width=image_width,
                        image_height=image_height,
                    )
                    or self._qwen_codex_text_area_crease_candidate(
                        detection=detection,
                        context_judge=context_judge,
                        zoom_judge=zoom_judge,
                    )
                )
            ):
                return "recall_reject_agreement"
            if (
                class_name == "surface_wear"
                and self._qwen_codex_surface_wear_recall_candidate(
                    detection=detection,
                    context_judge=context_judge,
                    zoom_judge=zoom_judge,
                    image_height=image_height,
                )
            ):
                return "recall_reject_agreement"
            if (
                class_name == "tear_chip"
                and self._qwen_codex_tear_chip_edge_recall_candidate(
                    detection=detection,
                    image_width=image_width,
                    image_height=image_height,
                )
            ):
                return "recall_reject_agreement"
            if allow_hygiene_skip and self._qwen_codex_reject_agreement_hygiene_flags(
                detection=detection,
                context_judge=context_judge,
                zoom_judge=zoom_judge,
                image_width=image_width,
                image_height=image_height,
            ):
                return ""
        if context_bucket == "physical":
            if (
                class_name == "surface_wear"
                and self._qwen_codex_surface_wear_confirm_print_risk(
                    context_judge=context_judge,
                    zoom_judge=zoom_judge,
                )
            ):
                return "skeptical_confirm_agreement"
            if (
                class_name == "staple_issue"
                and self._qwen_codex_staple_confirm_anchor_risk(
                    detection=detection,
                    context_judge=context_judge,
                    zoom_judge=zoom_judge,
                    image_width=image_width,
                )
            ):
                return "skeptical_confirm_agreement"
            if (
                class_name == "crease_bend"
                and self._qwen_codex_crease_confirm_class_ambiguity_risk(
                    detection=detection,
                    context_judge=context_judge,
                    zoom_judge=zoom_judge,
                    image_width=image_width,
                    image_height=image_height,
                )
            ):
                return "skeptical_confirm_agreement"
        return ""

    def _qwen_codex_reject_agreement_hygiene_flags(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        image_width: int,
        image_height: int,
    ) -> List[str]:
        if (
            self._qwen_codex_verdict_bucket(context_judge) != "reject"
            or self._qwen_codex_verdict_bucket(zoom_judge) != "reject"
        ):
            return []
        class_name = str(detection.get("class_name") or "")
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(context_judge),
                self._judge_reason(context_judge),
                self._judge_evidence(zoom_judge),
                self._judge_reason(zoom_judge),
            )
        )
        flags: List[str] = []
        if class_name == "corner_wear":
            frame_terms = (
                "scan background",
                "scan border",
                "image frame",
                "photo/frame",
                "off-cover",
                "outside comic cover",
                "white space",
                "page boundary",
                "clean page edge",
            )
            if (
                self._qwen_codex_has_valid_bbox(detection)
                and self._qwen_codex_bbox_touches_image_frame(detection, image_width, image_height)
            ) or any(term in evidence_text for term in frame_terms):
                flags.append("off_cover_or_scan_frame")
        elif class_name == "crease_bend":
            text_terms = (
                "typography",
                "lettering",
                "printed text",
                "printed letter",
                "title text",
                "logo",
                "printed art",
                "artwork",
                "letter ",
            )
            if any(term in evidence_text for term in text_terms):
                flags.append("printed_typography_collision")
        elif class_name == "surface_wear":
            texture_terms = (
                "printed art",
                "artwork",
                "decorative",
                "border pattern",
                "halftone",
                "gradient",
                "background texture",
                "print texture",
                "printed texture",
                "lettering",
                "title",
                "text",
            )
            if any(term in evidence_text for term in texture_terms):
                flags.append("printed_art_texture_collision")
        elif class_name == "tear_chip":
            edge_terms = (
                "clean page edge",
                "normal page edge",
                "natural gutter",
                "page boundary",
                "panel boundary",
                "no torn fibers",
                "no exposed backing",
                "no material loss",
                "normal comic cover edge",
            )
            if any(term in evidence_text for term in edge_terms):
                flags.append("clean_edge_or_page_boundary")

        if "printed art" in evidence_text and "printed_art_collision" not in flags:
            flags.append("printed_art_collision")
        return flags

    def _qwen_codex_surface_wear_title_band_guard_required(
        self,
        *,
        detection: Dict[str, Any],
        image_height: int,
    ) -> bool:
        if str(detection.get("class_name") or "") != "surface_wear":
            return False
        try:
            _x, y, _w, h = [float(value) for value in list((detection.get("bbox") or [])[:4])]
            img_h = float(image_height)
        except (TypeError, ValueError):
            return False
        if img_h <= 0:
            return False
        if y > img_h * 0.15 or h > img_h * 0.08:
            return False
        return self._qwen_codex_non_vlm_consensus_count(detection) <= 2

    def _qwen_codex_surface_wear_title_band_review_required(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
        image_height: int,
    ) -> bool:
        if not self._qwen_codex_surface_wear_title_band_guard_required(
            detection=detection,
            image_height=image_height,
        ):
            return False
        if self._qwen_codex_verdict_bucket(context_judge) != "physical":
            return False
        if self._qwen_codex_verdict_bucket(zoom_judge) != "physical":
            return False
        if self._qwen_codex_verdict(critic_judge) != "review_rebox_reclass":
            return False
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(context_judge),
                self._judge_reason(context_judge),
                self._judge_evidence(zoom_judge),
                self._judge_reason(zoom_judge),
                self._judge_evidence(critic_judge),
                self._judge_reason(critic_judge),
            )
        )
        physical_terms = (
            "abrasion",
            "scuff",
            "scratch",
            "gloss break",
            "gloss loss",
            "ink loss",
            "broken ink",
            "surface disruption",
            "texture disruption",
            "physical texture",
            "white speck",
            "non-printed",
            "non-repeating",
            "dull patch",
        )
        return any(term in evidence_text for term in physical_terms)

    def _qwen_codex_text_area_crease_candidate(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
    ) -> bool:
        if str(detection.get("class_name") or "") != "crease_bend":
            return False
        if self._qwen_codex_non_vlm_consensus_count(detection) < 2:
            return False
        try:
            _x, _y, w, h = [float(value) for value in list((detection.get("bbox") or [])[:4])]
        except (TypeError, ValueError):
            return False
        if w < 80.0 or h < 16.0 or w / max(h, 1.0) < 2.0:
            return False
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(context_judge),
                self._judge_reason(context_judge),
                self._judge_evidence(zoom_judge),
                self._judge_reason(zoom_judge),
            )
        )
        text_terms = (
            "typography",
            "lettering",
            "printed text",
            "text",
            "promotional",
            "price",
            "value",
            "title",
        )
        return any(term in evidence_text for term in text_terms)

    def _qwen_codex_surface_wear_recall_candidate(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        image_height: int,
    ) -> bool:
        if str(detection.get("class_name") or "") != "surface_wear":
            return False
        if self._qwen_codex_non_vlm_consensus_count(detection) < 2:
            return False
        if self._qwen_codex_surface_wear_title_band_guard_required(
            detection=detection,
            image_height=image_height,
        ):
            return False
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(context_judge),
                self._judge_reason(context_judge),
                self._judge_evidence(zoom_judge),
                self._judge_reason(zoom_judge),
            )
        )
        risk_terms = (
            "printed",
            "art",
            "artwork",
            "decorative",
            "border",
            "pattern",
            "texture",
            "title",
            "lettering",
            "text",
            "shading",
        )
        return any(term in evidence_text for term in risk_terms)

    def _qwen_codex_surface_wear_confirm_print_risk(
        self,
        *,
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
    ) -> bool:
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(context_judge),
                self._judge_reason(context_judge),
                self._judge_evidence(zoom_judge),
                self._judge_reason(zoom_judge),
            )
        )
        print_risk_terms = (
            "printed",
            "artwork",
            "character",
            "costume",
            "uniform",
            "speed line",
            "speed lines",
            "linework",
            "design contour",
            "printed line",
            "printed lines",
            "halftone",
            "texture",
            "title",
            "lettering",
            "logo",
        )
        return any(term in evidence_text for term in print_risk_terms)

    def _qwen_codex_staple_confirm_anchor_risk(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        image_width: int,
    ) -> bool:
        if not self._qwen_codex_bbox_near_spine_side(detection, image_width):
            return True
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(context_judge),
                self._judge_reason(context_judge),
                self._judge_evidence(zoom_judge),
                self._judge_reason(zoom_judge),
            )
        )
        staple_side_damage_terms = (
            "staple prong",
            "staple hole",
            "staple stress",
            "staple pull",
            "pulled staple",
            "staple-zone tear",
            "staple zone tear",
            "torn fiber",
            "torn fibers",
            "paper separation",
            "cover separation",
            "material separation",
            "exposed paper layer",
            "exposed paper layers",
            "radiating stress",
            "spine tear",
            "spine split",
            "rust staining",
        )
        return not any(term in evidence_text for term in staple_side_damage_terms)

    def _qwen_codex_crease_confirm_class_ambiguity_risk(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        image_width: int,
        image_height: int,
    ) -> bool:
        try:
            x, y, w, h = [float(value) for value in list((detection.get("bbox") or [])[:4])]
            img_w = float(image_width)
            img_h = float(image_height)
        except (TypeError, ValueError):
            return False
        if img_w <= 0 or img_h <= 0 or w <= 0 or h <= 0:
            return False
        near_edge = (
            x <= img_w * 0.16
            or x + w >= img_w * 0.84
            or y <= img_h * 0.12
            or y + h >= img_h * 0.88
        )
        if not near_edge:
            return False
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(context_judge),
                self._judge_reason(context_judge),
                self._judge_evidence(zoom_judge),
                self._judge_reason(zoom_judge),
            )
        )
        ambiguity_terms = (
            "corner",
            "edge",
            "spine",
            "chip",
            "chipping",
            "surface wear",
            "paper rounding",
            "writing",
            "marking",
            "paper fiber",
            "paper fibers",
            "fray",
            "fraying",
        )
        return any(term in evidence_text for term in ambiguity_terms)

    def _qwen_codex_tear_chip_edge_recall_candidate(
        self,
        *,
        detection: Dict[str, Any],
        image_width: int,
        image_height: int,
    ) -> bool:
        if str(detection.get("class_name") or "") != "tear_chip":
            return False
        if self._qwen_codex_non_vlm_consensus_count(detection) < 3:
            return False
        try:
            x, y, w, h = [float(value) for value in list((detection.get("bbox") or [])[:4])]
            img_w = float(image_width)
            img_h = float(image_height)
        except (TypeError, ValueError):
            return False
        if img_w <= 0 or img_h <= 0 or w <= 0 or h <= 0:
            return False

        edge_margin_x = max(18.0, img_w * 0.06)
        edge_margin_y = max(18.0, img_h * 0.06)
        near_left = x <= edge_margin_x
        near_right = x + w >= img_w - edge_margin_x
        near_top = y <= edge_margin_y
        near_bottom = y + h >= img_h - edge_margin_y
        if not (near_left or near_right or near_top or near_bottom):
            return False

        # Edge chips are usually small strips or compact notches. Broad interior
        # regions that merely touch an edge should rely on the stricter edge
        # consensus paths instead.
        return h <= img_h * 0.12 and w <= img_w * 0.35

    def _qwen_codex_crease_top_label_guard_required(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        image_width: int,
        image_height: int,
    ) -> bool:
        if str(detection.get("class_name") or "") != "crease_bend":
            return False
        if self._qwen_codex_verdict_bucket(context_judge) != "reject":
            return False
        try:
            x, y, w, h = [float(value) for value in list((detection.get("bbox") or [])[:4])]
            img_w = float(image_width)
            img_h = float(image_height)
        except (TypeError, ValueError):
            return False
        if img_w <= 0 or img_h <= 0 or w <= 0 or h <= 0:
            return False
        near_spine = x <= max(24.0, img_w * 0.18)
        top_label_band = y <= img_h * 0.16 and h <= img_h * 0.16
        if not (near_spine and top_label_band):
            return False
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(context_judge),
                self._judge_reason(context_judge),
            )
        )
        print_terms = (
            "printed",
            "logo",
            "label",
            "text",
            "typography",
            "lettering",
            "marvel",
            "price",
            "title",
            "artwork",
            "art ",
        )
        return any(term in evidence_text for term in print_terms)

    def _qwen_codex_tall_crease_candidate(
        self,
        detection: Dict[str, Any],
        image_height: int,
    ) -> bool:
        try:
            _x, _y, w, h = [float(value) for value in list((detection.get("bbox") or [])[:4])]
            img_h = float(image_height)
        except (TypeError, ValueError):
            return False
        if w <= 0 or h <= 0 or img_h <= 0:
            return False
        return h / w >= 1.5 and h >= max(120.0, img_h * 0.22)

    def _qwen_codex_lower_outer_crease_candidate(
        self,
        *,
        detection: Dict[str, Any],
        image_width: int,
        image_height: int,
    ) -> bool:
        if str(detection.get("class_name") or "") != "crease_bend":
            return False
        try:
            x, y, w, h = [float(value) for value in list((detection.get("bbox") or [])[:4])]
            img_w = float(image_width)
            img_h = float(image_height)
        except (TypeError, ValueError):
            return False
        if img_w <= 0 or img_h <= 0 or w <= 0 or h <= 0:
            return False
        near_outer_side = x <= img_w * 0.18 or x + w >= img_w * 0.82
        near_bottom = y + h >= img_h * 0.86
        compact = w <= img_w * 0.16 and h <= img_h * 0.16
        return near_outer_side and near_bottom and compact

    def _qwen_codex_surface_wear_print_risk(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        image_height: int,
    ) -> bool:
        try:
            _x, y, _w, _h = [float(value) for value in list((detection.get("bbox") or [])[:4])]
            img_h = float(image_height)
        except (TypeError, ValueError):
            return False
        if img_h <= 0 or y > img_h * 0.15:
            return False
        if _h > 0 and _h <= img_h * 0.08:
            return True
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(context_judge),
                self._judge_reason(context_judge),
                self._judge_evidence(zoom_judge),
                self._judge_reason(zoom_judge),
            )
        )
        risk_terms = (
            "lettering",
            "title",
            "typography",
            "logo",
            "letter ",
            "printed letter",
        )
        return any(term in evidence_text for term in risk_terms)

    def _qwen_codex_agreement_recall_accept_allowed(
        self,
        *,
        detection: Dict[str, Any],
        class_name: str,
        critic_judge: Optional[Dict[str, Any]],
        image_width: int,
        image_height: int,
    ) -> bool:
        if self._qwen_codex_verdict_bucket(critic_judge) != "physical":
            return False
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(critic_judge),
                self._judge_reason(critic_judge),
            )
        )
        if class_name == "tear_chip":
            non_vlm_consensus = self._qwen_codex_non_vlm_consensus_count(detection)
            if non_vlm_consensus < 2:
                return False
            material_terms = (
                "exposed white backing",
                "white backing",
                "paper loss",
                "missing material",
                "small missing",
                "minor missing",
                "torn fiber",
                "torn fibers",
                "frayed edge",
                "frayed paper edge",
                "worn edge",
                "worn paper edge",
                "paper edge wear",
                "edge wear",
                "slight wear",
                "slight edge wear",
                "chipping",
                "slight chipping",
                "edge chipping",
                "paper edge chipping",
                "small chip",
                "tiny chip",
                "irregular torn edge",
                "irregular paper edge",
                "irregular material loss",
                "physical tear",
                "edge chip",
                "edge nick",
                "small nick",
                "tiny nick",
                "minor nick",
            )
            return any(term in evidence_text for term in material_terms)
        if class_name == "crease_bend":
            if self._qwen_codex_non_vlm_consensus_count(detection) < 2:
                return False
            crease_terms = (
                "crease",
                "fold",
                "gloss break",
                "paper deformation",
                "deformation",
                "physical line",
                "vertical line",
            )
            if any(term in evidence_text for term in crease_terms):
                return True
            if self._qwen_codex_lower_outer_crease_candidate(
                detection=detection,
                image_width=image_width,
                image_height=image_height,
            ):
                adjacent_physical_terms = (
                    "corner rub",
                    "corner wear",
                    "edge wear",
                    "physical wear",
                    "paper edge",
                    "rounded",
                    "darkened",
                    "frayed",
                    "fray",
                    "chipping",
                    "chip",
                    "worn",
                    "paper fiber",
                    "paper fibers",
                )
                return any(term in evidence_text for term in adjacent_physical_terms)
            return False
        if class_name == "surface_wear":
            if self._qwen_codex_non_vlm_consensus_count(detection) < 2:
                return False
            wear_terms = (
                "abrasion",
                "surface abrasion",
                "scuff",
                "scuffed",
                "scuffing",
                "rubbed ink",
                "ink loss",
                "color loss",
                "gloss loss",
                "dull patch",
                "worn patch",
                "surface wear",
                "scratch",
                "scratches",
                "white abrasion",
                "white abrasions",
                "physical surface disruption",
                "surface disruption",
            )
            return any(term in evidence_text for term in wear_terms)
        return False

    def _qwen_codex_reference_confirm_override_allowed(
        self,
        *,
        detection: Dict[str, Any],
        class_name: str,
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
        reference_judge: Optional[Dict[str, Any]],
        image_width: int,
        image_height: int,
    ) -> bool:
        if self._qwen_codex_verdict_bucket(reference_judge) != "physical":
            return False
        if detection.get("clean_reference_comparator_available") is False:
            return False
        if self._qwen_codex_bbox_touches_image_frame(detection, image_width, image_height):
            return False

        zoom_physical = self._qwen_codex_verdict_bucket(zoom_judge) == "physical"
        critic_physical = self._qwen_codex_verdict_bucket(critic_judge) == "physical"
        if not (zoom_physical or critic_physical):
            return False
        if class_name in QWEN_CODEX_EDGE_STRICT_CLASSES and not zoom_physical:
            return False

        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(reference_judge),
                self._judge_reason(reference_judge),
                self._judge_evidence(zoom_judge),
                self._judge_reason(zoom_judge),
                self._judge_evidence(critic_judge),
                self._judge_reason(critic_judge),
            )
        )
        physical_terms = (
            "material loss",
            "missing material",
            "paper loss",
            "fray",
            "fraying",
            "frayed",
            "torn fiber",
            "torn fibers",
            "paper fiber",
            "paper fibers",
            "fiber exposure",
            "exposed white backing",
            "white backing",
            "edge nick",
            "edge chip",
            "physical tear",
            "tear edge",
            "tear edges",
            "staple pull",
            "pulled staple",
            "staple stress",
            "rust staining",
            "abrasion",
            "surface abrasion",
            "scuff",
            "scuffing",
            "crease",
            "fold",
            "stain",
            "soiling",
            "rounding",
            "rounded",
            "blunted",
        )
        return any(term in evidence_text for term in physical_terms)

    def _qwen_codex_proposal_edge_consensus_met(
        self,
        *,
        detection: Dict[str, Any],
        class_name: str,
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
    ) -> bool:
        if self._qwen_codex_verdict_bucket(zoom_judge) != "physical":
            return False
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(zoom_judge),
                self._judge_reason(zoom_judge),
                self._judge_evidence(critic_judge),
                self._judge_reason(critic_judge),
            )
        )
        if class_name == "tear_chip":
            non_vlm_consensus = self._qwen_codex_non_vlm_consensus_count(detection)
            if non_vlm_consensus < 2:
                return False
            material_terms = (
                "exposed white backing",
                "white backing",
                "paper loss",
                "missing material",
                "torn fiber",
                "torn fibers",
                "fiber separation",
                "irregular paper loss",
                "physical tear",
                "edge nick",
            )
            if non_vlm_consensus >= 3:
                return any(term in evidence_text for term in material_terms)
            if self._qwen_codex_verdict_bucket(critic_judge) != "physical":
                return False
            has_backing = "white backing" in evidence_text or "exposed backing" in evidence_text
            has_fibers = "torn fiber" in evidence_text or "torn fibers" in evidence_text
            return has_backing and has_fibers

        if class_name == "staple_issue":
            if self._qwen_codex_verdict_bucket(critic_judge) != "physical":
                return False
            if self._qwen_codex_non_vlm_consensus_count(detection) < 2:
                return False
            if self._qwen_codex_verdict_bucket(context_judge) == "reject":
                actual_anchor_terms = (
                    "visible staple prong",
                    "exposed staple prong",
                    "actual staple",
                    "around staple prong",
                    "staple hole",
                    "staple holes",
                    "pulled staple",
                    "staple pull",
                    "rust staining",
                    "rusted staple",
                    "staple-zone tear",
                    "staple zone tear",
                )
                hypothetical_terms = (
                    "would attach",
                    "would be",
                    "where staple",
                    "where the staple",
                )
                if any(term in evidence_text for term in hypothetical_terms) and not any(
                    term in evidence_text for term in actual_anchor_terms
                ):
                    return False
            staple_terms = (
                "staple prong",
                "prong protrusion",
                "staple location",
                "staple site",
                "staple stress",
                "staple pull",
                "pulled staple",
                "cover separation",
                "material separation",
                "paper separation",
                "tear and separation",
                "staple-zone tear",
                "staple zone tear",
                "paper tear",
                "visible tear",
                "tear edges",
                "exposed paper fiber",
                "exposed paper fibers",
                "paper fiber",
                "paper fibers",
                "fiber exposure",
                "edge split",
                "rust staining",
                "spine tear",
                "spine split",
            )
            return any(term in evidence_text for term in staple_terms)

        return False

    def _qwen_codex_staple_zoom_structural_rescue_met(
        self,
        *,
        detection: Dict[str, Any],
        class_name: str,
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
        image_width: int,
    ) -> bool:
        if class_name != "staple_issue":
            return False
        if self._qwen_codex_verdict_bucket(zoom_judge) != "physical":
            return False
        if self._qwen_codex_verdict_bucket(critic_judge) == "physical":
            return False
        if self._qwen_codex_non_vlm_consensus_count(detection) < 2:
            return False
        if not self._qwen_codex_bbox_near_spine_side(detection, image_width):
            return False
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(zoom_judge),
                self._judge_reason(zoom_judge),
            )
        )
        staple_terms = (
            "staple prong",
            "prong protrusion",
            "staple location",
            "staple site",
            "staple stress",
            "staple pull",
            "pulled staple",
            "cover separation",
            "material separation",
            "paper separation",
            "exposed paper layer",
            "exposed paper layers",
            "paper layer",
            "paper layers",
            "material loss",
            "tear and separation",
            "staple-zone tear",
            "staple zone tear",
            "paper tear",
            "visible tear",
            "tear edges",
            "torn fiber",
            "torn fibers",
            "exposed paper fiber",
            "exposed paper fibers",
            "paper fiber",
            "paper fibers",
            "fiber exposure",
            "edge split",
            "rust staining",
            "spine tear",
            "spine split",
        )
        return any(term in evidence_text for term in staple_terms)

    def _qwen_codex_tear_chip_context_material_rescue_met(
        self,
        *,
        detection: Dict[str, Any],
        class_name: str,
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
        image_width: int,
        image_height: int,
    ) -> bool:
        if class_name != "tear_chip":
            return False
        if self._qwen_codex_verdict_bucket(context_judge) != "physical":
            return False
        if self._qwen_codex_verdict_bucket(zoom_judge) == "physical":
            return False
        if self._qwen_codex_verdict_bucket(critic_judge) == "physical":
            return False
        non_vlm_consensus = self._qwen_codex_non_vlm_consensus_count(detection)
        if non_vlm_consensus < 2:
            return False
        if self._qwen_codex_bbox_touches_image_frame(detection, image_width, image_height):
            return False
        evidence_text = " ".join(
            str(value or "").lower()
            for value in (
                self._judge_evidence(context_judge),
                self._judge_reason(context_judge),
            )
        )
        material_terms = (
            "exposed white backing",
            "white backing",
            "paper loss",
            "missing material",
            "material loss",
            "torn fiber",
            "torn fibers",
            "fiber separation",
            "irregular paper loss",
            "irregular material loss",
            "physical tear",
            "edge chip",
            "edge nick",
            "layer break",
                "cover paper",
            )
        if non_vlm_consensus >= 3:
            return any(term in evidence_text for term in material_terms)

        try:
            x, y, w, h = [float(value) for value in list((detection.get("bbox") or [])[:4])]
            img_w = float(image_width)
            img_h = float(image_height)
        except (TypeError, ValueError):
            return False
        if img_w <= 0 or img_h <= 0 or w <= 0 or h <= 0:
            return False
        edge_margin_x = max(18.0, img_w * 0.06)
        edge_margin_y = max(18.0, img_h * 0.06)
        compact_edge_candidate = (
            (x <= edge_margin_x or x + w >= img_w - edge_margin_x or y <= edge_margin_y or y + h >= img_h - edge_margin_y)
            and h <= img_h * 0.12
            and w <= img_w * 0.35
        )
        if not compact_edge_candidate:
            return False
        has_backing = "white backing" in evidence_text or "exposed backing" in evidence_text
        has_fibers = "torn fiber" in evidence_text or "torn fibers" in evidence_text
        return has_backing and has_fibers

    def _qwen_codex_edge_consensus_review_rescue_required(
        self,
        *,
        detection: Dict[str, Any],
        class_name: str,
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
    ) -> bool:
        if not self._qwen_codex_edge_consensus_review_rescue_enabled:
            return False
        if class_name not in QWEN_CODEX_EDGE_CONSENSUS_REVIEW_RESCUE_CLASSES:
            return False
        if self._qwen_codex_verdict_bucket(zoom_judge) != "physical":
            return False
        if self._qwen_codex_verdict(critic_judge) != "review_rebox_reclass":
            return False
        if str(detection.get("class_name") or "") != class_name:
            return False
        return True

    def _qwen_codex_edge_consensus_review_rescue_judge(
        self,
        *,
        detection: Dict[str, Any],
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        out = dict(critic_judge or zoom_judge or {})
        class_name = str(detection.get("class_name") or "edge defect")
        out["verdict"] = "review_rebox_reclass"
        out["confirmed"] = False
        out["review_recommended"] = True
        out["qwen_codex_edge_consensus_review_rescue_enabled"] = True
        out["qwen_codex_edge_consensus_review_rescue_applied"] = True
        out["qwen_codex_edge_consensus_review_rescue_original_verdict"] = (
            self._qwen_codex_verdict(critic_judge) or self._qwen_codex_verdict(zoom_judge)
        )
        review_reasons = out.get("review_reasons")
        if not isinstance(review_reasons, list):
            review_reasons = []
        if "edge_consensus_zoom_physical_critic_review_rescue" not in review_reasons:
            review_reasons.append("edge_consensus_zoom_physical_critic_review_rescue")
        out["review_reasons"] = review_reasons
        out["box_or_class_issue"] = (
            out.get("box_or_class_issue")
            or f"{class_name} has zoom-visible physical cues but failed strict edge consensus; human QA should verify class and box"
        )
        reason = str(out.get("reason") or "").strip()
        rescue_reason = (
            "Strict edge consensus would hard-reject this candidate, but zoom found "
            "physical evidence and the critic requested review/rebox rather than rejection."
        )
        out["reason"] = f"{reason} {rescue_reason}".strip()
        return out

    def _qwen_codex_bbox_near_spine_side(
        self,
        detection: Dict[str, Any],
        image_width: int,
    ) -> bool:
        try:
            raw_bbox = list((detection.get("bbox") or [])[:4])
            if len(raw_bbox) != 4:
                return False
            x, _y, w, _h = [float(value) for value in raw_bbox]
            img_w = float(image_width)
        except (TypeError, ValueError):
            return False
        if img_w <= 0 or w <= 0:
            return False
        margin = max(24.0, img_w * 0.18)
        view = str(detection.get("view") or "").lower()
        near_left = x <= margin
        near_right = x + w >= img_w - margin
        if "back" in view:
            return near_right
        if "front" in view:
            return near_left
        return near_left or near_right

    def _qwen_codex_non_vlm_consensus_count(self, detection: Dict[str, Any]) -> int:
        sources = {str(source) for source in (detection.get("consensus_sources") or []) if source}
        non_vlm_sources = {source for source in sources if source != "vlm"}
        try:
            declared_count = int(detection.get("consensus_count") or 0)
        except (TypeError, ValueError):
            declared_count = 0
        if "vlm" in sources and declared_count > 0:
            declared_count -= 1
        return max(len(non_vlm_sources), declared_count)

    def _first_qwen_codex_non_missing(
        self,
        *judges: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        for judge in judges:
            if self._qwen_codex_verdict_bucket(judge) != "missing":
                return dict(judge or {})
        return dict(next((judge for judge in judges if isinstance(judge, dict)), {}) or {})

    def _qwen_codex_critic_failure_review_required(
        self,
        *,
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
    ) -> bool:
        context_bucket = self._qwen_codex_verdict_bucket(context_judge)
        zoom_bucket = self._qwen_codex_verdict_bucket(zoom_judge)
        if context_bucket == zoom_bucket:
            return False
        return self._qwen_codex_verdict_bucket(critic_judge) == "missing"

    def _qwen_codex_critic_failure_review_judge(
        self,
        *,
        detection: Dict[str, Any],
        context_judge: Optional[Dict[str, Any]],
        zoom_judge: Optional[Dict[str, Any]],
        critic_judge: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        primary = self._first_qwen_codex_non_missing(context_judge, zoom_judge)
        out = dict(primary)
        out["verdict"] = "review_rebox_reclass"
        out["confirmed"] = False
        out["adjusted_severity"] = int(out.get("adjusted_severity") or 2)
        try:
            confidence = float(out.get("adjusted_confidence", detection.get("confidence", 0.0)))
        except (TypeError, ValueError):
            confidence = 0.0
        out["adjusted_confidence"] = min(max(confidence, 0.35), 0.55)
        out["corrected_class"] = "same"
        out["review_recommended"] = True
        out["review_reasons"] = ["critic_unavailable_context_zoom_disagreement"]
        out["box_edit_reason"] = (
            "critic unavailable during context/zoom disagreement; retry the critic "
            "or escalate to a recheck lane before accepting or rejecting"
        )
        context_verdict = self._qwen_codex_verdict(context_judge) or "missing"
        zoom_verdict = self._qwen_codex_verdict(zoom_judge) or "missing"
        critic_reason = self._judge_reason(critic_judge) or self._judge_evidence(critic_judge)
        out["visual_evidence"] = (
            f"context={context_verdict}; zoom={zoom_verdict}; critic unavailable"
        )
        reason = (
            "Critic unavailable during context/zoom disagreement; route to retry/escalation "
            "instead of using a single primary pass as final evidence."
        )
        if critic_reason:
            reason = f"{reason} Critic failure: {critic_reason}"
        out["reason"] = reason
        return out

    def _force_qwen_codex_reject(self, judge: Dict[str, Any], reason: str) -> Dict[str, Any]:
        out = dict(judge)
        out["verdict"] = "reject"
        out["confirmed"] = False
        try:
            confidence = float(out.get("adjusted_confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        out["adjusted_confidence"] = min(confidence, 0.25)
        existing_reason = str(out.get("reason") or "").strip()
        out["reason"] = f"{reason}. {existing_reason}".strip()
        return out

    async def _run_shadow_memory_for_final_qwen_codex(
        self,
        *,
        detection: Dict[str, Any],
        crop: CropArtifact,
        describe_result: Optional[Any],
        view_slot: Optional[str],
        baseline_judge: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        location = _describe_location(
            detection["bbox"],
            crop.image_width,
            crop.image_height,
            view_slot=view_slot,
        )
        is_back = view_slot is not None and "back" in str(view_slot).lower()
        cover_ctx = (
            "Cover side: back (spine is on the RIGHT edge)\n"
            if is_back
            else "Cover side: front (spine is on the LEFT edge)\n"
        )
        family_bucket = family_bucket_for_class(str(detection.get("class_name", "")))
        family_card = self._knowledge_cards.get(family_bucket.value)
        knowledge_card_context = _render_knowledge_card_context(family_card)
        raw_hint = COMPACT_CLASS_HINTS.get(str(detection.get("class_name") or ""), "")
        if knowledge_card_context:
            class_hint = f"{cover_ctx}{knowledge_card_context}"
        elif raw_hint:
            class_hint = f"{cover_ctx}{raw_hint}\n"
        else:
            class_hint = cover_ctx
        heuristic_note = pre_vlm_prompt_note(detection)
        if heuristic_note:
            class_hint = f"{class_hint}{heuristic_note}\n"
        view_label = (
            view_slot.value
            if hasattr(view_slot, "value")
            else str(view_slot or crop.view.value)
        )
        packet_detection = dict(detection)
        packet_detection["crop_key"] = crop.key
        shadow = await self._run_shadow_memory_judge(
            detection=packet_detection,
            crop=crop,
            describe_result=describe_result,
            view_label=view_label,
            location=location,
            cover_ctx=cover_ctx,
            knowledge_card_context=knowledge_card_context,
            class_hint=class_hint,
            family_bucket=family_bucket,
            family_card=family_card,
            baseline_verdict=baseline_judge.get("verdict"),
        )
        if shadow is None:
            return None
        shadow_judge = shadow.get("shadow_memory_judge")
        if isinstance(shadow_judge, dict):
            shadow["shadow_memory_judge_delta"] = self._shadow_memory_judge_delta(
                baseline_judge,
                shadow_judge,
            )
            shadow["shadow_memory_judge_agrees"] = bool(
                shadow["shadow_memory_judge_delta"].get("verdict_agrees")
            )
        return shadow

    def _qwen_codex_verdict(self, judge: Optional[Dict[str, Any]]) -> str:
        if not isinstance(judge, dict):
            return ""
        return str(judge.get("verdict") or "").strip().lower()

    def _qwen_codex_apply_family_safety_guards(
        self,
        judge: Dict[str, Any],
        detection: Dict[str, Any],
    ) -> None:
        if not isinstance(judge, dict):
            return
        if self._qwen_codex_writing_marking_review_guard:
            judge["qwen_codex_writing_marking_review_guard_enabled"] = True
        class_name = _normalize_class_candidate(detection.get("class_name"))
        verdict = self._qwen_codex_verdict(judge)
        if (
            not self._qwen_codex_writing_marking_review_guard
            or class_name != "writing_marking"
            or verdict != "confirm"
        ):
            return
        judge["qwen_codex_writing_marking_review_guard_applied"] = True
        judge["qwen_codex_writing_marking_review_guard_original_verdict"] = verdict
        judge["verdict"] = "review_rebox_reclass"
        judge["review_recommended"] = True
        review_reasons = judge.get("review_reasons")
        if not isinstance(review_reasons, list):
            review_reasons = []
        review_reasons.append("writing_marking_canary_false_accept_guard")
        judge["review_reasons"] = review_reasons
        reason = str(judge.get("reason") or "").strip()
        guard_reason = (
            "Writing_marking canary guard demoted confirm to review for paid A/B "
            "precision safety."
        )
        judge["reason"] = f"{reason} {guard_reason}".strip()

    def _qwen_codex_verdict_bucket(self, judge: Optional[Dict[str, Any]]) -> str:
        verdict = self._qwen_codex_verdict(judge)
        if verdict in QWEN_CODEX_PHYSICAL_VERDICTS:
            return "physical"
        if verdict == "reject":
            return "reject"
        return "missing"

    def _judge_evidence(self, judge: Optional[Dict[str, Any]]) -> str:
        if not isinstance(judge, dict):
            return ""
        return str(judge.get("visual_evidence") or judge.get("reason") or "").strip()[:400]

    def _judge_reason(self, judge: Optional[Dict[str, Any]]) -> str:
        if not isinstance(judge, dict):
            return ""
        return str(judge.get("reason") or "").strip()[:600]

    def _merge_parse_failures(self, *judges: Optional[Dict[str, Any]]) -> Dict[str, int]:
        merged: Dict[str, int] = {}
        for judge in judges:
            if not isinstance(judge, dict):
                continue
            for model, count in (judge.get("parse_failures_by_model") or {}).items():
                merged[str(model)] = merged.get(str(model), 0) + int(count)
        return merged

    def _shadow_memory_judge_delta(
        self,
        baseline_judge: Dict[str, Any],
        shadow_judge: Dict[str, Any],
    ) -> Dict[str, Any]:
        baseline_verdict = str(baseline_judge.get("verdict") or "")
        shadow_verdict = str(shadow_judge.get("verdict") or "")
        baseline_class = baseline_judge.get("corrected_class") or baseline_judge.get("canonical_class")
        shadow_class = shadow_judge.get("corrected_class") or shadow_judge.get("canonical_class")
        delta: Dict[str, Any] = {
            "baseline_verdict": baseline_verdict,
            "shadow_verdict": shadow_verdict,
            "verdict_agrees": baseline_verdict == shadow_verdict,
            "baseline_class": baseline_class,
            "shadow_class": shadow_class,
            "class_agrees": baseline_class == shadow_class,
        }
        baseline_conf = self._optional_float(baseline_judge.get("adjusted_confidence"))
        shadow_conf = self._optional_float(shadow_judge.get("adjusted_confidence"))
        if baseline_conf is not None and shadow_conf is not None:
            delta["confidence_delta"] = round(shadow_conf - baseline_conf, 4)
        return delta

    def _optional_float(self, value: Any) -> Optional[float]:
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    async def _run_shadow_memory_judge(
        self,
        *,
        detection: Dict[str, Any],
        crop: CropArtifact,
        describe_result: Optional[Any],
        view_label: str,
        location: str,
        cover_ctx: str,
        knowledge_card_context: str,
        class_hint: str,
        family_bucket: FamilyBucket,
        family_card: Optional[Dict[str, Any]],
        baseline_verdict: Any = None,
    ) -> Optional[Dict[str, Any]]:
        policy = self._experience_memory_policy
        if not policy.shadow_judge_enabled or not policy.retrieval_enabled:
            return None

        allowed_buckets = memory_buckets_for_baseline_verdict(baseline_verdict)
        retrieved = self._experience_retriever.retrieve(
            family_id=family_bucket.value,
            candidate_class=str(detection.get("class_name") or ""),
            job_id=str(detection.get("job_id") or detection.get("image_id") or ""),
            allowed_buckets=allowed_buckets,
        )
        if not retrieved.has_examples():
            return {
                "shadow_memory_retrieved_example_counts": retrieved.counts(),
                "shadow_memory_allowed_buckets": sorted(allowed_buckets),
            }

        packet = build_judge_packet(
            detection=detection,
            crop=crop,
            family_id=family_bucket.value,
            family_card=family_card,
            view_slot=view_label,
            location_text=location,
            cover_context=cover_ctx,
            knowledge_card_context=knowledge_card_context,
            class_hint=class_hint,
            canonical_classes=JUDGE_CANONICAL_CLASS_NAMES,
            describe_result=describe_result,
            image_id=str(detection.get("image_id") or "unknown_image"),
            job_id=str(detection.get("job_id") or detection.get("image_id") or "unknown_job"),
            success_examples=[example.model_dump(mode="json") for example in retrieved.success_examples],
            caution_examples=[example.model_dump(mode="json") for example in retrieved.caution_examples],
            correction_examples=[example.model_dump(mode="json") for example in retrieved.correction_examples],
            memory_mode="shadow",
        )
        prompt = render_judge_prompt(
            packet,
            prompt_template=QWEN_JUDGE_PROMPT,
            canonical_classes_text=JUDGE_CANONICAL_CLASS_LIST_TEXT,
        )
        t0 = time.perf_counter()
        try:
            raw, parse_failures_by_model, model_used = await self._invoke_judge_vlm(
                detection=detection,
                crop=crop,
                prompt=prompt,
            )
        except Exception as exc:
            if self._vlm_provider == "openrouter" and openrouter_evaluation_enabled():
                if isinstance(exc, OpenRouterEvaluationTerminalError):
                    raise
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation shadow judge call failed",
                    stage="shadow_judge",
                    model=self._qwen_model,
                    kind="api_or_contract_error",
                ) from exc
            logger.warning("Shadow memory judge failed for %s: %s", detection["class_name"], exc)
            return {
                "shadow_memory_retrieved_example_counts": retrieved.counts(),
                "shadow_memory_judge": {
                    "verdict": "abstain",
                    "reason": f"api_error:{exc}",
                    "latency_ms": (time.perf_counter() - t0) * 1000,
                },
            }

        parsed = _parse_json(raw)
        if parsed is None:
            if not parse_failures_by_model:
                parse_failures_by_model[str(model_used or self._qwen_model)] = 1
            if self._vlm_provider == "openrouter" and openrouter_evaluation_enabled():
                raise OpenRouterEvaluationTerminalError(
                    "OpenRouter evaluation shadow judge returned unrecovered JSON",
                    stage="shadow_judge",
                    model=str(model_used or self._qwen_model),
                    kind="json_parse_failed",
                )
            shadow_judge = {
                "verdict": "uncertain",
                "adjusted_confidence": detection.get("confidence", 0.0),
                "adjusted_severity": 2,
                "reason": "shadow_memory_judge_json_parse_failed",
                "latency_ms": (time.perf_counter() - t0) * 1000,
                "parse_failures_by_model": parse_failures_by_model,
            }
        else:
            shadow_judge = self._normalize_judge_response(
                parsed,
                detection,
                family_card,
                (time.perf_counter() - t0) * 1000,
                crop=crop,
            )
            if parse_failures_by_model:
                shadow_judge["parse_failures_by_model"] = parse_failures_by_model
            shadow_judge = self._apply_describe_false_positive_veto(
                shadow_judge,
                describe_result,
            )
            shadow_judge = self._apply_judge_critic(shadow_judge, packet, detection)

        shadow_judge.update(packet_telemetry(packet))
        return {
            "shadow_memory_retrieved_example_counts": retrieved.counts(),
            "shadow_memory_allowed_buckets": sorted(allowed_buckets),
            "shadow_memory_judge": shadow_judge,
            "shadow_memory_judge_packet_id": packet.packet_id,
            "shadow_memory_judge_verdict": shadow_judge.get("verdict"),
            "shadow_memory_judge_confidence": shadow_judge.get("adjusted_confidence"),
            "shadow_memory_judge_reason": shadow_judge.get("reason"),
            "shadow_memory_judge_critic_severity": shadow_judge.get("judge_critic_severity"),
        }

    def _apply_judge_critic(
        self,
        judge: Dict[str, Any],
        packet: Any,
        detection: Dict[str, Any],
    ) -> Dict[str, Any]:
        if self._judge_critic_mode == "off":
            return judge

        critique = self._judge_critic.critique(packet, judge, detection=detection)
        out = dict(judge)
        out["judge_critic_mode"] = self._judge_critic_mode
        out["judge_critic_passed"] = critique.passed
        out["judge_critic_severity"] = critique.severity
        out["judge_critic_reasons"] = critique.reasons
        out["judge_critic_force_review"] = critique.force_review
        out["judge_critic_force_reject"] = critique.force_reject

        if self._judge_critic_mode != "active":
            return out

        critic_reason = ", ".join(critique.reasons)
        existing_reason = str(out.get("reason") or "").strip()
        if critique.force_reject:
            out["verdict"] = "reject"
            out["confirmed"] = False
            try:
                confidence = float(out.get("adjusted_confidence", 0.0))
            except (TypeError, ValueError):
                confidence = 0.0
            out["adjusted_confidence"] = min(confidence, 0.25)
            out["reason"] = (
                f"Judge critic rejected: {critic_reason}. {existing_reason}".strip()
            )
        elif critique.force_review:
            out["verdict"] = "uncertain"
            out["confirmed"] = False
            out["review_recommended"] = True
            review_reasons = out.get("review_reasons")
            if not isinstance(review_reasons, list):
                review_reasons = []
            out["review_reasons"] = [*review_reasons, *critique.reasons]
            out["reason"] = (
                f"Judge critic routed to review: {critic_reason}. {existing_reason}".strip()
            )
        return out

    def _apply_describe_false_positive_veto(
        self,
        judge: Dict[str, Any],
        describe_result: Optional[Any],
    ) -> Dict[str, Any]:
        if not describe_result or not getattr(describe_result, "success", False):
            return judge
        if self._judge_describer_context:
            return judge
        if getattr(describe_result, "likely_defect", True):
            return judge
        if judge.get("verdict") != "confirm":
            return judge

        try:
            confidence = float(judge.get("adjusted_confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence >= self._describe_false_veto_confidence:
            return judge

        describe_description = str(getattr(describe_result, "description", "")).strip()
        judge_reason = str(judge.get("reason", "")).strip()
        reason_parts = ["Describe model flagged likely false positive"]
        if describe_description:
            reason_parts.append(describe_description)
        if judge_reason:
            reason_parts.append(f"judge said: {judge_reason}")

        vetoed = dict(judge)
        vetoed["verdict"] = "reject"
        vetoed["adjusted_confidence"] = min(confidence, 0.25)
        vetoed["reason"] = "; ".join(reason_parts)
        return vetoed

    def _apply_gemma_false_positive_veto(
        self,
        judge: Dict[str, Any],
        gemma_result: Optional[Any],
    ) -> Dict[str, Any]:
        return self._apply_describe_false_positive_veto(judge, gemma_result)

    def _build_family_result(
        self,
        detection: Dict[str, Any],
        decision: Any,
        family_bucket: FamilyBucket,
        crop: Optional[CropArtifact],
        view: ViewSlot,
        img_w: int,
        img_h: int,
        image_id: str,
        judge: Optional[Dict[str, Any]],
    ) -> FamilyResult:
        x, y, w, h = detection["bbox"]
        reason_codes = self._family_result_reason_codes(decision, detection)
        normalized_box = [
            round(x / max(img_w, 1), 4),
            round(y / max(img_h, 1), 4),
            round((x + w) / max(img_w, 1), 4),
            round((y + h) / max(img_h, 1), 4),
        ]
        severity_text = detection.get("vlm_severity") or "minor"

        return FamilyResult(
            result_identity=ResultIdentity(
                job_id=image_id,
                lane_id=family_bucket.value,
            ),
            job_context=FamilyResultJobContext(
                job_state_at_emit=JobState.FAMILY_ANALYSIS_IN_PROGRESS,
                stage_id="family_analysis",
                source_image_id=image_id,
                roi_artifact_id=crop.key if crop is not None else None,
            ),
            family_scope=FamilyScope(
                family_bucket=family_bucket,
                family_ruleset_version=self._rubric_version_for(family_bucket),
                family_subtype_hint=detection.get("vlm_subtype") or detection["class_name"],
            ),
            existence_outcome=ExistenceOutcome(
                existence_status=self._existence_status_for(decision, detection),
                detector_status=DetectorStatus.PRESENT,
                challenger_status=self._challenger_status_for(judge, detection),
                existence_confidence=float(detection.get("confidence", 0.0)),
                existence_reason_codes=reason_codes,
                existence_notes=detection.get("vlm_description"),
            ),
            localization=Localization(
                localization_status=LocalizationStatus.STABLE,
                normalized_box=normalized_box,
                refined_box=normalized_box,
            ),
            challenge_outcome=ChallengeOutcome(
                challenge_final_state=self._challenge_state_for(decision, detection),
                challenge_reason_codes=reason_codes,
                challenge_notes=detection.get("vlm_description"),
                impostor_hypothesis=(
                    detection.get("vlm_impostor_hypothesis")
                    or ("heuristic_rejected" if detection.get("heuristic_rejected") else None)
                    or ("vlm_rejected" if detection.get("vlm_rejected") else None)
                ),
            ),
            severity_outcome=SeverityOutcome(
                severity_state=self._severity_state_for(decision),
                severity_label=SEVERITY_LABEL.get(severity_text, SeverityLabel.MINOR),
                severity_score_1_to_10=float(
                    {"minor": 3.0, "moderate": 5.0, "major": 7.0, "severe": 9.0}.get(
                        severity_text,
                        3.0,
                    )
                ),
                severity_detector_label=SEVERITY_LABEL.get(severity_text, SeverityLabel.MINOR),
                severity_challenger_label=SEVERITY_LABEL.get(severity_text, SeverityLabel.MINOR),
                severity_reason_codes=reason_codes,
                severity_notes=detection.get("vlm_description"),
            ),
            defect_detail=DefectDetail(
                defect_notes=(
                    detection.get("describe_description")
                    or detection.get("gemma_description")
                    or detection.get("vlm_description")
                ),
                collector_facing_notes=f"{detection['class_name']} on {view.value}",
            ),
            evidence_refs=FamilyResultEvidenceRefs(
                source_image_ids=[image_id],
                crop_artifact_ids=[crop.key] if crop is not None else [],
            ),
            trust_review=TrustReview(
                trust_tier=self._trust_tier_for(decision.trust_tier),
                human_review_eligible=decision.trust_tier == EngineTrustTier.MARGINAL,
                review_required=decision.trust_tier == EngineTrustTier.MARGINAL,
                review_reason_codes=reason_codes,
                review_status=(
                    ReviewStatus.REQUIRED_UNASSIGNED
                    if decision.trust_tier == EngineTrustTier.MARGINAL
                    else ReviewStatus.NOT_REQUIRED
                ),
            ),
            audit_refs=FamilyResultAuditRefs(),
        )

    def _rubric_version_for(self, family_bucket: FamilyBucket) -> str:
        try:
            rubric = self._loader.load_rubric(family_bucket.value, "1")
            return str(rubric.get("family_ruleset_version", "1.0"))
        except Exception:
            return "1.0"

    def _trust_tier_for(self, tier: EngineTrustTier) -> HarnessTrustTier:
        return {
            EngineTrustTier.HIGH: HarnessTrustTier.TIER_A,
            EngineTrustTier.CONFIRMED: HarnessTrustTier.TIER_B,
            EngineTrustTier.MARGINAL: HarnessTrustTier.TIER_C,
            EngineTrustTier.UNTRUSTED: HarnessTrustTier.TIER_D,
        }[tier]

    def _existence_status_for(self, decision: Any, detection: Dict[str, Any]) -> ExistenceStatus:
        if detection.get("vlm_required_missing"):
            return ExistenceStatus.REJECTED
        if detection.get("heuristic_rejected"):
            return ExistenceStatus.REJECTED
        if detection.get("vlm_rejected"):
            return ExistenceStatus.REJECTED
        if decision.trust_tier == EngineTrustTier.UNTRUSTED:
            return ExistenceStatus.REJECTED
        if decision.trust_tier == EngineTrustTier.MARGINAL:
            return ExistenceStatus.APPROVED_WITH_CAUTION
        return ExistenceStatus.APPROVED

    def _challenger_status_for(
        self,
        judge: Optional[Dict[str, Any]],
        detection: Optional[Dict[str, Any]] = None,
    ) -> ChallengerStatus:
        if detection and detection.get("vlm_required_missing"):
            return ChallengerStatus.FAIL
        if detection and detection.get("heuristic_rejected"):
            return ChallengerStatus.FAIL
        if judge is None or judge.get("verdict") == "abstain":
            return ChallengerStatus.PASS_WITH_CAUTION
        if judge.get("verdict") == "reject":
            return ChallengerStatus.FAIL
        return ChallengerStatus.PASS

    def _challenge_state_for(self, decision: Any, detection: Dict[str, Any]) -> str:
        if detection.get("vlm_required_missing"):
            return "rejected_vlm_not_run"
        if detection.get("heuristic_rejected"):
            return "rejected_by_heuristics"
        if detection.get("vlm_rejected"):
            return "rejected_by_challenge"
        if decision.trust_tier == EngineTrustTier.UNTRUSTED:
            return "rejected_by_challenge"
        return "accepted_after_challenge"

    def _severity_state_for(self, decision: Any) -> SeverityState:
        if decision.trust_tier == EngineTrustTier.UNTRUSTED:
            return SeverityState.NOT_RUN
        if decision.trust_tier == EngineTrustTier.MARGINAL:
            return SeverityState.CONFIRMED_WITH_CAUTION
        return SeverityState.CONFIRMED
