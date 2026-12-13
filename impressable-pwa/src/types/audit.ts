import type { AnnotationPolygon } from '../utils/annotationPolygon';
import type { Defect } from './nodeTypes';
import type { CanonicalDefectType } from '../utils/defectNormalization';
import type { MetadataFieldEdit } from './premiumJob';

export type { MetadataFieldEdit };
export type AuditFamily = CanonicalDefectType | 'spine_roll' | 'spine_split' | 'edge_wear' | 'custom';
export type RejectionReason =
  | 'nothing_there'
  | 'artwork'
  | 'wrong_type'
  | 'wrong_extent'
  | 'photo_artifact'
  | 'rejected_duplicate'
  | 'other';
export type DuplicateResolution = 'needs_canonical' | 'linked';
export type ViewMatch = { mode: 'same'; flatId: string } | { mode: 'distinct' };
export type AttachmentState = 'one_staple' | 'detached' | 'detached_split' | 'sized_piece' | 'partial_split' | 'third_of_cover' | 'through';

export type AuditStatus = 'pending' | 'accepted' | 'rejected' | 'needs_review';
export type AuditView =
  | 'front_flat'
  | 'back_flat'
  | 'front_angled'
  | 'back_angled'
  | 'centerfold';
export type CanvasMode = 'select' | 'draw';
export type OnlineState = 'online' | 'offline';
export type SeverityBand = 1 | 2 | 3 | 4 | 5;
export type PageColor =
  | 'unknown'
  | 'white'
  | 'off_white_to_white'
  | 'off_white'
  | 'cream_to_off_white'
  | 'cream'
  | 'light_tan_to_off_white'
  | 'light_tan'
  | 'tan'
  | 'brown'
  | 'slightly_brittle'
  | 'brittle';

export type AuditEventType =
  | 'proposal_imported_from_model'
  | 'proposal_accepted'
  | 'proposal_rejected'
  | 'proposal_marked_pending'
  | 'proposal_marked_review'
  | 'bbox_moved'
  | 'bbox_resized'
  | 'bbox_reset'
  | 'family_changed'
  | 'severity_changed'
  | 'view_match_changed'
  | 'vlm_notes_edited'
  | 'qa_note_edited'
  | 'box_added'
  | 'box_deleted'
  | 'defect_reset'
  | 'page_color_changed'
  | 'collection_saved'
  | 'metadata_field_edited';

export type AuditEventSyncStatus = 'queued' | 'syncing' | 'synced' | 'failed' | 'conflict';

export interface AuditSourceModels {
  detector: string;
  dino: string;
  vlm: string;
  policy_version: string;
  pipeline?: string;
  pipeline_action?: 'grading' | 'auditing' | string;
  detector_resolution_mode?: string;
  audit_import_run_id?: string;
}

export interface AuditEventState {
  view_match?: ViewMatch | null;
  polygon?: AnnotationPolygon | null;
  bbox?: [number, number, number, number];
  family?: AuditFamily;
  rejection_reason?: RejectionReason | null;
  duplicate_resolution?: DuplicateResolution | null;
  canonical_duplicate_audit_session_id?: string | null;
  canonical_duplicate_proposal_id?: string | null;
  severity_band?: SeverityBand | null;
  defect_count?: number | null;
  color_break?: boolean | null;
  attachment_state?: AttachmentState | null;
  status?: AuditStatus;
  vlm_notes?: string;
  vlm_review_reasons?: string[];
  reviewer_note?: string;
  page_color?: PageColor;
  proposal_exists?: boolean;
  collection_item_id?: string | null;
  /**
   * Additive carrier for metadata_field_edited events (WO-2026-07-17-C).
   * Mirrors app.models.audit.AuditEventState: the edited AuditCaseMetadata
   * field name/value/source ride on the same before/after snapshots already
   * used for page_color_changed (page_color) and collection_saved
   * (collection_item_id).
   */
  metadata_field?: string;
  metadata_value?: string | null;
  metadata_source?: string | null;
}

export interface AuditEventDisplay {
  action: string;
  details: string;
}

export interface AuditEvent {
  event_id: string;
  client_event_id: string;
  client_sequence?: number;
  audit_session_id: string;
  collection_item_id: string | null;
  gcd_issue_id: number | null;
  rl_group_id?: string | null;
  rl_group_index?: number | null;
  rl_group_size?: number | null;
  view: AuditView;
  proposal_id: string | null;
  event_type: AuditEventType;
  created_at_client: string;
  created_at_server: string | null;
  reviewer_id: string;
  online_state: OnlineState;
  source_models: AuditSourceModels;
  before: AuditEventState | null;
  after: AuditEventState | null;
  reason?: string;
  page_color: PageColor;
  display: AuditEventDisplay;
  sync_status: AuditEventSyncStatus;
}

export interface DinoEvidence {
  rank?: number;
  score?: number;
  percentile?: number;
  componentPad?: number;
  model?: string;
  proposalMode?: string;
  tileCount?: number;
  tileIndices?: number[];
}

export interface AuditProposalEvidence {
  source?: string | null;
  grade_eligible?: boolean | null;
  training_eligible?: boolean | null;
  training_excluded?: boolean;
  rejection_reason?: RejectionReason;
  needs_human_review?: boolean | null;
  human_review_reason_codes?: string[];
  audit_auto_accept?: boolean | null;
  live_preaccept?: boolean | null;
  pre_accept_policy_version?: string | null;
  pre_accept_reason?: string | null;
  audit_auto_resolved?: boolean | null;
  audit_auto_reject?: boolean | null;
  auto_resolve_decision?: 'accepted' | 'rejected' | null;
  auto_resolve_policy_version?: string | null;
  auto_resolve_reason?: string | null;
  auto_resolve_agreement?: number | null;
  auto_resolve_wilson_lower_95?: number | null;
  auto_resolve_labeled_samples?: number | null;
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
  human_verified?: boolean | null;
  resolution_mode?: string | null;
  audit_import_run_id?: string | null;
  view_resolution_mode?: string | null;
  detector_native_width?: number | null;
  detector_native_height?: number | null;
  detector_working_width?: number | null;
  detector_working_height?: number | null;
  detector_used_native_image?: boolean | null;
  detector_confidence?: number | null;
  pre_fusion_confidence?: number | null;
  post_fusion_confidence?: number | null;
  final_confidence?: number | null;
  consensus_group_id?: string | null;
  consensus_sources?: string[];
  consensus_count?: number | null;
  proposal_sources?: string[];
  proposal_source_count?: number | null;
  fused_group_size?: number | null;
  dino?: DinoEvidence;
  clean_reference?: Record<string, unknown> | null;
  vlm?: Record<string, unknown> | null;
}

export interface VlmEvidence {
  mode: 'combined' | 'matched';
  model: string;
  confidence: number | null;
  parsed: boolean;
  evidence?: AuditProposalEvidence;
}

export interface AuditProposal {
  id: string;
  family: AuditFamily;
  originalFamily: AuditFamily;
  rejectionReason?: RejectionReason;
  duplicateResolution?: DuplicateResolution;
  canonicalDuplicateAuditSessionId?: string;
  canonicalDuplicateProposalId?: string;
  trainingExcluded?: boolean;
  severityBand?: SeverityBand;
  originalSeverityBand?: SeverityBand;
  bbox: [number, number, number, number];
  originalBbox: [number, number, number, number];
  polygon?: AnnotationPolygon;
  originalPolygon?: AnnotationPolygon;
  status: AuditStatus;
  originalStatus?: AuditStatus;
  source: string;
  consensusGroupId?: string | null;
  proposalSources?: string[];
  proposalSourceCount?: number | null;
  fusedGroupSize?: number | null;
  pressability: Defect['pressability'];
  /** true or false once the pipeline or a person has read it; null while nobody has. */
  colorBreak: boolean | null;
  /** Guided audit: how many defects of this size the box holds. Absent means one. */
  defectCount?: number;
  viewMatch?: ViewMatch | null;
  /** Family-specific attachment, measured size or complete damage state. */
  attachmentState?: AttachmentState;
  dino?: DinoEvidence;
  vlm: VlmEvidence;
  vlmNotes: string;
  originalVlmNotes: string;
  vlmReviewReasons?: string[];
  originalVlmReviewReasons?: string[];
  reviewerNote: string;
  updatedAt: string;
}

/**
 * Comic identity + slab metadata surfaced for audit-side human review.
 * Field names/casing mirror app.models.audit.AuditSessionMetadata's camelCase
 * aliases exactly (WO-2026-07-17-A/B) so this object round-trips to
 * POST /audit/sessions and POST /audit/import/grading-result unchanged.
 */
export interface AuditCaseMetadata {
  seriesTitle?: string | null;
  issueNumber?: string | null;
  publisher?: string | null;
  year?: number | null;
  labelGrade?: string | null;
  certNo?: string | null;
  pageQuality?: string | null;
  identitySource?: string | null;
  identityMatchVerdict?: string | null;
}

export interface AuditCase {
  id: string;
  title: string;
  issue: string;
  view: AuditView;
  imageUrl: string;
  referenceLabel: string;
  pipelineVersion: string;
  sourceModels: AuditSourceModels;
  nativeImageWidth?: number | null;
  nativeImageHeight?: number | null;
  workingImageWidth?: number | null;
  workingImageHeight?: number | null;
  usedNativeImage?: boolean;
  resolutionMode?: string | null;
  pageColor: PageColor;
  createdAt: string;
  updatedAt: string;
  collectionItemId?: string | null;
  gcdIssueId?: number | null;
  submittedCoverImageUri?: string | null;
  cleanReferenceImageUri?: string | null;
  rlGroupId?: string | null;
  rlGroupIndex?: number | null;
  rlGroupSize?: number | null;
  reviewerId?: string;
  /** Additive comic identity/slab metadata (WO-2026-07-17-A/B). Undefined when no intake stage populated it. */
  metadata?: AuditCaseMetadata | null;
  /** Append-only ledger of tracked human edits to comic metadata fields. */
  metadataEdits?: MetadataFieldEdit[];
  proposals: AuditProposal[];
  auditLog: AuditEvent[];
}

export interface AuditUndoStep {
  id: string;
  label: string;
  cases: AuditCase[];
  selectedCaseIndex: number;
  selectedProposalId: string;
  createdAt: string;
}

export interface PendingTextUndo {
  fieldKey: string;
  proposalId: string;
  baseline: string;
  label: string;
  cases: AuditCase[];
  selectedCaseIndex: number;
  selectedProposalId: string;
}

export interface AuditSessionRecord extends Omit<AuditCase, 'proposals' | 'auditLog'> {
  syncState: 'local' | 'queued' | 'synced' | 'conflict';
}

export interface AuditProposalRecord extends AuditProposal {
  sessionId: string;
  proposalOrder: number;
}

export interface AuditUndoStackRecord extends AuditUndoStep {
  sessionId: string;
}

export interface AuditSyncQueueEntry {
  id: string;
  event_id: string;
  client_event_id: string;
  client_sequence?: number;
  audit_session_id: string;
  created_at: string;
  retry_count: number;
  status: 'queued' | 'syncing' | 'failed' | 'synced';
  last_error?: string;
  next_retry_at?: string;
}

export interface AuditWorkspace {
  cases: AuditCase[];
  undoStack: AuditUndoStep[];
}

export interface AuditSyncSummary {
  queued: number;
  syncing: number;
  failed: number;
  synced: number;
  total: number;
}
