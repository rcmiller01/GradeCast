/**
 * Premium Job — type definitions.
 *
 * State machine:
 *
 *   SYNC_PENDING
 *     ↓ (sync worker picks up, starts uploading)
 *   SYNC_UPLOADING
 *     ↓ (all images PUT to S3)
 *   SYNC_SUBMITTED   ← POST /premium/jobs/finalize accepted
 *     ↓
 *   FINAL_RUNNING    ← server VLM worker is executing
 *     ↓
 *   FINAL_COMPLETE   ← final_result available
 *     ↓ (or any step fails)
 *   FINAL_FAILED
 *
 *   SYNC_STALE parks local-only records that exhausted retries or were
 *   explicitly dismissed from diagnostics. They are retained for inspection.
 *
 * Local inference runs concurrently and independently of this state machine.
 * It populates local_result before the job is ever synced.
 */

import type { ImageQualityReport } from './uploadQuality';

// ---------------------------------------------------------------------------
// Slot names (4 required for the new premium workflow)
// ---------------------------------------------------------------------------

export const PREMIUM_SLOTS = [
    'front_cover',
    'back_cover',
    'angled_front',
    'back_angled',
    'centerfold',
] as const;

export type PremiumSlot = (typeof PREMIUM_SLOTS)[number];

export const SLOT_LABELS: Record<PremiumSlot, string> = {
    front_cover: 'Front Cover',
    back_cover: 'Back Cover',
    angled_front: 'Front Cover (Angled)',
    back_angled: 'Back Cover (Angled)',
    centerfold: 'Centerfold / Staple',
};

export const SLOT_HINTS: Record<PremiumSlot, string> = {
    front_cover: 'Square-on, flat. Primary defect detection.',
    back_cover: 'Square-on, flat. Full rear view.',
    angled_front:
        'Hold at ~30° angle toward light to reveal spine roll, embossing and spine stress.',
    back_angled: 'Hold the back at ~30° toward light to reveal hidden creases.',
    centerfold: 'Open to centerfold — captures staple condition and interior detachment.',
};

// ---------------------------------------------------------------------------
// Sync / finalization status
// ---------------------------------------------------------------------------

export type SyncStatus =
    | 'SYNC_PENDING'
    | 'SYNC_UPLOADING'
    | 'SYNC_SUBMITTED'
    | 'FINAL_RUNNING'
    | 'FINAL_COMPLETE'
    | 'FINAL_FAILED'
    | 'SYNC_STALE';

export const TERMINAL_SYNC_STATUSES: SyncStatus[] = ['FINAL_COMPLETE', 'FINAL_FAILED'];

export type LocalInferenceStatus = 'idle' | 'running' | 'complete' | 'failed';

export type PremiumSlotStorageSource = 'capture_buffer' | 'cover_blob';
export type PremiumJobMode = 'premium_grade' | 'audit_single';
export type PremiumPipelineAction = 'grading' | 'auditing';

// ---------------------------------------------------------------------------
// Captured slot record (stored in IndexedDB; images in OPFS/Cache)
// ---------------------------------------------------------------------------

export interface CapturedSlot {
    slot: PremiumSlot;
    /** OPFS file name (relative to the job's OPFS directory).  Used to retrieve bytes later. */
    opfs_filename: string;
    /** Where the sync worker should load image bytes from. Defaults to capture_buffer. */
    storage_source?: PremiumSlotStorageSource;
    /** Cover blob ref id when storage_source is cover_blob. */
    cover_blob_id?: string;
    /** SHA-256 hex hash of the raw image bytes (used for de-dup / integrity). */
    hash: string;
    captured_at: number; // epoch ms
    /** Set after successful S3 PUT */
    s3_key?: string;
    uploaded: boolean;
    /** MIME type */
    content_type: string;
    /** Size in bytes */
    size_bytes: number;
    /** Recorded upload-time quality verdict and acknowledgment provenance. */
    quality_gate?: ImageQualityReport;
}

// ---------------------------------------------------------------------------
// Local inference schema (YOLO + Mask2Former on-device)
// ---------------------------------------------------------------------------

export interface YoloDetection {
    defect_type: string;
    bbox: [number, number, number, number]; // [x1, y1, x2, y2] normalised 0-1
    confidence: number;
    slot: PremiumSlot;
}

export interface Mask2FormerSummary {
    defect_type: string;
    mask_present: boolean;
    mask_iou: number;
    confidence: number;
    slot: PremiumSlot;
}

export interface DerivedDefect {
    id: string;
    defect_type: string;
    severity: 'negligible' | 'minor' | 'moderate' | 'major' | 'severe';
    confidence: number;
    bbox: [number, number, number, number];
    slot: PremiumSlot;
    pressable: boolean;
    source: string;
    detector_confidence?: number | null;
    pre_fusion_confidence?: number | null;
    post_fusion_confidence?: number | null;
    vlm_confidence_adjustment?: number | null;
    vlm_adjusted_confidence?: number | null;
    consensus_group_id?: string | null;
    proposal_sources?: string[];
    proposal_source_count?: number | null;
    fused_group_size?: number | null;
    clean_reference_vlm?: Record<string, unknown> | null;
    grade_eligible?: boolean | null;
    needs_human_review?: boolean | null;
    human_review_reason_codes?: string[];
    geometry_snap_applied?: boolean | null;
    geometry_snap_source?: string | null;
    geometry_snap_original_bbox?: [number, number, number, number] | null;
    geometry_snap_reason?: string | null;
    audit_auto_accept?: boolean | null;
    auto_accept_policy_version?: string | null;
    auto_accept_reason?: string | null;
    auto_accept_accept_rate?: number | null;
    auto_accept_labeled_samples?: number | null;
    auto_accept_min_confidence?: number | null;
    auto_accept_training_export_eligible?: boolean | null;
    auto_accept_training_min_confidence?: number | null;
    auto_accept_severity_gate_passed?: boolean | null;
    severity_required?: boolean | null;
    qa_sample?: boolean | null;
    /** Optional: mask data (RLE or base64) from Mask2Former */
    mask_rle?: string;
}

/** Local pipeline result (YOLO + Mask2Former running on device). */
export interface LocalPremiumResult {
    schema_version: '1.0';
    job_id: string;
    pipeline: 'yolo_mask2former_local';
    pipeline_version: string;
    generated_at: number; // epoch ms
    slots_processed: PremiumSlot[];
    yolo_detections: YoloDetection[];
    mask2former_summaries: Mask2FormerSummary[];
    derived_defects: DerivedDefect[];
    current_grade_estimate: number;
    potential_grade_estimate: number;
    confidence: number;
    is_stub: boolean;
}

// ---------------------------------------------------------------------------
// Comic identity / slab metadata (server-side intake OCR — additive,
// WO-2026-07-17-A). Mirrors app/models/premium.py's ComicIssueIdentity,
// SlabMetadata, CoverIdentityEvidence, IdentityMatchVerdict, and
// MetadataFieldEdit as surfaced (snake_case, no alias) inside
// WorkspaceReadModel.metadata on GET /premium/jobs/{job_id}.
// ---------------------------------------------------------------------------

export type IdentitySource =
    | 'user_submitted'
    | 'label_ocr'
    | 'cover_ocr'
    | 'cert_lookup'
    | 'filename'
    | string;

export interface ComicIssueIdentity {
    series_name?: string | null;
    issue_number?: string | null;
    publisher?: string | null;
    year?: number | null;
    source?: IdentitySource;
    verification_state?: string;
    gcd_issue_id?: number | null;
    gcd_series_id?: number | null;
    needs_user_confirmation?: boolean;
    notes?: string | null;
}

export interface SlabCertLookupEvidence {
    status?: string;
    cert_no?: string | null;
    service?: string | null;
    title?: string | null;
    issue_no?: string | null;
    publisher?: string | null;
    issue_date?: string | null;
    grade?: string | null;
    page_quality?: string | null;
    restoration?: string | null;
    error?: string | null;
    filled_fields?: string[];
    raw?: Record<string, unknown>;
    summary_text?: string | null;
}

export interface SlabMetadata {
    is_slabbed?: boolean;
    slab_service?: string | null;
    cert_no?: string | null;
    label_grade?: string | null;
    label_page_quality?: string | null;
    label_restoration?: string | null;
    label_variant_notes?: string[];
    label_raw_lines?: string[];
    label_confidence?: number | null;
    metadata_source?: string | null;
    grade_mismatch?: boolean;
    label_crop_paths?: Record<string, string>;
    rejected_cert_candidates?: string[];
    cert_lookup?: SlabCertLookupEvidence | null;
    cert_lookup_mismatches?: string[];
}

export interface CoverIdentityEvidence {
    series_title?: string;
    issue_number?: string;
    publisher?: string;
    cover_date?: string;
    cover_price?: string;
    variant_notes?: string;
    raw_lines?: string[];
    field_confidence?: Record<string, number>;
    mode_used?: string;
    low_trust_fields?: string[];
}

export interface IdentityMatchVerdict {
    verdict?: string;
    confidence?: number;
    matched_elements?: string[];
    mismatch_reasons?: string[];
    model?: string;
    latency_ms?: number;
    error?: string | null;
}

/**
 * Tracked user edit to a single identity/slab_metadata field. Mirrors
 * app.models.premium.MetadataFieldEdit — reused as-is (not reinvented) by
 * the audit-session metadata ledger (WO-2026-07-17-A/B).
 */
export interface MetadataFieldEdit {
    field: string;
    original_value?: string | null;
    original_source?: string | null;
    new_value?: string | null;
    edited_by?: string | null;
    edited_at?: string | null;
}

/**
 * MetadataConfirmation projection carried as FinalPremiumResult.metadata
 * (app/core/workspace_read_model.py's MetadataConfirmation, dumped without
 * aliasing). identity/slab_metadata/cover_identity_evidence/
 * identity_match_verdict/metadata_edits are all None/[] when no intake stage
 * ran (flag-off) — additive, never required.
 */
export interface PremiumResultMetadata {
    comic_id?: string;
    title?: string | null;
    issue_number?: string | null;
    publisher?: string | null;
    year?: string | null;
    variant?: string | null;
    view_type?: string;
    views_captured?: string[];
    page_quality?: string | null;
    identity?: ComicIssueIdentity | null;
    slab_metadata?: SlabMetadata | null;
    metadata_edits?: MetadataFieldEdit[];
    cover_identity_evidence?: CoverIdentityEvidence | null;
    identity_match_verdict?: IdentityMatchVerdict | null;
    confirmed?: boolean;
}

// ---------------------------------------------------------------------------
// Final server result (VLM enrichment)
// ---------------------------------------------------------------------------

export interface VlmAssessment {
    overall_impression: string;
    page_quality: string;
    grade_modifier: number;
    missed_defects: DerivedDefect[];
    severity_overrides: Array<{ defect_id: string; new_severity: string }>;
}

export interface FinalDefect extends DerivedDefect {
    vlm_verified: boolean;
    vlm_description?: string;
    mask_iou?: number;
}

export interface PressingAnalysis {
    recommendation: 'recommended' | 'possible' | 'not_recommended' | 'uncertain';
    pressable_defects: number;
    non_pressable_defects: number;
    grade_lift_estimate: number;
}

export interface BouncerHealth {
    m2f_selected: number;
    m2f_kept: number;
    m2f_rejected: number;
    rejection_rate: number;
}

export interface PremiumReadModelDefect {
    id: string;
    defect_type: string;
    family: string;
    trust_tier?: string;
    view: string;
    location?: string;
    bbox: number[];
    severity_label: string;
    severity_score: number;
    confidence: number;
    color_break?: boolean;
    depth_assessment?: string | null;
    pressing_difficulty?: string | null;
    detection_sources?: string[];
    proposal_sources?: string[];
    proposal_source_count?: number;
    fused_group_size?: number;
    geometry_snap_applied?: boolean;
    geometry_snap_source?: string | null;
    geometry_snap_reason?: string | null;
    crop_artifact_ref?: string | null;
    clean_reference_vlm?: Record<string, unknown> | null;
    grade_eligible?: boolean | null;
    needs_human_review?: boolean | null;
    /** Model-authored prose is preserved for audits, but never rendered by WO-B. */
    notes?: string | null;
    vlm_description?: string | null;
    vlm_visual_evidence?: string | null;
}

export interface PremiumWorstDefect {
    defect_id: string;
    defect_type: string;
    family: string;
    severity_label: string;
    severity_score: number;
    grade_impact: number;
}

export interface PremiumGradeReport {
    comic_id?: string;
    current_grade?: string | number | null;
    potential_grade?: string | number | null;
    grade_confidence?: number | null;
    grade_range?: [number, number] | null;
    grading_status?: string;
    audit_lock_required?: boolean;
    audit_locked?: boolean;
    dimension_scores?: Record<string, number>;
    breakdown_by_category?: Array<{
        category: string;
        dimension_score: number;
        deduction: number;
        worst_defect_types?: string[];
    }>;
    worst_defects?: PremiumWorstDefect[];
    defects_accepted?: number;
    defects_pending_review?: number;
    views_analyzed?: number;
    analysis_complete?: boolean;
    pressing_recommendation?: string | null;
    pressing_improvement?: number | null;
    pressable_defect_ids?: string[];
    non_pressable_defect_ids?: string[];
    estimated_current_value?: number | null;
    estimated_pressed_value?: number | null;
    estimated_pressing_cost?: number | null;
    estimated_grading_fee?: number | null;
    pressing_roi_percentage?: number | null;
    caps_applied?: string[];
    warnings?: string[];
    provenance?: {
        model_refs?: Record<string, string>;
        policy_version?: string | null;
    } | null;
}

/**
 * Final server-authoritative result.
 *
 * New jobs use the canonical workspace read-model fields. Legacy raw-pipeline
 * fields remain optional so old IndexedDB records still render safely.
 */
export interface FinalPremiumResult {
    schema_version?: string;
    job_id?: string;
    pipeline?: string;
    pipeline_action?: PremiumPipelineAction;
    grade_scope?: 'full_book' | 'audit_only' | string;
    grading_status?: 'complete' | 'not_requested' | string;
    pipeline_version?: string;
    auto_accept_summary?: {
        policy_version?: string | null;
        evaluated: number;
        accepted: number;
        rejected: number;
        families: Record<string, {
            evaluated: number;
            accepted: number;
            rejected_by_reason: Record<string, number>;
        }>;
    } | null;
    generated_at?: number; // epoch seconds (server)
    comic_title?: string;
    issue_number?: string;
    slots_processed?: string[];
    current_grade?: number;
    potential_grade?: number;
    grade_confidence?: number;
    grade_confidence_status?: 'normal' | 'degraded_no_vlm' | string;
    grade_label?: string;
    defects?: FinalDefect[];
    defect_count?: number;
    pressable_defect_count?: number;
    vlm_assessment?: VlmAssessment;
    pressing_analysis?: PressingAnalysis;
    bouncer_health?: BouncerHealth;
    is_stub?: boolean;
    /** MetadataConfirmation projection (title/issue/identity/slab_metadata/etc). Additive, WO-2026-07-17-A/B. */
    metadata?: PremiumResultMetadata;
    accepted_defects?: {
        total_count?: number;
        families?: Array<{ family: string; defects: PremiumReadModelDefect[] }>;
        items?: PremiumReadModelDefect[];
    };
    review_required?: {
        total_count?: number;
        items?: Array<Record<string, unknown> & {
            grade_eligible?: boolean | null;
            needs_human_review?: boolean | null;
        }>;
    };
    set_aside_summary?: {
        total_count?: number;
        reasons?: Record<string, number>;
    };
    notes_and_severities?: {
        items?: Array<Record<string, unknown>>;
    };
    grade_report?: PremiumGradeReport;
    provenance?: {
        model_refs?: Record<string, string>;
        policy_version?: string | null;
    };
}

// ---------------------------------------------------------------------------
// Master job record (persisted in IndexedDB as lightweight metadata)
// ---------------------------------------------------------------------------

export interface PremiumJobRecord {
    /** UUID — authoritative identifier */
    job_id: string;
    created_at: number; // epoch ms
    updated_at: number; // epoch ms
    /** Comic metadata */
    comic_title: string;
    issue_number: string;
    /** GCD catalog ID from disambiguation (optional) */
    comic_catalog_id?: string;
    /** comic_key = slug(title) + "_#" + issue_number (used in S3 key) */
    comic_key: string;
    /** Per-slot capture info (image refs in OPFS; NOT the actual bytes) */
    slots: Partial<Record<PremiumSlot, CapturedSlot>>;
    source?: 'premium_upload' | 'cover_import';
    job_mode?: PremiumJobMode;
    pipeline_action?: PremiumPipelineAction;
    cover_import_batch_id?: string;
    cover_import_pair_id?: string;
    /** On-device inference state */
    local_inference_status: LocalInferenceStatus;
    local_result?: LocalPremiumResult;
    /** Server sync/finalization state */
    finalization_status: SyncStatus;
    finalization_attempts: number;
    triage_stage?: string;
    triage_candidates_total?: number;
    triage_candidates_remaining?: number;
    last_error?: string;
    /** Set when an imported audit job has been saved/linked to collection. */
    audit_consumed_at?: number;
    audit_collection_item_id?: string;
    /** Populated by polling once finalization completes */
    final_result?: FinalPremiumResult;
    pipeline_version: string;
}
