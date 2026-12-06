import { polygonBounds, polygonValue } from '../utils/annotationPolygon';
import { authFetchJson } from '../api/apiClient';
import type {
  AuditCase,
  AuditFamily,
  RejectionReason,
  DuplicateResolution,
  AuditCaseMetadata,
  AuditEvent,
  AttachmentState,
  AuditEventType,
  AuditProposal,
  AuditSourceModels,
  AuditStatus,
  AuditView,
  MetadataFieldEdit,
  PageColor,
  SeverityBand,
} from '../types/audit';
import type { Defect } from '../types/nodeTypes';
import {
  CANONICAL_DEFECT_TYPES,
  normalizeDefectType,
  type CanonicalDefectType,
} from '../utils/defectNormalization';
import { isSlabAuditMetadata, pageColorFromQuality } from '../utils/pageColor';

export interface GradingResultAuditImportRequest {
  grade_result: unknown;
  submission_id?: string;
  import_id?: string;
  title?: string;
  issue?: string;
  collection_item_id?: string;
  gcd_issue_id?: number;
  rl_group_id?: string;
  rl_group_size?: number;
  rl_group_offset?: number;
  reviewer_id?: string;
  submitted_cover_image_uris?: Partial<Record<AuditView, string>>;
  clean_reference_image_uris?: Partial<Record<AuditView, string>>;
  source_models?: AuditSourceModels;
}

interface AuditImportResponse {
  imported_sessions: number;
  imported_proposals: number;
  persisted: boolean;
  sessions: unknown[];
  server_sessions?: unknown[];
}

const fallbackSourceModels: AuditSourceModels = {
  detector: 'detector',
  dino: 'none',
  vlm: 'unknown_vlm',
  policy_version: 'dino-vlm-cover-audit-v1',
  pipeline: 'grading_pipeline',
};

const auditStatuses: AuditStatus[] = ['pending', 'accepted', 'rejected', 'needs_review'];
const auditEventTypes: AuditEventType[] = [
  'proposal_imported_from_model',
  'proposal_accepted',
  'proposal_rejected',
  'proposal_marked_pending',
  'proposal_marked_review',
  'bbox_moved',
  'bbox_resized',
  'bbox_reset',
  'family_changed',
  'severity_changed',
  'vlm_notes_edited',
  'qa_note_edited',
  'box_added',
  'box_deleted',
  'defect_reset',
  'page_color_changed',
  'collection_saved',
];
const auditViews: AuditView[] = [
  'front_flat',
  'back_flat',
  'front_angled',
  'back_angled',
  'centerfold',
];
const pageColors: PageColor[] = [
  'unknown',
  'white',
  'off_white_to_white',
  'off_white',
  'cream_to_off_white',
  'cream',
  'light_tan_to_off_white',
  'light_tan',
  'tan',
  'brown',
  'brittle',
];
const pressabilities: Defect['pressability'][] = ['high', 'medium', 'low', 'none', 'unknown'];
const canonicalDefects = new Set<string>(CANONICAL_DEFECT_TYPES);
const severityBands: SeverityBand[] = [1, 2, 3, 4, 5];
const severityLabelBands: Record<string, SeverityBand> = {
  trace: 1,
  negligible: 1,
  minor: 2,
  moderate: 3,
  major: 4,
  severe: 5,
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function stringValue(value: unknown, fallback = ''): string {
  return typeof value === 'string' && value.trim() ? value : fallback;
}

function nullableStringValue(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value : null;
}

function numberValue(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}

function optionalNumberValue(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function severityBandValue(value: unknown): SeverityBand | undefined {
  if (typeof value === 'number' && severityBands.includes(value as SeverityBand)) {
    return value as SeverityBand;
  }
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase();
    return severityLabelBands[normalized];
  }
  return undefined;
}

function severityBandFromRecord(raw: Record<string, unknown>): SeverityBand | undefined {
  const direct = severityBandValue(raw.severityBand ?? raw.severity_band);
  if (direct) return direct;
  const assessment = isRecord(raw.severity_assessment)
    ? raw.severity_assessment
    : isRecord(raw.severityAssessment)
      ? raw.severityAssessment
      : null;
  return severityBandValue(raw.severity ?? assessment?.level);
}

function dinoEvidenceValue(value: unknown, index: number): AuditProposal['dino'] {
  if (!isRecord(value)) return undefined;
  const rank = optionalNumberValue(value.rank);
  const score = optionalNumberValue(value.score);
  const percentile = optionalNumberValue(value.percentile);
  const componentPad = optionalNumberValue(value.componentPad ?? value.component_pad);
  const hasSignal = rank !== null || score !== null || percentile !== null;
  if (!hasSignal) return undefined;
  const evidence: NonNullable<AuditProposal['dino']> = {};
  if (rank !== null) evidence.rank = rank;
  else evidence.rank = index + 1;
  if (score !== null) evidence.score = score;
  if (percentile !== null) evidence.percentile = percentile;
  if (componentPad !== null) evidence.componentPad = componentPad;
  const model = stringValue(value.model);
  if (model) evidence.model = model;
  const proposalMode = stringValue(value.proposalMode ?? value.proposal_mode);
  if (proposalMode) evidence.proposalMode = proposalMode;
  const tileCount = optionalNumberValue(value.tileCount ?? value.tile_count);
  if (tileCount !== null) evidence.tileCount = tileCount;
  const tileIndices = value.tileIndices ?? value.tile_indices;
  if (Array.isArray(tileIndices)) {
    evidence.tileIndices = tileIndices
      .filter((item): item is number => typeof item === 'number' && Number.isFinite(item));
  }
  return evidence;
}

function proposalEvidenceValue(value: unknown): AuditProposal['vlm']['evidence'] {
  if (!isRecord(value)) return undefined;
  const evidence = { ...value } as NonNullable<AuditProposal['vlm']['evidence']>;
  const dino = dinoEvidenceValue(value.dino, 0);
  if (dino) evidence.dino = dino;
  return evidence;
}

function stringListValue(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === 'string' && item.trim().length > 0);
}

function vlmReviewReasonsValue(raw: Record<string, unknown>, evidence?: AuditProposal['vlm']['evidence']): string[] {
  const evidenceVlm = isRecord(evidence?.vlm) ? evidence.vlm : {};
  return stringListValue(raw.vlmReviewReasons ?? raw.vlm_review_reasons ?? evidenceVlm.review_reasons);
}

function originalVlmReviewReasonsValue(
  raw: Record<string, unknown>,
  current: string[],
  evidence?: AuditProposal['vlm']['evidence'],
): string[] {
  const evidenceVlm = isRecord(evidence?.vlm) ? evidence.vlm : {};
  const original = stringListValue(
    raw.originalVlmReviewReasons
      ?? raw.original_vlm_review_reasons
      ?? raw.vlmReviewReasons
      ?? raw.vlm_review_reasons
      ?? evidenceVlm.review_reasons,
  );
  return original.length > 0 ? original : current;
}

function bboxValue(value: unknown, fallback: [number, number, number, number] = [0, 0, 12, 12]): [number, number, number, number] {
  if (!Array.isArray(value) || value.length < 4) return fallback;
  const next = value.slice(0, 4).map((part) => numberValue(part));
  return next as [number, number, number, number];
}

function statusValue(value: unknown): AuditStatus {
  return auditStatuses.includes(value as AuditStatus) ? (value as AuditStatus) : 'pending';
}

function viewValue(value: unknown): AuditView {
  return auditViews.includes(value as AuditView) ? (value as AuditView) : 'front_flat';
}

function pageColorValue(value: unknown): PageColor {
  return pageColors.includes(value as PageColor) ? (value as PageColor) : 'unknown';
}

/** A colour break is only what was read: anything but true or false stays unread. */
function colorBreakValue(value: unknown): boolean | null {
  return typeof value === 'boolean' ? value : null;
}

function defectCountValue(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 50 ? value : undefined;
}

const attachmentStates: AttachmentState[] = ['one_staple', 'detached', 'detached_split'];
function attachmentStateValue(value: unknown): AttachmentState | undefined {
  return attachmentStates.includes(value as AttachmentState) ? (value as AttachmentState) : undefined;
}

function pressabilityValue(value: unknown): Defect['pressability'] {
  return pressabilities.includes(value as Defect['pressability']) ? (value as Defect['pressability']) : 'unknown';
}

function familyValue(value: unknown): AuditFamily {
  if (value === 'custom') return 'custom';
  const normalized = normalizeDefectType(stringValue(value, 'surface_wear'));
  return canonicalDefects.has(normalized) ? (normalized as CanonicalDefectType) : 'surface_wear';
}

function sourceModelsValue(value: unknown, pipelineVersion: string): AuditSourceModels {
  const raw = isRecord(value) ? value : {};
  const pipelineAction = stringValue(raw.pipeline_action);
  return {
    detector: stringValue(raw.detector, fallbackSourceModels.detector),
    dino: stringValue(raw.dino, fallbackSourceModels.dino),
    vlm: stringValue(raw.vlm, fallbackSourceModels.vlm),
    policy_version: stringValue(raw.policy_version, pipelineVersion || fallbackSourceModels.policy_version),
    pipeline: stringValue(raw.pipeline, fallbackSourceModels.pipeline),
    ...(pipelineAction ? { pipeline_action: pipelineAction } : {}),
    ...(stringValue(raw.detector_resolution_mode)
      ? { detector_resolution_mode: stringValue(raw.detector_resolution_mode) }
      : {}),
    ...(stringValue(raw.audit_import_run_id)
      ? { audit_import_run_id: stringValue(raw.audit_import_run_id) }
      : {}),
  };
}

function eventTypeValue(value: unknown): AuditEventType | null {
  return auditEventTypes.includes(value as AuditEventType) ? (value as AuditEventType) : null;
}

function syncStatusValue(value: unknown): AuditEvent['sync_status'] {
  return value === 'syncing' || value === 'synced' || value === 'failed' || value === 'conflict'
    ? value
    : 'queued';
}

function eventStateValue(value: unknown): AuditEvent['before'] {
  if (!isRecord(value)) return null;
  const polygon = readPolygon(value.polygon);
  return { ...value, ...(Object.prototype.hasOwnProperty.call(value, 'polygon') ? { polygon: polygon ?? null } : {}),
    ...(polygon ? { bbox: polygonBounds(polygon) } : {}) } as AuditEvent['before'];
}

// ---------------------------------------------------------------------------
// Comic identity / slab metadata (WO-2026-07-17-A/B). Accepts both the live
// wire shape (AuditSessionUpsert dumped by_alias=True — camelCase, e.g. from
// POST /audit/import/grading-result's `sessions` field) and snake_case, for
// round-tripping locally exported/imported audit JSON defensively.
// ---------------------------------------------------------------------------

function auditCaseMetadataValue(value: unknown): AuditCaseMetadata | undefined {
  if (!isRecord(value)) return undefined;
  return {
    seriesTitle: nullableStringValue(value.seriesTitle ?? value.series_title),
    issueNumber: nullableStringValue(value.issueNumber ?? value.issue_number),
    publisher: nullableStringValue(value.publisher),
    year: typeof value.year === 'number' && Number.isFinite(value.year) ? value.year : null,
    labelGrade: nullableStringValue(value.labelGrade ?? value.label_grade),
    certNo: nullableStringValue(value.certNo ?? value.cert_no),
    pageQuality: nullableStringValue(value.pageQuality ?? value.page_quality),
    identitySource: nullableStringValue(value.identitySource ?? value.identity_source),
    identityMatchVerdict: nullableStringValue(value.identityMatchVerdict ?? value.identity_match_verdict),
  };
}

function metadataFieldEditValue(value: unknown): MetadataFieldEdit | null {
  if (!isRecord(value)) return null;
  const field = stringValue(value.field);
  if (!field) return null;
  return {
    field,
    original_value: nullableStringValue(value.original_value),
    original_source: nullableStringValue(value.original_source),
    new_value: nullableStringValue(value.new_value),
    edited_by: nullableStringValue(value.edited_by),
    edited_at: nullableStringValue(value.edited_at),
  };
}

function metadataEditsValue(value: unknown): MetadataFieldEdit[] {
  if (!Array.isArray(value)) return [];
  return value
    .map((item) => metadataFieldEditValue(item))
    .filter((item): item is MetadataFieldEdit => item !== null);
}

function normalizeAuditEvent(value: unknown, auditCase: Omit<AuditCase, 'auditLog'>): AuditEvent | null {
  if (!isRecord(value)) return null;

  const eventId = stringValue(value.event_id);
  const eventType = eventTypeValue(value.event_type);
  if (!eventId || !eventType) return null;

  const display = isRecord(value.display) ? value.display : {};
  const createdAt = stringValue(value.created_at_client, auditCase.updatedAt);
  const sourceModels = isRecord(value.source_models)
    ? sourceModelsValue(value.source_models, auditCase.pipelineVersion)
    : auditCase.sourceModels;

  return {
    event_id: eventId,
    client_event_id: stringValue(value.client_event_id, eventId),
    ...(typeof value.client_sequence === 'number'
      && Number.isInteger(value.client_sequence)
      && value.client_sequence >= 0
      ? { client_sequence: value.client_sequence }
      : {}),
    audit_session_id: stringValue(value.audit_session_id, auditCase.id),
    collection_item_id: nullableStringValue(value.collection_item_id) ?? auditCase.collectionItemId ?? null,
    gcd_issue_id: typeof value.gcd_issue_id === 'number' ? value.gcd_issue_id : auditCase.gcdIssueId ?? null,
    rl_group_id: nullableStringValue(value.rl_group_id) ?? auditCase.rlGroupId ?? null,
    rl_group_index: typeof value.rl_group_index === 'number' ? value.rl_group_index : auditCase.rlGroupIndex ?? null,
    rl_group_size: typeof value.rl_group_size === 'number' ? value.rl_group_size : auditCase.rlGroupSize ?? null,
    view: viewValue(value.view ?? auditCase.view),
    proposal_id: nullableStringValue(value.proposal_id),
    event_type: eventType,
    created_at_client: createdAt,
    created_at_server: nullableStringValue(value.created_at_server),
    reviewer_id: stringValue(value.reviewer_id, auditCase.reviewerId ?? 'local-pwa-reviewer'),
    online_state: value.online_state === 'offline' ? 'offline' : 'online',
    source_models: sourceModels,
    before: eventStateValue(value.before),
    after: eventStateValue(value.after),
    reason: stringValue(value.reason) || undefined,
    page_color: pageColorValue(value.page_color ?? auditCase.pageColor),
    display: {
      action: stringValue(display.action, eventType),
      details: stringValue(display.details),
    },
    sync_status: syncStatusValue(value.sync_status),
  };
}

function normalizeAuditLog(value: unknown, auditCase: Omit<AuditCase, 'auditLog'>): AuditEvent[] {
  if (!Array.isArray(value)) return [];
  return value
    .map((event) => normalizeAuditEvent(event, auditCase))
    .filter((event): event is AuditEvent => event !== null);
}

function readPolygon(value: unknown) {
  if (value === null || value === undefined) return undefined;
  const polygon = polygonValue(value);
  if (!polygon) throw new Error('Invalid defect outline in audit data.');
  return polygon;
}

function normalizeProposal(value: unknown, index: number, updatedAt: string): AuditProposal {
  const raw = isRecord(value) ? value : {};
  const family = familyValue(raw.family);
  const polygon = readPolygon(raw.polygon);
  const originalPolygon = readPolygon(raw.originalPolygon ?? raw.original_polygon);
  const bbox = polygon ? polygonBounds(polygon) : bboxValue(raw.bbox);
  const originalFamily = familyValue(raw.originalFamily ?? raw.original_family ?? raw.family);
  const severityBand = severityBandFromRecord(raw);
  const originalSeverityBand =
    severityBandValue(raw.originalSeverityBand ?? raw.original_severity_band)
    ?? severityBand;
  const vlm = isRecord(raw.vlm) ? raw.vlm : {};
  const evidence = proposalEvidenceValue(vlm.evidence ?? raw.evidence);
  const vlmReviewReasons = vlmReviewReasonsValue(raw, evidence);

  return {
    id: stringValue(raw.id ?? raw.proposal_id, `proposal-${index + 1}`),
    family,
    originalFamily,
    ...(severityBand ? { severityBand } : {}),
    ...(originalSeverityBand ? { originalSeverityBand } : {}),
    bbox,
    polygon,
    originalPolygon,
    originalBbox: originalPolygon ? polygonBounds(originalPolygon) : bboxValue(raw.originalBbox ?? raw.original_bbox, bbox),
    status: statusValue(raw.status),
    originalStatus: statusValue(raw.originalStatus ?? raw.original_status),
    source: stringValue(raw.source, 'detector'),
    consensusGroupId: nullableStringValue(raw.consensusGroupId ?? raw.consensus_group_id),
    proposalSources: stringListValue(raw.proposalSources ?? raw.proposal_sources),
    proposalSourceCount: optionalNumberValue(raw.proposalSourceCount ?? raw.proposal_source_count),
    fusedGroupSize: optionalNumberValue(raw.fusedGroupSize ?? raw.fused_group_size),
    pressability: pressabilityValue(raw.pressability),
    colorBreak: colorBreakValue(raw.colorBreak ?? raw.color_break),
    ...(defectCountValue(raw.defectCount ?? raw.defect_count) ? { defectCount: defectCountValue(raw.defectCount ?? raw.defect_count) } : {}),
    ...(attachmentStateValue(raw.attachmentState ?? raw.attachment_state) ? { attachmentState: attachmentStateValue(raw.attachmentState ?? raw.attachment_state) } : {}),
    dino: dinoEvidenceValue(raw.dino, index),
    vlm: {
      mode: vlm.mode === 'matched' ? 'matched' : 'combined',
      model: stringValue(vlm.model, fallbackSourceModels.vlm),
      confidence: optionalNumberValue(vlm.confidence),
      parsed: typeof vlm.parsed === 'boolean' ? vlm.parsed : true,
      ...(evidence ? { evidence } : {}),
    },
    vlmNotes: stringValue(raw.vlmNotes ?? raw.vlm_notes),
    originalVlmNotes: stringValue(raw.originalVlmNotes ?? raw.original_vlm_notes ?? raw.vlmNotes ?? raw.vlm_notes),
    vlmReviewReasons,
    originalVlmReviewReasons: originalVlmReviewReasonsValue(raw, vlmReviewReasons, evidence),
    reviewerNote: stringValue(raw.reviewerNote ?? raw.reviewer_note),
    rejectionReason: (raw.rejectionReason ?? raw.rejection_reason ?? evidence?.rejection_reason ?? undefined) as RejectionReason | undefined,
    duplicateResolution: (raw.duplicateResolution ?? raw.duplicate_resolution ?? undefined) as DuplicateResolution | undefined,
    canonicalDuplicateAuditSessionId: nullableStringValue(raw.canonicalDuplicateAuditSessionId ?? raw.canonical_duplicate_audit_session_id) ?? undefined,
    canonicalDuplicateProposalId: nullableStringValue(raw.canonicalDuplicateProposalId ?? raw.canonical_duplicate_proposal_id) ?? undefined,
    trainingExcluded: raw.trainingExcluded === true || raw.training_excluded === true || evidence?.training_excluded === true || family === 'custom',
    updatedAt: stringValue(raw.updatedAt ?? raw.updated_at_client, updatedAt),
  };
}

export function normalizeImportedAuditCases(sessions: unknown): AuditCase[] {
  if (!Array.isArray(sessions)) return [];

  return sessions
    .map<AuditCase>((session, index) => {
      const raw = isRecord(session) ? session : {};
      const createdAt = stringValue(raw.createdAt ?? raw.created_at_client, new Date().toISOString());
      const updatedAt = stringValue(raw.updatedAt ?? raw.updated_at_client, createdAt);
      const pipelineVersion = stringValue(raw.pipelineVersion ?? raw.pipeline_version, fallbackSourceModels.policy_version);
      const imageUrl = stringValue(
        raw.imageUrl ?? raw.image_url ?? raw.submittedCoverImageUri ?? raw.submitted_cover_image_uri,
      );
      const metadata = auditCaseMetadataValue(raw.metadata);
      const importedPageColor = pageColorValue(raw.pageColor ?? raw.page_color);
      const labelPageColor = isSlabAuditMetadata(metadata)
        ? pageColorFromQuality(metadata?.pageQuality)
        : 'unknown';

      const auditCase: Omit<AuditCase, 'auditLog'> = {
        id: stringValue(raw.id ?? raw.audit_session_id, `imported-session-${index + 1}`),
        title: stringValue(raw.title, 'Imported Comic'),
        issue: stringValue(raw.issue, '-'),
        view: viewValue(raw.view),
        imageUrl,
        referenceLabel: stringValue(raw.referenceLabel ?? raw.reference_label, 'Clean reference pending'),
        pipelineVersion,
        sourceModels: sourceModelsValue(raw.sourceModels ?? raw.source_models, pipelineVersion),
        nativeImageWidth: optionalNumberValue(raw.nativeImageWidth ?? raw.native_image_width),
        nativeImageHeight: optionalNumberValue(raw.nativeImageHeight ?? raw.native_image_height),
        workingImageWidth: optionalNumberValue(raw.workingImageWidth ?? raw.working_image_width),
        workingImageHeight: optionalNumberValue(raw.workingImageHeight ?? raw.working_image_height),
        usedNativeImage: Boolean(raw.usedNativeImage ?? raw.used_native_image),
        resolutionMode: nullableStringValue(raw.resolutionMode ?? raw.resolution_mode),
        pageColor: importedPageColor === 'unknown' ? labelPageColor : importedPageColor,
        createdAt,
        updatedAt,
        collectionItemId: nullableStringValue(raw.collectionItemId ?? raw.collection_item_id),
        gcdIssueId: typeof raw.gcdIssueId === 'number' ? raw.gcdIssueId : typeof raw.gcd_issue_id === 'number' ? raw.gcd_issue_id : null,
        rlGroupId: nullableStringValue(raw.rlGroupId ?? raw.rl_group_id),
        rlGroupIndex: typeof raw.rlGroupIndex === 'number' ? raw.rlGroupIndex : typeof raw.rl_group_index === 'number' ? raw.rl_group_index : null,
        rlGroupSize: typeof raw.rlGroupSize === 'number' ? raw.rlGroupSize : typeof raw.rl_group_size === 'number' ? raw.rl_group_size : null,
        submittedCoverImageUri: nullableStringValue(raw.submittedCoverImageUri ?? raw.submitted_cover_image_uri),
        cleanReferenceImageUri: nullableStringValue(raw.cleanReferenceImageUri ?? raw.clean_reference_image_uri),
        reviewerId: stringValue(raw.reviewerId ?? raw.reviewer_id, 'local-pwa-reviewer'),
        metadata,
        metadataEdits: metadataEditsValue(raw.metadataEdits ?? raw.metadata_edits),
        proposals: Array.isArray(raw.proposals)
          ? raw.proposals.map((proposal, proposalIndex) => normalizeProposal(proposal, proposalIndex, updatedAt))
          : [],
      };

      return {
        ...auditCase,
        auditLog: normalizeAuditLog(raw.auditLog, auditCase),
      };
    })
    .filter((auditCase) => auditCase.imageUrl.length > 0);
}

export function extractAuditExportCases(payload: unknown): AuditCase[] | null {
  if (!isRecord(payload) || !Array.isArray(payload.cases)) return null;
  return normalizeImportedAuditCases(payload.cases);
}

export async function importGradingResultForAudit(
  request: GradingResultAuditImportRequest,
): Promise<AuditCase[]> {
  const response = await authFetchJson<AuditImportResponse>('/audit/import/grading-result', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  });
  return normalizeImportedAuditCases(response.sessions);
}
