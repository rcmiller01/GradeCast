import { getCoverImportPair, updateCoverImportPair } from '../db/coverImportDB';
import { fetchJobImageBlob, getJobStatus, getPremiumJobImportReadyResults } from '../api/premiumJobsApi';
import { authFetch } from '../api/apiClient';
import type { JobStatusResponse } from '../api/premiumJobsApi';
import { getAllPremiumJobs, savePremiumJob } from '../db/premiumJobDB';
import { loadCoverBlobAsObjectURL } from './coverBlobStore';
import type {
  AuditCase,
  AuditCaseMetadata,
  AuditProposal,
  AuditSourceModels,
  AuditView,
  PageColor,
} from '../types/audit';
import type {
  CapturedSlot,
  FinalDefect,
  FinalPremiumResult,
  MetadataFieldEdit,
  PremiumJobRecord,
  PremiumResultMetadata,
  PremiumSlot,
  SyncStatus,
} from '../types/premiumJob';
import type { Defect } from '../types/nodeTypes';
import {
  CANONICAL_DEFECT_TYPES,
  normalizeDefectType,
  type CanonicalDefectType,
} from '../utils/defectNormalization';
import { pageColorFromQuality } from '../utils/pageColor';

export interface CoverImportAuditProjectionResult {
  cases: AuditCase[];
  importedJobCount: number;
  importedSessionCount: number;
  skippedJobCount: number;
}

const COVER_BLOB_URI_PREFIX = 'cover_blob:';
const JOB_IMAGE_URI_PREFIX = 'job_image:';
const CAPTURE_ASSET_URI_PREFIX = 'capture_asset:';
const SERVER_IMPORT_READY_LIMIT = 10;
const canonicalDefects = new Set<string>(CANONICAL_DEFECT_TYPES);

type ImportableFinalResult = FinalPremiumResult & {
  model_versions?: Record<string, unknown>;
  warnings?: string[];
  telemetry_snapshot?: Record<string, unknown>;
  accepted_defects?: {
    items?: ReadModelDefect[];
  };
  review_required?: {
    items?: ReadModelDefect[];
  };
  grade_report?: {
    current_grade?: string | number | null;
    potential_grade?: string | number | null;
    grade_confidence?: number | null;
  };
  // metadata (title/issue_number/page_quality/identity/slab_metadata/etc) is
  // declared on FinalPremiumResult itself (PremiumResultMetadata) — no local
  // override needed here (WO-2026-07-17-B).
  notes_and_severities?: {
    items?: ReadModelNote[];
  };
  provenance?: {
    model_refs?: Record<string, string>;
    policy_version?: string | null;
  };
};

interface ReadModelDefect {
  id?: string;
  defect_type?: string;
  view?: string;
  bbox?: [number, number, number, number] | number[];
  confidence?: number;
  severity_label?: string;
  severity_score?: number;
  color_break?: boolean;
  notes?: string | null;
  vlm_description?: string | null;
  gemma_description?: string | null;
  vlm_judge_attempted?: boolean;
  vlm_verdict?: string | null;
  vlm_visual_evidence?: string | null;
  vlm_review_reasons?: string[];
  vlm_box_fit?: string | null;
  vlm_box_edit_hint?: string | null;
  vlm_box_edit_recommended?: boolean | null;
  vlm_box_edit_reason?: string | null;
  vlm_corrected_bbox_xywh?: number[] | null;
  vlm_original_bbox?: number[] | null;
  vlm_corrected_bbox?: number[] | null;
  vlm_bbox_edit_applied?: boolean | null;
  vlm_bbox_edit_source?: string | null;
  vlm_bbox_edit_verified?: boolean | null;
  vlm_bbox_edit_verification_required?: boolean | null;
  vlm_bbox_edit_iou?: number | null;
  vlm_bbox_edit_area_ratio?: number | null;
  vlm_bbox_edit_center_shift_px?: number | null;
  vlm_bbox_edit_ignored_reason?: string | null;
  vlm_bbox_edit_verification_reason?: string | null;
  family?: string;
  trust_tier?: string;
  grade_eligible?: boolean | null;
  needs_human_review?: boolean | null;
  human_review_reason_codes?: string[];
  detection_sources?: string[];
  consensus_group_id?: string | null;
  proposal_sources?: string[];
  proposal_source_count?: number;
  fused_group_size?: number;
  detector_confidence?: number | null;
  pre_fusion_confidence?: number | null;
  post_fusion_confidence?: number | null;
  vlm_confidence_adjustment?: number | null;
  vlm_adjusted_confidence?: number | null;
  clean_reference_vlm?: Record<string, unknown> | null;
  resolution_mode?: string | null;
  audit_import_run_id?: string | null;
  live_preaccept?: boolean | null;
  pre_accept_policy_version?: string | null;
  pre_accept_reason?: string | null;
  view_resolution_mode?: string | null;
  detector_native_width?: number | null;
  detector_native_height?: number | null;
  detector_working_width?: number | null;
  detector_working_height?: number | null;
  detector_used_native_image?: boolean | null;
  audit_auto_accept?: boolean | null;
  auto_accept_policy_version?: string | null;
  auto_accept_reason?: string | null;
  auto_accept_min_confidence?: number | null;
  auto_accept_accept_rate?: number | null;
  auto_accept_labeled_samples?: number | null;
  auto_accept_training_export_eligible?: boolean | null;
  auto_accept_training_min_confidence?: number | null;
  auto_accept_severity_gate_passed?: boolean | null;
  severity_required?: boolean | null;
  qa_sample?: boolean | null;
}

interface ReadModelNote {
  defect_id?: string;
  combined_note?: string | null;
  vlm_note?: string | null;
  vlm_visual_evidence?: string | null;
  vlm_review_reasons?: string[];
  gemma_note?: string | null;
  clean_reference_note?: string | null;
}

type AuditImportDefect = FinalDefect & {
  view?: string;
  source?: string;
  detection_source?: string;
  color_break?: boolean;
  notes?: string | null;
  detectionSources?: string[];
  detection_sources?: string[];
  proposal_sources?: string[];
  proposal_source_count?: number;
  fused_group_size?: number;
  consensus_group_id?: string | null;
  detector_confidence?: number | null;
  pre_fusion_confidence?: number | null;
  post_fusion_confidence?: number | null;
  vlm_confidence_adjustment?: number | null;
  vlm_adjusted_confidence?: number | null;
  clean_reference_vlm?: Record<string, unknown> | null;
  gemma_description?: string | null;
  vlm_judge_attempted?: boolean;
  vlm_verdict?: string | null;
  vlm_visual_evidence?: string | null;
  vlm_review_reasons?: string[];
  vlm_box_fit?: string | null;
  vlm_box_edit_hint?: string | null;
  vlm_box_edit_recommended?: boolean | null;
  vlm_box_edit_reason?: string | null;
  vlm_corrected_bbox_xywh?: number[] | null;
  vlm_original_bbox?: number[] | null;
  vlm_corrected_bbox?: number[] | null;
  vlm_bbox_edit_applied?: boolean | null;
  vlm_bbox_edit_source?: string | null;
  vlm_bbox_edit_verified?: boolean | null;
  vlm_bbox_edit_verification_required?: boolean | null;
  vlm_bbox_edit_iou?: number | null;
  vlm_bbox_edit_area_ratio?: number | null;
  vlm_bbox_edit_center_shift_px?: number | null;
  vlm_bbox_edit_ignored_reason?: string | null;
  vlm_bbox_edit_verification_reason?: string | null;
  grade_eligible?: boolean | null;
  needs_human_review?: boolean | null;
  human_review_reason_codes?: string[];
  resolution_mode?: string | null;
  audit_import_run_id?: string | null;
  live_preaccept?: boolean | null;
  pre_accept_policy_version?: string | null;
  pre_accept_reason?: string | null;
  view_resolution_mode?: string | null;
  detector_native_width?: number | null;
  detector_native_height?: number | null;
  detector_working_width?: number | null;
  detector_working_height?: number | null;
  detector_used_native_image?: boolean | null;
  dino_anomaly_rank?: number;
  dino_anomaly_score?: number;
  dino_anomaly_percentile?: number;
  dino_component_pad?: number;
  dino_model_id?: string;
  dino_proposal_mode?: string;
  dino_tile_count?: number;
  dino_tile_indices?: number[];
};

function nowIso(): string {
  return new Date().toISOString();
}

function coverBlobUri(id: string): string {
  return `${COVER_BLOB_URI_PREFIX}${id}`;
}

function coverBlobIdFromUri(uri?: string | null): string | null {
  if (!uri?.startsWith(COVER_BLOB_URI_PREFIX)) return null;
  return uri.slice(COVER_BLOB_URI_PREFIX.length) || null;
}

function jobImageUri(jobId: string, slot: PremiumSlot): string {
  return `${JOB_IMAGE_URI_PREFIX}${jobId}:${slot}`;
}

function jobImageRefFromUri(uri?: string | null): { jobId: string; slot: PremiumSlot } | null {
  if (!uri?.startsWith(JOB_IMAGE_URI_PREFIX)) return null;
  const raw = uri.slice(JOB_IMAGE_URI_PREFIX.length);
  const match = raw.match(/^(.+):(front_cover|back_cover|angled_front|back_angled|centerfold)$/);
  if (!match) return null;
  return { jobId: match[1], slot: match[2] as PremiumSlot };
}

function captureAssetRefFromUri(uri?: string | null): { submissionId: string; assetId: string } | null {
  if (!uri?.startsWith(CAPTURE_ASSET_URI_PREFIX)) return null;
  const match = uri.slice(CAPTURE_ASSET_URI_PREFIX.length).match(/^([^:]+):([^:]+)$/);
  return match ? { submissionId: match[1], assetId: match[2] } : null;
}

function auditViewForSlot(slot?: string): AuditView | null {
  if (slot === 'front_cover' || slot === 'front_flat') return 'front_flat';
  if (slot === 'back_cover' || slot === 'back_flat') return 'back_flat';
  if (slot === 'angled_front' || slot === 'front_angled') return 'front_angled';
  if (slot === 'back_angled') return 'back_angled';
  if (slot === 'centerfold') return 'centerfold';
  return null;
}

function slotForAuditView(view: AuditView): PremiumSlot {
  const slots: Record<AuditView, PremiumSlot> = {
    front_flat: 'front_cover',
    back_flat: 'back_cover',
    front_angled: 'angled_front',
    back_angled: 'back_angled',
    centerfold: 'centerfold',
  };
  return slots[view];
}

function auditViewsForJob(job: PremiumJobRecord, result: ImportableFinalResult): AuditView[] {
  const views: AuditView[] = [];
  const slotsProcessed = new Set((result.slots_processed ?? []).map(String));
  if (job.slots.front_cover || slotsProcessed.has('front_cover') || slotsProcessed.has('front_flat')) {
    views.push('front_flat');
  }
  if (job.slots.back_cover || slotsProcessed.has('back_cover') || slotsProcessed.has('back_flat')) {
    views.push('back_flat');
  }
  if (job.slots.angled_front || slotsProcessed.has('angled_front') || slotsProcessed.has('front_angled')) {
    views.push('front_angled');
  }
  if (job.slots.back_angled || slotsProcessed.has('back_angled')) {
    views.push('back_angled');
  }
  if (job.slots.centerfold || slotsProcessed.has('centerfold')) {
    views.push('centerfold');
  }
  return views.length > 0 ? views : ['front_flat', 'back_flat'];
}

function epochMs(value: number | undefined): number {
  if (!value || !Number.isFinite(value)) return Date.now();
  return value < 1_000_000_000_000 ? value * 1000 : value;
}

function contentTypeForImageKey(key: string): string {
  const lower = key.toLowerCase();
  if (lower.endsWith('.png')) return 'image/png';
  if (lower.endsWith('.webp')) return 'image/webp';
  if (lower.endsWith('.heic')) return 'image/heic';
  if (lower.endsWith('.heif')) return 'image/heif';
  return 'image/jpeg';
}

function slotRecordsFromImageKeys(
  imageS3Keys: Record<string, string>,
  capturedAt: number,
): Partial<Record<PremiumSlot, CapturedSlot>> {
  const slots: Partial<Record<PremiumSlot, CapturedSlot>> = {};
  for (const [rawSlot, s3Key] of Object.entries(imageS3Keys)) {
    if (
      rawSlot !== 'front_cover' &&
      rawSlot !== 'back_cover' &&
      rawSlot !== 'angled_front' &&
      rawSlot !== 'back_angled' &&
      rawSlot !== 'centerfold'
    ) {
      continue;
    }
    const slot = rawSlot as PremiumSlot;
    slots[slot] = {
      slot,
      opfs_filename: '',
      hash: '',
      captured_at: capturedAt,
      s3_key: s3Key,
      uploaded: true,
      content_type: contentTypeForImageKey(s3Key),
      size_bytes: 0,
    };
  }
  return slots;
}

function serverJobRecordFromStatus(status: JobStatusResponse): PremiumJobRecord | null {
  if (status.status_final !== 'FINAL_COMPLETE' || !status.final_result) return null;
  const result = status.final_result as ImportableFinalResult;
  const createdAt = epochMs(status.created_at);
  return {
    job_id: status.job_id,
    created_at: createdAt,
    updated_at: epochMs(status.updated_at),
    comic_title: status.comic_title || result.comic_title || result.metadata?.title || 'Imported Comic',
    issue_number: status.issue_number || result.issue_number || result.metadata?.issue_number || '',
    comic_key: `${status.comic_title || status.job_id}_#${status.issue_number || 'unknown'}`,
    slots: slotRecordsFromImageKeys(status.image_s3_keys ?? {}, createdAt),
    source: 'cover_import',
    job_mode: status.job_mode ?? 'audit_single',
    pipeline_action: status.pipeline_action ?? 'auditing',
    cover_import_batch_id: 'server-import-history',
    local_inference_status: 'idle',
    finalization_status: 'FINAL_COMPLETE',
    finalization_attempts: 0,
    last_error: undefined,
    final_result: status.final_result,
    pipeline_version: status.pipeline_version || result.pipeline_version || 'audit_single_bulk_import_v1',
  };
}

function jobImageRefFromAuditCase(auditCase: AuditCase): { jobId: string; slot: PremiumSlot } | null {
  const match = auditCase.id.match(
    /^audit:(.+):(front_flat|back_flat|front_angled|back_angled|centerfold)$/,
  );
  if (!match) return null;
  return {
    jobId: match[1],
    slot: slotForAuditView(match[2] as AuditView),
  };
}

function defectView(defect: FinalDefect): AuditView | null {
  const raw = (defect as FinalDefect & { view?: string }).view ?? defect.slot;
  return auditViewForSlot(raw);
}

function finiteNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null;
}

function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === 'string' && item.trim().length > 0);
}

function proposalSourceFromDefect(defect: AuditImportDefect): string {
  if (defect.detection_source) return defect.detection_source;
  if (defect.source) return defect.source;
  const firstSource = defect.proposal_sources?.[0] ?? defect.detection_sources?.[0] ?? defect.detectionSources?.[0];
  return firstSource || 'detector';
}

function cleanReferenceReason(cleanReference?: Record<string, unknown> | null): string | null {
  return nonEmptyString(cleanReference?.reason);
}

function hasVlmNotes(defect: AuditImportDefect): boolean {
  return Boolean(
    nonEmptyString(defect.vlm_description)
    || nonEmptyString(defect.notes)
    || nonEmptyString(defect.gemma_description)
    || nonEmptyString(defect.vlm_visual_evidence)
    || nonEmptyString(defect.vlm_verdict)
    || nonEmptyString(defect.vlm_box_fit)
    || nonEmptyString(defect.vlm_box_edit_reason)
    || cleanReferenceReason(defect.clean_reference_vlm)
    || defect.vlm_judge_attempted,
  );
}

function vlmNotesFromDefect(defect: AuditImportDefect, family: CanonicalDefectType, jobLabel: string): string {
  const boxParts = [
    defect.vlm_box_fit ? `fit=${defect.vlm_box_fit}` : null,
    nonEmptyString(defect.vlm_box_edit_reason),
  ].filter((part): part is string => Boolean(part));
  const parts = [
    nonEmptyString(defect.vlm_description),
    nonEmptyString(defect.notes),
    defect.vlm_verdict ? `VLM verdict: ${defect.vlm_verdict}` : null,
    defect.vlm_visual_evidence && defect.vlm_visual_evidence !== defect.vlm_description
      ? `VLM evidence: ${defect.vlm_visual_evidence}`
      : null,
    boxParts.length > 0 ? `VLM box: ${boxParts.join('; ')}` : null,
    defect.gemma_description && defect.gemma_description !== defect.vlm_description
      ? `Visual: ${defect.gemma_description}`
      : null,
    cleanReferenceReason(defect.clean_reference_vlm),
  ].filter((part): part is string => Boolean(part));

  if (parts.length > 0) {
    return Array.from(new Set(parts)).join('\n');
  }
  if (defect.vlm_judge_attempted) {
    return 'VLM judge attempted; no narrative note returned.';
  }
  return `Detected ${family.replace(/_/g, ' ')} from completed ${jobLabel}.`;
}

function dinoEvidenceFromDefect(defect: AuditImportDefect, index: number): AuditProposal['dino'] {
  const rank = finiteNumber(defect.dino_anomaly_rank);
  const score = finiteNumber(defect.dino_anomaly_score);
  const percentile = finiteNumber(defect.dino_anomaly_percentile);
  const componentPad = finiteNumber(defect.dino_component_pad);
  const tileCount = finiteNumber(defect.dino_tile_count);
  const hasSignal = rank !== null || score !== null || percentile !== null;
  if (!hasSignal) return undefined;

  return {
    rank: rank ?? index + 1,
    ...(score !== null ? { score } : {}),
    ...(percentile !== null ? { percentile } : {}),
    ...(componentPad !== null ? { componentPad } : {}),
    ...(defect.dino_model_id ? { model: defect.dino_model_id } : {}),
    ...(defect.dino_proposal_mode ? { proposalMode: defect.dino_proposal_mode } : {}),
    ...(tileCount !== null ? { tileCount } : {}),
    ...(Array.isArray(defect.dino_tile_indices) ? { tileIndices: defect.dino_tile_indices } : {}),
  };
}

function proposalEvidenceFromDefect(
  defect: AuditImportDefect,
  source: string,
  dino: AuditProposal['dino'],
): NonNullable<AuditProposal['vlm']['evidence']> {
  const detectorConfidence = finiteNumber(defect.detector_confidence);
  const preFusionConfidence = finiteNumber(defect.pre_fusion_confidence);
  const postFusionConfidence = finiteNumber(defect.post_fusion_confidence);
  const finalConfidence = finiteNumber(defect.confidence);
  const vlmConfidenceAdjustment = finiteNumber(defect.vlm_confidence_adjustment);
  const vlmAdjustedConfidence = finiteNumber(defect.vlm_adjusted_confidence);
  const proposalSources = defect.proposal_sources ?? defect.detection_sources ?? defect.detectionSources ?? [];
  const reviewReasons = Array.from(new Set([
    ...stringList(defect.human_review_reason_codes),
    ...autoAcceptDemotionReasons(defect),
  ]));
  const vlmEvidence: Record<string, unknown> = {};
  if (vlmConfidenceAdjustment !== null) vlmEvidence.confidence_adjustment = vlmConfidenceAdjustment;
  if (vlmAdjustedConfidence !== null) vlmEvidence.adjusted_confidence = vlmAdjustedConfidence;
  if (defect.vlm_judge_attempted) vlmEvidence.judge_attempted = true;
  if (defect.vlm_verdict) vlmEvidence.verdict = defect.vlm_verdict;
  if (defect.vlm_visual_evidence) vlmEvidence.visual_evidence = defect.vlm_visual_evidence;
  if (stringList(defect.vlm_review_reasons).length > 0) {
    vlmEvidence.review_reasons = stringList(defect.vlm_review_reasons);
  }
  for (const [sourceKey, targetKey] of [
    ['vlm_box_fit', 'box_fit'],
    ['vlm_box_edit_hint', 'box_edit_hint'],
    ['vlm_box_edit_recommended', 'box_edit_recommended'],
    ['vlm_box_edit_reason', 'box_edit_reason'],
    ['vlm_corrected_bbox_xywh', 'corrected_bbox_xywh'],
    ['vlm_original_bbox', 'original_bbox'],
    ['vlm_corrected_bbox', 'corrected_bbox'],
    ['vlm_bbox_edit_applied', 'bbox_edit_applied'],
    ['vlm_bbox_edit_source', 'bbox_edit_source'],
    ['vlm_bbox_edit_verified', 'bbox_edit_verified'],
    ['vlm_bbox_edit_verification_required', 'bbox_edit_verification_required'],
    ['vlm_bbox_edit_iou', 'bbox_edit_iou'],
    ['vlm_bbox_edit_area_ratio', 'bbox_edit_area_ratio'],
    ['vlm_bbox_edit_center_shift_px', 'bbox_edit_center_shift_px'],
    ['vlm_bbox_edit_ignored_reason', 'bbox_edit_ignored_reason'],
    ['vlm_bbox_edit_verification_reason', 'bbox_edit_verification_reason'],
  ] as const) {
    const value = defect[sourceKey];
    if (value !== null && value !== undefined && value !== false) {
      vlmEvidence[targetKey] = value;
    }
  }

  return {
    source,
    grade_eligible: typeof defect.grade_eligible === 'boolean' ? defect.grade_eligible : null,
    needs_human_review: typeof defect.needs_human_review === 'boolean' ? defect.needs_human_review : null,
    human_review_reason_codes: reviewReasons,
    audit_auto_accept:
      typeof defect.audit_auto_accept === 'boolean' ? defect.audit_auto_accept : null,
    live_preaccept:
      typeof defect.live_preaccept === 'boolean' ? defect.live_preaccept : null,
    pre_accept_policy_version: defect.pre_accept_policy_version ?? null,
    pre_accept_reason: defect.pre_accept_reason ?? null,
    auto_accept_policy_version: defect.auto_accept_policy_version ?? null,
    auto_accept_reason: defect.auto_accept_reason ?? null,
    auto_accept_min_confidence: finiteNumber(defect.auto_accept_min_confidence),
    auto_accept_accept_rate: finiteNumber(defect.auto_accept_accept_rate),
    auto_accept_labeled_samples: finiteNumber(defect.auto_accept_labeled_samples),
    auto_accept_training_export_eligible:
      typeof defect.auto_accept_training_export_eligible === 'boolean'
        ? defect.auto_accept_training_export_eligible
        : null,
    auto_accept_training_min_confidence: finiteNumber(
      defect.auto_accept_training_min_confidence,
    ),
    auto_accept_severity_gate_passed:
      typeof defect.auto_accept_severity_gate_passed === 'boolean'
        ? defect.auto_accept_severity_gate_passed
        : null,
    severity_required:
      typeof defect.severity_required === 'boolean' ? defect.severity_required : null,
    qa_sample: typeof defect.qa_sample === 'boolean' ? defect.qa_sample : null,
    resolution_mode: defect.resolution_mode ?? defect.view_resolution_mode ?? null,
    audit_import_run_id: defect.audit_import_run_id ?? null,
    view_resolution_mode: defect.view_resolution_mode ?? null,
    detector_native_width: finiteNumber(defect.detector_native_width),
    detector_native_height: finiteNumber(defect.detector_native_height),
    detector_working_width: finiteNumber(defect.detector_working_width),
    detector_working_height: finiteNumber(defect.detector_working_height),
    detector_used_native_image:
      typeof defect.detector_used_native_image === 'boolean'
        ? defect.detector_used_native_image
        : null,
    detector_confidence: detectorConfidence,
    pre_fusion_confidence: preFusionConfidence,
    post_fusion_confidence: postFusionConfidence,
    final_confidence: finalConfidence,
    consensus_group_id: defect.consensus_group_id ?? null,
    proposal_sources: proposalSources,
    proposal_source_count: defect.proposal_source_count ?? proposalSources.length,
    fused_group_size: defect.fused_group_size ?? null,
    ...(dino ? { dino } : {}),
    ...(defect.clean_reference_vlm ? { clean_reference: defect.clean_reference_vlm } : {}),
    ...(Object.keys(vlmEvidence).length > 0 ? { vlm: vlmEvidence } : {}),
  };
}

function sourceModelsForJob(job: PremiumJobRecord, result: ImportableFinalResult): AuditSourceModels {
  const modelRefs = {
    ...(result.model_versions ?? {}),
    ...(result.provenance?.model_refs ?? {}),
  };
  const yoloSha = typeof modelRefs.yolo_sha256 === 'string' ? modelRefs.yolo_sha256 : '';
  const yoloRef = yoloSha ? `yolo_sahi:${yoloSha.slice(0, 12)}` : 'yolo_sahi_server';
  const rfdetrRefs = objectModelRef(modelRefs.rfdetr_specialists);
  const rfdetrCount = rfdetrRefs ? Object.keys(rfdetrRefs).length : 0;
  const vlmRef = modelRefs.vlm_model || modelRefs.qwen || modelRefs.gemini || modelRefs.vlm;
  const dinoRef = modelRefs.dino_reference_model || modelRefs.dino || 'none';

  return {
    detector: rfdetrCount > 0 ? `rfdetr:${rfdetrCount}+${yoloRef}` : yoloRef,
    dino: dinoRef === 'disabled' ? 'none' : String(dinoRef),
    vlm: typeof vlmRef === 'string' ? vlmRef : (result.is_stub ? 'premium_vlm_worker_stub' : 'unknown'),
    policy_version: result.provenance?.policy_version || result.pipeline_version || job.pipeline_version,
    pipeline: result.pipeline || (typeof modelRefs.pipeline === 'string' ? modelRefs.pipeline : 'grading_pipeline'),
    pipeline_action: result.pipeline_action || job.pipeline_action || 'grading',
    detector_resolution_mode:
      typeof modelRefs.detector_resolution_mode === 'string'
        ? modelRefs.detector_resolution_mode
        : undefined,
    audit_import_run_id:
      typeof modelRefs.audit_import_run_id === 'string'
        ? modelRefs.audit_import_run_id
        : job.job_id,
  };
}

function objectModelRef(value: unknown): Record<string, unknown> | null {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  if (typeof value !== 'string') {
    return null;
  }

  const trimmed = value.trim();
  if (!trimmed.startsWith('{')) {
    return null;
  }

  try {
    const parsed = JSON.parse(trimmed) as unknown;
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
  } catch {
    return null;
  }
  return null;
}

function familyValue(value: string): CanonicalDefectType {
  const normalized = normalizeDefectType(value || 'surface_wear');
  return canonicalDefects.has(normalized) ? (normalized as CanonicalDefectType) : 'surface_wear';
}

function pressabilityValue(defect: AuditImportDefect): Defect['pressability'] {
  if (defectColorBreak(defect)) return 'none';
  if (defect.pressable === true) return 'low';
  if (defect.pressable === false) return 'none';
  return 'unknown';
}

function defectColorBreak(defect: AuditImportDefect): boolean | null {
  // The pipeline's record defaults to false, which is not a reading: only a true is carried.
  return (defect as FinalDefect & { color_break?: boolean }).color_break === true ? true : null;
}

function auditStatusFromDefect(defect: AuditImportDefect): AuditProposal['status'] {
  if (autoAcceptDemotionReasons(defect).length > 0) return 'needs_review';
  if (defect.needs_human_review === true) return 'needs_review';
  if (defect.grade_eligible === true && defect.live_preaccept === true) return 'accepted';
  return 'pending';
}

function autoAcceptDemotionReasons(defect: AuditImportDefect): string[] {
  if (defect.audit_auto_accept !== true) return [];
  const reasons: string[] = [];
  if (defect.severity_required === true && !defect.severity) {
    reasons.push('auto_accept_missing_severity');
  }
  if (defect.auto_accept_severity_gate_passed === false) {
    reasons.push('auto_accept_severity_gate_failed');
  }
  return reasons;
}

function clampCanvas(value: number): number {
  return Math.max(0, Math.min(1000, Math.round(value)));
}

function bboxValue(defect: FinalDefect): [number, number, number, number] {
  const raw = Array.isArray(defect.bbox) ? defect.bbox : [0.05, 0.05, 0.2, 0.2];
  let [x1, y1, x2, y2] = raw.map((part) => Number(part) || 0) as [number, number, number, number];

  if (Math.max(x1, y1, x2, y2) <= 1.5) {
    x1 *= 1000;
    y1 *= 1000;
    x2 *= 1000;
    y2 *= 1000;
  }

  if (x2 < x1) [x1, x2] = [x2, x1];
  if (y2 < y1) [y1, y2] = [y2, y1];
  if (x2 - x1 < 12) x2 = x1 + 12;
  if (y2 - y1 < 12) y2 = y1 + 12;

  return [clampCanvas(x1), clampCanvas(y1), clampCanvas(x2), clampCanvas(y2)];
}

function proposalFromDefect(
  defect: AuditImportDefect,
  index: number,
  sourceModels: AuditSourceModels,
  updatedAt: string,
  idPrefix: string,
  pipelineAction: string,
): AuditProposal {
  const family = familyValue(defect.defect_type);
  const bbox = bboxValue(defect);
  const jobLabel = pipelineAction === 'auditing' ? 'audit job' : 'grading job';
  const notes = vlmNotesFromDefect(defect, family, jobLabel);
  const source = proposalSourceFromDefect(defect);
  const dino = dinoEvidenceFromDefect(defect, index);
  const evidence = proposalEvidenceFromDefect(defect, source, dino);
  const status = auditStatusFromDefect(defect);
  const reviewReasons = Array.from(new Set([
    ...stringList(defect.vlm_review_reasons),
    ...autoAcceptDemotionReasons(defect),
  ]));

  return {
    id: `${idPrefix}:${defect.id || `defect-${index + 1}`}`,
    family,
    originalFamily: family,
    bbox,
    originalBbox: bbox,
    status,
    originalStatus: status,
    source,
    consensusGroupId: defect.consensus_group_id ?? null,
    proposalSources: defect.proposal_sources ?? defect.detection_sources ?? [],
    proposalSourceCount: defect.proposal_source_count ?? defect.proposal_sources?.length ?? null,
    fusedGroupSize: defect.fused_group_size ?? null,
    pressability: pressabilityValue(defect),
    colorBreak: defectColorBreak(defect),
    dino,
    vlm: {
      mode: defect.vlm_verified ? 'matched' : 'combined',
      model: sourceModels.vlm,
      confidence: defect.confidence ?? 0,
      parsed: hasVlmNotes(defect),
      evidence,
    },
    vlmNotes: notes,
    originalVlmNotes: notes,
    vlmReviewReasons: reviewReasons,
    originalVlmReviewReasons: reviewReasons,
    reviewerNote: '',
    updatedAt,
  };
}

function noteByDefectId(result: ImportableFinalResult): Map<string, string> {
  const notes = new Map<string, string>();
  for (const item of result.notes_and_severities?.items ?? []) {
    const id = item.defect_id;
    const parts = [
      nonEmptyString(item.combined_note) || nonEmptyString(item.vlm_note),
      item.vlm_visual_evidence ? `VLM evidence: ${item.vlm_visual_evidence}` : null,
      item.gemma_note ? `Visual: ${item.gemma_note}` : null,
      nonEmptyString(item.clean_reference_note),
    ].filter((part): part is string => Boolean(part));
    const note = Array.from(new Set(parts)).join('\n');
    if (id && note) {
      notes.set(id, note);
    }
  }
  return notes;
}

function readModelItems(result: ImportableFinalResult): ReadModelDefect[] {
  return [
    ...(result.accepted_defects?.items ?? []).map((item) => ({
      ...item,
      grade_eligible: item.grade_eligible ?? true,
      needs_human_review: item.needs_human_review ?? false,
    })),
    ...(result.review_required?.items ?? []).map((item) => ({
      ...item,
      grade_eligible: item.grade_eligible ?? false,
      needs_human_review: item.needs_human_review ?? true,
    })),
  ];
}

function readModelItemByDefectId(result: ImportableFinalResult): Map<string, ReadModelDefect> {
  const byId = new Map<string, ReadModelDefect>();
  for (const item of readModelItems(result)) {
    if (item.id) byId.set(item.id, item);
  }
  return byId;
}

function enrichRawDefectFromReadModel(
  defect: AuditImportDefect,
  readModel: ReadModelDefect | undefined,
  note: string | undefined,
): AuditImportDefect {
  if (!readModel && !note) return defect;
  return {
    ...defect,
    view: defect.view ?? readModel?.view,
    color_break: defect.color_break ?? readModel?.color_break,
    notes: note ?? defect.notes ?? readModel?.notes,
    detectionSources: defect.detectionSources ?? readModel?.detection_sources,
    detection_sources: defect.detection_sources ?? readModel?.detection_sources,
    consensus_group_id: defect.consensus_group_id ?? readModel?.consensus_group_id,
    proposal_sources: defect.proposal_sources ?? readModel?.proposal_sources,
    proposal_source_count: defect.proposal_source_count ?? readModel?.proposal_source_count,
    fused_group_size: defect.fused_group_size ?? readModel?.fused_group_size,
    detector_confidence: defect.detector_confidence ?? readModel?.detector_confidence,
    pre_fusion_confidence: defect.pre_fusion_confidence ?? readModel?.pre_fusion_confidence,
    post_fusion_confidence: defect.post_fusion_confidence ?? readModel?.post_fusion_confidence,
    vlm_confidence_adjustment: defect.vlm_confidence_adjustment ?? readModel?.vlm_confidence_adjustment,
    vlm_adjusted_confidence: defect.vlm_adjusted_confidence ?? readModel?.vlm_adjusted_confidence,
    vlm_description: defect.vlm_description ?? readModel?.vlm_description ?? undefined,
    gemma_description: defect.gemma_description ?? readModel?.gemma_description,
    vlm_judge_attempted: defect.vlm_judge_attempted ?? readModel?.vlm_judge_attempted,
    vlm_verdict: defect.vlm_verdict ?? readModel?.vlm_verdict,
    vlm_visual_evidence: defect.vlm_visual_evidence ?? readModel?.vlm_visual_evidence,
    vlm_review_reasons: defect.vlm_review_reasons ?? readModel?.vlm_review_reasons,
    vlm_box_fit: defect.vlm_box_fit ?? readModel?.vlm_box_fit,
    vlm_box_edit_hint: defect.vlm_box_edit_hint ?? readModel?.vlm_box_edit_hint,
    vlm_box_edit_recommended: defect.vlm_box_edit_recommended ?? readModel?.vlm_box_edit_recommended,
    vlm_box_edit_reason: defect.vlm_box_edit_reason ?? readModel?.vlm_box_edit_reason,
    vlm_corrected_bbox_xywh: defect.vlm_corrected_bbox_xywh ?? readModel?.vlm_corrected_bbox_xywh,
    vlm_original_bbox: defect.vlm_original_bbox ?? readModel?.vlm_original_bbox,
    vlm_corrected_bbox: defect.vlm_corrected_bbox ?? readModel?.vlm_corrected_bbox,
    vlm_bbox_edit_applied: defect.vlm_bbox_edit_applied ?? readModel?.vlm_bbox_edit_applied,
    vlm_bbox_edit_source: defect.vlm_bbox_edit_source ?? readModel?.vlm_bbox_edit_source,
    vlm_bbox_edit_verified: defect.vlm_bbox_edit_verified ?? readModel?.vlm_bbox_edit_verified,
    vlm_bbox_edit_verification_required:
      defect.vlm_bbox_edit_verification_required ?? readModel?.vlm_bbox_edit_verification_required,
    vlm_bbox_edit_iou: defect.vlm_bbox_edit_iou ?? readModel?.vlm_bbox_edit_iou,
    vlm_bbox_edit_area_ratio: defect.vlm_bbox_edit_area_ratio ?? readModel?.vlm_bbox_edit_area_ratio,
    vlm_bbox_edit_center_shift_px: defect.vlm_bbox_edit_center_shift_px ?? readModel?.vlm_bbox_edit_center_shift_px,
    vlm_bbox_edit_ignored_reason: defect.vlm_bbox_edit_ignored_reason ?? readModel?.vlm_bbox_edit_ignored_reason,
    vlm_bbox_edit_verification_reason:
      defect.vlm_bbox_edit_verification_reason ?? readModel?.vlm_bbox_edit_verification_reason,
    clean_reference_vlm: defect.clean_reference_vlm ?? readModel?.clean_reference_vlm,
    grade_eligible: defect.grade_eligible ?? readModel?.grade_eligible,
    needs_human_review: defect.needs_human_review ?? readModel?.needs_human_review,
    human_review_reason_codes:
      defect.human_review_reason_codes ?? readModel?.human_review_reason_codes,
    resolution_mode: defect.resolution_mode ?? readModel?.resolution_mode,
    audit_import_run_id: defect.audit_import_run_id ?? readModel?.audit_import_run_id,
    live_preaccept: defect.live_preaccept ?? readModel?.live_preaccept,
    pre_accept_policy_version:
      defect.pre_accept_policy_version ?? readModel?.pre_accept_policy_version,
    pre_accept_reason: defect.pre_accept_reason ?? readModel?.pre_accept_reason,
    view_resolution_mode: defect.view_resolution_mode ?? readModel?.view_resolution_mode,
    detector_native_width: defect.detector_native_width ?? readModel?.detector_native_width,
    detector_native_height: defect.detector_native_height ?? readModel?.detector_native_height,
    detector_working_width: defect.detector_working_width ?? readModel?.detector_working_width,
    detector_working_height: defect.detector_working_height ?? readModel?.detector_working_height,
    detector_used_native_image: defect.detector_used_native_image ?? readModel?.detector_used_native_image,
  };
}

function severityFromReadModel(label?: string): AuditImportDefect['severity'] {
  const normalized = (label ?? '').toLowerCase();
  if (normalized.includes('severe')) return 'severe';
  if (normalized.includes('major')) return 'major';
  if (normalized.includes('moderate')) return 'moderate';
  if (normalized.includes('minor')) return 'minor';
  return 'minor';
}

function readModelDefects(result: ImportableFinalResult): AuditImportDefect[] {
  const rawDefects = result.defects;
  if (Array.isArray(rawDefects) && rawDefects.length > 0) {
    const notes = noteByDefectId(result);
    const readModelById = readModelItemByDefectId(result);
    return (rawDefects as AuditImportDefect[]).map((defect, index) => {
      const id = defect.id || `raw-defect-${index + 1}`;
      return enrichRawDefectFromReadModel(defect, readModelById.get(id), notes.get(id));
    });
  }

  const notes = noteByDefectId(result);
  const items = readModelItems(result);

  return items.map((defect, index) => {
    const id = defect.id || `read-model-defect-${index + 1}`;
    const defectType = defect.defect_type || 'surface_wear';
    return {
      id,
      defect_type: defectType,
      severity: severityFromReadModel(defect.severity_label),
      confidence: defect.confidence ?? 0,
      bbox: (defect.bbox ?? [0.05, 0.05, 0.2, 0.2]) as [number, number, number, number],
      slot: 'front_cover',
      view: defect.view,
      pressable: false,
      source: 'yolo_m2f',
      detectionSources: defect.detection_sources ?? [],
      vlm_verified: defect.trust_tier === 'confirmed',
      vlm_description: defect.vlm_description || undefined,
      gemma_description: defect.gemma_description || undefined,
      vlm_judge_attempted: defect.vlm_judge_attempted,
      vlm_verdict: defect.vlm_verdict,
      vlm_visual_evidence: defect.vlm_visual_evidence,
      vlm_review_reasons: defect.vlm_review_reasons,
      vlm_box_fit: defect.vlm_box_fit,
      vlm_box_edit_hint: defect.vlm_box_edit_hint,
      vlm_box_edit_recommended: defect.vlm_box_edit_recommended,
      vlm_box_edit_reason: defect.vlm_box_edit_reason,
      vlm_corrected_bbox_xywh: defect.vlm_corrected_bbox_xywh,
      vlm_original_bbox: defect.vlm_original_bbox,
      vlm_corrected_bbox: defect.vlm_corrected_bbox,
      vlm_bbox_edit_applied: defect.vlm_bbox_edit_applied,
      vlm_bbox_edit_source: defect.vlm_bbox_edit_source,
      vlm_bbox_edit_verified: defect.vlm_bbox_edit_verified,
      vlm_bbox_edit_verification_required: defect.vlm_bbox_edit_verification_required,
      vlm_bbox_edit_iou: defect.vlm_bbox_edit_iou,
      vlm_bbox_edit_area_ratio: defect.vlm_bbox_edit_area_ratio,
      vlm_bbox_edit_center_shift_px: defect.vlm_bbox_edit_center_shift_px,
      vlm_bbox_edit_ignored_reason: defect.vlm_bbox_edit_ignored_reason,
      vlm_bbox_edit_verification_reason: defect.vlm_bbox_edit_verification_reason,
      color_break: defect.color_break,
      notes: notes.get(id) || defect.notes || undefined,
      consensus_group_id: defect.consensus_group_id,
      proposal_sources: defect.proposal_sources,
      proposal_source_count: defect.proposal_source_count,
      fused_group_size: defect.fused_group_size,
      detector_confidence: defect.detector_confidence,
      pre_fusion_confidence: defect.pre_fusion_confidence,
      post_fusion_confidence: defect.post_fusion_confidence,
      vlm_confidence_adjustment: defect.vlm_confidence_adjustment,
      vlm_adjusted_confidence: defect.vlm_adjusted_confidence,
      clean_reference_vlm: defect.clean_reference_vlm,
      grade_eligible: defect.grade_eligible,
      needs_human_review: defect.needs_human_review,
      human_review_reason_codes: defect.human_review_reason_codes,
      resolution_mode: defect.resolution_mode,
      audit_import_run_id: defect.audit_import_run_id,
      live_preaccept: defect.live_preaccept,
      pre_accept_policy_version: defect.pre_accept_policy_version,
      pre_accept_reason: defect.pre_accept_reason,
      view_resolution_mode: defect.view_resolution_mode,
      detector_native_width: defect.detector_native_width,
      detector_native_height: defect.detector_native_height,
      detector_working_width: defect.detector_working_width,
      detector_working_height: defect.detector_working_height,
      detector_used_native_image: defect.detector_used_native_image,
    };
  });
}

function pageColorForResult(result: ImportableFinalResult): PageColor {
  const metadata = resultMetadata(result);
  return pageColorFromQuality(
    metadata?.slab_metadata?.label_page_quality
      || result.vlm_assessment?.page_quality
      || metadata?.page_quality,
  );
}

function resultTitle(result: ImportableFinalResult, job: PremiumJobRecord): string {
  return result.comic_title || result.metadata?.title || job.comic_title || 'Imported Comic';
}

function resultIssue(result: ImportableFinalResult, job: PremiumJobRecord): string {
  return result.issue_number || result.metadata?.issue_number || job.issue_number || '-';
}

function stripStructuralTitlePrefix(value: string): string {
  const trimmed = value.trim();
  const withoutPrefix = trimmed.replace(/^(?:images|singles)[\s:_-]+/i, '').trim();
  return withoutPrefix || trimmed;
}

// ---------------------------------------------------------------------------
// Identity / slab metadata projection (WO-2026-07-17-B)
//
// OCR-derived identity (result.metadata.identity) outranks the
// filename/comic_title fallback chain when present. The structural-prefix
// title stripping only ever applies to the fallback chain — OCR series names
// are never mangled by it.
// ---------------------------------------------------------------------------

function resultMetadata(result: ImportableFinalResult): PremiumResultMetadata | undefined {
  return result.metadata as PremiumResultMetadata | undefined;
}

function identitySeriesName(result: ImportableFinalResult): string | null {
  return nonEmptyString(resultMetadata(result)?.identity?.series_name);
}

function identityIssueNumber(result: ImportableFinalResult): string | null {
  return nonEmptyString(resultMetadata(result)?.identity?.issue_number);
}

function identityGcdIssueId(result: ImportableFinalResult): number | null {
  return finiteNumber(resultMetadata(result)?.identity?.gcd_issue_id);
}

function resolvedTitleForCase(result: ImportableFinalResult, job: PremiumJobRecord): string {
  const identityTitle = identitySeriesName(result);
  return identityTitle ?? stripStructuralTitlePrefix(resultTitle(result, job));
}

function resolvedIssueForCase(result: ImportableFinalResult, job: PremiumJobRecord): string {
  return identityIssueNumber(result) ?? resultIssue(result, job);
}

function resolvedGcdIssueIdForCase(result: ImportableFinalResult, job: PremiumJobRecord): number | null {
  const identityValue = identityGcdIssueId(result);
  if (identityValue !== null) return identityValue;
  return job.comic_catalog_id ? Number(job.comic_catalog_id) || null : null;
}

function auditCaseMetadataFromResult(result: ImportableFinalResult): AuditCaseMetadata | undefined {
  const metadata = resultMetadata(result);
  const identity = metadata?.identity ?? null;
  const slab = metadata?.slab_metadata ?? null;
  if (!identity && !slab) return undefined;

  const verdict = metadata?.identity_match_verdict ?? null;
  return {
    seriesTitle: identity?.series_name ?? null,
    issueNumber: identity?.issue_number ?? null,
    publisher: identity?.publisher ?? null,
    year: identity?.year ?? null,
    labelGrade: slab?.label_grade ?? null,
    certNo: slab?.cert_no ?? null,
    pageQuality: slab?.label_page_quality ?? metadata?.page_quality ?? null,
    identitySource: identity?.source ?? null,
    identityMatchVerdict: verdict?.verdict ?? null,
  };
}

function auditMetadataEditsFromResult(result: ImportableFinalResult): MetadataFieldEdit[] {
  return resultMetadata(result)?.metadata_edits ?? [];
}

async function shouldSkipCompletedCoverImportPair(job: PremiumJobRecord, options: {
  allowMissingPair?: boolean;
} = {}): Promise<boolean> {
  if (job.audit_consumed_at || job.audit_collection_item_id) return true;
  if (!job.cover_import_pair_id) return !options.allowMissingPair;
  const pair = await getCoverImportPair(job.cover_import_pair_id);
  if (!pair) return true;
  return pair.status === 'complete';
}

function resultPipelineVersion(result: ImportableFinalResult, job: PremiumJobRecord): string {
  return (
    result.pipeline_version ||
    result.provenance?.model_refs?.pipeline ||
    job.pipeline_version
  );
}

async function imageFieldsForJobView(job: PremiumJobRecord, view: AuditView, options: {
  includeDevAllUsers?: boolean;
} = {}): Promise<{
  imageUrl: string;
  submittedCoverImageUri: string | null;
}> {
  const slot = slotForAuditView(view);
  const slotInfo = job.slots[slot];
  if (!slotInfo) {
    return {
      imageUrl: '',
      submittedCoverImageUri: null,
    };
  }
  const coverBlobId = slotInfo?.cover_blob_id;
  const submittedCoverImageUri = coverBlobId ? coverBlobUri(coverBlobId) : jobImageUri(job.job_id, slot);
  let imageUrl = coverBlobId ? await loadCoverBlobAsObjectURL(coverBlobId) ?? '' : '';

  if (!imageUrl) {
    imageUrl = await loadJobImageAsObjectURL(job.job_id, slot, {
      includeDevAllUsers: options.includeDevAllUsers,
    }) ?? '';
  }

  return {
    imageUrl,
    submittedCoverImageUri,
  };
}

async function loadJobImageAsObjectURL(jobId: string, slot: PremiumSlot, options: {
  includeDevAllUsers?: boolean;
} = {}): Promise<string | null> {
  try {
    const blob = options.includeDevAllUsers === undefined
      ? await fetchJobImageBlob(jobId, slot)
      : await fetchJobImageBlob(jobId, slot, {
        includeDevAllUsers: options.includeDevAllUsers,
      });
    return URL.createObjectURL(blob);
  } catch {
    return null;
  }
}

async function casesFromCompletedJob(job: PremiumJobRecord, options: {
  allowServerHistoryJob?: boolean;
  includeDevAllUsersForImages?: boolean;
} = {}): Promise<AuditCase[]> {
  if (job.source !== 'cover_import' || job.finalization_status !== 'FINAL_COMPLETE' || !job.final_result) {
    return [];
  }
  if (await shouldSkipCompletedCoverImportPair(job, {
    allowMissingPair: options.allowServerHistoryJob,
  })) {
    return [];
  }

  const result = job.final_result as ImportableFinalResult;
  const pipelineAction = result.pipeline_action || job.pipeline_action || 'grading';
  const defects = readModelDefects(result);
  const updatedAt = nowIso();
  const sourceModels = sourceModelsForJob(job, result);
  const pageColor = pageColorForResult(result);
  const views = auditViewsForJob(job, result);
  const caseTitle = resolvedTitleForCase(result, job);
  const caseIssue = resolvedIssueForCase(result, job);
  const caseGcdIssueId = resolvedGcdIssueIdForCase(result, job);
  const caseMetadata = auditCaseMetadataFromResult(result);
  const caseMetadataEdits = auditMetadataEditsFromResult(result);
  const cases: AuditCase[] = [];

  for (const view of views) {
    const proposals = defects
      .filter((defect) => defectView(defect) === view)
      .map((defect, index) =>
        proposalFromDefect(
          defect,
          index,
          sourceModels,
          updatedAt,
          `${job.job_id}:${view}`,
          pipelineAction,
        ),
      );

    const imageFields = await imageFieldsForJobView(job, view, {
      includeDevAllUsers: options.includeDevAllUsersForImages,
    });
    if (!imageFields.imageUrl && !imageFields.submittedCoverImageUri) continue;

    cases.push({
      id: `audit:${job.job_id}:${view}`,
      title: caseTitle,
      issue: caseIssue,
      view,
      imageUrl: imageFields.imageUrl,
      referenceLabel: proposals.length === 0 ? 'No proposals detected' : 'Clean reference pending',
      pipelineVersion: resultPipelineVersion(result, job),
      sourceModels,
      resolutionMode: sourceModels.detector_resolution_mode ?? null,
      pageColor,
      createdAt: new Date(job.created_at).toISOString(),
      updatedAt,
      collectionItemId: null,
      gcdIssueId: caseGcdIssueId,
      submittedCoverImageUri: imageFields.submittedCoverImageUri,
      cleanReferenceImageUri: null,
      rlGroupId: job.cover_import_batch_id ?? null,
      rlGroupIndex: null,
      rlGroupSize: null,
      reviewerId: 'local-pwa-reviewer',
      ...(caseMetadata ? { metadata: caseMetadata } : {}),
      ...(caseMetadataEdits.length > 0 ? { metadataEdits: caseMetadataEdits } : {}),
      proposals,
      auditLog: [],
    });
  }

  return cases;
}

async function hydrateCompletedJob(job: PremiumJobRecord): Promise<PremiumJobRecord> {
  if (job.source !== 'cover_import') return job;
  if (
    job.finalization_status === 'FINAL_COMPLETE'
    && job.final_result
    && readModelDefects(job.final_result as ImportableFinalResult).length > 0
  ) {
    return job;
  }

  try {
    const status = await getJobStatus(job.job_id);
    if (status.status_final !== 'FINAL_COMPLETE' || !status.final_result) {
      if (job.finalization_status === 'FINAL_COMPLETE' && status.status_final !== 'FINAL_COMPLETE') {
        const refreshed: PremiumJobRecord = {
          ...job,
          finalization_status: status.status_final as SyncStatus,
          updated_at: Date.now(),
        };
        await savePremiumJob(refreshed);
        return refreshed;
      }
      return job;
    }

    const hydrated: PremiumJobRecord = {
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: status.final_result,
    };
    await savePremiumJob(hydrated);
    return hydrated;
  } catch {
    return job;
  }
}

export async function refreshAuditCaseImageUrls(cases: AuditCase[]): Promise<AuditCase[]> {
  return Promise.all(
    cases.map(async (auditCase) => {
      const captureRef = captureAssetRefFromUri(auditCase.submittedCoverImageUri);
      const coverBlobId = coverBlobIdFromUri(auditCase.submittedCoverImageUri);
      const title = stripStructuralTitlePrefix(auditCase.title);
      if (captureRef) {
        const response = await authFetch(
          `/capture-submissions/${captureRef.submissionId}/assets/${captureRef.assetId}`,
          { cache: 'no-store' },
        );
        if (response.ok) {
          const imageUrl = URL.createObjectURL(await response.blob());
          return { ...auditCase, title, imageUrl };
        }
      }
      if (coverBlobId) {
        const imageUrl = await loadCoverBlobAsObjectURL(coverBlobId);
        if (imageUrl) return { ...auditCase, title, imageUrl };
      }

      const jobRef = jobImageRefFromUri(auditCase.submittedCoverImageUri) ?? jobImageRefFromAuditCase(auditCase);
      if (!jobRef) return { ...auditCase, title };

      const imageUrl = await loadJobImageAsObjectURL(jobRef.jobId, jobRef.slot, {
        includeDevAllUsers: true,
      });
      const submittedCoverImageUri = auditCase.submittedCoverImageUri ?? jobImageUri(jobRef.jobId, jobRef.slot);
      return imageUrl ? { ...auditCase, title, imageUrl, submittedCoverImageUri } : { ...auditCase, title, submittedCoverImageUri };
    }),
  );
}

async function loadServerImportReadyJobs(): Promise<PremiumJobRecord[]> {
  try {
    const statuses = await getPremiumJobImportReadyResults({
      limit: SERVER_IMPORT_READY_LIMIT,
      includeDevAllUsers: true,
      excludeAudited: true,
    });
    if (!Array.isArray(statuses)) return [];
    return statuses
      .map(serverJobRecordFromStatus)
      .filter((job): job is PremiumJobRecord => Boolean(job));
  } catch {
    return [];
  }
}

export async function projectCompletedCoverImportJobsToAudit(
  existingCases: AuditCase[] = [],
): Promise<CoverImportAuditProjectionResult> {
  const existingById = new Map(existingCases.map((auditCase) => [auditCase.id, auditCase]));
  const jobs = await getAllPremiumJobs();
  let importedJobCount = 0;
  let skippedJobCount = 0;

  for (const job of jobs) {
    const completedJob = await hydrateCompletedJob(job);
    const projectedCases = await casesFromCompletedJob(completedJob);
    if (projectedCases.length === 0) {
      skippedJobCount += 1;
      continue;
    }

    importedJobCount += 1;
    for (const auditCase of projectedCases) {
      if (!existingById.has(auditCase.id)) {
        existingById.set(auditCase.id, auditCase);
      }
    }

    if (completedJob.cover_import_pair_id) {
      await updateCoverImportPair(completedJob.cover_import_pair_id, {
        audit_session_ids: projectedCases.map((auditCase) => auditCase.id),
        status: 'audit_ready',
        last_error: null,
      });
    }
  }

  const serverJobs = await loadServerImportReadyJobs();
  for (const job of serverJobs) {
    const projectedCases = await casesFromCompletedJob(job, {
      allowServerHistoryJob: true,
      includeDevAllUsersForImages: true,
    });
    if (projectedCases.length === 0) {
      skippedJobCount += 1;
      continue;
    }

    importedJobCount += 1;
    for (const auditCase of projectedCases) {
      if (!existingById.has(auditCase.id)) {
        existingById.set(auditCase.id, auditCase);
      }
    }
  }

  const cases = Array.from(existingById.values()).sort((a, b) => a.createdAt.localeCompare(b.createdAt));
  return {
    cases,
    importedJobCount,
    importedSessionCount: cases.filter((auditCase) => auditCase.id.startsWith('audit:')).length,
    skippedJobCount,
  };
}
