import { FlatMatchChoice } from '../components/FlatMatchChoice';
import { PaperLossChoices } from '../components/PaperLossChoices';
import type { AuditGuide } from '../types/auditGuide';
import { retype, severityGuide, severityValue, sizeChoice, structuralKind, structuralLabel, withCountedBand } from '../utils/auditSeverity';
import { fitPolygon, polygonBounds, validPolygon, type AnnotationPolygon } from '../utils/annotationPolygon';
import { type ChangeEvent, useEffect, useMemo, useRef, useState } from 'react';

import auditFamilyPolicy from '../../../config/audit_family_policy.json';

import { AuditImageViewport } from '../components/AuditImageViewport';
import { PhysicalDefectSelector } from '../components/PhysicalDefectSelector';
import { clearAuditWorkspace, getAuditSyncSummary, getAuditWorkspace, saveAuditWorkspace } from '../db/auditDB';
import { clearCoverImportRunCache, markCoverImportPairsCompleteForAuditSessions } from '../db/coverImportDB';
import {
  clearCoverImportPremiumJobs,
  markCoverImportPremiumJobsAuditConsumedForSessions,
} from '../db/premiumJobDB';
import { addCollectionItem, getAllCollectionItems } from '../storage/collectionDB';
import {
  processAuditSyncQueue,
  resetSyncingAuditEvents,
  startAuditSyncService,
  stopAuditSyncService,
  subscribeAuditSync,
} from '../services/auditSyncService';
import {
  extractAuditExportCases,
  importGradingResultForAudit,
  type GradingResultAuditImportRequest,
} from '../services/auditImportService';
import { buildTrainingCandidateExport } from '../services/auditTrainingExportService';
import { importAuditReadyCaptures } from '../services/captureAuditService';
import { physicalComicIdForAuditCase } from '../services/physicalDefectService';
import {
  projectCompletedCoverImportJobsToAudit,
  refreshAuditCaseImageUrls,
} from '../services/coverImportAuditService';
import {
  auditFamilyDriftRows,
  auditProposalEvidence,
  auditThroughput,
  isAuditAutoResolved,
  markProposalHumanVerified,
  partitionAuditCase,
  proposalIsHumanVerified,
  saveBlockersForAuditBook,
} from '../services/auditTriageService';
import type {
  AuditCase,
  AuditFamily,
  RejectionReason,
  AuditCaseMetadata,
  AuditEvent,
  AuditEventState,
  AuditEventType,
  AuditProposal,
  AuditStatus,
  AuditSyncSummary,
  AuditUndoStep,
  AuditView,
  CanvasMode,
  MetadataFieldEdit,
  PageColor,
  PendingTextUndo,
  SeverityBand,
} from '../types/audit';
import { nextAuditClientSequence } from '../utils/auditEventOrdering';
import type { CollectionItem } from '../types/collection';
import type { Defect } from '../types/nodeTypes';
import { CANONICAL_DEFECT_TYPES } from '../utils/defectNormalization';
import { isSlabAuditMetadata, pageColorFromQuality, pageChoice, pageColorLabels, pageColorOptions } from '../utils/pageColor';
import './AuditPage.css';

const LEGACY_STORAGE_KEY = 'impressable.audit.workspace.v1';
const AUDIT_LAYOUT_STORAGE_KEY = 'impressable.audit.layout.v1';
const MIN_BOX_SIZE = 12;
const MAX_UNDO_STEPS = 30;
const MAX_AUDIT_SYNC_DRAIN_TICKS = 20;
const DEFAULT_REVIEWER_ID = 'local-pwa-reviewer';
const DEFAULT_DINO_MODEL = 'facebook/dinov3-vits16-pretrain-lvd1689m';
const rejectionReasons: Record<RejectionReason, string> = {
  nothing_there: 'Nothing there', artwork: "That’s the art", wrong_type: 'Wrong type',
  wrong_extent: 'Wrong extent', photo_artifact: 'Photo artifact',
  rejected_duplicate: 'Rejected duplicate — same real defect',
  other: 'Other — explain in notes',
};

interface AuditLayoutPreferences {
  casePanelCollapsed: boolean;
  evidencePanelCollapsed: boolean;
  bottomPanelCollapsed: boolean;
  metadataExpanded?: boolean;
}

function loadAuditLayoutPreferences(): Partial<AuditLayoutPreferences> {
  if (typeof window === 'undefined') return {};
  try {
    const value = window.localStorage.getItem(AUDIT_LAYOUT_STORAGE_KEY);
    return value ? JSON.parse(value) as Partial<AuditLayoutPreferences> : {};
  } catch {
    return {};
  }
}

function placeholderCoverUrl(label: string): string {
  const svg = [
    '<svg xmlns="http://www.w3.org/2000/svg" width="900" height="1350" viewBox="0 0 900 1350">',
    '<rect width="900" height="1350" fill="#111827"/>',
    '<rect x="48" y="48" width="804" height="1254" rx="24" fill="none" stroke="#64748b" stroke-width="8" stroke-dasharray="24 20"/>',
    `<text x="450" y="675" fill="#cbd5e1" font-family="sans-serif" font-size="42" text-anchor="middle">${label}</text>`,
    '</svg>',
  ].join('');
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

const frontCoverUrl = placeholderCoverUrl('Front cover not loaded');
const backCoverUrl = placeholderCoverUrl('Back cover not loaded');

const defaultSourceModels = {
  detector: 'dino_focus_zone',
  dino: DEFAULT_DINO_MODEL,
  vlm: 'gemini-3.1-flash-image-preview',
  policy_version: 'dino-vlm-cover-audit-v1',
  pipeline: 'dino_vlm_human_audit',
};

const statusLabels: Record<AuditStatus, string> = {
  pending: 'Pending',
  accepted: 'Accepted',
  rejected: 'Rejected',
  needs_review: 'Review',
};

const statusClassNames: Record<AuditStatus, string> = {
  pending: 'pending',
  accepted: 'accepted',
  rejected: 'rejected',
  needs_review: 'review',
};

const statusEventTypes: Record<AuditStatus, AuditEventType> = {
  pending: 'proposal_marked_pending',
  accepted: 'proposal_accepted',
  rejected: 'proposal_rejected',
  needs_review: 'proposal_marked_review',
};

function changeBookPaper(cases: AuditCase[], pageColor: PageColor) {
  return cases.map(auditCase => {
    const previous = auditCase.pageColor ?? 'unknown';
    if (previous === pageColor) return auditCase;
    const event = makeAuditEvent({ auditCase, eventType: 'page_color_changed', pageColor,
      before: { page_color: previous }, after: { page_color: pageColor }, details: pageColorLabels[pageColor] });
    return { ...auditCase, pageColor, updatedAt: nowIso(), auditLog: [event, ...auditCase.auditLog] };
  });
}

export function GuidedPaperChoice({ cases, setCases }: { cases: AuditCase[]; setCases: (next: AuditCase[]) => void }) {
  return <PaperChoice guided cases={cases} change={value => setCases(changeBookPaper(cases, value))} />;
}

function PaperChoice({ cases, change, guided = false }: {
  cases: AuditCase[]; change: (value: PageColor) => void; guided?: boolean;
}) {
  const value = pageChoice(cases);
  return <div className={guided ? 'guided-field' : 'audit-field'}>
    <label htmlFor="audit-page-color">{guided ? 'Page condition for this book' : 'Page color'}</label>
    <select id="audit-page-color" className="audit-select" value={value}
      onChange={event => change(event.target.value as PageColor)}>
      {!value && <option disabled value="">Photos disagree. Choose one condition</option>}
      {pageColorOptions.map(color => <option key={color} value={color}>{pageColorLabels[color]}</option>)}
    </select>
    <p className={guided ? 'guided-hint' : 'audit-field-hint'}>One answer applies to the whole book. Unknown keeps the original reading.</p>
  </div>;
}

const severityBandLabels: Record<SeverityBand, string> = {
  1: 'trace (1)',
  2: 'minor (2)',
  3: 'moderate (3)',
  4: 'major (4)',
  5: 'severe (5)',
};

const severityBandOptions: SeverityBand[] = [1, 2, 3, 4, 5];

/**
 * Editable comic-metadata fields shown on the audit page's metadata panel
 * (WO-2026-07-17-C). `key` addresses the field on AuditCaseMetadata (the
 * camelCase PWA projection); `ledgerField` is the flat AuditSessionMetadata
 * field name recorded on MetadataFieldEdit / the metadata_field_edited
 * event, matching the backend's snake_case model field names directly
 * (there is no nested identity/slab_metadata object on the audit side to
 * dot-path into, unlike the premium pipeline's record_metadata_edit).
 */
const metadataFieldDefs: Array<{
  key: keyof AuditCaseMetadata;
  ledgerField: string;
  label: string;
  numeric?: boolean;
}> = [
  { key: 'seriesTitle', ledgerField: 'series_title', label: 'Series title' },
  { key: 'issueNumber', ledgerField: 'issue_number', label: 'Issue number' },
  { key: 'publisher', ledgerField: 'publisher', label: 'Publisher' },
  { key: 'year', ledgerField: 'year', label: 'Year', numeric: true },
  { key: 'labelGrade', ledgerField: 'label_grade', label: 'Label grade' },
  { key: 'certNo', ledgerField: 'cert_no', label: 'Cert number' },
  { key: 'pageQuality', ledgerField: 'page_quality', label: 'Page quality' },
];
/** What says which comic it is. For a captured comic its owner sets these in the card above the editor (alpha M2.7). */
const comicNameFields = new Set<keyof AuditCaseMetadata>(['seriesTitle', 'issueNumber', 'publisher', 'year']);

const identitySourceLabels: Record<string, string> = {
  label_ocr: 'Label OCR',
  cover_ocr: 'Cover OCR',
  cert_lookup: 'Cert lookup',
  filename: 'Filename',
  user_submitted: 'User submitted',
  human: 'Human edited',
};

const identityMatchVerdictLabels: Record<string, { label: string; tone: string }> = {
  same_issue: { label: 'Matched', tone: 'accepted' },
  different_issue: { label: 'Mismatch', tone: 'rejected' },
  uncertain: { label: 'Not checked', tone: 'info' },
};

function metadataSourceLabel(source: string | null | undefined): string {
  if (!source) return 'No source';
  return identitySourceLabels[source] ?? source;
}

function metadataCorroboration(
  verdict: string | null | undefined,
): { label: string; tone: string } | null {
  if (!verdict) return null;
  return identityMatchVerdictLabels[verdict] ?? { label: verdict, tone: 'info' };
}

function metadataFieldDisplayValue(
  metadata: AuditCaseMetadata | null | undefined,
  key: keyof AuditCaseMetadata,
): string {
  const value = metadata?.[key];
  return value === null || value === undefined ? '' : String(value);
}

const defaultCases: AuditCase[] = [
  {
    id: 'audit-batman-118-front',
    title: 'Batman',
    issue: '118',
    view: 'front_flat',
    imageUrl: frontCoverUrl,
    referenceLabel: 'Clean reference matched',
    pipelineVersion: 'dino_v3_vlm_low_family_probe',
    sourceModels: defaultSourceModels,
    pageColor: 'unknown',
    createdAt: '2026-06-04T09:15:00.000Z',
    updatedAt: '2026-06-04T09:20:00.000Z',
    collectionItemId: null,
    gcdIssueId: null,
    submittedCoverImageUri: frontCoverUrl,
    cleanReferenceImageUri: null,
    reviewerId: DEFAULT_REVIEWER_ID,
    proposals: [
      {
        id: 'batman-118-front-roi-03',
        family: 'surface_wear',
        originalFamily: 'surface_wear',
        bbox: [132, 748, 212, 934],
        originalBbox: [132, 748, 212, 934],
        status: 'pending',
        originalStatus: 'pending',
        source: 'dino_vlm',
        pressability: 'none',
        colorBreak: true,
        dino: { rank: 3, score: 0.82, percentile: 97, componentPad: 0.02 },
        vlm: {
          mode: 'combined',
          model: 'gemini-3.1-flash-image-preview',
          confidence: 0.9,
          parsed: true,
        },
        originalVlmNotes:
          'The submitted crop shows abrasion and white fibrous lines through the red ink inside the DINO focus zone. The clean reference crop does not show the same scuffed paper texture.',
        vlmNotes:
          'The submitted crop shows abrasion and white fibrous lines through the red ink inside the DINO focus zone. The clean reference crop does not show the same scuffed paper texture.',
        vlmReviewReasons: [],
        originalVlmReviewReasons: [],
        reviewerNote: '',
        updatedAt: '2026-06-04T09:15:00.000Z',
      },
      {
        id: 'batman-118-front-roi-07',
        family: 'stain',
        originalFamily: 'stain',
        bbox: [288, 730, 390, 814],
        originalBbox: [288, 730, 390, 814],
        status: 'needs_review',
        originalStatus: 'needs_review',
        source: 'dino_vlm',
        pressability: 'low',
        colorBreak: false,
        dino: { rank: 7, score: 0.61, percentile: 97, componentPad: 0.02 },
        vlm: {
          mode: 'matched',
          model: 'gemini-3.1-flash-image-preview',
          confidence: 0.66,
          parsed: true,
        },
        originalVlmNotes:
          'Possible irregular brown discoloration near the lower cover art. The VLM called this stain, but the edge is soft and may overlap with printed shadow.',
        vlmNotes:
          'Possible irregular brown discoloration near the lower cover art. The VLM called this stain, but the edge is soft and may overlap with printed shadow.',
        vlmReviewReasons: ['ambiguous printed shadow overlap'],
        originalVlmReviewReasons: ['ambiguous printed shadow overlap'],
        reviewerNote: 'Check against physical scan before accepting.',
        updatedAt: '2026-06-04T09:20:00.000Z',
      },
    ],
    auditLog: [],
  },
  {
    id: 'audit-action-94-back',
    title: 'Action Comics',
    issue: '94',
    view: 'back_flat',
    imageUrl: backCoverUrl,
    referenceLabel: 'Clean reference matched',
    pipelineVersion: 'dino_v3_vlm_low_family_probe',
    sourceModels: defaultSourceModels,
    pageColor: 'unknown',
    createdAt: '2026-06-04T09:31:00.000Z',
    updatedAt: '2026-06-04T09:33:00.000Z',
    collectionItemId: null,
    gcdIssueId: null,
    submittedCoverImageUri: backCoverUrl,
    cleanReferenceImageUri: null,
    reviewerId: DEFAULT_REVIEWER_ID,
    proposals: [
      {
        id: 'action-94-back-roi-01',
        family: 'foxing',
        originalFamily: 'foxing',
        bbox: [516, 130, 614, 238],
        originalBbox: [516, 130, 614, 238],
        status: 'pending',
        originalStatus: 'pending',
        source: 'dino_vlm',
        pressability: 'none',
        colorBreak: false,
        dino: { rank: 1, score: 0.88, percentile: 97, componentPad: 0.02 },
        vlm: {
          mode: 'matched',
          model: 'gemini-3.1-flash-image-preview',
          confidence: 0.74,
          parsed: true,
        },
        originalVlmNotes:
          'Several small reddish brown spots are visible in the submitted crop and absent from the clean reference crop. The spots are clustered enough to match foxing.',
        vlmNotes:
          'Several small reddish brown spots are visible in the submitted crop and absent from the clean reference crop. The spots are clustered enough to match foxing.',
        vlmReviewReasons: [],
        originalVlmReviewReasons: [],
        reviewerNote: '',
        updatedAt: '2026-06-04T09:31:00.000Z',
      },
      {
        id: 'action-94-back-roi-05',
        family: 'water_damage',
        originalFamily: 'water_damage',
        bbox: [68, 366, 202, 476],
        originalBbox: [68, 366, 202, 476],
        status: 'pending',
        originalStatus: 'pending',
        source: 'dino_vlm',
        pressability: 'low',
        colorBreak: false,
        dino: { rank: 5, score: 0.7, percentile: 97, componentPad: 0.02 },
        vlm: {
          mode: 'matched',
          model: 'gemini-3.1-flash-image-preview',
          confidence: 0.81,
          parsed: true,
        },
        originalVlmNotes:
          'The focus zone contains a brown tide line along the edge of the paper. Shape and color are consistent with water exposure rather than normal printing.',
        vlmNotes:
          'The focus zone contains a brown tide line along the edge of the paper. Shape and color are consistent with water exposure rather than normal printing.',
        vlmReviewReasons: [],
        originalVlmReviewReasons: [],
        reviewerNote: '',
        updatedAt: '2026-06-04T09:33:00.000Z',
      },
    ],
    auditLog: [],
  },
];

function formatFamily(value: string): string {
  return value
    .split('_')
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ');
}

function nowIso(): string {
  return new Date().toISOString();
}

function cloneCases(cases: AuditCase[]): AuditCase[] {
  return JSON.parse(JSON.stringify(cases)) as AuditCase[];
}

function findDefaultProposal(proposalId: string): AuditProposal | undefined {
  return defaultCases.flatMap((auditCase) => auditCase.proposals).find((proposal) => proposal.id === proposalId);
}

function isDefaultSmokeWorkspace(casesToCheck: AuditCase[]): boolean {
  if (casesToCheck.length !== defaultCases.length) return false;
  const ids = new Set(casesToCheck.map((auditCase) => auditCase.id));
  return defaultCases.every((auditCase) => ids.has(auditCase.id));
}

function browserOnlineState() {
  return typeof navigator === 'undefined' || navigator.onLine ? 'online' : 'offline';
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function stringValue(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value : undefined;
}

function numberValue(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}

function severityBandValue(value: unknown): SeverityBand | undefined {
  return typeof value === 'number' && severityBandOptions.includes(value as SeverityBand)
    ? (value as SeverityBand)
    : undefined;
}

function formatSeverityBand(value?: SeverityBand): string {
  return value ? severityBandLabels[value] : 'Unset';
}

function importIdFromPayload(payload: unknown, fileName: string): string {
  const record = isRecord(payload) ? payload : {};
  const gradeResult = isRecord(record.grade_result) ? record.grade_result : isRecord(record.result) ? record.result : record;
  const explicitId =
    stringValue(record.import_id) ??
    stringValue(record.job_id) ??
    stringValue(record.audit_id) ??
    stringValue(record.comic_id) ??
    stringValue(gradeResult.comic_id);
  const fileStem = fileName.replace(/\.json$/i, '');
  return explicitId ?? (fileStem || `audit-import-${Date.now()}`);
}

function imageUriMap(value: unknown): Partial<Record<AuditView, string>> {
  if (!isRecord(value)) return {};
  const mapped: Partial<Record<AuditView, string>> = {};
  const views: AuditView[] = ['front_flat', 'back_flat', 'front_angled', 'back_angled', 'centerfold'];
  for (const view of views) {
    const uri = stringValue(value[view]);
    if (uri) mapped[view] = uri;
  }
  return mapped;
}

function buildAuditImportRequest(payload: unknown, fileName: string): GradingResultAuditImportRequest {
  const record = isRecord(payload) ? payload : {};
  const gradeResult = record.grade_result ?? record.result ?? payload;
  const submittedUris = imageUriMap(record.submitted_cover_image_uris ?? record.submittedCoverImageUris);
  const cleanReferenceUris = imageUriMap(record.clean_reference_image_uris ?? record.cleanReferenceImageUris);
  const frontImage = stringValue(record.front_image_url ?? record.frontCoverImageUri ?? record.front_cover_image_uri);
  const backImage = stringValue(record.back_image_url ?? record.backCoverImageUri ?? record.back_cover_image_uri);

  if (frontImage) submittedUris.front_flat = frontImage;
  if (backImage) submittedUris.back_flat = backImage;

  return {
    grade_result: gradeResult,
    import_id: importIdFromPayload(payload, fileName),
    title: stringValue(record.title ?? record.comic_name),
    issue: stringValue(record.issue ?? record.issue_number),
    collection_item_id: stringValue(record.collection_item_id ?? record.collectionItemId),
    gcd_issue_id: numberValue(record.gcd_issue_id ?? record.gcdIssueId),
    rl_group_id: stringValue(record.rl_group_id ?? record.rlGroupId),
    rl_group_size: numberValue(record.rl_group_size ?? record.rlGroupSize),
    rl_group_offset: numberValue(record.rl_group_offset ?? record.rlGroupOffset),
    reviewer_id: DEFAULT_REVIEWER_ID,
    submitted_cover_image_uris: submittedUris,
    clean_reference_image_uris: cleanReferenceUris,
  };
}

function withImageFallbacks(importedCases: AuditCase[]): AuditCase[] {
  return importedCases.map((auditCase) => {
    const fallbackImage = auditCase.view === 'back_flat' || auditCase.view === 'back_angled'
      ? backCoverUrl
      : frontCoverUrl;
    const imageUrl = auditCase.imageUrl || auditCase.submittedCoverImageUri || fallbackImage;
    return {
      ...auditCase,
      imageUrl,
      submittedCoverImageUri: auditCase.submittedCoverImageUri ?? imageUrl,
    };
  });
}

function importErrorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function auditSyncSummaryMessage(summary: AuditSyncSummary): string {
  return `${summary.queued} queued, ${summary.syncing} syncing, ${summary.failed} failed`;
}

async function drainAuditSyncQueueForClear(): Promise<AuditSyncSummary> {
  await resetSyncingAuditEvents();
  let summary = await getAuditSyncSummary();

  for (let attempt = 0; attempt < MAX_AUDIT_SYNC_DRAIN_TICKS && summary.total > 0; attempt += 1) {
    summary = await processAuditSyncQueue({ force: true });
    if (summary.total === 0 || summary.failed > 0) break;
  }

  return getAuditSyncSummary();
}

export function proposalSnapshot(proposal: AuditProposal): AuditEventState {
  return {
    bbox: proposal.bbox,
    polygon: proposal.polygon ?? null,
    family: proposal.family,
    severity_band: proposal.severityBand ?? null,
    attachment_state: proposal.attachmentState ?? null,
    defect_count: proposal.defectCount ?? null,
    view_match: proposal.viewMatch ?? null,
    color_break: proposal.colorBreak ?? null,
    status: proposal.status,
    vlm_notes: proposal.vlmNotes,
    vlm_review_reasons: proposal.vlmReviewReasons ?? [],
    reviewer_note: proposal.reviewerNote,
    rejection_reason: proposal.rejectionReason ?? null,
    duplicate_resolution: proposal.duplicateResolution ?? null,
    canonical_duplicate_audit_session_id: proposal.canonicalDuplicateAuditSessionId ?? null,
    canonical_duplicate_proposal_id: proposal.canonicalDuplicateProposalId ?? null,
    proposal_exists: true,
  };
}

function eventActionLabel(eventType: AuditEventType): string {
  return eventType
    .split('_')
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ');
}

function buildSourceModels(auditCase: AuditCase, proposal?: AuditProposal | null) {
  return {
    ...auditCase.sourceModels,
    vlm: proposal?.vlm.model ?? auditCase.sourceModels.vlm,
    policy_version: auditCase.sourceModels.policy_version || auditCase.pipelineVersion,
  };
}

export function makeAuditEvent({
  auditCase,
  proposal,
  eventType,
  before,
  after,
  details,
  reason,
  pageColor,
  collectionItemId,
}: {
  auditCase: AuditCase;
  proposal?: AuditProposal | null;
  eventType: AuditEventType;
  before: AuditEventState | null;
  after: AuditEventState | null;
  details: string;
  reason?: string;
  pageColor?: PageColor;
  collectionItemId?: string | null;
}): AuditEvent {
  const eventId = crypto.randomUUID();
  const createdAt = nowIso();
  return {
    event_id: eventId,
    client_event_id: crypto.randomUUID(),
    client_sequence: nextAuditClientSequence(auditCase),
    audit_session_id: auditCase.id,
    collection_item_id: collectionItemId ?? auditCase.collectionItemId ?? null,
    gcd_issue_id: auditCase.gcdIssueId ?? null,
    rl_group_id: auditCase.rlGroupId ?? null,
    rl_group_index: auditCase.rlGroupIndex ?? null,
    rl_group_size: auditCase.rlGroupSize ?? null,
    view: auditCase.view,
    proposal_id: proposal?.id ?? null,
    event_type: eventType,
    created_at_client: createdAt,
    created_at_server: null,
    reviewer_id: auditCase.reviewerId ?? DEFAULT_REVIEWER_ID,
    online_state: browserOnlineState(),
    source_models: buildSourceModels(auditCase, proposal),
    before,
    after,
    reason,
    page_color: pageColor ?? auditCase.pageColor ?? 'unknown',
    display: {
      action: eventActionLabel(eventType),
      details,
    },
    sync_status: 'queued',
  };
}

interface MetadataFieldEditPlan {
  caseId: string;
  event: AuditEvent;
  ledgerEntry: MetadataFieldEdit;
}

/**
 * Build the per-case event + ledger entry for a committed metadata field
 * edit, for the active case and every same-book sibling it should propagate
 * to (WO-2026-07-17-C deliverable 3). Each affected case gets its own
 * MetadataFieldEdit (recording *that* case's own pre-edit value/source) and
 * its own metadata_field_edited AuditEvent, mirroring how collection_saved
 * already emits one event per book-sibling case in handleSaveBookToCollection.
 *
 * `originalCasesById` is a pre-edit snapshot (captured on focus, before live
 * typing mutates the active case's metadata via handleMetadataFieldChange)
 * so the active case's own "original" value is not clobbered by its
 * in-progress edit by the time blur commits it.
 */
function buildMetadataFieldEditPlans(
  affectedCases: AuditCase[],
  originalCasesById: Map<string, AuditCase>,
  fieldDef: (typeof metadataFieldDefs)[number],
  newValueText: string | null,
  editedAt: string,
): MetadataFieldEditPlan[] {
  return affectedCases.map((auditCase) => {
    const originalCase = originalCasesById.get(auditCase.id) ?? auditCase;
    const rawOriginal = metadataFieldDisplayValue(originalCase.metadata, fieldDef.key);
    const originalValue = rawOriginal === '' ? null : rawOriginal;
    const originalSource = originalCase.metadata?.identitySource ?? null;
    const ledgerEntry: MetadataFieldEdit = {
      field: fieldDef.ledgerField,
      original_value: originalValue,
      original_source: originalSource,
      new_value: newValueText,
      edited_by: 'human_qa',
      edited_at: editedAt,
    };
    const event = makeAuditEvent({
      auditCase,
      proposal: null,
      eventType: 'metadata_field_edited',
      before: {
        metadata_field: fieldDef.ledgerField,
        metadata_value: originalValue,
        metadata_source: originalSource,
      },
      after: {
        metadata_field: fieldDef.ledgerField,
        metadata_value: newValueText,
        metadata_source: 'human',
      },
      details: `${fieldDef.label} set to ${newValueText ?? '(empty)'}`,
    });
    return { caseId: auditCase.id, event, ledgerEntry };
  });
}

function classifyBboxEvent(before: [number, number, number, number], after: [number, number, number, number]): AuditEventType {
  const beforeWidth = before[2] - before[0];
  const beforeHeight = before[3] - before[1];
  const afterWidth = after[2] - after[0];
  const afterHeight = after[3] - after[1];
  return beforeWidth === afterWidth && beforeHeight === afterHeight ? 'bbox_moved' : 'bbox_resized';
}

function clearLegacyAuditStorage() {
  if (typeof window === 'undefined') return;
  window.localStorage.removeItem(LEGACY_STORAGE_KEY);
}

function clamp(value: number, min = 0, max = 1000): number {
  return Math.max(min, Math.min(max, value));
}

function sanitizeBbox(bbox: [number, number, number, number]): [number, number, number, number] {
  let [x1, y1, x2, y2] = bbox.map((value) => Math.round(clamp(value))) as [number, number, number, number];
  if (x2 < x1) [x1, x2] = [x2, x1];
  if (y2 < y1) [y1, y2] = [y2, y1];
  if (x2 - x1 < MIN_BOX_SIZE) x2 = clamp(x1 + MIN_BOX_SIZE);
  if (y2 - y1 < MIN_BOX_SIZE) y2 = clamp(y1 + MIN_BOX_SIZE);
  if (x2 > 1000) {
    x1 = clamp(1000 - MIN_BOX_SIZE);
    x2 = 1000;
  }
  if (y2 > 1000) {
    y1 = clamp(1000 - MIN_BOX_SIZE);
    y2 = 1000;
  }
  return [x1, y1, x2, y2];
}

function statusCounts(proposals: AuditProposal[]) {
  return proposals.reduce<Record<AuditStatus, number>>(
    (acc, proposal) => {
      acc[proposal.status] += 1;
      return acc;
    },
    { pending: 0, accepted: 0, rejected: 0, needs_review: 0 },
  );
}

function isDisabledModelRef(value?: string | null): boolean {
  const normalized = (value ?? '').trim().toLowerCase();
  return !normalized || normalized === 'none' || normalized === 'disabled' || normalized === 'unknown';
}

function sourceLabelForProposal(auditCase: AuditCase, proposal: AuditProposal): string {
  if (proposal.source === 'manual') return 'Human';
  const hasVlm = !isDisabledModelRef(auditCase.sourceModels.vlm);
  const hasDino = !isDisabledModelRef(auditCase.sourceModels.dino);
  const hasRfdetr = auditCase.sourceModels.detector.toLowerCase().includes('rfdetr');
  const pipeline = auditCase.sourceModels.pipeline?.toLowerCase() ?? '';

  if (!hasVlm) {
    if (hasRfdetr) return 'RF-DETR only';
    return pipeline.includes('harness') ? 'YOLO/SAHI only' : 'Detector only';
  }
  if (hasRfdetr) return 'RF-DETR + VLM';
  if (hasDino) return 'DINO + VLM';
  return 'YOLO/SAHI + VLM';
}

function detectorSignalLabel(auditCase: AuditCase): string {
  if (auditCase.sourceModels.detector.toLowerCase().includes('rfdetr')) return 'RF-DETR';
  return isDisabledModelRef(auditCase.sourceModels.dino) ? 'Detector' : 'DINO';
}

function vlmSignalText(auditCase: AuditCase, proposal: AuditProposal): string {
  if (isDisabledModelRef(auditCase.sourceModels.vlm)) return 'disabled';
  if (proposal.vlm.confidence === null) return `${proposal.vlm.mode} · score unavailable`;
  return `${proposal.vlm.mode} · ${(proposal.vlm.confidence * 100).toFixed(0)}%`;
}

function proposalConfidenceText(proposal: AuditProposal): string {
  return proposal.vlm.confidence === null
    ? 'score unavailable'
    : `${(proposal.vlm.confidence * 100).toFixed(0)}%`;
}

function proposalToDefect(proposal: AuditProposal): Defect {
  return {
    id: proposal.id,
    type: proposal.family,
    severity: proposal.status === 'needs_review' ? 'moderate' : 'minor',
    ...(proposal.severityBand ? { severity_band: proposal.severityBand } : {}),
    color_break: proposal.colorBreak ?? false,
    pressability: proposal.pressability,
    fix_method_category: proposal.pressability === 'none' ? 'none' : 'review_required',
    safety_level: proposal.pressability === 'none' ? 'low' : 'medium',
    expected_grade_delta_min: 0,
    expected_grade_delta_max: proposal.status === 'accepted' ? 0.2 : 0,
    bbox: proposal.bbox,
    polygon: proposal.polygon,
    confidence: proposal.vlm.confidence ?? 0,
    label: formatFamily(proposal.family),
    description: proposal.vlmNotes,
    pressable: proposal.pressability !== 'none',
  };
}

function normalizedBookKey(auditCase: AuditCase): string {
  if (auditCase.gcdIssueId) return `gcd:${auditCase.gcdIssueId}`;
  return `${auditCase.title.trim().toLowerCase()}#${auditCase.issue.trim().toLowerCase()}`;
}

function auditJobId(auditCase: AuditCase): string | null {
  return auditCase.id.match(
    /^audit:(.+):(?:front_flat|back_flat|front_angled|back_angled|centerfold)$/,
  )?.[1] ?? null;
}

function completionKeyForAuditCase(auditCase: AuditCase): string {
  return auditJobId(auditCase) ?? normalizedBookKey(auditCase);
}

function unsavedAuditCases(casesToCheck: AuditCase[]): AuditCase[] {
  return casesToCheck.filter((auditCase) => !auditCase.collectionItemId);
}

function displayNameForAuditBook(auditCase: AuditCase): string {
  return auditCase.issue && auditCase.issue !== '-' ? `${auditCase.title} #${auditCase.issue}` : auditCase.title;
}

function collectionItemMatchesAuditBook(item: CollectionItem, auditCase: AuditCase): boolean {
  if (auditCase.gcdIssueId && item.gcdIssueId === String(auditCase.gcdIssueId)) return true;
  const itemTitle = (item.title || item.issue).trim().toLowerCase();
  const itemIssue = (item.issueNumber || '').trim().toLowerCase();
  return itemTitle === auditCase.title.trim().toLowerCase() && itemIssue === auditCase.issue.trim().toLowerCase();
}

export function buildCollectionItemFromAuditCases(bookCases: AuditCase[]): CollectionItem {
  const primaryCase = bookCases[0];
  const finalProposals = bookCases.flatMap((auditCase) =>
    auditCase.proposals.filter((proposal) => proposal.status !== 'rejected' && proposal.family !== 'custom' && !proposal.trainingExcluded),
  );
  const defects = finalProposals.map(proposalToDefect);
  const images = Array.from(
    new Set(
      bookCases
        .map((auditCase) => auditCase.submittedCoverImageUri || auditCase.imageUrl)
        .filter((value): value is string => Boolean(value)),
    ),
  );
  const accepted = finalProposals.filter((proposal) => proposal.status === 'accepted').length;
  const review = finalProposals.filter((proposal) => proposal.status === 'needs_review').length;
  const pageColors = Array.from(new Set(bookCases.map((auditCase) => pageColorLabels[auditCase.pageColor ?? 'unknown'])));
  const roi = {
    currentValue: 0,
    potentialValue: 0,
    estimatedProfit: 0,
    priceSource: 'none' as const,
    recommendation: 'unknown' as const,
    isStale: false,
    currentGrade: '',
    potentialGrade: '',
    reasoningTags: ['audit_saved'],
  };

  return {
    id: crypto.randomUUID(),
    issue: displayNameForAuditBook(primaryCase),
    currentGrade: '',
    potentialGrade: '',
    defects,
    pressabilityScore: Math.max(0, 100 - defects.length * 10),
    roi,
    currentPriceSource: null,
    potentialPriceSource: null,
    estimatedProfit: 0,
    recommendation: 'unknown',
    dateAdded: Date.now(),
    lastAnalyzed: Date.now(),
    images,
    notes: `Saved from audit. Accepted: ${accepted}; review: ${review}; page color: ${pageColors.join(', ')}.`
      + bookCases.flatMap(c => c.proposals.filter(p => p.family === 'custom' || p.trainingExcluded)
        .map(p => `\nCustom feedback (not graded or trained): ${p.reviewerNote}`)).join(''),
    pageQuality: pageColors.join(', '),
    title: primaryCase.title,
    publisher: primaryCase.metadata?.publisher ?? undefined,
    year: primaryCase.metadata?.year ?? undefined,
    issueNumber: primaryCase.issue === '-' ? undefined : primaryCase.issue,
    gcdIssueId: primaryCase.gcdIssueId ? String(primaryCase.gcdIssueId) : undefined,
    coverUrl: primaryCase.cleanReferenceImageUri ?? undefined,
    tags: ['audit'],
  };
}

export function unresolvedDefectsForSave(bookCases: AuditCase[]): Array<{ auditCase: AuditCase; proposal: AuditProposal }> {
  return saveBlockersForAuditBook(bookCases, severityRequiredForAuditFamily)
    .map(({ auditCase, proposal }) => ({ auditCase, proposal }));
}

export function severityRequiredForAuditFamily(family: AuditFamily): boolean {
  return family !== 'custom' && !auditFamilyPolicy.severity_optional_families.includes(family);
}

function defaultTriageProposalId(auditCase: AuditCase | undefined): string {
  if (!auditCase) return '';
  const buckets = partitionAuditCase(auditCase);
  return buckets.needsDecision[0]?.id
    ?? buckets.spotCheck[0]?.id
    ?? [...buckets.autoResolvedByFamily.values()][0]?.[0]?.id
    ?? '';
}

export function auditProposalsForOverlay(
  proposals: AuditProposal[],
  hiddenProposalIds: ReadonlySet<string>,
  showAutoResolvedLayer: boolean,
): AuditProposal[] {
  return proposals
    .filter((proposal) => proposal.status !== 'rejected')
    .filter((proposal) => !hiddenProposalIds.has(proposal.id))
    .filter((proposal) => showAutoResolvedLayer || !isAuditAutoResolved(proposal));
}

export function auditCasesForJsonExport(casesToExport: AuditCase[]): AuditCase[] {
  return casesToExport.map((auditCase) => ({
    ...auditCase,
    proposals: auditCase.proposals.map((proposal) => ({
      ...proposal,
      ...(proposal.severityBand ? { severity_band: proposal.severityBand } : {}),
      ...(proposal.originalSeverityBand ? { original_severity_band: proposal.originalSeverityBand } : {}),
    })),
  }));
}

export interface CaptureAuditAdapter {
  blocked?: boolean;
  /** The page shows a "This comic" card above the editor where the owner says what comic it is. The server lays
   *  that name over the saved audit, so the editor shows the name and does not edit it. */
  comicNamedAbove?: boolean;
  /** The kinds the server's audit guide offers (the guided audit's list). When given, the editor offers these and
   *  the box's own kind, so both editors agree: spine roll and split, no separate ticks (Robert, 12 Nov). */
  offeredKinds?: string[];
  guide?: AuditGuide;
  physicalComicId?: string;
  /** Each view's cover outline in canvas units, by case id: the ruler's scale. A view without one gets no ruler. */
  coverOutlines?: Record<string, number[][]>;
  initialCases: AuditCase[];
  selectedCaseId: string | null;
  reviewEverything: boolean;
  onChange: (cases: AuditCase[], selectedCaseId: string | null, reviewEverything: boolean) => void;
  onComplete: (cases: AuditCase[], reviewEverything: boolean, destination?: 'grade') => Promise<void>;
}

export function AuditPage({ capture }: { capture?: CaptureAuditAdapter } = {}) {
  const initialLayoutPreferences = useRef(loadAuditLayoutPreferences()).current;
  const [cases, setCases] = useState<AuditCase[]>(capture?.initialCases ?? []);
  const [selectedCaseIndex, setSelectedCaseIndex] = useState(() => Math.max(0, capture?.initialCases.findIndex(c => c.id === capture.selectedCaseId) ?? 0));
  const [selectedProposalId, setSelectedProposalId] = useState('');
  const [canvasMode, setCanvasMode] = useState<CanvasMode>('select');
  const [newBoxFamily, setNewBoxFamily] = useState<AuditFamily>();
  const [metadataExpanded, setMetadataExpanded] = useState(
    initialLayoutPreferences.metadataExpanded ?? Boolean(capture),
  );
  const [casePanelCollapsed, setCasePanelCollapsed] = useState(
    initialLayoutPreferences.casePanelCollapsed ?? false,
  );
  const [evidencePanelCollapsed, setEvidencePanelCollapsed] = useState(
    initialLayoutPreferences.evidencePanelCollapsed ?? false,
  );
  const [bottomPanelCollapsed, setBottomPanelCollapsed] = useState(
    initialLayoutPreferences.bottomPanelCollapsed ?? false,
  );
  const [hiddenProposalIds, setHiddenProposalIds] = useState<Set<string>>(() => new Set());
  const [undoStack, setUndoStack] = useState<AuditUndoStep[]>([]);
  const [storageState, setStorageState] = useState<'loading' | 'saved' | 'saving' | 'error'>('loading');
  const [importState, setImportState] = useState<'idle' | 'importing' | 'clearing' | 'error'>('idle');
  const [importError, setImportError] = useState<string | null>(null);
  const [collectionSaveState, setCollectionSaveState] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');
  const [collectionSaveError, setCollectionSaveError] = useState<string | null>(null);
  const [reviewEverything, setReviewEverything] = useState(capture?.reviewEverything ?? false);
  const [showAutoResolvedLayer, setShowAutoResolvedLayer] = useState(true);
  const [expandedAutoFamilies, setExpandedAutoFamilies] = useState<Set<AuditFamily>>(() => new Set());
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [syncSummary, setSyncSummary] = useState<AuditSyncSummary>({ queued: 0, syncing: 0, failed: 0, synced: 0, total: 0 });
  const [isBrowserOnline, setIsBrowserOnline] = useState(() =>
    typeof navigator === 'undefined' ? true : navigator.onLine,
  );
  const hasHydratedRef = useRef(false);
  const devUrlImportRef = useRef(false);
  const importFileRef = useRef<HTMLInputElement | null>(null);
  const pendingTextUndoRef = useRef<Record<string, PendingTextUndo>>({});
  // Reuses PendingTextUndo's shape for metadata-field undo baselines; the
  // `proposalId` slot holds the audit case id (metadata edits are
  // case-scoped, not proposal-scoped), keyed by `${caseId}:metadata:${key}`.
  const pendingMetadataUndoRef = useRef<Record<string, PendingTextUndo>>({});
  const sessionStartedAtRef = useRef(Date.now());

  const activeCase = cases[selectedCaseIndex] ?? cases[0] ?? null;
  const activeProposal = activeCase?.proposals.find((proposal) => proposal.id === selectedProposalId) ?? activeCase?.proposals[0] ?? null;
  const activeKind = activeProposal ? severityGuide(activeProposal.family, capture?.guide) : undefined;
  const activeBookCases = useMemo(
    () => (capture ? cases : activeCase ? cases.filter((auditCase) => completionKeyForAuditCase(auditCase) === completionKeyForAuditCase(activeCase)) : []),
    [activeCase, cases, capture],
  );
  const activeBookCollectionItemId = activeBookCases.find((auditCase) => auditCase.collectionItemId)?.collectionItemId ?? null;
  const activeBookKey = activeCase ? completionKeyForAuditCase(activeCase) : null;
  const previousBookKey = useRef(activeBookKey);

  useEffect(() => {
    if (capture) return;
    let isMounted = true;

    async function hydrateAuditWorkspace() {
      try {
        const workspace = await getAuditWorkspace();
        if (!isMounted) return;

        let nextCases = workspace ? await refreshAuditCaseImageUrls(unsavedAuditCases(workspace.cases)) : [];
        let nextUndoStack = workspace?.undoStack.slice(0, MAX_UNDO_STEPS) ?? [];

        if (workspace && isDefaultSmokeWorkspace(workspace.cases)) {
          nextCases = [];
          nextUndoStack = [];
          await clearAuditWorkspace();
        }

        setCases(nextCases);
        setUndoStack(nextUndoStack);
        setSelectedCaseIndex(0);
        setSelectedProposalId(defaultTriageProposalId(nextCases[0]));
        clearLegacyAuditStorage();
        hasHydratedRef.current = true;
        setStorageState('saved');
        void processAuditSyncQueue();
      } catch (error) {
        if (!isMounted) return;
        hasHydratedRef.current = true;
        setStorageState('error');
        setImportState('error');
        setImportError(importErrorMessage(error));
      }
    }

    void hydrateAuditWorkspace();

    return () => {
      isMounted = false;
    };
  }, []);

  useEffect(() => {
    if (capture) {
      capture.onChange(cases, cases[selectedCaseIndex]?.id ?? null, reviewEverything);
      return;
    }
    if (!hasHydratedRef.current) return;
    setStorageState('saving');
    const saveTimer = window.setTimeout(() => {
      saveAuditWorkspace(cases, undoStack)
        .then(() => {
          setStorageState('saved');
          void processAuditSyncQueue();
        })
        .catch(() => setStorageState('error'));
    }, 250);
    return () => window.clearTimeout(saveTimer);
  }, [cases, undoStack, selectedCaseIndex, reviewEverything, capture?.onChange]);

  useEffect(() => {
    if (capture) return;
    const unsubscribe = subscribeAuditSync(setSyncSummary);
    startAuditSyncService();
    void resetSyncingAuditEvents();
    return () => {
      unsubscribe();
      stopAuditSyncService();
    };
  }, []);

  useEffect(() => {
    const handleOnline = () => setIsBrowserOnline(true);
    const handleOffline = () => setIsBrowserOnline(false);
    window.addEventListener('online', handleOnline);
    window.addEventListener('offline', handleOffline);
    return () => {
      window.removeEventListener('online', handleOnline);
      window.removeEventListener('offline', handleOffline);
    };
  }, []);

  useEffect(() => {
    if (!activeCase) return;
    if (!activeCase.proposals.some((proposal) => proposal.id === selectedProposalId)) {
      setSelectedProposalId(defaultTriageProposalId(activeCase));
    }
  }, [activeCase, selectedProposalId]);

  useEffect(() => {
    // Initial async hydration already starts with review-all off. Do not let
    // that delayed effect erase a user's first click after the editor appears.
    if (!capture && previousBookKey.current !== null) setReviewEverything(false);
    previousBookKey.current = activeBookKey;
    setExpandedAutoFamilies(new Set());
  }, [activeBookKey]);

  useEffect(() => {
    try {
      window.localStorage.setItem(AUDIT_LAYOUT_STORAGE_KEY, JSON.stringify({
        casePanelCollapsed,
        evidencePanelCollapsed,
        bottomPanelCollapsed,
        metadataExpanded,
      } satisfies AuditLayoutPreferences));
    } catch {
      // The audit remains usable when browser storage is unavailable.
    }
  }, [casePanelCollapsed, evidencePanelCollapsed, bottomPanelCollapsed, metadataExpanded]);

  useEffect(() => {
    setHiddenProposalIds(new Set());
  }, [activeBookKey]);

  useEffect(() => {
    if (capture) setCollectionSaveError(null);
  }, [cases]);

  useEffect(() => {
    const tick = () => setElapsedSeconds(Math.floor((Date.now() - sessionStartedAtRef.current) / 1000));
    tick();
    const interval = window.setInterval(tick, 30_000);
    return () => window.clearInterval(interval);
  }, []);

  useEffect(() => {
    if (!activeBookCollectionItemId && collectionSaveState === 'saved') {
      setCollectionSaveState('idle');
    }
  }, [activeBookCollectionItemId, collectionSaveState]);

  useEffect(() => {
    if (!import.meta.env.DEV || !hasHydratedRef.current || devUrlImportRef.current) return;

    const currentUrl = new URL(window.location.href);
    const importPathParam = currentUrl.searchParams.get('auditImport');
    if (!importPathParam) return;
    const importPath = importPathParam;

    devUrlImportRef.current = true;
    setImportState('importing');
    setImportError(null);

    async function importDevAuditJson() {
      try {
        const importUrl = new URL(importPath, window.location.origin);
        if (importUrl.origin !== window.location.origin || !importUrl.pathname.startsWith('/audit-imports/')) {
          throw new Error('Dev audit import must be a same-origin /audit-imports/ JSON file.');
        }

        const response = await fetch(importUrl.toString(), { cache: 'no-store' });
        if (!response.ok) {
          throw new Error(`Dev audit import failed: HTTP ${response.status}`);
        }

        const payload = (await response.json()) as unknown;
        const exportedCases = extractAuditExportCases(payload);
        if (!exportedCases) {
          throw new Error('Dev audit import did not include audit export cases.');
        }

        const nextCases = withImageFallbacks(exportedCases);
        if (nextCases.length === 0) {
          throw new Error('Dev audit import did not include cover cases.');
        }

        await saveAuditWorkspace(nextCases, []);
        pushUndoStep('Import dev audit JSON');
        setCases(nextCases);
        setSelectedCaseIndex(0);
        setSelectedProposalId(defaultTriageProposalId(nextCases[0]));
        setCanvasMode('select');
        setImportState('idle');
        setCollectionSaveState('idle');
        setCollectionSaveError(null);
        pendingTextUndoRef.current = {};
        currentUrl.searchParams.delete('auditImport');
        window.history.replaceState(null, '', `${currentUrl.pathname}${currentUrl.search}${currentUrl.hash}`);
      } catch (error) {
        setImportState('error');
        setImportError(importErrorMessage(error));
      }
    }

    void importDevAuditJson();
  });

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (capture?.blocked) return;
      if (event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement || event.target instanceof HTMLSelectElement) {
        return;
      }
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'z') {
        event.preventDefault();
        handleUndo();
      }
      if (event.key.toLowerCase() === 'a') handleDecision('accepted');
      if (event.key.toLowerCase() === 'r') handleDecision('rejected');
      if (event.key.toLowerCase() === 'n') moveToNextProposal();
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  });

  const triageBuckets = useMemo(
    () => activeCase ? partitionAuditCase(activeCase, reviewEverything) : null,
    [activeCase, reviewEverything],
  );
  const throughput = useMemo(() => auditThroughput(cases), [cases]);
  const familyDrift = useMemo(() => auditFamilyDriftRows(cases), [cases]);
  const selectedIds = useMemo(
    () => new Set(
      activeProposal && activeProposal.status !== 'rejected' && !hiddenProposalIds.has(activeProposal.id)
        ? [activeProposal.id]
        : [],
    ),
    [activeProposal, hiddenProposalIds],
  );
  const autoResolvedIds = useMemo(
    () => new Set(
      activeCase?.proposals
        .filter((proposal) => isAuditAutoResolved(proposal))
        .map((proposal) => proposal.id) ?? [],
    ),
    [activeCase],
  );
  const defects = useMemo(
    () => activeCase
      ? auditProposalsForOverlay(activeCase.proposals, hiddenProposalIds, showAutoResolvedLayer)
          .map(proposalToDefect)
      : [],
    [activeCase, hiddenProposalIds, showAutoResolvedLayer],
  );
  const hiddenProposalCount = useMemo(
    () => activeCase?.proposals.filter((proposal) => hiddenProposalIds.has(proposal.id)).length ?? 0,
    [activeCase, hiddenProposalIds],
  );
  const mutedAutoResolvedIds = useMemo(
    () => reviewEverything ? new Set<string>() : autoResolvedIds,
    [autoResolvedIds, reviewEverything],
  );
  const canUndo = undoStack.length > 0;
  const collectionSaveLabel =
    collectionSaveState === 'saving'
      ? 'Saving Book'
      : activeBookCollectionItemId || collectionSaveState === 'saved'
        ? 'Book Saved'
        : 'Save Book';
  const storageLabel =
    storageState === 'loading' ? 'Loading' : storageState === 'saving' ? 'Saving' : storageState === 'error' ? 'Save error' : 'Saved';
  const storagePillClass = storageState === 'error' ? 'rejected' : storageState === 'saved' ? 'accepted' : 'info';
  const syncLabel =
    syncSummary.failed > 0
      ? `${syncSummary.failed} sync failed`
      : syncSummary.syncing > 0
        ? `${syncSummary.syncing} syncing`
        : syncSummary.queued > 0
          ? `${syncSummary.queued} queued`
          : 'Synced';
  const syncPillClass = syncSummary.failed > 0 ? 'rejected' : syncSummary.queued > 0 || syncSummary.syncing > 0 ? 'info' : 'accepted';
  const importBusy = importState === 'importing' || importState === 'clearing';

  function pushUndoStep(label: string) {
    setUndoStack((previous) => [
      {
        id: crypto.randomUUID(),
        label,
        cases: cloneCases(cases),
        selectedCaseIndex,
        selectedProposalId,
        createdAt: nowIso(),
      },
      ...previous,
    ].slice(0, MAX_UNDO_STEPS));
  }

  function updateProposal(
    proposalId: string,
    updater: (proposal: AuditProposal) => AuditProposal,
    event?: AuditEvent,
    undoLabel?: string,
  ) {
    if (undoLabel) {
      pushUndoStep(undoLabel);
    }
    setCases((previous) =>
      previous.map((auditCase, index) => {
        if (index !== selectedCaseIndex) return auditCase;
        return {
          ...auditCase,
          updatedAt: nowIso(),
          proposals: auditCase.proposals.map((proposal) =>
            proposal.id === proposalId
              ? (event ? markProposalHumanVerified(updater(proposal)) : updater(proposal))
              : proposal,
          ),
          auditLog: event ? [event, ...auditCase.auditLog] : auditCase.auditLog,
        };
      }),
    );
  }

  function updateActiveCase(
    updater: (auditCase: AuditCase) => AuditCase,
    event?: AuditEvent,
    undoLabel?: string,
  ) {
    if (undoLabel) {
      pushUndoStep(undoLabel);
    }
    setCases((previous) =>
      previous.map((auditCase, index) => {
        if (index !== selectedCaseIndex) return auditCase;
        const updatedCase = updater(auditCase);
        return {
          ...updatedCase,
          auditLog: event ? [event, ...updatedCase.auditLog] : updatedCase.auditLog,
        };
      }),
    );
  }

  function handlePageColorChange(pageColor: PageColor) {
    if (!activeCase) return;
    if (capture) {
      pushUndoStep(`Change book page condition to ${pageColorLabels[pageColor]}`);
      setCases(changeBookPaper(cases, pageColor));
      return;
    }
    const event = makeAuditEvent({
      auditCase: activeCase,
      proposal: activeProposal,
      eventType: 'page_color_changed',
      before: { page_color: activeCase.pageColor ?? 'unknown' },
      after: { page_color: pageColor },
      details: pageColorLabels[pageColor],
      pageColor,
    });
    updateActiveCase(
      (auditCase) => ({ ...auditCase, pageColor, updatedAt: nowIso() }),
      event,
      `Change page color to ${pageColorLabels[pageColor]}`,
    );
  }

  function beginMetadataFieldUndo(fieldDef: (typeof metadataFieldDefs)[number]) {
    if (!activeCase) return;
    const undoKey = `${activeCase.id}:metadata:${fieldDef.key}`;
    if (pendingMetadataUndoRef.current[undoKey]) return;
    pendingMetadataUndoRef.current[undoKey] = {
      fieldKey: fieldDef.key,
      proposalId: activeCase.id,
      baseline: metadataFieldDisplayValue(activeCase.metadata, fieldDef.key),
      label: `Edit ${fieldDef.label}`,
      cases: cloneCases(cases),
      selectedCaseIndex,
      selectedProposalId,
    };
  }

  function handleMetadataFieldChange(fieldDef: (typeof metadataFieldDefs)[number], rawValue: string) {
    if (!activeCase) return;
    const typedValue = fieldDef.numeric
      ? (rawValue.trim() === '' ? null : Number.parseInt(rawValue, 10))
      : (rawValue === '' ? null : rawValue);
    const nextValue = fieldDef.numeric && Number.isNaN(typedValue) ? null : typedValue;
    updateActiveCase((auditCase) => ({
      ...auditCase,
      metadata: { ...(auditCase.metadata ?? {}), [fieldDef.key]: nextValue },
      updatedAt: nowIso(),
    }));
  }

  function handleMetadataFieldBlur(fieldDef: (typeof metadataFieldDefs)[number]) {
    if (!activeCase) return;
    const undoKey = `${activeCase.id}:metadata:${fieldDef.key}`;
    const pending = pendingMetadataUndoRef.current[undoKey];
    const currentText = metadataFieldDisplayValue(activeCase.metadata, fieldDef.key);
    if (!pending || pending.baseline === currentText) {
      delete pendingMetadataUndoRef.current[undoKey];
      return;
    }

    const editedAt = nowIso();
    const newValueText = currentText === '' ? null : currentText;
    const affectedCases = activeBookCases.length > 0 ? activeBookCases : [activeCase];
    const originalCasesById = new Map(pending.cases.map((auditCase) => [auditCase.id, auditCase]));
    const plans = buildMetadataFieldEditPlans(affectedCases, originalCasesById, fieldDef, newValueText, editedAt);
    const planByCaseId = new Map(plans.map((plan) => [plan.caseId, plan]));
    const newTypedValue = activeCase.metadata ? activeCase.metadata[fieldDef.key] ?? null : null;
    const syncSlabPageColor = fieldDef.key === 'pageQuality' && isSlabAuditMetadata(activeCase.metadata);
    const derivedPageColor = syncSlabPageColor ? pageColorFromQuality(currentText) : null;
    const pageColorEventsByCaseId = new Map<string, AuditEvent>();
    if (derivedPageColor) {
      for (const auditCase of affectedCases) {
        const currentPageColor = auditCase.pageColor ?? 'unknown';
        if (currentPageColor === derivedPageColor) continue;
        const metadataEventSequence = planByCaseId.get(auditCase.id)?.event.client_sequence;
        const event = makeAuditEvent({
          auditCase,
          proposal: null,
          eventType: 'page_color_changed',
          before: { page_color: currentPageColor },
          after: { page_color: derivedPageColor },
          details: `${pageColorLabels[derivedPageColor]} from slab page quality`,
          reason: 'slab_page_quality_sync',
          pageColor: derivedPageColor,
        });
        if (metadataEventSequence !== undefined) {
          event.client_sequence = metadataEventSequence + 1;
        }
        pageColorEventsByCaseId.set(auditCase.id, event);
      }
    }

    pushUndoStep(`Edit ${fieldDef.label}`);
    setCases((previous) =>
      previous.map((auditCase) => {
        const plan = planByCaseId.get(auditCase.id);
        if (!plan) return auditCase;
        const pageColorEvent = pageColorEventsByCaseId.get(auditCase.id);
        return {
          ...auditCase,
          ...(derivedPageColor ? { pageColor: derivedPageColor } : {}),
          metadata: {
            ...(auditCase.metadata ?? {}),
            [fieldDef.key]: newTypedValue,
            identitySource: 'human',
          },
          metadataEdits: [...(auditCase.metadataEdits ?? []), plan.ledgerEntry],
          updatedAt: editedAt,
          auditLog: [
            ...(pageColorEvent ? [pageColorEvent] : []),
            plan.event,
            ...auditCase.auditLog,
          ],
        };
      }),
    );

    delete pendingMetadataUndoRef.current[undoKey];
  }

  function handleDecision(status: AuditStatus) {
    if (!activeCase || !activeProposal) return;
    const updatedAt = nowIso();
    const nextProposal = {
      ...activeProposal,
      status,
      ...(status === 'rejected' ? { viewMatch: null } : {}),
      ...(status !== 'rejected' ? {
        rejectionReason: undefined,
        duplicateResolution: undefined,
        canonicalDuplicateAuditSessionId: undefined,
        canonicalDuplicateProposalId: undefined,
      } : {}),
      updatedAt,
    };
    const event = makeAuditEvent({
      auditCase: activeCase,
      proposal: activeProposal,
      eventType: statusEventTypes[status],
      before: proposalSnapshot(activeProposal),
      after: proposalSnapshot(nextProposal),
      details: `${formatFamily(activeProposal.family)} set to ${statusLabels[status]}`,
    });
    updateProposal(
      activeProposal.id,
      () => nextProposal,
      event,
      `Change status to ${statusLabels[status]}`,
    );
  }

  function handleHideActiveProposal() {
    if (!activeProposal || activeProposal.status === 'rejected') return;
    setHiddenProposalIds((previous) => new Set(previous).add(activeProposal.id));
  }

  function handleShowHiddenProposals() {
    if (!activeCase) return;
    const activeIds = new Set(activeCase.proposals.map((proposal) => proposal.id));
    setHiddenProposalIds((previous) => {
      const next = new Set(previous);
      activeIds.forEach((id) => next.delete(id));
      return next;
    });
  }

  function handleFamilyChange(value: AuditFamily, band?: SeverityBand) {
    if (!activeCase || !activeProposal) return;
    const updatedAt = nowIso();
    const nextProposal = { ...sizeChoice(retype(activeProposal, value), band), trainingExcluded: activeProposal.trainingExcluded || value === 'custom',
      reviewerNote: value === 'custom' && activeProposal.reviewerNote === 'Human-added box.' ? '' : activeProposal.reviewerNote, updatedAt };
    const event = makeAuditEvent({
      auditCase: activeCase,
      proposal: activeProposal,
      eventType: 'family_changed',
      before: proposalSnapshot(activeProposal),
      after: proposalSnapshot(nextProposal),
      details: `${formatFamily(activeProposal.family)} to ${formatFamily(value)}`,
    });
    updateProposal(
      activeProposal.id,
      () => nextProposal,
      event,
      `Change family to ${formatFamily(value)}`,
    );
  }

  function handleSeverityChange(value: string) {
    if (!activeCase || !activeProposal) return;
    const state = activeKind?.states?.find(option => option.id === value)?.id;
    const nextProposal = { ...sizeChoice(activeProposal, severityBandValue(Number(value)), state), updatedAt: nowIso() };
    const describe = (p: AuditProposal) => structuralLabel(p, capture?.guide) ?? formatSeverityBand(p.severityBand);
    const event = makeAuditEvent({
      auditCase: activeCase,
      proposal: activeProposal,
      eventType: 'severity_changed',
      before: proposalSnapshot(activeProposal),
      after: proposalSnapshot(nextProposal),
      details: `${describe(activeProposal)} to ${describe(nextProposal)}`,
    });
    updateProposal(
      activeProposal.id,
      () => nextProposal,
      event,
      `Change severity to ${describe(nextProposal)}`,
    );
  }

  function handleMeasurement(change: Pick<AuditProposal, 'defectCount'> | Pick<AuditProposal, 'colorBreak'>, details: string) {
    if (!activeCase || !activeProposal) return;
    const next = withCountedBand({ ...activeProposal, ...change, updatedAt: nowIso() }, activeKind?.count_bands);
    const event = makeAuditEvent({ auditCase: activeCase, proposal: activeProposal, eventType: 'severity_changed',
      before: proposalSnapshot(activeProposal), after: proposalSnapshot(next), details });
    updateProposal(activeProposal.id, () => next, event, details);
  }

  function handleReviewerNoteChange(value: string) {
    if (!activeProposal) return;
    updateProposal(activeProposal.id, (proposal) => ({ ...proposal, reviewerNote: value, updatedAt: nowIso() }));
  }

  function handleRejectionReason(value: RejectionReason) {
    if (!activeCase || !activeProposal) return;
    const next = {
      ...activeProposal,
      rejectionReason: value,
      duplicateResolution: value === 'rejected_duplicate' ? 'needs_canonical' as const : undefined,
      canonicalDuplicateAuditSessionId: undefined,
      canonicalDuplicateProposalId: undefined,
      updatedAt: nowIso(),
    };
    const event = makeAuditEvent({ auditCase: activeCase, proposal: activeProposal, eventType: 'proposal_rejected',
      before: proposalSnapshot(activeProposal), after: proposalSnapshot(next), details: rejectionReasons[value] });
    event.reason = value;
    updateProposal(activeProposal.id, () => next, event, 'Change rejection reason');
  }

  function handleDuplicateCanonicalChange(proposalId: string) {
    if (!activeCase || !activeProposal || activeProposal.rejectionReason !== 'rejected_duplicate') return;
    const canonical = activeCase.proposals.find((proposal) =>
      proposal.id === proposalId && proposal.status === 'accepted' && proposal.id !== activeProposal.id,
    );
    if (!canonical) return;
    const next = {
      ...activeProposal,
      duplicateResolution: 'linked' as const,
      canonicalDuplicateAuditSessionId: activeCase.id,
      canonicalDuplicateProposalId: canonical.id,
      updatedAt: nowIso(),
    };
    const event = makeAuditEvent({
      auditCase: activeCase,
      proposal: activeProposal,
      eventType: 'proposal_rejected',
      before: proposalSnapshot(activeProposal),
      after: proposalSnapshot(next),
      details: `Rejected duplicate linked to ${formatFamily(canonical.family)} (${canonical.id})`,
      reason: 'rejected_duplicate',
    });
    updateProposal(activeProposal.id, () => next, event, 'Link rejected duplicate');
  }

  function handleResetAll() {
    if (!window.confirm('Reset all review decisions, notes and boxes for this comic? Comic metadata stays. You can Undo this reset.')) return;
    const ids = new Set(activeBookCases.map(c => c.id));
    pushUndoStep('Reset all review decisions');
    setCases(previous => previous.map(c => {
      if (!ids.has(c.id)) return c;
      const events: AuditEvent[] = [];
      const proposals = c.proposals.filter(p => {
        if (p.source !== 'manual') return true;
        events.push(makeAuditEvent({ auditCase: c, proposal: p, eventType: 'box_deleted', before: proposalSnapshot(p),
          after: { proposal_exists: false }, details: 'Manual box removed by Reset all', reason: 'reset_all' }));
        return false;
      }).map(p => {
        const restored = { ...p, family: p.originalFamily, bbox: p.originalBbox, polygon: p.originalPolygon, severityBand: structuralKind(p.originalFamily) ? undefined : p.originalSeverityBand,
          attachmentState: undefined, defectCount: undefined, viewMatch: null,
          status: 'pending' as AuditStatus, reviewerNote: '', rejectionReason: undefined,
          duplicateResolution: undefined, canonicalDuplicateAuditSessionId: undefined,
          canonicalDuplicateProposalId: undefined, updatedAt: nowIso() };
        events.push(makeAuditEvent({ auditCase: c, proposal: p, eventType: 'defect_reset', before: proposalSnapshot(p),
          after: proposalSnapshot(restored), details: 'Restored original proposal by Reset all', reason: 'reset_all' }));
        return restored;
      });
      return { ...c, proposals, auditLog: [...events, ...c.auditLog], updatedAt: nowIso() };
    }));
  }

  function beginTextUndo(proposal: AuditProposal, fieldKey: string, baseline: string, label: string) {
    const key = `${proposal.id}:${fieldKey}`;
    if (pendingTextUndoRef.current[key]) return;
    pendingTextUndoRef.current[key] = {
      fieldKey,
      proposalId: proposal.id,
      baseline,
      label,
      cases: cloneCases(cases),
      selectedCaseIndex,
      selectedProposalId,
    };
  }

  function commitPendingTextUndo(proposalId: string, fieldKey: string) {
    const key = `${proposalId}:${fieldKey}`;
    const pending = pendingTextUndoRef.current[key];
    if (!pending) return;
    setUndoStack((previous) => [
      {
        id: crypto.randomUUID(),
        label: pending.label,
        cases: pending.cases,
        selectedCaseIndex: pending.selectedCaseIndex,
        selectedProposalId: pending.selectedProposalId,
        createdAt: nowIso(),
      },
      ...previous,
    ].slice(0, MAX_UNDO_STEPS));
    delete pendingTextUndoRef.current[key];
  }

  function handleReviewerNoteBlur() {
    if (!activeCase || !activeProposal) return;
    const pending = pendingTextUndoRef.current[`${activeProposal.id}:reviewer_note`];
    if (pending && pending.baseline !== activeProposal.reviewerNote) {
      const before = { ...proposalSnapshot(activeProposal), reviewer_note: pending.baseline };
      const after = proposalSnapshot(activeProposal);
      const event = makeAuditEvent({
        auditCase: activeCase,
        proposal: activeProposal,
        eventType: 'qa_note_edited',
        before,
        after,
        details: `${activeProposal.reviewerNote.length} characters saved`,
      });
      commitPendingTextUndo(activeProposal.id, 'reviewer_note');
      updateProposal(activeProposal.id, (proposal) => proposal, event);
    } else {
      delete pendingTextUndoRef.current[`${activeProposal.id}:reviewer_note`];
    }
  }

  function handleBboxPartChange(index: number, rawValue: string) {
    if (!activeCase || !activeProposal) return;
    const value = Number.parseInt(rawValue, 10);
    if (Number.isNaN(value)) return;
    const nextBbox = [...activeProposal.bbox] as [number, number, number, number];
    nextBbox[index] = value;
    const sanitized = sanitizeBbox(nextBbox);
    const updatedAt = nowIso();
    const polygon = activeProposal.polygon ? fitPolygon(activeProposal.polygon, sanitized) : undefined;
    if (polygon && !validPolygon(polygon)) return;
    const nextProposal = { ...activeProposal, bbox: sanitized, polygon, updatedAt };
    const event = makeAuditEvent({
      auditCase: activeCase,
      proposal: activeProposal,
      eventType: classifyBboxEvent(activeProposal.bbox, sanitized),
      before: proposalSnapshot(activeProposal),
      after: proposalSnapshot(nextProposal),
      details: sanitized.join(','),
    });
    updateProposal(
      activeProposal.id,
      () => nextProposal,
      event,
      'Edit box coordinates',
    );
  }

  function handleCanvasDefectUpdate(id: string, field: keyof Defect, value: Defect[keyof Defect]) {
    if (!activeCase) return;
    if (field !== 'bbox' && field !== 'polygon') return;
    const currentProposal = activeCase.proposals.find((proposal) => proposal.id === id);
    if (!currentProposal) return;
    if (field === 'polygon' && !validPolygon(value)) return;
    const polygon = field === 'polygon' ? value as AnnotationPolygon : currentProposal.polygon
      ? fitPolygon(currentProposal.polygon, sanitizeBbox(value as [number, number, number, number])) : undefined;
    if (polygon && !validPolygon(polygon)) return;
    const bbox = polygon ? polygonBounds(polygon) : sanitizeBbox(value as [number, number, number, number]);
    const updatedAt = nowIso();
    const nextProposal = { ...currentProposal, bbox, polygon, updatedAt };
    const event = makeAuditEvent({
      auditCase: activeCase,
      proposal: currentProposal,
      eventType: field === 'polygon' ? 'bbox_resized' : classifyBboxEvent(currentProposal.bbox, bbox),
      before: proposalSnapshot(currentProposal),
      after: proposalSnapshot(nextProposal),
      details: bbox.join(','),
    });
    updateProposal(
      id,
      () => nextProposal,
      event,
      'Move or resize box',
    );
  }

  function handleDefectCreate(bbox: [number, number, number, number], polygon?: AnnotationPolygon) {
    if (!activeCase) return;
    const createdAt = nowIso();
    const family = newBoxFamily ?? activeProposal?.family ?? 'surface_wear';
    const proposal: AuditProposal = {
      id: `manual-${crypto.randomUUID()}`,
      family,
      originalFamily: family,
      bbox: polygon ? polygonBounds(polygon) : sanitizeBbox(bbox),
      originalBbox: polygon ? polygonBounds(polygon) : sanitizeBbox(bbox),
      polygon,
      originalPolygon: polygon?.map(p => [...p]),
      status: 'needs_review',
      originalStatus: 'needs_review',
      source: 'manual',
      pressability: 'unknown',
      colorBreak: null,
      vlm: { mode: 'combined', model: 'human_added', confidence: 1, parsed: true },
      originalVlmNotes: '',
      vlmNotes: '',
      vlmReviewReasons: [],
      originalVlmReviewReasons: [],
      reviewerNote: family === 'custom' ? '' : polygon ? 'Human-drawn outline.' : 'Human-added box.',
      trainingExcluded: family === 'custom',
      updatedAt: createdAt,
    };
    const event = makeAuditEvent({
      auditCase: activeCase,
      proposal,
      eventType: 'box_added',
      before: { proposal_exists: false },
      after: proposalSnapshot(proposal),
      details: proposal.bbox.join(','),
      reason: 'Human-added box',
    });
    pushUndoStep(polygon ? 'Draw outline' : 'Draw manual box');
    setCases((previous) =>
      previous.map((auditCase, index) =>
        index === selectedCaseIndex
          ? {
              ...auditCase,
              updatedAt: nowIso(),
              proposals: [...auditCase.proposals, proposal],
              auditLog: [event, ...auditCase.auditLog],
            }
          : auditCase,
      ),
    );
    setSelectedProposalId(proposal.id);
    setCanvasMode('select');
  }

  function moveToNextProposal() {
    if (!activeCase || !activeProposal) return;
    const currentProposalIndex = activeCase.proposals.findIndex((proposal) => proposal.id === activeProposal.id);
    if (currentProposalIndex >= 0 && currentProposalIndex < activeCase.proposals.length - 1) {
      setSelectedProposalId(activeCase.proposals[currentProposalIndex + 1].id);
      return;
    }
    const nextCaseIndex = selectedCaseIndex < cases.length - 1 ? selectedCaseIndex + 1 : 0;
    setSelectedCaseIndex(nextCaseIndex);
    setSelectedProposalId(defaultTriageProposalId(cases[nextCaseIndex]));
  }

  function handleResetWorkspace() {
    pushUndoStep('Reset workspace');
    void clearAuditWorkspace();
    setCases([]);
    setSelectedCaseIndex(0);
    setSelectedProposalId('');
    setImportError(null);
    setCollectionSaveState('idle');
    setCollectionSaveError(null);
    pendingTextUndoRef.current = {};
  }

  async function handleClearImportRun() {
    const confirmed = window.confirm(
      'Clear the local audit queue and local cover-import audit/grading job cache? The app will first sync any queued audit events. Backend results and collection data will be preserved.',
    );
    if (!confirmed) return;

    setImportState('clearing');
    setImportError(null);

    try {
      const summary = await drainAuditSyncQueueForClear();
      if (summary.total > 0) {
        throw new Error(
          `Audit sync still has ${auditSyncSummaryMessage(summary)}. Retry sync or export a recovery bundle before clearing the local audit queue.`,
        );
      }

      await Promise.all([
        clearAuditWorkspace(),
        clearCoverImportPremiumJobs(),
        clearCoverImportRunCache(),
      ]);
      clearLegacyAuditStorage();
      setCases([]);
      setUndoStack([]);
      setSelectedCaseIndex(0);
      setSelectedProposalId('');
      setCanvasMode('select');
      setCollectionSaveState('idle');
      setCollectionSaveError(null);
      pendingTextUndoRef.current = {};
      setImportState('idle');
    } catch (error) {
      setImportState('error');
      setImportError(importErrorMessage(error));
    }
  }

  async function handleImportReadyJobs() {
    setImportState('importing');
    setImportError(null);

    try {
      const existingCases = isDefaultSmokeWorkspace(cases) ? [] : unsavedAuditCases(cases);
      const projection = await projectCompletedCoverImportJobsToAudit(existingCases);

      if (projection.importedJobCount === 0) {
        throw new Error('No completed bulk-import audit or grading jobs are available in this browser.');
      }

      const nextCases = await refreshAuditCaseImageUrls(projection.cases);
      pushUndoStep('Import ready audit/grading jobs');
      setCases(nextCases);
      setSelectedCaseIndex(0);
      setSelectedProposalId(defaultTriageProposalId(nextCases[0]));
      setCanvasMode('select');
      setImportState('idle');
      setCollectionSaveState('idle');
      setCollectionSaveError(null);
      pendingTextUndoRef.current = {};
    } catch (error) {
      setImportState('error');
      setImportError(importErrorMessage(error));
    }
  }

  async function handleImportPhoneCaptures() {
    setImportState('importing');
    setImportError(null);
    try {
      const existingCases = isDefaultSmokeWorkspace(cases) ? [] : unsavedAuditCases(cases);
      const projection = await importAuditReadyCaptures(existingCases);
      if (projection.importedSubmissionCount === 0) {
        throw new Error('No new phone captures are audit ready.');
      }
      pushUndoStep('Import phone captures');
      setCases(projection.cases);
      setSelectedCaseIndex(0);
      setSelectedProposalId(defaultTriageProposalId(projection.cases[0]));
      setCanvasMode('select');
      setImportState('idle');
      setCollectionSaveState('idle');
      setCollectionSaveError(null);
      pendingTextUndoRef.current = {};
    } catch (error) {
      setImportState('error');
      setImportError(importErrorMessage(error));
    }
  }

  async function handleSaveBookToCollection(destination?: 'grade') {
    if (!activeCase || activeBookCases.length === 0) return;
    setCollectionSaveState('saving');
    setCollectionSaveError(null);

    try {
      const activeBookKey = completionKeyForAuditCase(activeCase);
      if (capture) {
        const incomplete = activeBookCases.some(c => c.proposals.some(p =>
          (p.status === 'rejected' && (!isAuditAutoResolved(p) || proposalIsHumanVerified(p, c.auditLog))
            && (!p.rejectionReason || (p.rejectionReason === 'other' && !p.reviewerNote.trim())
              || (p.rejectionReason === 'rejected_duplicate' && p.duplicateResolution !== 'linked')))
          || (p.family === 'custom' && !p.reviewerNote.trim())));
        if (incomplete) throw new Error('Choose a reason for each rejection, link rejected duplicates to an accepted canonical box, and add notes for Other or Custom findings before finishing this review.');
      }
      const unresolvedDefects = saveBlockersForAuditBook(
        activeBookCases,
        severityRequiredForAuditFamily,
        reviewEverything,
      );
      if (unresolvedDefects.length > 0) {
        const invalidLinks = unresolvedDefects.filter(({ reason }) => reason === 'view_match');
        const missingSeverity = unresolvedDefects.filter(({ reason }) => reason === 'severity');
        const unresolvedSpotChecks = unresolvedDefects.filter(({ reason }) => reason === 'spot_check');
        const unresolvedDuplicates = unresolvedDefects.filter(({ reason }) => reason === 'duplicate_canonical');
        const first = invalidLinks[0] ?? unresolvedSpotChecks[0] ?? unresolvedDuplicates[0] ?? missingSeverity[0] ?? unresolvedDefects[0];
        const firstCaseIndex = cases.findIndex((auditCase) => auditCase.id === first.auditCase.id);
        if (firstCaseIndex >= 0) setSelectedCaseIndex(firstCaseIndex);
        setSelectedProposalId(first.proposal.id);
        setCanvasMode('select');
        const [x1, y1, x2, y2] = first.proposal.bbox.map((value) => Math.round(value));
        const blocker = `${formatFamily(first.proposal.family)} (${first.proposal.id}, box ${x1},${y1}-${x2},${y2})`;
        const finishAction = capture ? 'finishing this review' : 'Save Book';
        if (invalidLinks.length) throw new Error('A flat box changed or is already paired. Review the match on the angled photo.');
        throw new Error(
          unresolvedSpotChecks.length > 0
            ? `Confirm or override every spot-check item before ${finishAction}. ${unresolvedSpotChecks.length} spot checks remain; first is ${blocker} on ${displayNameForAuditBook(first.auditCase)}.`
            : unresolvedDuplicates.length > 0
            ? `Select an accepted canonical defect for every rejected duplicate before ${finishAction}. ${unresolvedDuplicates.length} duplicate links remain; first is ${blocker} on ${displayNameForAuditBook(first.auditCase)}.`
            : missingSeverity.length > 0
            ? `Choose a severity or attachment for each kept defect before ${finishAction}. ${missingSeverity.length} accepted defects are missing required severity; first is ${blocker} on ${displayNameForAuditBook(first.auditCase)}.`
            : `Review all defects with Accept or Reject before ${finishAction}. ${unresolvedDefects.length} still need a decision; first unresolved is ${blocker} on ${displayNameForAuditBook(first.auditCase)}.`,
        );
      }
      if (capture) {
        if (destination) await capture.onComplete(cases, reviewEverything, destination);
        else await capture.onComplete(cases, reviewEverything);
        setCollectionSaveState('saved');
        return;
      }
      const reviewedBookCaseById = new Map(activeBookCases.map((auditCase) => [auditCase.id, auditCase]));
      const existingItems = await getAllCollectionItems();
      const existingItem = existingItems.find((item) => collectionItemMatchesAuditBook(item, activeCase));
      const collectionItem = existingItem ?? buildCollectionItemFromAuditCases(activeBookCases);
      const collectionItemId = collectionItem.id;

      if (!existingItem) {
        await addCollectionItem(collectionItem);
      }

      const savedAuditSessionIds = activeBookCases.map((auditCase) => auditCase.id);
      await Promise.all([
        markCoverImportPairsCompleteForAuditSessions(savedAuditSessionIds, collectionItemId),
        markCoverImportPremiumJobsAuditConsumedForSessions(savedAuditSessionIds, collectionItemId),
      ]);

      const firstSavedIndex = cases.findIndex((auditCase) => completionKeyForAuditCase(auditCase) === activeBookKey);
      const savedCases = cases.map((auditCase) => {
        if (completionKeyForAuditCase(auditCase) !== activeBookKey) return auditCase;
        const reviewedCase = reviewedBookCaseById.get(auditCase.id) ?? auditCase;
        const event = makeAuditEvent({
          auditCase: reviewedCase,
          proposal: null,
          eventType: 'collection_saved',
          before: { collection_item_id: reviewedCase.collectionItemId ?? null },
          after: { collection_item_id: collectionItemId },
          details: `${displayNameForAuditBook(reviewedCase)} linked to collection`,
          reason: existingItem ? 'Matched existing collection item' : 'Saved audited book to collection',
          collectionItemId,
        });
        return {
          ...reviewedCase,
          collectionItemId,
          updatedAt: nowIso(),
          auditLog: [event, ...reviewedCase.auditLog],
        };
      });
      await saveAuditWorkspace(savedCases, undoStack);
      await processAuditSyncQueue();

      const remainingCases = savedCases.filter((auditCase) => completionKeyForAuditCase(auditCase) !== activeBookKey);
      const nextSelectedCaseIndex = remainingCases.length === 0
        ? 0
        : Math.min(Math.max(firstSavedIndex, 0), remainingCases.length - 1);

      setCases(remainingCases);
      setSelectedCaseIndex(nextSelectedCaseIndex);
      setSelectedProposalId(defaultTriageProposalId(remainingCases[nextSelectedCaseIndex]));
      setCanvasMode('select');
      setCollectionSaveState('idle');
      pendingTextUndoRef.current = {};
    } catch (error) {
      setCollectionSaveState('error');
      setCollectionSaveError(error instanceof Error ? error.message : String(error));
    }
  }

  async function handleImportFileChange(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) return;

    setImportState('importing');
    setImportError(null);

    try {
      const payload = JSON.parse(await file.text()) as unknown;
      const exportedCases = extractAuditExportCases(payload);
      const importedCases = exportedCases ?? (await importGradingResultForAudit(buildAuditImportRequest(payload, file.name)));
      const nextCases = withImageFallbacks(importedCases);

      if (nextCases.length === 0) {
        throw new Error('Import did not include cover cases.');
      }

      pushUndoStep('Import audit JSON');
      setCases(nextCases);
      setSelectedCaseIndex(0);
      setSelectedProposalId(defaultTriageProposalId(nextCases[0]));
      setCanvasMode('select');
      setImportState('idle');
      setCollectionSaveState('idle');
      setCollectionSaveError(null);
      pendingTextUndoRef.current = {};
    } catch (error) {
      setImportState('error');
      setImportError(importErrorMessage(error));
    } finally {
      event.target.value = '';
    }
  }

  function handleResetBox() {
    if (!activeCase || !activeProposal) return;
    const updatedAt = nowIso();
    const nextProposal = { ...activeProposal, bbox: activeProposal.originalBbox, polygon: activeProposal.originalPolygon, updatedAt };
    const event = makeAuditEvent({
      auditCase: activeCase,
      proposal: activeProposal,
      eventType: 'bbox_reset',
      before: proposalSnapshot(activeProposal),
      after: proposalSnapshot(nextProposal),
      details: activeProposal.originalBbox.join(','),
    });
    updateProposal(
      activeProposal.id,
      () => nextProposal,
      event,
      'Reset selected box',
    );
  }

  function handleResetDefect() {
    if (!activeCase || !activeProposal) return;
    const defaultProposal = findDefaultProposal(activeProposal.id);
    const originalStatus = activeProposal.originalStatus ?? defaultProposal?.originalStatus ?? defaultProposal?.status ?? 'pending';
    const updatedAt = nowIso();
    const nextProposal = {
      ...activeProposal,
      family: activeProposal.originalFamily,
      severityBand: structuralKind(activeProposal.originalFamily) ? undefined : activeProposal.originalSeverityBand,
      attachmentState: undefined,
      defectCount: undefined,
      bbox: activeProposal.originalBbox,
      polygon: activeProposal.originalPolygon,
      status: originalStatus,
      vlmNotes: activeProposal.originalVlmNotes,
      vlmReviewReasons: activeProposal.originalVlmReviewReasons ?? [],
      reviewerNote: '',
      updatedAt,
    };
    const event = makeAuditEvent({
      auditCase: activeCase,
      proposal: activeProposal,
      eventType: 'defect_reset',
      before: proposalSnapshot(activeProposal),
      after: proposalSnapshot(nextProposal),
      details: 'Restored original family, status, notes, and box',
    });
    updateProposal(
      activeProposal.id,
      () => nextProposal,
      event,
      'Reset selected defect',
    );
  }

  function handleDeleteDefect() {
    if (!activeCase || !activeProposal) return;
    const currentProposalIndex = activeCase.proposals.findIndex((proposal) => proposal.id === activeProposal.id);
    const remainingProposals = activeCase.proposals.filter((proposal) => proposal.id !== activeProposal.id);
    const nextProposalId = remainingProposals[Math.min(currentProposalIndex, remainingProposals.length - 1)]?.id ?? '';
    const event = makeAuditEvent({
      auditCase: activeCase,
      proposal: activeProposal,
      eventType: 'box_deleted',
      before: proposalSnapshot(activeProposal),
      after: { proposal_exists: false },
      details: `${formatFamily(activeProposal.family)} removed from audit case`,
    });

    pushUndoStep('Delete selected defect');
    setCases((previous) =>
      previous.map((auditCase, index) =>
        index === selectedCaseIndex
          ? {
              ...auditCase,
              updatedAt: nowIso(),
              proposals: auditCase.proposals.filter((proposal) => proposal.id !== activeProposal.id),
              auditLog: [event, ...auditCase.auditLog],
            }
          : auditCase,
      ),
    );
    setSelectedProposalId(nextProposalId);
  }

  function handleUndo() {
    const nextUndo = undoStack[0];
    if (!nextUndo) return;
    setCases(cloneCases(nextUndo.cases));
    setSelectedCaseIndex(nextUndo.selectedCaseIndex);
    setSelectedProposalId(nextUndo.selectedProposalId);
    setUndoStack((previous) => previous.slice(1));
    pendingTextUndoRef.current = {};
  }

  function downloadJson(payload: unknown, filename: string) {
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    anchor.click();
    URL.revokeObjectURL(url);
  }

  function downloadAuditJsonExport(casesToExport: AuditCase[]) {
    const payload = {
      exportedAt: nowIso(),
      pipeline: 'dino_vlm_human_audit',
      cases: auditCasesForJsonExport(casesToExport),
    };
    downloadJson(payload, `dino-vlm-audit-${Date.now()}.json`);
  }

  function downloadTrainingCandidateExport(casesToExport: AuditCase[]) {
    const payload = buildTrainingCandidateExport(casesToExport);
    downloadJson(payload, `dino-vlm-training-candidates-${Date.now()}.json`);
  }

  function handleExport() {
    downloadAuditJsonExport(cases);
  }

  function handleTrainingExport() {
    downloadTrainingCandidateExport(cases);
  }

  async function handlePersistedExport(exporter: (casesToExport: AuditCase[]) => void) {
    try {
      setImportError(null);
      const workspace = await getAuditWorkspace();
      exporter(workspace?.cases ?? []);
    } catch (error) {
      setImportState('error');
      setImportError(importErrorMessage(error));
    }
  }

  if (!activeCase) {
    return (
      <div className="audit-page">
        <div className="audit-empty-shell">
          <input
            accept="application/json,.json"
            className="audit-file-input"
            onChange={handleImportFileChange}
            ref={importFileRef}
            type="file"
          />
          <section className="audit-empty-panel">
            <div>
              <h1 className="audit-title">Audit Queue Empty</h1>
              <p className="audit-subtitle">No audit or grading jobs are loaded.</p>
            </div>
            <div className="audit-status-pills">
              <span className={`audit-pill ${isBrowserOnline ? 'accepted' : 'review'}`}>
                {isBrowserOnline ? 'Online' : 'Offline'}
              </span>
              <span className={`audit-pill ${storagePillClass}`}>{storageLabel}</span>
              <span className={`audit-pill ${syncPillClass}`}>{syncLabel}</span>
            </div>
            <div className="audit-empty-actions">
              <button
                className="audit-button"
                disabled={importBusy}
                onClick={handleImportPhoneCaptures}
                title="Import completed five-view phone captures"
                type="button"
              >
                {importState === 'importing' ? 'Importing' : 'Import Phone Captures'}
              </button>
              <button
                className="audit-button"
                disabled={importBusy}
                onClick={handleImportReadyJobs}
                title="Import completed bulk-import audit and grading jobs into this audit workspace"
                type="button"
              >
                {importState === 'importing' ? 'Importing' : 'Import Ready Jobs'}
              </button>
              <button
                className="audit-button"
                disabled={importBusy}
                onClick={handleImportPhoneCaptures}
                title="Import completed five-view phone captures"
                type="button"
              >
                {importState === 'importing' ? 'Importing' : 'Import Phone Captures'}
              </button>
              <button
                className="audit-button"
                disabled={importBusy}
                onClick={() => importFileRef.current?.click()}
                type="button"
              >
                {importState === 'importing' ? 'Importing' : 'Import JSON'}
              </button>
              <button
                className="audit-button danger"
                disabled={importBusy}
                onClick={handleClearImportRun}
                title="Clear the local audit queue and cover-import job cache"
                type="button"
              >
                {importState === 'clearing' ? 'Clearing' : 'Clear Audit Queue'}
              </button>
              <button
                className="audit-button"
                disabled={storageState === 'loading'}
                onClick={() => void handlePersistedExport(downloadAuditJsonExport)}
                type="button"
              >
                Export JSON
              </button>
              <button
                className="audit-button"
                disabled={storageState === 'loading'}
                onClick={() => void handlePersistedExport(downloadTrainingCandidateExport)}
                type="button"
              >
                Export Training
              </button>
            </div>
            {importError && (
              <div className="audit-import-error inline" role="alert">
                {importError}
              </div>
            )}
          </section>
        </div>
      </div>
    );
  }

  const activeMetadataCorroboration = metadataCorroboration(activeCase.metadata?.identityMatchVerdict);
  const activeTriageBuckets = triageBuckets ?? partitionAuditCase(activeCase, reviewEverything);

  function renderTriageProposalButton(
    proposal: AuditProposal,
    bucket: 'needs-decision' | 'spot-check' | 'auto-resolved',
  ) {
    const verified = proposalIsHumanVerified(proposal, activeCase.auditLog);
    return (
      <button
        className={`audit-proposal-button ${bucket} ${proposal.id === activeProposal?.id ? 'active' : ''} ${hiddenProposalIds.has(proposal.id) || proposal.status === 'rejected' ? 'box-hidden' : ''}`}
        data-triage-bucket={bucket}
        key={proposal.id}
        onClick={() => {
          if (proposal.status !== 'rejected') {
            setHiddenProposalIds((previous) => {
              const next = new Set(previous);
              next.delete(proposal.id);
              return next;
            });
          }
          setSelectedProposalId(proposal.id);
        }}
        type="button"
      >
        <span className="audit-proposal-title-row">
          <span className="audit-proposal-family">{formatFamily(proposal.family)}</span>
          <span className={`audit-pill ${statusClassNames[proposal.status]}`}>
            {statusLabels[proposal.status]}
          </span>
        </span>
        <span className="audit-proposal-source">
          {(hiddenProposalIds.has(proposal.id) || proposal.status === 'rejected') && 'Box hidden · '}
          {bucket === 'spot-check'
            ? verified ? 'Spot check resolved' : 'Press A to confirm · edit or R to disagree'
            : bucket === 'auto-resolved'
              ? verified ? 'Human edited' : 'Model-origin · untouched'
              : proposal.source === 'manual'
                ? 'Human added'
                : `${sourceLabelForProposal(activeCase, proposal)} · ${proposalConfidenceText(proposal)}`}
        </span>
      </button>
    );
  }

  const metadataPanel = (
          <section className={`audit-metadata-panel ${metadataExpanded ? 'expanded' : 'collapsed'}`}>
            <div className="audit-metadata-panel-header">
              <button
                aria-controls="audit-metadata-fields"
                aria-expanded={metadataExpanded}
                aria-label={`${metadataExpanded ? 'Hide' : 'Show'} comic metadata`}
                className="audit-metadata-toggle"
                data-testid="audit-metadata-toggle"
                onClick={() => setMetadataExpanded((expanded) => !expanded)}
                type="button"
              >
                <span aria-hidden="true" className="audit-metadata-toggle-icon">
                  {metadataExpanded ? '−' : '+'}
                </span>
                <span className="audit-field-label">Comic metadata</span>
              </button>
              <div className="audit-metadata-badges">
                <span className="audit-pill info" data-testid="audit-metadata-source">
                  {metadataSourceLabel(activeCase.metadata?.identitySource)}
                </span>
                {activeMetadataCorroboration && (
                  <span
                    className={`audit-pill ${activeMetadataCorroboration.tone}`}
                    data-testid="audit-metadata-corroboration"
                  >
                    {activeMetadataCorroboration.label}
                  </span>
                )}
              </div>
            </div>
            {metadataExpanded && (
              <div className="audit-metadata-grid" id="audit-metadata-fields">
                {capture?.comicNamedAbove && (
                  <p className="audit-metadata-hint" id="audit-metadata-name-hint">
                    The title, issue, publisher and year are set in “This comic” above.
                  </p>
                )}
                {metadataFieldDefs.map((fieldDef) => (
                  <div className="audit-field" key={fieldDef.key}>
                    <label htmlFor={`audit-metadata-${fieldDef.key}`}>{fieldDef.label}</label>
                    <input
                      className="audit-input"
                      id={`audit-metadata-${fieldDef.key}`}
                      onBlur={() => handleMetadataFieldBlur(fieldDef)}
                      onChange={(event) => handleMetadataFieldChange(fieldDef, event.target.value)}
                      onFocus={() => beginMetadataFieldUndo(fieldDef)}
                      readOnly={Boolean(capture?.comicNamedAbove) && comicNameFields.has(fieldDef.key)}
                      aria-describedby={capture?.comicNamedAbove && comicNameFields.has(fieldDef.key) ? 'audit-metadata-name-hint' : undefined}
                      type={fieldDef.numeric ? 'number' : 'text'}
                      value={metadataFieldDisplayValue(activeCase.metadata, fieldDef.key)}
                    />
                  </div>
                ))}
              </div>
            )}
          </section>
  );

  return (
    <div className={`audit-page ${capture ? 'audit-page--capture' : ''}`}>
      {capture && metadataPanel}
      <div className={`audit-shell ${casePanelCollapsed ? 'audit-shell--cases-collapsed' : ''} ${evidencePanelCollapsed ? 'audit-shell--evidence-collapsed' : ''}`}>
        <aside className={`audit-panel ${casePanelCollapsed ? 'audit-side-collapsed' : ''}`}>
          {casePanelCollapsed ? (
            <button className="audit-panel-rail-button" onClick={() => setCasePanelCollapsed(false)} type="button">
              Show views
            </button>
          ) : <>
          <div className="audit-panel-header">
            <div className="audit-title-row">
              <div>
                <h1 className="audit-title">{capture ? 'Comic review' : 'DINO-VLM Audit'}</h1>
                <p className="audit-subtitle">{capture ? 'All captured views · saved to your account' : 'Cover-only RL QA workspace'}</p>
              </div>
              <div className="audit-status-pills">
                <button aria-label="Hide views panel" className="audit-panel-collapse-button" onClick={() => setCasePanelCollapsed(true)} type="button">
                  Hide panel
                </button>
                <span className={`audit-pill ${isBrowserOnline ? 'accepted' : 'review'}`}>
                  {isBrowserOnline ? 'Online' : 'Offline'}
                </span>
                {!capture && <span className={`audit-pill ${storagePillClass}`}>{storageLabel}</span>}
                {!capture && <span className={`audit-pill ${syncPillClass}`}>{syncLabel}</span>}
              </div>
            </div>

            <div className="audit-summary-grid">
              <div className="audit-metric">
                <span className="audit-metric-value">{throughput.humanDecisions}</span>
                <span className="audit-metric-label">Human decisions</span>
              </div>
              <div className="audit-metric">
                <span className="audit-metric-value">{throughput.autoResolvedUntouched}</span>
                <span className="audit-metric-label">Auto-resolved</span>
              </div>
              <div className="audit-metric">
                <span className="audit-metric-value">{throughput.spotChecked}</span>
                <span className="audit-metric-label">Spot-checked</span>
              </div>
              <div className="audit-metric">
                <span className="audit-metric-value">{Math.floor(elapsedSeconds / 60)}m</span>
                <span className="audit-metric-label">Active elapsed</span>
              </div>
            </div>
            {familyDrift.length > 0 && (
              <div className="audit-drift-widget" data-testid="audit-drift-widget">
                <div className="audit-drift-title">First-pass drift</div>
                {familyDrift.map((row) => (
                  <div className={`audit-drift-row ${row.warning ? 'warning' : ''}`} key={row.family}>
                    <span>{formatFamily(row.family)}</span>
                    <span>{row.autoResolved} auto</span>
                    <span>{row.spotCheckConfirmed}✓ / {row.spotCheckDisagreed}≠</span>
                    <span>
                      {row.agreement === null ? '—' : `${(row.agreement * 100).toFixed(1)}%`}
                      {' · LB '}
                      {row.wilsonLower95 === null ? '—' : row.wilsonLower95.toFixed(3)}
                    </span>
                    {row.warning && <span className="audit-drift-warning">Demotion warning</span>}
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="audit-case-list">
            {cases.map((auditCase, index) => {
              const counts = statusCounts(auditCase.proposals);
              return (
                <button
                  className={`audit-case-button ${index === selectedCaseIndex ? 'active' : ''}`}
                  key={auditCase.id}
                  onClick={() => {
                    setSelectedCaseIndex(index);
                    setSelectedProposalId(defaultTriageProposalId(auditCase));
                  }}
                  type="button"
                >
                  <span className="audit-case-topline">
                    <span className="audit-case-title">
                      {auditCase.title} #{auditCase.issue}
                    </span>
                    <span className="audit-pill pending">{auditCase.proposals.length}</span>
                  </span>
                  <span className="audit-case-meta">
                    {auditCase.view.replace('_', ' ')} · {auditCase.referenceLabel}
                  </span>
                  <span className="audit-case-progress">
                    <span className="audit-pill pending">{counts.pending} P</span>
                    <span className="audit-pill review">{counts.needs_review} R</span>
                    <span className="audit-pill accepted">{counts.accepted} A</span>
                  </span>
                </button>
              );
            })}
          </div>
          </>}
        </aside>

        <section className="audit-stage">
          <div className="audit-stage-header">
            <div className="audit-stage-heading">
              <h2 className="audit-stage-title">
                {activeCase.title} #{activeCase.issue}
              </h2>
              <div className="audit-stage-meta">
                {activeCase.view.replace('_', ' ')} · {pageColorLabels[activeCase.pageColor ?? 'unknown']} · {activeCase.pipelineVersion}
              </div>
            </div>
            <div className="audit-stage-actions">
              <input
                accept="application/json,.json"
                className="audit-file-input"
                onChange={handleImportFileChange}
                ref={importFileRef}
                type="file"
              />
              <button
                className={`audit-button ${canvasMode === 'select' ? 'primary' : ''}`}
                onClick={() => setCanvasMode('select')}
                title="Select, move, and resize boxes"
                type="button"
              >
                Select
              </button>
              <button
                className={`audit-button ${canvasMode === 'draw' ? 'primary' : ''}`}
                onClick={() => { setNewBoxFamily(undefined); setCanvasMode('draw'); }}
                title="Trace a human-added defect outline"
                type="button"
              >
                Draw outline
              </button>
              {capture && <button className={`audit-button ${canvasMode === 'draw' && newBoxFamily === 'custom' ? 'primary' : ''}`}
                title="Trace around a defect not in our families, then describe it in the QA note. Never used for training."
                onClick={() => { setNewBoxFamily('custom'); setCanvasMode('draw'); }} type="button">
                {canvasMode === 'draw' && newBoxFamily === 'custom' ? 'Draw custom outline…' : 'Add custom'}
              </button>}
              <button
                aria-pressed={reviewEverything}
                className={`audit-button ${reviewEverything ? 'warning' : ''}`}
                onClick={() => setReviewEverything((enabled) => !enabled)}
                title="Require explicit human review for every auto-resolved item in this book"
                type="button"
              >
                {reviewEverything ? 'Review everything: On' : 'Review everything'}
              </button>
              <button
                aria-pressed={showAutoResolvedLayer}
                className="audit-button"
                onClick={() => setShowAutoResolvedLayer((visible) => !visible)}
                type="button"
              >
                Auto layer: {showAutoResolvedLayer ? 'Shown' : 'Hidden'}
              </button>
              {hiddenProposalCount > 0 && (
                <button className="audit-button" onClick={handleShowHiddenProposals} type="button">
                  Show hidden ({hiddenProposalCount})
                </button>
              )}
              {!capture && <button
                className="audit-button"
                disabled={importBusy}
                onClick={handleImportReadyJobs}
                title="Import completed bulk-import audit and grading jobs into this audit workspace"
                type="button"
              >
                {importState === 'importing' ? 'Importing' : 'Import Ready Jobs'}
              </button>}
              {!capture && <button
                className="audit-button"
                disabled={importBusy}
                onClick={() => importFileRef.current?.click()}
                type="button"
              >
                {importState === 'importing' ? 'Importing' : 'Import JSON'}
              </button>}
              {!capture && <button
                className="audit-button danger"
                disabled={importBusy}
                onClick={handleClearImportRun}
                title="Clear the local audit queue and cover-import job cache"
                type="button"
              >
                {importState === 'clearing' ? 'Clearing' : 'Clear Audit Queue'}
              </button>}
              <button className="audit-button" onClick={handleExport} type="button">
                Export JSON
              </button>
              <button className="audit-button" onClick={handleTrainingExport} type="button">
                Export Training
              </button>
              <button
                className={`audit-button ${activeBookCollectionItemId || collectionSaveState === 'saved' ? 'success' : ''}`}
                disabled={capture?.blocked || collectionSaveState === 'saving' || Boolean(activeBookCollectionItemId)}
                onClick={() => void handleSaveBookToCollection()}
                type="button"
              >
                {capture ? collectionSaveState === 'saving' ? 'Saving review…' : 'Finish & next' : collectionSaveLabel}
              </button>
              {capture && <button type="button" className="audit-button success"
                disabled={capture.blocked || collectionSaveState === 'saving' || Boolean(activeBookCollectionItemId)}
                onClick={() => void handleSaveBookToCollection('grade')}>Finish and see grade</button>}
              <button
                className="audit-button"
                disabled={!canUndo}
                onClick={handleUndo}
                title={canUndo ? `Undo ${undoStack[0].label}` : 'No changes to undo'}
                type="button"
              >
                Undo
              </button>
              {!capture && <button className="audit-button" onClick={handleResetWorkspace} type="button">
                Reset
              </button>}
            </div>
          </div>
          {importError && (
            <div className="audit-import-error" role="alert">
              {importError}
            </div>
          )}
          {collectionSaveError && (
            <div className="audit-import-error" role="alert">
              {collectionSaveError}
            </div>
          )}

          {!capture && metadataPanel}

              <AuditImageViewport
                key={`${activeCase.id}:${activeCase.imageUrl}`}
                imageUrl={activeCase.imageUrl}
                defects={defects}
                selectedIds={selectedIds}
                mutedIds={mutedAutoResolvedIds}
                onDefectClick={setSelectedProposalId}
                mode={canvasMode}
                drawShape="outline"
                onDefectCreate={handleDefectCreate}
                onDefectUpdate={handleCanvasDefectUpdate}
                showRoiGrid={false}
                coverOutline={capture?.coverOutlines?.[activeCase.id]}
              />
          <div className="audit-bottom-panel-header">
            <span>Defects</span>
            <button
              aria-label={`${bottomPanelCollapsed ? 'Show' : 'Hide'} bottom panel`}
              aria-controls="audit-triage-panel"
              aria-expanded={!bottomPanelCollapsed}
              className="audit-panel-collapse-button"
              onClick={() => setBottomPanelCollapsed(collapsed => !collapsed)}
              type="button"
            >
              {bottomPanelCollapsed ? 'Show panel' : 'Hide panel'}
            </button>
          </div>
          {!bottomPanelCollapsed && (
          <div className="audit-proposal-strip audit-triage" data-testid="audit-triage" id="audit-triage-panel">
            <section className="audit-triage-section needs-decision">
              <div className="audit-triage-heading">
                <span>Needs decision</span>
                <span className="audit-pill review">{activeTriageBuckets.needsDecision.length}</span>
              </div>
              <div className="audit-triage-grid">
                {activeTriageBuckets.needsDecision.length > 0
                  ? activeTriageBuckets.needsDecision.map((proposal) => renderTriageProposalButton(proposal, 'needs-decision'))
                  : <span className="audit-triage-empty">No open decisions.</span>}
              </div>
            </section>

            <section className="audit-triage-section spot-check">
              <div className="audit-triage-heading">
                <span>Spot check</span>
                <span className="audit-pill info">{activeTriageBuckets.spotCheck.length}</span>
              </div>
              <div className="audit-triage-grid">
                {activeTriageBuckets.spotCheck.length > 0
                  ? activeTriageBuckets.spotCheck.map((proposal) => renderTriageProposalButton(proposal, 'spot-check'))
                  : <span className="audit-triage-empty">No sampled decisions in this view.</span>}
              </div>
            </section>

            <section className="audit-triage-section auto-resolved">
              <div className="audit-triage-heading">
                <span>Auto-resolved</span>
                <span className="audit-pill accepted">
                  {[...activeTriageBuckets.autoResolvedByFamily.values()].reduce((count, rows) => count + rows.length, 0)}
                </span>
              </div>
              <div className="audit-auto-family-list">
                {[...activeTriageBuckets.autoResolvedByFamily.entries()].map(([family, proposals]) => {
                  const expanded = expandedAutoFamilies.has(family);
                  const evidence = auditProposalEvidence(proposals[0]);
                  return (
                    <div className="audit-auto-family" key={family}>
                      <button
                        aria-expanded={expanded}
                        className="audit-auto-family-summary"
                        onClick={() => setExpandedAutoFamilies((previous) => {
                          const next = new Set(previous);
                          if (next.has(family)) next.delete(family);
                          else next.add(family);
                          return next;
                        })}
                        type="button"
                      >
                        <span>{formatFamily(family)}: {proposals.length} auto-accepted</span>
                        <span>{evidence.auto_resolve_policy_version ?? 'policy unavailable'} · {expanded ? 'Collapse' : 'Review'}</span>
                      </button>
                      {expanded && (
                        <div className="audit-triage-grid expanded">
                          {proposals.map((proposal) => renderTriageProposalButton(proposal, 'auto-resolved'))}
                        </div>
                      )}
                    </div>
                  );
                })}
                {activeTriageBuckets.autoResolvedByFamily.size === 0 && (
                  <span className="audit-triage-empty">
                    {reviewEverything ? 'Review everything is active.' : 'No unattended decisions in this view.'}
                  </span>
                )}
              </div>
            </section>
          </div>
          )}
        </section>

        <aside className={`audit-inspector ${evidencePanelCollapsed ? 'audit-side-collapsed' : ''}`}>
          {evidencePanelCollapsed ? (
            <button className="audit-panel-rail-button" onClick={() => setEvidencePanelCollapsed(false)} type="button">
              Show evidence
            </button>
          ) : <>
          <div className="audit-inspector-header">
            <div className="audit-title-row">
              <div>
                <h2 className="audit-title">Evidence</h2>
                <p className="audit-subtitle">{activeProposal ? activeProposal.id : 'No proposal selected'}</p>
              </div>
              <div className="audit-status-pills">
                {activeProposal && (
                  <span className={`audit-pill ${statusClassNames[activeProposal.status]}`}>
                    {statusLabels[activeProposal.status]}
                  </span>
                )}
                <button aria-label="Hide evidence panel" className="audit-panel-collapse-button" onClick={() => setEvidencePanelCollapsed(true)} type="button">
                  Hide panel
                </button>
              </div>
            </div>
          </div>

          {activeCase && <PaperChoice cases={capture ? cases : [activeCase]} change={handlePageColorChange} />}
          {!activeProposal ? (
            <div className="audit-inspector-empty">No proposal selected.</div>
          ) : (
            <div className="audit-form">
              <div className="audit-button-row four">
                <button className="audit-button success" onClick={() => handleDecision('accepted')} type="button">
                  Accept
                </button>
                <button className="audit-button danger" onClick={() => handleDecision('rejected')} type="button">
                  Reject
                </button>
                <button className="audit-button warning" title="Leave this finding undecided and come back to it. Resolve it before finishing the audit." onClick={() => handleDecision('needs_review')} type="button">
                  Review later
                </button>
                {!capture && <button className="audit-button" onClick={() => handleDecision('pending')} type="button">
                  Pending
                </button>}
              </div>
              {activeProposal.status === 'rejected' && <div className="audit-field">
                <label htmlFor="audit-rejection-reason">Reason for rejection</label>
                <select id="audit-rejection-reason" className="audit-select" value={activeProposal.rejectionReason ?? ''}
                  onChange={event => handleRejectionReason(event.target.value as RejectionReason)}>
                  <option value="" disabled>Choose a reason</option>
                  {Object.entries(rejectionReasons).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select>
                <p className="audit-subtitle">
                  {activeProposal.rejectionReason === 'rejected_duplicate'
                    ? 'Saved as duplicate-suppression feedback, with the original model finding retained.'
                    : 'Saved as negative feedback, with the original model finding retained.'}
                </p>
                {activeProposal.rejectionReason === 'rejected_duplicate' && (
                  <div className="audit-field" data-testid="audit-duplicate-canonical">
                    <label htmlFor="audit-duplicate-canonical-proposal">Accepted canonical defect</label>
                    <select
                      className="audit-select"
                      id="audit-duplicate-canonical-proposal"
                      onChange={(event) => handleDuplicateCanonicalChange(event.target.value)}
                      value={activeProposal.canonicalDuplicateProposalId ?? ''}
                    >
                      <option disabled value="">Choose the accepted box for this real defect</option>
                      {activeCase.proposals
                        .filter((proposal) => proposal.id !== activeProposal.id && proposal.status === 'accepted')
                        .map((proposal) => (
                          <option key={proposal.id} value={proposal.id}>
                            {formatFamily(proposal.family)} · {activeCase.view.replace(/_/g, ' ')} · {proposal.id}
                          </option>
                        ))}
                    </select>
                    {activeCase.proposals.every((proposal) =>
                      proposal.id === activeProposal.id || proposal.status !== 'accepted',
                    ) && (
                      <p className="audit-subtitle" role="alert">
                        Accept the canonical box first, or choose a different rejection reason.
                      </p>
                    )}
                    <p className="audit-subtitle">
                      This remains duplicate-suppression evidence and is never exported as detector background.
                    </p>
                  </div>
                )}
              </div>}

              <div className="audit-button-row four">
                <button
                  className="audit-button"
                  disabled={!canUndo}
                  onClick={handleUndo}
                  title={canUndo ? `Undo ${undoStack[0].label}` : 'No changes to undo'}
                  type="button"
                >
                  Undo
                </button>
                {capture && <button className="audit-button" onClick={handleResetAll} type="button">Reset all</button>}
                <button
                  className="audit-button"
                  disabled={activeProposal.status === 'rejected' || hiddenProposalIds.has(activeProposal.id)}
                  onClick={handleHideActiveProposal}
                  title="Hide this box without changing the audit decision"
                  type="button"
                >
                  Hide box
                </button>
                {!capture && <button className="audit-button" onClick={handleResetBox} type="button">
                  Reset Box
                </button>}
                {!capture && <button className="audit-button" onClick={handleResetDefect} type="button">
                  Reset Defect
                </button>}
                {!capture && <button className="audit-button danger" onClick={handleDeleteDefect} type="button">
                  Delete
                </button>}
              </div>

              <div className="audit-field-grid two">
                <div className="audit-field">
                  <label htmlFor="audit-family">Family</label>
                  <select
                    className="audit-select"
                    id="audit-family"
                    onChange={(event) => handleFamilyChange(event.target.value as AuditFamily)}
                    value={activeProposal.family}
                  >
                    {(capture?.offeredKinds?.length
                      ? [...new Set([...capture.offeredKinds, activeProposal.family].filter(type => type !== 'custom'))]
                      : CANONICAL_DEFECT_TYPES).map((type) => (
                      <option key={type} value={type}>
                        {formatFamily(type)}
                      </option>
                    ))}
                    <option value="custom">Custom — not used for training</option>
                  </select>
                  {activeProposal.family === 'custom' && <p className="audit-subtitle">Describe the missing defect in QA notes. Kept for feedback, not training or automatic grading.</p>}
                </div>

                <div className="audit-field">
                  {activeKind?.count_bands ? <>
                    <label htmlFor="audit-ticks">Spine ticks</label>
                    <input type="number" id="audit-ticks" className="audit-select" min={1} max={50} step={1}
                      value={activeProposal.defectCount ?? ''} placeholder="Count 1 to 50"
                      onChange={event => {
                        const n = event.target.valueAsNumber;
                        const defectCount = Number.isInteger(n) && n > 0 && n <= 50 ? n : undefined;
                        handleMeasurement({ defectCount }, defectCount ? `Spine ticks · ${n}` : 'Tick count cleared');
                      }} />
                    <p className="audit-field-hint">{activeProposal.defectCount && activeProposal.severityBand
                      ? severityBandLabels[activeProposal.severityBand] : 'Count the ticks before finishing.'}</p>
                  </> : <>
                  <label htmlFor="audit-severity">
                    {activeProposal.family === 'detached_cover' ? 'Cover attachment' : 'Severity'}
                  </label>
                  <select className="audit-select" id="audit-severity"
                    onChange={event => handleSeverityChange(event.target.value)}
                    value={severityValue(activeProposal)}>
                    <option value="">Choose an answer</option>
                    {activeProposal.family !== 'detached_cover' && severityBandOptions.map(band => (
                      <option key={band} value={band}>
                        {severityBandLabels[band]}{activeKind?.descriptions?.[band - 1] && ' · ' + activeKind.descriptions[band - 1]}
                      </option>
                    ))}
                    {activeKind?.states?.map(state => <option key={state.id} value={state.id}>{state.label}</option>)}
                  </select>
                  </>}
                  {activeKind?.guidance && <p className="audit-field-hint">{activeKind.guidance}</p>}
                  <PaperLossChoices family={activeProposal.family} choose={handleFamilyChange} />
                </div>
              </div>

              {capture && activeProposal.family !== 'custom' && activeProposal.family !== 'detached_cover'
                && !activeKind?.states?.some(s => s.id === activeProposal.attachmentState) &&
                <div className="audit-field-grid two">
                  {!activeKind?.count_bands && <div className="audit-field">
                    <label htmlFor="audit-count">Marks in this box</label>
                    <input id="audit-count" type="number" className="audit-select" min={1} max={50} step={1}
                      placeholder="1" value={activeProposal.defectCount ?? ''}
                      onChange={event => {
                        const n = event.target.valueAsNumber;
                        const defectCount = Number.isInteger(n) && n > 0 && n <= 50 ? n : undefined;
                        handleMeasurement({ defectCount }, `Marks in this box · ${defectCount ?? 1}`);
                      }} />
                  </div>}
                  {activeKind?.asks_colour_break && <div className="audit-field">
                    <label htmlFor="audit-break">Color break</label>
                    <select id="audit-break" className="audit-select" value={String(activeProposal.colorBreak ?? '')}
                      onChange={event => handleMeasurement({ colorBreak: event.target.value === '' ? null : event.target.value === 'true' },
                        'Color break · ' + event.target.selectedOptions[0].text)}>
                      <option value="">Not sure</option><option value="true">Yes</option><option value="false">No</option>
                    </select>
                  </div>}
                </div>}
              {capture && <FlatMatchChoice cases={cases} angle={activeCase} box={activeProposal} onChange={viewMatch => {
                const after = { ...activeProposal, viewMatch, updatedAt: nowIso() };
                const event = makeAuditEvent({ auditCase: activeCase, proposal: activeProposal,
                  eventType: 'view_match_changed', before: proposalSnapshot(activeProposal),
                  after: proposalSnapshot(after), details: viewMatch?.mode ?? 'auto' });
                updateProposal(activeProposal.id, () => after, event, 'Change match to the flat photo');
              }} />}
              {activeProposal.status === 'accepted' && (
                <PhysicalDefectSelector
                  actorId={activeCase.reviewerId ?? DEFAULT_REVIEWER_ID}
                  auditCase={activeCase}
                  physicalComicId={physicalComicIdForAuditCase(activeCase, capture?.physicalComicId)}
                  proposal={activeProposal}
                />
              )}

              <div className="audit-field">
                <div className="audit-field-label">VLM notes</div>
                <div className="audit-readonly-note" data-testid="audit-vlm-notes">
                  {activeProposal.vlmNotes || 'No VLM note provided.'}
                </div>
              </div>

              <div className="audit-field">
                <div className="audit-field-label">VLM review reasons</div>
                {(activeProposal.vlmReviewReasons ?? []).length > 0 ? (
                  <div className="audit-reason-list" data-testid="audit-vlm-review-reasons">
                    {(activeProposal.vlmReviewReasons ?? []).map((reason) => (
                      <span className="audit-reason-chip" key={reason}>{reason}</span>
                    ))}
                  </div>
                ) : (
                  <div className="audit-readonly-note compact" data-testid="audit-vlm-review-reasons">None</div>
                )}
              </div>

              <div className="audit-field">
                <label htmlFor="audit-reviewer-note">QA note</label>
                <textarea
                  className="audit-textarea"
                  id="audit-reviewer-note"
                  onBlur={handleReviewerNoteBlur}
                  onChange={(event) => handleReviewerNoteChange(event.target.value)}
                  onFocus={() => {
                    beginTextUndo(activeProposal, 'reviewer_note', activeProposal.reviewerNote, 'Edit QA note');
                  }}
                  value={activeProposal.reviewerNote}
                />
              </div>

              <div>
                <div className="audit-field-label">Box</div>
                <div className="audit-bbox-grid">
                  {activeProposal.bbox.map((value, index) => (
                    <div className="audit-field" key={`${activeProposal.id}-${index}`}>
                      <label htmlFor={`bbox-${index}`}>{['x1', 'y1', 'x2', 'y2'][index]}</label>
                      <input
                        className="audit-input"
                        id={`bbox-${index}`}
                        max={1000}
                        min={0}
                        onChange={(event) => handleBboxPartChange(index, event.target.value)}
                        type="number"
                        value={value}
                      />
                    </div>
                  ))}
                </div>
              </div>

              <div className="audit-button-row">
                <button className="audit-button" onClick={moveToNextProposal} type="button">
                  Next
                </button>
                <button className="audit-button" onClick={handleExport} type="button">
                  Export
                </button>
              </div>

              <div className="audit-provenance">
                <div className="audit-provenance-row">
                  <span className="audit-provenance-key">Page color</span>
                  <span className="audit-provenance-value">{pageColorLabels[activeCase.pageColor ?? 'unknown']}</span>
                </div>
                <div className="audit-provenance-row">
                  <span className="audit-provenance-key">Source</span>
                  <span className="audit-provenance-value">{sourceLabelForProposal(activeCase, activeProposal)}</span>
                </div>
                <div className="audit-provenance-row">
                  <span className="audit-provenance-key">Original family</span>
                  <span className="audit-provenance-value">{formatFamily(activeProposal.originalFamily)}</span>
                </div>
                <div className="audit-provenance-row">
                  <span className="audit-provenance-key">{detectorSignalLabel(activeCase)}</span>
                  <span className="audit-provenance-value">
                    {activeProposal.dino
                      ? `rank ${activeProposal.dino.rank ?? '-'} · score ${(activeProposal.dino.score ?? 0).toFixed(2)}`
                      : 'No DINO signal'}
                  </span>
                </div>
                <div className="audit-provenance-row">
                  <span className="audit-provenance-key">VLM</span>
                  <span className="audit-provenance-value">
                    {vlmSignalText(activeCase, activeProposal)}
                  </span>
                </div>
                <div className="audit-provenance-row">
                  <span className="audit-provenance-key">Updated</span>
                  <span className="audit-provenance-value">
                    {new Date(activeProposal.updatedAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                  </span>
                </div>
              </div>

              <div className="audit-log">
                {activeCase.auditLog.length === 0 ? (
                  <div className="audit-log-entry">
                    <strong>No audit events yet</strong>
                    Local edits will appear here.
                  </div>
                ) : (
                  activeCase.auditLog.slice(0, 40).map((event) => (
                    <div className="audit-log-entry" key={event.event_id}>
                      <strong>{event.display.action}</strong>
                      {event.display.details}
                    </div>
                  ))
                )}
              </div>
            </div>
          )}
          </>}
        </aside>
      </div>
    </div>
  );
}
