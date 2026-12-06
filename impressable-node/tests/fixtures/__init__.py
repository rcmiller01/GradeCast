"""
tests/fixtures/harness_schema_fixtures.py
==========================================

Example fixture objects for harness schema validation tests.

These fixtures represent realistic (but simplified) canonical records
that cover the main validation paths.  They are pure-Python helpers —
no pytest dependency — so they can be imported directly by any test
or REPL session.
"""

from __future__ import annotations

from datetime import datetime, timezone


# ---------------------------------------------------------------------------
# Raw dict fixtures (importable without pydantic)
# ---------------------------------------------------------------------------

def minimal_job_record_dict() -> dict:
    """Smallest valid JobRecord dict — only required fields populated."""
    return {
        "job_identity": {
            "job_id": "job_test_001",
            "created_at": "2024-01-15T10:00:00",
            "updated_at": "2024-01-15T10:00:00",
            "created_by_user_id": "user_001",
        },
        "job_status": {
            "state": "job_created",
            "is_terminal": False,
            "needs_human_review": False,
            "reentry_allowed": False,
        },
        "intake": {
            "input_mode": "nlp_text",
            "raw_user_description": "Amazing Fantasy #15 1962 first Spider-Man",
            "metadata_confirmed": False,
        },
    }


def full_job_record_dict() -> dict:
    """Fully-populated JobRecord dict covering all 13 sections."""
    return {
        "job_identity": {
            "job_id": "job_test_full_001",
            "created_at": "2024-01-15T10:00:00",
            "updated_at": "2024-01-15T12:30:00",
            "created_by_user_id": "user_001",
            "workspace_id": "ws_001",
            "source_channel": "web_upload",
            "external_reference_id": None,
        },
        "job_status": {
            "state": "awaiting_human_review",
            "is_terminal": False,
            "needs_human_review": True,
            "reentry_allowed": True,
            "status_reason_code": "review_triggered_localization_unstable",
            "status_note": "One spine result has unstable localization.",
            "last_successful_stage": "report_compilation",
        },
        "intake": {
            "input_mode": "nlp_text",
            "raw_user_description": "Amazing Fantasy #15 1962 first Spider-Man",
            "metadata_confirmed": True,
            "parsed_title": "Amazing Fantasy",
            "parsed_issue_number": "15",
            "parsed_series_year": "1962",
            "parsed_variant_text": None,
            "parse_confidence": 0.95,
            "parse_version": "1.0",
        },
        "comic_identity": {
            "display_title": "Amazing Fantasy",
            "issue_number": "15",
            "identity_confirmed_by_user": True,
            "series_year": "1962",
            "publisher": "Atlas Comics",
            "variant_description": None,
        },
        "verification": {
            "verification_state": "gcd_confirmed",
            "gcd_confirmed": True,
            "gcd_match_id": "gcd_12345",
            "gcd_match_title": "Amazing Fantasy",
            "gcd_match_issue": "15",
        },
        "image_set": {
            "image_ids": ["img_001", "img_002"],
            "image_count": 2,
            "primary_image_id": "img_001",
            "image_roles": {
                "img_001": "front_cover",
                "img_002": "back_cover",
            },
        },
        "runtime": {
            "current_stage": "awaiting_human_review",
            "checkpoint_ids": ["ckpt_001", "ckpt_002"],
            "active_lane_ids": [],
            "completed_lane_ids": ["lane_spine_001", "lane_corner_001"],
            "failed_lane_ids": [],
            "runtime_version": "1.0",
            "graph_version": "1.0",
        },
        "artifacts": {
            "scout_report_ids": ["scout_001"],
            "roi_artifact_ids": ["roi_001", "roi_002"],
            "family_result_ids": ["fr_001", "fr_002"],
            "review_packet_ids": ["rp_001"],
            "report_package_id": None,
            "grading_input_package_id": None,
            "valuation_input_package_id": None,
        },
        "family_lanes": [
            {
                "family_bucket": "spine_defects",
                "lane_id": "lane_spine_001",
                "lane_state": "completed",
                "approved_finding_count": 1,
                "review_required": True,
                "highest_trust_tier": "tier_b",
                "result_ids": ["fr_001"],
            },
            {
                "family_bucket": "corner_edge_wear",
                "lane_id": "lane_corner_001",
                "lane_state": "completed",
                "approved_finding_count": 0,
                "review_required": False,
                "highest_trust_tier": None,
                "result_ids": ["fr_002"],
            },
        ],
        "review": {
            "needs_human_review": True,
            "review_reason_codes": ["localization_unstable"],
            "review_status": "required_unassigned",
            "assigned_reviewer_id": None,
        },
        "grading": {
            "grade_status": None,
            "final_grade": None,
        },
        "valuation": {
            "valuation_status": None,
        },
        "audit": {
            "decision_ledger_id": "dl_001",
            "event_log_id": "el_001",
            "schema_version": "1.0",
            "created_with_app_version": "2.0.0",
        },
    }


def partial_complete_job_dict() -> dict:
    """JobRecord dict for a job_partial_completed state.

    Per spec: partial_completed must carry needs_human_review=True
    and reentry_allowed=True.
    """
    base = minimal_job_record_dict()
    base["job_status"] = {
        "state": "job_partial_completed",
        "is_terminal": False,   # partial_completed is NOT terminal
        "needs_human_review": True,
        "reentry_allowed": True,
        "status_reason_code": "non_critical_lane_failure",
    }
    return base


def gcd_unconfirmed_job_dict() -> dict:
    """JobRecord dict where GCD not found but user identity accepted (v1 rule)."""
    base = minimal_job_record_dict()
    base["job_status"]["state"] = "metadata_resolved"
    base["intake"]["metadata_confirmed"] = True
    base["comic_identity"] = {
        "display_title": "Unknown Rare Comic",
        "issue_number": "1",
        "identity_confirmed_by_user": True,
        "series_year": "1952",
    }
    base["verification"] = {
        "verification_state": "gcd_not_found",
        "gcd_confirmed": False,
        "verification_notes": "GCD had no matching entry; user identity retained per v1 policy.",
    }
    return base


# ---------------------------------------------------------------------------
# Event record fixtures
# ---------------------------------------------------------------------------

def _base_timing() -> dict:
    return {
        "started_at": "2024-01-15T10:00:00",
        "completed_at": "2024-01-15T10:00:01",
        "latency_ms": 1000,
    }


def job_created_event_dict() -> dict:
    """EventRecord dict for the job_created lifecycle event."""
    return {
        "event_identity": {
            "event_id": "evt_001",
            "job_id": "job_001",
            "occurred_at": "2024-01-15T10:00:00",
            "event_sequence": 1,
        },
        "job_context": {
            "job_state_at_event": "job_created",
            "stage_id": "job_lifecycle",
        },
        "actor": {
            "actor_type": "runtime",
            "actor_name": "harness_runtime",
            "actor_version": "1.0",
        },
        "event_type": {
            "event_name": "job_created",
            "event_category": "job_lifecycle",
        },
        "timing": _base_timing(),
        "status": {
            "result_status": "completed",
        },
    }


def family_detector_completed_event_dict() -> dict:
    """EventRecord dict for a family detector finishing on a routed ROI."""
    return {
        "event_identity": {
            "event_id": "evt_042",
            "job_id": "job_001",
            "occurred_at": "2024-01-15T10:05:00",
            "event_sequence": 42,
        },
        "job_context": {
            "job_state_at_event": "family_analysis_in_progress",
            "stage_id": "family_analysis",
            "lane_id": "lane_spine_001",
            "family_bucket": "spine_defects",
        },
        "actor": {
            "actor_type": "agent",
            "actor_name": "spine_detector_v1",
            "model_name": "claude-sonnet-4-6",
            "policy_version": "1.0",
        },
        "event_type": {
            "event_name": "family_detector_completed",
            "event_category": "family_detection",
        },
        "input_refs": {
            "image_ids": ["img_001"],
            "artifact_ids": ["roi_001"],
        },
        "output_refs": {
            "created_artifact_ids": ["detector_result_001"],
        },
        "tooling": {
            "tool_calls": [
                {
                    "tool_name": "spine_detector",
                    "tool_action": "analyze_roi",
                    "tool_status": "completed",
                    "tool_latency_ms": 850,
                }
            ],
            "tool_count": 1,
            "tool_failures": 0,
        },
        "timing": {
            "started_at": "2024-01-15T10:05:00",
            "completed_at": "2024-01-15T10:05:02",
            "latency_ms": 2000,
        },
        "status": {
            "result_status": "completed",
        },
    }


def review_required_event_dict() -> dict:
    """EventRecord dict for the runtime escalating a finding to human review."""
    return {
        "event_identity": {
            "event_id": "evt_100",
            "job_id": "job_001",
            "occurred_at": "2024-01-15T10:15:00",
            "event_sequence": 100,
        },
        "job_context": {
            "job_state_at_event": "report_compilation_in_progress",
            "stage_id": "report_compilation",
            "lane_id": "lane_spine_001",
            "family_bucket": "spine_defects",
            "review_packet_id": "rp_001",
        },
        "actor": {
            "actor_type": "runtime",
            "actor_name": "harness_runtime",
            "policy_version": "1.0",
        },
        "event_type": {
            "event_name": "review_required",
            "event_category": "review",
        },
        "timing": {
            "started_at": "2024-01-15T10:15:00",
            "completed_at": "2024-01-15T10:15:00",
            "latency_ms": 10,
        },
        "status": {
            "result_status": "escalated",
        },
        "metadata": {
            "notes": "Localization marked unstable — escalating to review.",
            "ui_visibility": "workspace_visible",
        },
    }


def job_checkpoint_written_event_dict() -> dict:
    """EventRecord dict for a checkpoint write after family analysis completion."""
    return {
        "event_identity": {
            "event_id": "evt_050",
            "job_id": "job_001",
            "occurred_at": "2024-01-15T10:08:00",
            "event_sequence": 50,
        },
        "job_context": {
            "job_state_at_event": "family_analysis_in_progress",
            "stage_id": "checkpoint",
            "checkpoint_id": "ckpt_002",
        },
        "actor": {
            "actor_type": "runtime",
            "actor_name": "harness_runtime",
        },
        "event_type": {
            "event_name": "job_checkpoint_written",
            "event_category": "checkpoint",
        },
        "output_refs": {
            "next_checkpoint_id": "ckpt_002",
        },
        "timing": {
            "started_at": "2024-01-15T10:08:00",
            "completed_at": "2024-01-15T10:08:00",
            "latency_ms": 50,
        },
        "status": {
            "result_status": "completed",
        },
    }


def job_completed_event_dict() -> dict:
    """EventRecord dict for the terminal job_completed event."""
    return {
        "event_identity": {
            "event_id": "evt_999",
            "job_id": "job_001",
            "occurred_at": "2024-01-15T10:30:00",
            "event_sequence": 999,
        },
        "job_context": {
            "job_state_at_event": "job_completed",
            "stage_id": "finalization",
        },
        "actor": {
            "actor_type": "runtime",
            "actor_name": "harness_runtime",
        },
        "event_type": {
            "event_name": "job_completed",
            "event_category": "job_lifecycle",
        },
        "timing": {
            "started_at": "2024-01-15T10:30:00",
            "completed_at": "2024-01-15T10:30:00",
            "latency_ms": 5,
        },
        "status": {
            "result_status": "completed",
        },
        "metadata": {
            "ui_visibility": "workspace_visible",
        },
    }


# ---------------------------------------------------------------------------
# Decision record fixtures
# ---------------------------------------------------------------------------

def _base_decision_identity(decision_id: str, sequence: int) -> dict:
    return {
        "decision_id": decision_id,
        "job_id": "job_001",
        "recorded_at": "2024-01-15T10:06:00",
        "decision_sequence": sequence,
    }


def approve_existence_decision_dict() -> dict:
    """DecisionRecord: runtime approves existence after detector + challenger pass."""
    return {
        "decision_identity": _base_decision_identity("dec_001", 1),
        "job_context": {
            "job_state_at_decision": "family_analysis_in_progress",
            "stage_id": "existence_gate",
            "lane_id": "lane_spine_001",
            "family_bucket": "spine_defects",
            "finding_id": "finding_001",
        },
        "decision_type": {
            "decision_category": "existence_gate",
            "decision_name": "approve_existence",
        },
        "decision_subject": {
            "subject_type": "finding",
            "subject_id": "finding_001",
        },
        "actor": {
            "actor_type": "runtime_policy",
            "actor_name": "existence_gate_policy_v1",
            "policy_version": "1.0",
            "ruleset_version": "1.0",
        },
        "rationale": {
            "reason_codes": ["family_detector_pass", "challenger_pass"],
            "reason_summary": "Detector confirmed present; challenger passed without veto.",
        },
        "outcome": {
            "outcome_status": "accepted",
            "trust_tier": "tier_a",
        },
        "reviewability": {
            "human_review_eligible": False,
        },
    }


def challenger_veto_decision_dict() -> dict:
    """DecisionRecord: challenger vetoes a detector finding — existence rejected."""
    return {
        "decision_identity": _base_decision_identity("dec_010", 10),
        "job_context": {
            "job_state_at_decision": "family_analysis_in_progress",
            "stage_id": "existence_gate",
            "lane_id": "lane_stain_001",
            "family_bucket": "stain_discoloration",
            "finding_id": "finding_010",
        },
        "decision_type": {
            "decision_category": "existence_gate",
            "decision_name": "reject_existence",
        },
        "decision_subject": {
            "subject_type": "finding",
            "subject_id": "finding_010",
        },
        "actor": {
            "actor_type": "runtime_policy",
            "actor_name": "existence_gate_policy_v1",
            "policy_version": "1.0",
        },
        "rationale": {
            "reason_codes": ["challenger_veto", "challenger_impostor_confirmed"],
            "reason_summary": "Challenger identified pattern as printing artifact, not a stain.",
            "disagreement_flags": ["detector_present_vs_challenger_fail"],
        },
        "outcome": {
            "outcome_status": "rejected",
            "trust_tier": "tier_d",
        },
        "reviewability": {
            "human_review_eligible": True,
            "review_required": False,
        },
    }


def mark_localization_unstable_decision_dict() -> dict:
    """DecisionRecord: localization marked unstable → escalate to review."""
    return {
        "decision_identity": _base_decision_identity("dec_020", 20),
        "job_context": {
            "job_state_at_decision": "family_analysis_in_progress",
            "stage_id": "localization_quality",
            "lane_id": "lane_spine_001",
            "family_bucket": "spine_defects",
            "roi_artifact_id": "roi_001",
            "finding_id": "finding_001",
        },
        "decision_type": {
            "decision_category": "localization_quality",
            "decision_name": "mark_localization_unstable",
        },
        "decision_subject": {
            "subject_type": "finding",
            "subject_id": "finding_001",
        },
        "actor": {
            "actor_type": "runtime_policy",
            "actor_name": "localization_quality_policy_v1",
            "policy_version": "1.0",
        },
        "rationale": {
            "reason_codes": ["localization_unstable", "localization_coordinate_drift"],
            "reason_summary": "Bounding-box drift exceeds stability threshold.",
        },
        "outcome": {
            "outcome_status": "escalated_to_review",
            "trust_tier": "tier_c",
        },
        "reviewability": {
            "human_review_eligible": True,
            "review_required": True,
            "review_reason_codes": ["localization_unstable"],
        },
    }


def require_review_due_to_severity_disagreement_dict() -> dict:
    """DecisionRecord: severity disagreement > 1 level triggers review."""
    return {
        "decision_identity": _base_decision_identity("dec_030", 30),
        "job_context": {
            "job_state_at_decision": "severity_analysis_in_progress",
            "stage_id": "severity_gate",
            "lane_id": "lane_corner_001",
            "family_bucket": "corner_edge_wear",
            "finding_id": "finding_020",
        },
        "decision_type": {
            "decision_category": "severity_gate",
            "decision_name": "require_review_due_to_disagreement",
        },
        "decision_subject": {
            "subject_type": "finding",
            "subject_id": "finding_020",
        },
        "actor": {
            "actor_type": "runtime_policy",
            "actor_name": "severity_gate_policy_v1",
            "policy_version": "1.0",
        },
        "rationale": {
            "reason_codes": ["severity_exceeds_tolerance", "severity_detector_challenger_disagree"],
            "reason_summary": "Detector: major. Challenger: minor. Disagreement of 2 levels exceeds tolerance.",
        },
        "evidence_refs": {
            "artifact_ids": ["detector_result_020", "challenge_result_020"],
        },
        "outcome": {
            "outcome_status": "escalated_to_review",
            "trust_tier": "tier_c",
        },
        "reviewability": {
            "human_review_eligible": True,
            "review_required": True,
            "review_reason_codes": ["severity_disagreement_exceeds_tolerance"],
        },
    }


# ---------------------------------------------------------------------------
# Tool trace fixtures
# ---------------------------------------------------------------------------

def vision_model_tool_trace_dict() -> dict:
    """ToolTrace dict — vision model call for family detection."""
    return {
        "tool_trace_id": "tt_001",
        "job_id": "job_001",
        "event_id": "evt_042",
        "tool_name": "spine_detector",
        "tool_action": "analyze_roi",
        "tool_version": "1.0",
        "input_payload": {
            "roi_artifact_id": "roi_001",
            "family_bucket": "spine_defects",
        },
        "output_payload": {
            "detector_status": "present",
            "confidence": 0.91,
            "notes": "Tick visible at top third of spine.",
        },
        "status": "completed",
        "started_at": "2024-01-15T10:05:00",
        "completed_at": "2024-01-15T10:05:01",
        "latency_ms": 850,
        "model_name": "claude-sonnet-4-6",
        "prompt_tokens": 420,
        "completion_tokens": 120,
        "estimated_cost": 0.0023,
    }


def gcd_lookup_tool_trace_dict() -> dict:
    """ToolTrace dict — GCD API lookup (no model tokens)."""
    return {
        "tool_trace_id": "tt_010",
        "job_id": "job_001",
        "event_id": "evt_005",
        "tool_name": "gcd_lookup",
        "tool_action": "series_search",
        "tool_version": "2.1",
        "input_payload": {
            "title": "Amazing Fantasy",
            "issue_number": "15",
            "series_year": "1962",
        },
        "output_payload": {
            "match_found": True,
            "gcd_match_id": "gcd_12345",
        },
        "status": "completed",
        "started_at": "2024-01-15T10:01:00",
        "completed_at": "2024-01-15T10:01:00",
        "latency_ms": 310,
    }


def failed_tool_trace_dict() -> dict:
    """ToolTrace dict — transient tool failure with error detail."""
    return {
        "tool_trace_id": "tt_020",
        "job_id": "job_001",
        "event_id": "evt_031",
        "tool_name": "roi_generator",
        "tool_action": "generate_crop",
        "status": "failed",
        "error_code": "ARTIFACT_GENERATION_TIMEOUT",
        "error_message": "Crop generation exceeded 10s timeout.",
        "started_at": "2024-01-15T10:03:00",
        "completed_at": "2024-01-15T10:03:10",
        "latency_ms": 10000,
    }


# ---------------------------------------------------------------------------
# Family result fixtures
# ---------------------------------------------------------------------------

def accepted_spine_defect_result_dict() -> dict:
    """FamilyResult dict — spine defect approved, Tier A, no review required."""
    return {
        "result_identity": {
            "family_result_id": "fr_spine_001",
            "job_id": "job_001",
            "lane_id": "lane_spine_defects_001",
            "created_at": "2024-01-15T10:10:00",
            "updated_at": "2024-01-15T10:10:00",
            "schema_version": "1.0",
        },
        "job_context": {
            "job_state_at_emit": "family_analysis_in_progress",
            "stage_id": "family_analysis",
            "roi_artifact_id": "roi_001",
            "source_image_id": "img_001",
            "checkpoint_id": None,
        },
        "family_scope": {
            "family_bucket": "spine_defects",
            "family_ruleset_version": "1.0",
            "family_subtype_hint": "spine_roll",
            "family_notes": None,
        },
        "existence_outcome": {
            "existence_status": "approved",
            "detector_status": "present",
            "challenger_status": "pass",
            "existence_confidence": 0.92,
            "existence_reason_codes": ["detector_high_confidence", "challenger_agree"],
        },
        "localization": {
            "localization_status": "stable",
            "normalized_box": [0.1, 0.05, 0.12, 0.95],
            "refined_box": [0.1, 0.05, 0.115, 0.95],
        },
        "challenge_outcome": {
            "challenge_final_state": "accepted_after_challenge",
            "challenge_reason_codes": ["detector_challenger_agree_on_existence"],
        },
        "severity_outcome": {
            "severity_state": "confirmed",
            "severity_label": "minor",
            "severity_score_1_to_10": 2.5,
            "severity_detector_label": "minor",
            "severity_challenger_label": "minor",
            "severity_reason_codes": ["one_level_agreement"],
        },
        "defect_detail": {
            "defect_notes": "Mild spine roll consistent with reading wear.",
            "collector_facing_notes": "Spine roll visible under raking light.",
        },
        "evidence_refs": {
            "source_image_ids": ["img_001"],
            "crop_artifact_ids": ["crop_spine_001"],
            "detector_artifact_ids": ["det_001"],
        },
        "trust_review": {
            "trust_tier": "tier_a",
            "human_review_eligible": False,
            "review_required": False,
        },
        "audit_refs": {
            "decision_ids": ["dec_001"],
            "event_ids": ["evt_010"],
        },
    }


def rejected_challenger_veto_result_dict() -> dict:
    """FamilyResult dict — existence rejected by challenger, Tier D."""
    return {
        "result_identity": {
            "family_result_id": "fr_corner_002",
            "job_id": "job_001",
            "lane_id": "lane_corner_edge_wear_001",
            "created_at": "2024-01-15T10:11:00",
            "updated_at": "2024-01-15T10:11:00",
            "schema_version": "1.0",
        },
        "job_context": {
            "job_state_at_emit": "family_analysis_in_progress",
            "stage_id": "family_analysis",
            "roi_artifact_id": "roi_002",
            "source_image_id": "img_001",
        },
        "family_scope": {
            "family_bucket": "corner_edge_wear",
            "family_ruleset_version": "1.0",
        },
        "existence_outcome": {
            "existence_status": "rejected",
            "detector_status": "maybe_present",
            "challenger_status": "fail",
            "existence_confidence": 0.28,
            "existence_reason_codes": ["challenger_veto", "low_detector_confidence"],
        },
        "localization": {
            "localization_status": "not_applicable",
        },
        "challenge_outcome": {
            "challenge_final_state": "rejected_by_challenge",
            "challenge_reason_codes": ["challenger_veto"],
            "impostor_hypothesis": "Shadow artifact misidentified as corner wear.",
        },
        "severity_outcome": {
            "severity_state": "not_run",
        },
        "trust_review": {
            "trust_tier": "tier_d",
            "human_review_eligible": False,
            "review_required": False,
        },
        "audit_refs": {
            "decision_ids": ["dec_002"],
        },
    }


def unstable_localization_review_required_result_dict() -> dict:
    """FamilyResult dict — existence approved but localization unstable → Tier C, review required."""
    return {
        "result_identity": {
            "family_result_id": "fr_crease_003",
            "job_id": "job_001",
            "lane_id": "lane_crease_fold_defects_001",
            "created_at": "2024-01-15T10:12:00",
            "updated_at": "2024-01-15T10:12:00",
            "schema_version": "1.0",
        },
        "job_context": {
            "job_state_at_emit": "family_analysis_in_progress",
            "stage_id": "family_analysis",
            "roi_artifact_id": "roi_003",
            "source_image_id": "img_001",
        },
        "family_scope": {
            "family_bucket": "crease_fold_defects",
            "family_ruleset_version": "1.0",
        },
        "existence_outcome": {
            "existence_status": "approved_with_caution",
            "detector_status": "present",
            "challenger_status": "pass_with_caution",
            "existence_confidence": 0.65,
            "existence_reason_codes": ["detector_moderate_confidence", "localization_unstable"],
        },
        "localization": {
            "localization_status": "unstable_review_required",
            "normalized_box": [0.3, 0.2, 0.7, 0.6],
            "localization_reason_codes": ["localization_unstable"],
            "geometry_notes": "Bounding box shifts >15% between model runs.",
        },
        "challenge_outcome": {
            "challenge_final_state": "escalated_by_challenge",
            "challenge_reason_codes": ["localization_unstable"],
        },
        "severity_outcome": {
            "severity_state": "review_required",
            "severity_label": "moderate",
            "severity_score_1_to_10": 5.0,
            "severity_detector_label": "minor",
            "severity_challenger_label": "moderate",
            "severity_reason_codes": ["severity_disagreement_one_level"],
        },
        "trust_review": {
            "trust_tier": "tier_c",
            "human_review_eligible": True,
            "review_required": True,
            "review_reason_codes": ["localization_unstable"],
        },
        "audit_refs": {
            "decision_ids": ["dec_003"],
        },
    }


# ---------------------------------------------------------------------------
# Review packet fixtures
# ---------------------------------------------------------------------------

def _base_review_packet_dict(packet_id: str, job_id: str = "job_001") -> dict:
    """Shared base for review packet dicts."""
    return {
        "review_packet_identity": {
            "review_packet_id": packet_id,
            "job_id": job_id,
            "created_at": "2024-01-15T10:30:00",
            "updated_at": "2024-01-15T10:30:00",
            "schema_version": "1.0",
        },
        "job_context": {
            "job_state_at_create": "awaiting_human_review",
            "stage_id": "human_review",
            "lane_id": "lane_spine_defects_001",
            "family_bucket": "spine_defects",
            "source_image_id": "img_001",
        },
        "subject": {
            "subject_type": "family_result",
            "subject_id": "fr_spine_001",
        },
        "machine_result_refs": {
            "primary_family_result_id": "fr_spine_001",
        },
        "evidence_bundle": {
            "source_image_ids": ["img_001"],
            "tight_crop_artifact_ids": ["crop_spine_001"],
            "review_trigger_reason_codes": ["localization_unstable"],
        },
        "review_trigger": {
            "review_reason_codes": ["localization_unstable"],
            "review_priority": "normal",
        },
    }


def approved_as_is_review_packet_dict() -> dict:
    """ReviewPacket dict — reviewer approves machine result as-is."""
    base = _base_review_packet_dict("rp_001")
    base["review_workflow"] = {
        "review_status": "completed",
        "assigned_reviewer_id": "reviewer_001",
        "assigned_at": "2024-01-15T10:35:00",
        "started_at": "2024-01-15T10:36:00",
        "completed_at": "2024-01-15T10:40:00",
    }
    base["review_resolution"] = {
        "resolution_status": "approved_as_is",
        "reviewed_notes": "Spine roll confirmed; machine result accurate.",
    }
    base["canonicalization"] = {
        "canonical_source": "human_review_resolution",
        "canonical_family_result_id": "fr_spine_001",
        "canonicalized_at": "2024-01-15T10:40:00",
    }
    return base


def rejected_review_packet_dict() -> dict:
    """ReviewPacket dict — reviewer rejects the finding."""
    base = _base_review_packet_dict("rp_002")
    base["review_workflow"] = {
        "review_status": "completed",
        "assigned_reviewer_id": "reviewer_001",
        "completed_at": "2024-01-15T11:00:00",
    }
    base["review_resolution"] = {
        "resolution_status": "rejected",
        "reviewed_notes": "Finding is print artifact, not physical defect.",
    }
    base["canonicalization"] = {
        "canonical_source": "human_review_resolution",
        "canonicalized_at": "2024-01-15T11:00:00",
    }
    return base


def corrected_severity_review_packet_dict() -> dict:
    """ReviewPacket dict — reviewer corrects severity label and score."""
    base = _base_review_packet_dict("rp_003")
    base["review_workflow"] = {
        "review_status": "completed",
        "assigned_reviewer_id": "reviewer_002",
        "completed_at": "2024-01-15T11:30:00",
    }
    base["review_resolution"] = {
        "resolution_status": "corrected",
        "reviewed_severity_label": "major",
        "reviewed_severity_score_1_to_10": 7.5,
        "reviewed_notes": "Severity under-called; spine roll is substantial.",
    }
    base["canonicalization"] = {
        "canonical_source": "human_review_resolution",
        "canonicalized_at": "2024-01-15T11:30:00",
    }
    return base


def better_image_requested_review_packet_dict() -> dict:
    """ReviewPacket dict — reviewer requests better image (unresolved for now)."""
    base = _base_review_packet_dict("rp_004")
    base["review_workflow"] = {
        "review_status": "better_image_requested",
        "assigned_reviewer_id": "reviewer_001",
    }
    base["review_resolution"] = {
        "resolution_status": "better_image_requested",
        "reviewed_notes": "Image too dark to confirm spine roll extent.",
    }
    return base
