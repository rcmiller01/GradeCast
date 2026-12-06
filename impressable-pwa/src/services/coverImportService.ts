import {
  type CoverImportBatchState,
  saveCoverImportBatchState,
} from '../db/coverImportDB';
import { storeCoverBlob } from './coverBlobStore';
import type {
  CoverImportBatchRecord,
  CoverImportDetectedSide,
  CoverImportEventRecord,
  CoverImportItemRecord,
  CoverImportMode,
  CoverImportPairRecord,
  CoverImportPairStatus,
  CoverImportSourceType,
} from '../types/coverImport';
import type { PremiumJobRecord } from '../types/premiumJob';
import type { ImageQualityReport } from '../types/uploadQuality';
import { qualityVerdict } from '../types/uploadQuality';

const FRONT_TOKENS = new Set(['front', 'fc', 'obverse']);
const BACK_TOKENS = new Set(['back', 'bc', 'rear', 'reverse']);
const SIDE_TOKENS = new Set([...FRONT_TOKENS, ...BACK_TOKENS, 'cover']);
const CAMERA_TOKENS = new Set(['img', 'image', 'photo', 'scan', 'dsc', 'dscn']);
const SUFFIX_TOKENS = new Set(['copy', 'edited', 'edit', 'final', 'raw', 'crop', 'cropped', 'retry']);
const IMAGE_EXTENSIONS = new Set(['jpg', 'jpeg', 'png', 'webp', 'heic', 'heif']);
const GENERATED_FOLDER_TOKENS = new Set([
  'crops',
  'crop',
  'tiles',
  'tile',
  'overlays',
  'overlay',
  'visual_qa',
  'visualizations',
  'visualization',
  'comparison_results',
  'processed_images',
  'debug',
  'tmp',
  'temp',
  'yolo_dataset',
  'yolo_vlm_3k_dataset',
  'premium_dataset',
  'synth_v0.2',
]);

const STAGING_IMAGES_FOLDER = 'images';
const STAGING_SINGLES_FOLDER = 'singles';
const STRUCTURAL_PAIR_FOLDER_KEYS = new Set([STAGING_IMAGES_FOLDER, STAGING_SINGLES_FOLDER]);
const MAX_REVIEW_TO_READY_RATIO = 4;
const MAX_REVIEW_GROUPS_WITH_READY_PAIRS = 20;
const SUCCESSFUL_COVER_IMPORT_PAIR_STATUSES = new Set<CoverImportPairStatus>(['audit_ready', 'complete']);
const SUCCESSFUL_PREMIUM_JOB_STATUS = 'FINAL_COMPLETE';

export interface CoverImportFileInput {
  blob: Blob;
  name: string;
  relativePath?: string;
  side?: CoverImportDetectedSide;
  manifestRowId?: string | null;
  qualityGate?: ImageQualityReport;
}

export interface CreateCoverImportBatchInput {
  files: CoverImportFileInput[];
  sourceType?: CoverImportSourceType;
  importMode?: CoverImportMode;
  batchId?: string;
  rlGroupId?: string | null;
  rlGroupSize?: number | null;
  now?: string;
  idFactory?: () => string;
}

export interface CoverImportSelectionSummary {
  totalFiles: number;
  importableFiles: number;
  selectedFiles: number;
  skippedNonImages: number;
  skippedGeneratedArtifacts: number;
  cappedFiles: number;
  frontItems: number;
  backItems: number;
  unknownItems: number;
  readyPairs: number;
  readySingles: number;
  reviewGroups: number;
  stagingSingles: number;
}

export interface CoverImportSelectionPlan {
  files: CoverImportFileInput[];
  summary: CoverImportSelectionSummary;
  warnings: string[];
}

export interface PreviouslyImportedCoverFilterResult {
  files: CoverImportFileInput[];
  skippedCount: number;
  skippedPaths: string[];
}

export interface PreviouslyImportedCoverReference {
  relative_path?: string | null;
  original_filename?: string | null;
  sha256?: string | null;
  s3_key?: string | null;
  uploaded_object_uri?: string | null;
}

export class CoverImportSelectionError extends Error {
  summary: CoverImportSelectionSummary;

  constructor(message: string, summary: CoverImportSelectionSummary) {
    super(message);
    this.name = 'CoverImportSelectionError';
    this.summary = summary;
  }
}

function createId(prefix: string, idFactory?: () => string): string {
  if (idFactory) return `${prefix}_${idFactory()}`;
  const uuid = typeof crypto !== 'undefined' && crypto.randomUUID
    ? crypto.randomUUID()
    : Math.random().toString(36).slice(2);
  return `${prefix}_${uuid}`;
}

function splitPath(path: string): string[] {
  return path.split(/[\\/]+/).filter(Boolean);
}

function normalizedRelativePath(input: CoverImportFileInput): string {
  return input.relativePath || input.name;
}

function normalizedImportPathKey(path: string): string {
  return path.replace(/\\/g, '/').replace(/^\/+/, '').trim().replace(/\/+/g, '/').toLowerCase();
}

function shaIdentityKeys(value: string): string[] {
  const normalized = normalizedImportPathKey(value);
  const tokens = normalized.match(/[a-f0-9]{12,64}/g) ?? [];
  const keys = new Set<string>();
  for (const token of tokens) {
    keys.add(`sha:${token}`);
    if (token.length >= 16) keys.add(`sha:${token.slice(0, 16)}`);
    if (token.length >= 12) keys.add(`sha:${token.slice(0, 12)}`);
  }
  return Array.from(keys);
}

function filenameIdentityKeys(path: string): string[] {
  const normalized = normalizedImportPathKey(path);
  const filename = splitPath(normalized).pop() ?? normalized;
  const stem = filename
    .replace(/\.[a-z0-9]{2,5}$/i, '')
    .replace(/_#unknown_issue__[^_]+__\d+$/i, '')
    .replace(/__[^_]+__\d+$/i, '')
    .replace(/_#unknown_issue$/i, '');
  const tokens = stem.split(/[^a-z0-9]+/).filter(Boolean);
  if (tokens.length < 3) return [];
  return [`name:${tokens.join('-')}`];
}

function importPathKeys(path: string): string[] {
  const normalized = normalizedImportPathKey(path);
  const parts = splitPath(normalized);
  const keys = new Set<string>([
    normalized,
    ...shaIdentityKeys(normalized),
    ...filenameIdentityKeys(normalized),
  ]);

  for (const structuralFolder of STRUCTURAL_PAIR_FOLDER_KEYS) {
    const index = parts.lastIndexOf(structuralFolder);
    if (index >= 0 && index < parts.length - 1) {
      keys.add(parts.slice(index).join('/'));
    }
  }

  return Array.from(keys).filter(Boolean);
}

function referenceKeys(reference: PreviouslyImportedCoverReference): string[] {
  if (isRawCoverImportItemReference(reference)) return [];

  const keys = new Set<string>();
  const pathValues = [
    reference.relative_path,
    reference.original_filename,
    reference.s3_key,
    reference.uploaded_object_uri,
  ];

  for (const value of pathValues) {
    if (!value) continue;
    importPathKeys(value).forEach((key) => keys.add(key));
  }

  if (reference.sha256) {
    shaIdentityKeys(reference.sha256).forEach((key) => keys.add(key));
  }

  return Array.from(keys);
}

function isRawCoverImportItemReference(reference: PreviouslyImportedCoverReference): boolean {
  const raw = reference as Record<string, unknown>;
  return (
    typeof raw.item_id === 'string' &&
    typeof raw.batch_id === 'string' &&
    typeof raw.blob_ref_id === 'string'
  );
}

function successfulCoverImportPairItemIds(
  pairs: Pick<CoverImportPairRecord, 'status' | 'single_item_id' | 'front_item_id' | 'back_item_id'>[],
): Set<string> {
  const itemIds = new Set<string>();
  for (const pair of pairs) {
    if (!SUCCESSFUL_COVER_IMPORT_PAIR_STATUSES.has(pair.status)) continue;
    for (const itemId of [pair.single_item_id, pair.front_item_id, pair.back_item_id]) {
      if (itemId) itemIds.add(itemId);
    }
  }
  return itemIds;
}

export function coverImportReferencesFromCoverImportItems(
  items: Pick<CoverImportItemRecord, 'item_id' | 'relative_path' | 'original_filename' | 'sha256'>[],
  pairs: Pick<CoverImportPairRecord, 'status' | 'single_item_id' | 'front_item_id' | 'back_item_id'>[],
): PreviouslyImportedCoverReference[] {
  const successfulItemIds = successfulCoverImportPairItemIds(pairs);
  if (successfulItemIds.size === 0) return [];

  return items
    .filter((item) => successfulItemIds.has(item.item_id))
    .map((item) => ({
      relative_path: item.relative_path,
      original_filename: item.original_filename,
      sha256: item.sha256,
    }));
}

export function coverImportReferencesFromPremiumJobs(
  jobs: Pick<PremiumJobRecord, 'source' | 'slots' | 'finalization_status'>[],
): PreviouslyImportedCoverReference[] {
  return jobs
    .filter((job) =>
      job.source === 'cover_import' &&
      job.finalization_status === SUCCESSFUL_PREMIUM_JOB_STATUS,
    )
    .flatMap((job) =>
      Object.values(job.slots).flatMap((slot) => {
        if (!slot) return [];
        return [{
          relative_path: slot.s3_key ?? slot.opfs_filename,
          original_filename: slot.s3_key?.split('/').pop() ?? slot.opfs_filename,
          s3_key: slot.s3_key ?? null,
          sha256: slot.hash,
        }];
      }),
    );
}

export function coverImportReferencesFromServerJobHistory(
  jobs: {
    status_final?: string | null;
    image_s3_keys?: Record<string, string> | null;
    source_image_refs?: Record<string, PreviouslyImportedCoverReference | null> | null;
  }[],
): PreviouslyImportedCoverReference[] {
  return jobs.filter((job) => job.status_final === SUCCESSFUL_PREMIUM_JOB_STATUS).flatMap((job) => {
    const fromSourceRefs = Object.entries(job.source_image_refs ?? {}).flatMap(([slot, sourceRef]) => {
      if (!sourceRef) return [];
      const s3Key = sourceRef.s3_key ?? job.image_s3_keys?.[slot] ?? null;
      return [{
        relative_path: sourceRef.relative_path ?? null,
        original_filename: sourceRef.original_filename ?? (s3Key?.split('/').pop() ?? null),
        s3_key: s3Key,
        sha256: sourceRef.sha256 ?? null,
        uploaded_object_uri: sourceRef.uploaded_object_uri ?? null,
      }];
    });

    const fromLegacyS3Keys = Object.values(job.image_s3_keys ?? {}).flatMap((s3Key) => {
      if (!s3Key) return [];
      return [{
        relative_path: s3Key,
        original_filename: s3Key.split('/').pop() ?? s3Key,
        s3_key: s3Key,
      }];
    });

    return [...fromSourceRefs, ...fromLegacyS3Keys];
  });
}

export function filterPreviouslyImportedCoverFiles(
  files: CoverImportFileInput[],
  importedItems: PreviouslyImportedCoverReference[],
): PreviouslyImportedCoverFilterResult {
  const importedPaths = new Set(
    importedItems
      .flatMap(referenceKeys)
      .filter(Boolean),
  );
  const kept: CoverImportFileInput[] = [];
  const skippedPaths: string[] = [];

  for (const file of files) {
    const path = normalizedRelativePath(file);
    if (importPathKeys(path).some((key) => importedPaths.has(key))) {
      skippedPaths.push(path);
      continue;
    }
    kept.push(file);
  }

  return {
    files: kept,
    skippedCount: skippedPaths.length,
    skippedPaths,
  };
}

function extensionFor(name: string): string {
  return name.toLowerCase().match(/\.([a-z0-9]{2,5})$/)?.[1] ?? '';
}

function stripExtension(name: string): string {
  return name.replace(/\.[^.]+$/, '');
}

function tokensFor(value: string): string[] {
  return stripExtension(value)
    .toLowerCase()
    .replace(/[#()[\]{}]/g, ' ')
    .split(/[^a-z0-9]+/)
    .filter(Boolean);
}

function isResolutionToken(token: string): boolean {
  return /^\d{3,5}x\d{3,5}$/.test(token) || /^\d{3,4}dpi$/.test(token);
}

export function isImportableCoverFile(input: CoverImportFileInput): boolean {
  if (input.blob.type.startsWith('image/')) return true;
  return IMAGE_EXTENSIONS.has(extensionFor(input.name));
}

export function isLikelyGeneratedImportArtifact(path: string): boolean {
  return splitPath(path).some((part) => GENERATED_FOLDER_TOKENS.has(part.toLowerCase()));
}

export function inferCoverSide(path: string): CoverImportDetectedSide {
  const parts = splitPath(path);
  const filename = parts.pop() ?? path;
  const tokens = tokensFor(filename);
  const hasBack = tokens.some((token) => BACK_TOKENS.has(token));
  const hasFront =
    tokens.some((token) => FRONT_TOKENS.has(token)) ||
    (tokens.includes('cover') && !hasBack);

  if (hasFront && !hasBack) return 'front';
  if (hasBack && !hasFront) return 'back';

  const folderSideTokens = parts.flatMap((part) => {
    const folderTokens = tokensFor(part);
    return folderTokens.length === 1 ? folderTokens : [];
  });
  const folderHasFront = folderSideTokens.some((token) => FRONT_TOKENS.has(token));
  const folderHasBack = folderSideTokens.some((token) => BACK_TOKENS.has(token));
  if (folderHasFront && !folderHasBack) return 'front';
  if (folderHasBack && !folderHasFront) return 'back';

  return 'unknown';
}

function normalizePathPart(part: string): string {
  const rawTokens = tokensFor(part);
  const cameraStyle = rawTokens.some((token) => CAMERA_TOKENS.has(token));
  const normalized = rawTokens.filter((token) => {
    if (SIDE_TOKENS.has(token)) return false;
    if (SUFFIX_TOKENS.has(token)) return false;
    if (isResolutionToken(token)) return false;
    if (cameraStyle && (/^\d+$/.test(token) || CAMERA_TOKENS.has(token))) return false;
    return true;
  });
  return normalized.join('-');
}

export function pairGroupKeyFor(path: string): string {
  const parts = splitPath(path);
  const filename = parts.pop() ?? path;
  const normalizedFolderParts = parts.map(normalizePathPart);
  let titleFolderStart = 0;
  normalizedFolderParts.forEach((part, index) => {
    if (STRUCTURAL_PAIR_FOLDER_KEYS.has(part)) {
      titleFolderStart = index + 1;
    }
  });
  const folderParts = normalizedFolderParts
    .slice(titleFolderStart)
    .filter((part) => part && !STRUCTURAL_PAIR_FOLDER_KEYS.has(part));
  const stem = normalizePathPart(filename);
  const keyParts = [...folderParts.slice(-2), stem].filter(Boolean);
  return keyParts.join('__') || 'unmatched';
}

function hasPathSegment(path: string, segment: string): boolean {
  return splitPath(path).some((part) => part.toLowerCase() === segment);
}

function summarizeSelection(files: CoverImportFileInput[], base: {
  totalFiles: number;
  importableFiles: number;
  skippedNonImages: number;
  skippedGeneratedArtifacts: number;
  cappedFiles: number;
  stagingSingles: number;
}): CoverImportSelectionSummary {
  let frontItems = 0;
  let backItems = 0;
  let unknownItems = 0;
  const groups = new Map<string, { front: number; back: number; unknown: number }>();

  for (const file of files) {
    const path = normalizedRelativePath(file);
    const side = file.side ?? inferCoverSide(path);
    if (side === 'front') frontItems += 1;
    if (side === 'back') backItems += 1;
    if (side === 'unknown') unknownItems += 1;

    const key = pairGroupKeyFor(path);
    const group = groups.get(key) ?? { front: 0, back: 0, unknown: 0 };
    group[side] += 1;
    groups.set(key, group);
  }

  let readyPairs = 0;
  let reviewGroups = 0;
  for (const group of groups.values()) {
    if (group.front === 1 && group.back === 1 && group.unknown === 0) {
      readyPairs += 1;
    } else {
      reviewGroups += 1;
    }
  }

  return {
    ...base,
    selectedFiles: files.length,
    frontItems,
    backItems,
    unknownItems,
    readyPairs,
    readySingles: 0,
    reviewGroups,
  };
}

export function prepareCoverImportSelection(input: {
  files: CoverImportFileInput[];
  sourceType?: CoverImportSourceType;
  importMode?: CoverImportMode;
  cap?: number | 'all';
  requireReadyPair?: boolean;
}): CoverImportSelectionPlan {
  const sourceType = input.sourceType ?? 'files';
  const importMode = input.importMode ?? 'pairs';
  const requireReadyPair = input.requireReadyPair ?? importMode === 'pairs';
  const importable = input.files.filter(isImportableCoverFile);
  const skippedNonImages = input.files.length - importable.length;
  const artifactFiltered = sourceType === 'folder'
    ? importable.filter((file) => !isLikelyGeneratedImportArtifact(normalizedRelativePath(file)))
    : importable;
  const skippedGeneratedArtifacts = importable.length - artifactFiltered.length;
  const stagingSingles = artifactFiltered.filter((file) =>
    hasPathSegment(normalizedRelativePath(file), STAGING_SINGLES_FOLDER),
  ).length;
  const stagingImages = artifactFiltered.filter((file) =>
    hasPathSegment(normalizedRelativePath(file), STAGING_IMAGES_FOLDER),
  ).length;
  const cap = input.cap === undefined || input.cap === 'all'
    ? artifactFiltered.length
    : Math.max(0, input.cap);
  const selectedFiles = artifactFiltered.slice(0, cap);
  const cappedFiles = Math.max(0, artifactFiltered.length - selectedFiles.length);
  const base = {
    totalFiles: input.files.length,
    importableFiles: artifactFiltered.length,
    skippedNonImages,
    skippedGeneratedArtifacts,
    cappedFiles,
    stagingSingles,
  };
  const summary = summarizeSelection(selectedFiles, base);
  if (importMode === 'singles') {
    summary.readySingles = selectedFiles.length;
  }

  if (artifactFiltered.length === 0) {
    throw new CoverImportSelectionError(
      'No importable cover images were found in that selection. Choose the staged images folder or image files only.',
      summary,
    );
  }

  if (importMode === 'pairs' && sourceType === 'folder' && stagingSingles > 0 && stagingImages > 0) {
    throw new CoverImportSelectionError(
      'That folder includes staged singles along with paired images. For grading import, select the images folder only.',
      summary,
    );
  }

  if (importMode === 'pairs' && sourceType === 'folder' && stagingSingles > 0 && stagingImages === 0) {
    throw new CoverImportSelectionError(
      'That folder contains single-side candidates, not front/back grading pairs. Select a paired images folder instead.',
      summary,
    );
  }

  if (requireReadyPair && summary.readyPairs === 0) {
    throw new CoverImportSelectionError(
      'No ready front/back pairs were found. Choose a folder with one front and one back image per comic.',
      summary,
    );
  }

  if (importMode === 'singles' && selectedFiles.length === 0) {
    throw new CoverImportSelectionError(
      'No single cover images were selected.',
      summary,
    );
  }

  const excessiveReviewGroups = summary.reviewGroups > Math.max(
    MAX_REVIEW_GROUPS_WITH_READY_PAIRS,
    summary.readyPairs * MAX_REVIEW_TO_READY_RATIO,
  );
  if (importMode === 'pairs' && sourceType === 'folder' && summary.readyPairs > 0 && excessiveReviewGroups) {
    throw new CoverImportSelectionError(
      'That folder has many unpaired or ambiguous images compared with ready pairs. Select the paired images folder or run the staging script first.',
      summary,
    );
  }

  const warnings: string[] = [];
  if (summary.skippedNonImages > 0) {
    warnings.push(`Skipped ${summary.skippedNonImages} non-image file${summary.skippedNonImages === 1 ? '' : 's'}.`);
  }
  if (summary.skippedGeneratedArtifacts > 0) {
    warnings.push(`Skipped ${summary.skippedGeneratedArtifacts} generated artifact image${summary.skippedGeneratedArtifacts === 1 ? '' : 's'}.`);
  }
  if (summary.cappedFiles > 0) {
    warnings.push(`Imported first ${summary.selectedFiles} of ${summary.importableFiles} usable images.`);
  }

  return { files: selectedFiles, summary, warnings };
}

function eventRecord(input: {
  batchId: string;
  eventType: CoverImportEventRecord['event_type'];
  createdAt: string;
  idFactory?: () => string;
  itemId?: string | null;
  pairId?: string | null;
  after?: Record<string, unknown> | null;
}): CoverImportEventRecord {
  return {
    event_id: createId('cover_import_event', input.idFactory),
    batch_id: input.batchId,
    item_id: input.itemId ?? null,
    pair_id: input.pairId ?? null,
    event_type: input.eventType,
    before: null,
    after: input.after ?? null,
    created_at: input.createdAt,
    sync_status: 'local',
  };
}

function buildPairs(input: {
  batchId: string;
  items: CoverImportItemRecord[];
  createdAt: string;
  idFactory?: () => string;
}): {
  items: CoverImportItemRecord[];
  pairs: CoverImportPairRecord[];
  events: CoverImportEventRecord[];
  needsReviewCount: number;
} {
  const groups = new Map<string, CoverImportItemRecord[]>();
  for (const item of input.items) {
    const group = groups.get(item.pair_group_key) ?? [];
    group.push(item);
    groups.set(item.pair_group_key, group);
  }

  const nextItems = [...input.items];
  const pairs: CoverImportPairRecord[] = [];
  const events: CoverImportEventRecord[] = [];
  let needsReviewCount = 0;

  function setPairStatus(itemId: string, pairStatus: CoverImportItemRecord['pair_status']) {
    const index = nextItems.findIndex((item) => item.item_id === itemId);
    if (index >= 0) {
      nextItems[index] = { ...nextItems[index], pair_status: pairStatus, updated_at: input.createdAt };
    }
  }

  for (const [pairGroupKey, group] of groups.entries()) {
    const fronts = group.filter((item) => item.side === 'front');
    const backs = group.filter((item) => item.side === 'back');
    const unknowns = group.filter((item) => item.side === 'unknown');
    const exactPair = fronts.length === 1 && backs.length === 1 && unknowns.length === 0;
    const pairId = createId('cover_pair', input.idFactory);

    if (exactPair) {
      setPairStatus(fronts[0].item_id, 'paired');
      setPairStatus(backs[0].item_id, 'paired');
      pairs.push({
        pair_id: pairId,
        batch_id: input.batchId,
        front_item_id: fronts[0].item_id,
        back_item_id: backs[0].item_id,
        audit_session_ids: [],
        pair_group_key: pairGroupKey,
        status: 'ready',
        created_at: input.createdAt,
        updated_at: input.createdAt,
        title: null,
        issue: null,
        gcd_issue_id: null,
        collection_item_id: null,
        premium_job_id: null,
        last_error: null,
      });
      events.push(eventRecord({
        batchId: input.batchId,
        eventType: 'pair_created',
        createdAt: input.createdAt,
        idFactory: input.idFactory,
        pairId,
        after: { front_item_id: fronts[0].item_id, back_item_id: backs[0].item_id },
      }));
      continue;
    }

    needsReviewCount += 1;
    group.forEach((item) => setPairStatus(item.item_id, unknowns.length > 0 || group.length > 1 ? 'ambiguous' : 'unpaired'));

    const frontItemId = fronts.length === 1 ? fronts[0].item_id : null;
    const backItemId = backs.length === 1 ? backs[0].item_id : null;
    pairs.push({
      pair_id: pairId,
      batch_id: input.batchId,
      front_item_id: frontItemId,
      back_item_id: backItemId,
      audit_session_ids: [],
      pair_group_key: pairGroupKey,
      status: 'needs_review',
      created_at: input.createdAt,
      updated_at: input.createdAt,
      title: null,
      issue: null,
      gcd_issue_id: null,
      collection_item_id: null,
      premium_job_id: null,
      last_error: null,
    });
    events.push(eventRecord({
      batchId: input.batchId,
      eventType: frontItemId || backItemId ? 'pair_needs_review' : 'item_unpaired',
      createdAt: input.createdAt,
      idFactory: input.idFactory,
      pairId,
      after: {
        pair_group_key: pairGroupKey,
        front_count: fronts.length,
        back_count: backs.length,
        unknown_count: unknowns.length,
      },
    }));
  }

  return { items: nextItems, pairs, events, needsReviewCount };
}

function buildSingles(input: {
  batchId: string;
  items: CoverImportItemRecord[];
  createdAt: string;
  idFactory?: () => string;
}): {
  items: CoverImportItemRecord[];
  pairs: CoverImportPairRecord[];
  events: CoverImportEventRecord[];
  needsReviewCount: number;
} {
  const nextItems = input.items.map((item) => ({
    ...item,
    pair_status: 'single' as const,
    updated_at: input.createdAt,
  }));
  const pairs: CoverImportPairRecord[] = [];
  const events: CoverImportEventRecord[] = [];

  for (const item of nextItems) {
    const pairId = createId('cover_single', input.idFactory);
    pairs.push({
      pair_id: pairId,
      batch_id: input.batchId,
      single_item_id: item.item_id,
      front_item_id: item.side === 'front' ? item.item_id : null,
      back_item_id: item.side === 'back' ? item.item_id : null,
      audit_session_ids: [],
      pair_group_key: item.pair_group_key,
      status: 'single_ready',
      created_at: input.createdAt,
      updated_at: input.createdAt,
      title: null,
      issue: null,
      gcd_issue_id: null,
      collection_item_id: null,
      premium_job_id: null,
      last_error: null,
    });
    events.push(eventRecord({
      batchId: input.batchId,
      eventType: 'single_created',
      createdAt: input.createdAt,
      idFactory: input.idFactory,
      itemId: item.item_id,
      pairId,
      after: {
        single_item_id: item.item_id,
        side: item.side,
        relative_path: item.relative_path,
      },
    }));
  }

  return { items: nextItems, pairs, events, needsReviewCount: 0 };
}

export async function createCoverImportBatch(input: CreateCoverImportBatchInput): Promise<CoverImportBatchState> {
  const createdAt = input.now ?? new Date().toISOString();
  const batchId = input.batchId ?? createId('cover_batch', input.idFactory);
  const sourceType = input.sourceType ?? 'files';
  const importMode = input.importMode ?? 'pairs';
  const items: CoverImportItemRecord[] = [];
  const events: CoverImportEventRecord[] = [
    eventRecord({
      batchId,
      eventType: 'batch_created',
      createdAt,
      idFactory: input.idFactory,
      after: { source_type: sourceType, import_mode: importMode, file_count: input.files.length },
    }),
  ];

  let failedCount = 0;
  for (const fileInput of input.files) {
    if (!isImportableCoverFile(fileInput)) {
      failedCount += 1;
      continue;
    }

    const relativePath = fileInput.relativePath || fileInput.name;
    const itemId = createId('cover_item', input.idFactory);
    const side: CoverImportDetectedSide = fileInput.side ?? inferCoverSide(relativePath);
    const blobRef = await storeCoverBlob({
      batchId,
      itemId,
      side,
      blob: fileInput.blob,
      originalFilename: fileInput.name,
      contentType: fileInput.blob.type || undefined,
      now: createdAt,
    });

    items.push({
      item_id: itemId,
      batch_id: batchId,
      side,
      original_filename: fileInput.name,
      relative_path: relativePath,
      blob_ref_id: blobRef.id,
      sha256: blobRef.sha256,
      size_bytes: blobRef.size_bytes,
      mime_type: blobRef.mime_type,
      pair_group_key: pairGroupKeyFor(relativePath),
      pair_status: 'unpaired',
      manifest_row_id: fileInput.manifestRowId ?? null,
      created_at: createdAt,
      updated_at: createdAt,
      quality_gate: fileInput.qualityGate,
    });
    events.push(eventRecord({
      batchId,
      eventType: 'item_imported',
      createdAt,
      idFactory: input.idFactory,
      itemId,
      after: { side, relative_path: relativePath, blob_ref_id: blobRef.id },
    }));
  }

  const paired = importMode === 'singles'
    ? buildSingles({ batchId, items, createdAt, idFactory: input.idFactory })
    : buildPairs({ batchId, items, createdAt, idFactory: input.idFactory });
  const qualityBlockedItemIds = new Set(
    paired.items
      .filter((item) =>
        item.quality_gate
        && qualityVerdict(item.quality_gate) === 'block'
        && item.quality_gate.allowed !== true,
      )
      .map((item) => item.item_id),
  );
  if (qualityBlockedItemIds.size > 0) {
    for (const pair of paired.pairs) {
      const referencedItemIds = [
        pair.single_item_id,
        pair.front_item_id,
        pair.back_item_id,
      ].filter((itemId): itemId is string => Boolean(itemId));
      const blockedItems = paired.items.filter(
        (item) =>
          referencedItemIds.includes(item.item_id)
          && qualityBlockedItemIds.has(item.item_id),
      );
      if (blockedItems.length === 0) continue;
      pair.status = 'needs_review';
      pair.last_error = `Re-shoot required: ${blockedItems
        .map((item) => item.original_filename)
        .join(', ')} failed the photo-quality gate.`;
      pair.updated_at = createdAt;
      for (const item of blockedItems) {
        item.pair_status = 'ambiguous';
      }
      paired.events.push(eventRecord({
        batchId,
        eventType: 'pair_needs_review',
        createdAt,
        idFactory: input.idFactory,
        pairId: pair.pair_id,
        after: {
          reason: 'upload_quality_blocked',
          blocked_item_ids: blockedItems.map((item) => item.item_id),
        },
      }));
    }
  }
  const readyPairCount = paired.pairs.filter((pair) => pair.status === 'ready').length;
  const readySingleCount = paired.pairs.filter((pair) => pair.status === 'single_ready').length;
  const needsReviewCount = paired.pairs.filter(
    (pair) => pair.status === 'needs_review',
  ).length;
  const status: CoverImportBatchRecord['status'] =
    failedCount > 0 && paired.items.length === 0
      ? 'failed'
      : needsReviewCount > 0
        ? 'needs_review'
        : 'ready';

  const batch: CoverImportBatchRecord = {
    batch_id: batchId,
    source_type: sourceType,
    import_mode: importMode,
    created_at: createdAt,
    updated_at: createdAt,
    status,
    imported_count: paired.items.length,
    paired_count: readyPairCount,
    single_count: readySingleCount,
    failed_count: failedCount,
    needs_review_count: needsReviewCount,
    rl_group_id: input.rlGroupId ?? null,
    rl_group_size: input.rlGroupSize ?? null,
    storage_bytes: paired.items.reduce((total, item) => total + item.size_bytes, 0),
    quality_pass_count: paired.items.filter(
      (item) => item.quality_gate && qualityVerdict(item.quality_gate) === 'pass',
    ).length,
    quality_warn_count: paired.items.filter(
      (item) => item.quality_gate && qualityVerdict(item.quality_gate) === 'warn',
    ).length,
    quality_block_count: paired.items.filter(
      (item) => item.quality_gate && qualityVerdict(item.quality_gate) === 'block',
    ).length,
  };

  const state: CoverImportBatchState = {
    batch,
    items: paired.items,
    pairs: paired.pairs,
    events: [...events, ...paired.events],
  };

  await saveCoverImportBatchState(state);
  return state;
}

export function fileToCoverImportInput(file: File): CoverImportFileInput {
  return {
    blob: file,
    name: file.name,
    relativePath: (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name,
  };
}
