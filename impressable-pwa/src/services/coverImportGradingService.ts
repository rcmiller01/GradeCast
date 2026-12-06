import {
  type CoverImportBatchState,
  saveCoverImportBatchState,
} from '../db/coverImportDB';
import { savePremiumJob } from '../db/premiumJobDB';
import { getCoverBlob } from './coverBlobStore';
import type {
  CapturedSlot,
  PremiumJobRecord,
  PremiumPipelineAction,
  PremiumSlot,
} from '../types/premiumJob';
import type {
  CoverImportEventRecord,
  CoverImportItemRecord,
  CoverImportPairRecord,
} from '../types/coverImport';
import { qualityVerdict } from '../types/uploadQuality';

export interface QueueCoverImportPairsOptions {
  now?: number;
  idFactory?: () => string;
  pipelineVersion?: string;
}

export interface QueueCoverImportPairsResult {
  queuedCount: number;
  skippedCount: number;
  failedCount: number;
  jobIds: string[];
  state: CoverImportBatchState;
}

function makeId(prefix: string, idFactory?: () => string): string {
  if (idFactory) return `${prefix}_${idFactory()}`;
  const uuid = typeof crypto !== 'undefined' && crypto.randomUUID
    ? crypto.randomUUID()
    : Math.random().toString(36).slice(2);
  return `${prefix}_${uuid}`;
}

function numericTime(value: string, fallback: number): number {
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function titleFromPair(pair: CoverImportPairRecord): string {
  const title = pair.title?.trim() || pair.pair_group_key.replace(/[-_]+/g, ' ').trim() || 'Imported Comic';
  return title.replace(/^(?:images|singles)\s+/i, '').trim() || title;
}

function slotFromItem(slot: PremiumSlot, item: CoverImportItemRecord, now: number): CapturedSlot {
  const qualityGate = item.quality_gate;
  const recordedQuality = qualityGate && qualityVerdict(qualityGate) === 'warn'
    ? {
      ...qualityGate,
      allowed: true,
      requires_acknowledgment: false,
      acknowledged: true,
      acknowledged_at: new Date(now).toISOString(),
      acknowledgment_source: 'retailer_batch_queue',
    }
    : qualityGate;
  return {
    slot,
    opfs_filename: item.blob_ref_id,
    storage_source: 'cover_blob',
    cover_blob_id: item.blob_ref_id,
    hash: item.sha256,
    captured_at: numericTime(item.created_at, now),
    uploaded: false,
    content_type: item.mime_type || 'image/jpeg',
    size_bytes: item.size_bytes,
    quality_gate: recordedQuality,
  };
}

function slotForSingleItem(item: CoverImportItemRecord): PremiumSlot {
  return item.side === 'back' ? 'back_cover' : 'front_cover';
}

function eventRecord(input: {
  batchId: string;
  pairId: string;
  jobId: string;
  action: PremiumPipelineAction;
  createdAt: string;
  idFactory?: () => string;
}): CoverImportEventRecord {
  return {
    event_id: makeId('cover_import_event', input.idFactory),
    batch_id: input.batchId,
    pair_id: input.pairId,
    item_id: null,
    event_type: input.action === 'auditing' ? 'audit_job_created' : 'grading_job_created',
    before: null,
    after: { premium_job_id: input.jobId, pipeline_action: input.action },
    created_at: input.createdAt,
    sync_status: 'local',
  };
}

export async function queueReadyCoverImportPairsForGrading(
  state: CoverImportBatchState,
  options: QueueCoverImportPairsOptions = {},
): Promise<QueueCoverImportPairsResult> {
  const now = options.now ?? Date.now();
  const nowIso = new Date(now).toISOString();
  const itemById = new Map(state.items.map((item) => [item.item_id, item]));
  const nextPairs: CoverImportPairRecord[] = [];
  const nextEvents: CoverImportEventRecord[] = [...state.events];
  const jobIds: string[] = [];
  let queuedCount = 0;
  let skippedCount = 0;
  let failedCount = 0;

  for (const pair of state.pairs) {
    if (pair.status !== 'ready' || pair.premium_job_id) {
      skippedCount += 1;
      nextPairs.push(pair);
      continue;
    }

    const front = pair.front_item_id ? itemById.get(pair.front_item_id) : undefined;
    const back = pair.back_item_id ? itemById.get(pair.back_item_id) : undefined;
    if (!front || !back) {
      failedCount += 1;
      nextPairs.push({
        ...pair,
        status: 'failed',
        last_error: 'Ready pair is missing a front or back item.',
        updated_at: nowIso,
      });
      continue;
    }

    const [frontBlob, backBlob] = await Promise.all([
      getCoverBlob(front.blob_ref_id),
      getCoverBlob(back.blob_ref_id),
    ]);
    if (!frontBlob || !backBlob) {
      failedCount += 1;
      nextPairs.push({
        ...pair,
        status: 'failed',
        last_error: 'Ready pair is missing local image bytes.',
        updated_at: nowIso,
      });
      continue;
    }

    const jobId = makeId('premium_bulk_job', options.idFactory);
    const comicTitle = titleFromPair(pair);
    const issueNumber = pair.issue?.trim() || '';
    const job: PremiumJobRecord = {
      job_id: jobId,
      created_at: now,
      updated_at: now,
      comic_title: comicTitle,
      issue_number: issueNumber,
      comic_catalog_id: pair.gcd_issue_id ? String(pair.gcd_issue_id) : undefined,
      comic_key: `${comicTitle}_#${issueNumber || 'unknown'}`,
      slots: {
        front_cover: slotFromItem('front_cover', front, now),
        back_cover: slotFromItem('back_cover', back, now),
      },
      source: 'cover_import',
      job_mode: 'premium_grade',
      pipeline_action: 'grading',
      cover_import_batch_id: state.batch.batch_id,
      cover_import_pair_id: pair.pair_id,
      local_inference_status: 'idle',
      finalization_status: 'SYNC_PENDING',
      finalization_attempts: 0,
      pipeline_version: options.pipelineVersion ?? 'grading_bulk_import_v1',
    };

    await savePremiumJob(job);
    jobIds.push(jobId);
    queuedCount += 1;
    nextPairs.push({
      ...pair,
      premium_job_id: jobId,
      status: 'queued',
      last_error: null,
      updated_at: nowIso,
    });
    nextEvents.push(eventRecord({
      batchId: state.batch.batch_id,
      pairId: pair.pair_id,
      jobId,
      action: 'grading',
      createdAt: nowIso,
      idFactory: options.idFactory,
    }));
  }

  const nextBatch = {
    ...state.batch,
    status: queuedCount > 0 ? 'processing' as const : state.batch.status,
    updated_at: nowIso,
  };
  const nextState: CoverImportBatchState = {
    batch: nextBatch,
    items: state.items,
    pairs: nextPairs,
    events: nextEvents,
  };

  await saveCoverImportBatchState(nextState);
  return {
    queuedCount,
    skippedCount,
    failedCount,
    jobIds,
    state: nextState,
  };
}

export async function queueReadyCoverImportSinglesForAudit(
  state: CoverImportBatchState,
  options: QueueCoverImportPairsOptions = {},
): Promise<QueueCoverImportPairsResult> {
  const now = options.now ?? Date.now();
  const nowIso = new Date(now).toISOString();
  const itemById = new Map(state.items.map((item) => [item.item_id, item]));
  const nextPairs: CoverImportPairRecord[] = [];
  const nextEvents: CoverImportEventRecord[] = [...state.events];
  const jobIds: string[] = [];
  let queuedCount = 0;
  let skippedCount = 0;
  let failedCount = 0;

  for (const pair of state.pairs) {
    if (pair.status !== 'single_ready' || pair.premium_job_id) {
      skippedCount += 1;
      nextPairs.push(pair);
      continue;
    }

    const singleItemId = pair.single_item_id ?? pair.front_item_id ?? pair.back_item_id;
    const item = singleItemId ? itemById.get(singleItemId) : undefined;
    if (!item) {
      failedCount += 1;
      nextPairs.push({
        ...pair,
        status: 'failed',
        last_error: 'Single-ready record is missing its cover item.',
        updated_at: nowIso,
      });
      continue;
    }

    const blob = await getCoverBlob(item.blob_ref_id);
    if (!blob) {
      failedCount += 1;
      nextPairs.push({
        ...pair,
        status: 'failed',
        last_error: 'Single-ready record is missing local image bytes.',
        updated_at: nowIso,
      });
      continue;
    }

    const jobId = makeId('premium_single_job', options.idFactory);
    const comicTitle = titleFromPair(pair);
    const issueNumber = pair.issue?.trim() || '';
    const slot = slotForSingleItem(item);
    const slots: Partial<Record<PremiumSlot, CapturedSlot>> = {};
    slots[slot] = slotFromItem(slot, item, now);

    const job: PremiumJobRecord = {
      job_id: jobId,
      created_at: now,
      updated_at: now,
      comic_title: comicTitle,
      issue_number: issueNumber,
      comic_catalog_id: pair.gcd_issue_id ? String(pair.gcd_issue_id) : undefined,
      comic_key: `${comicTitle}_#${issueNumber || 'unknown'}`,
      slots,
      source: 'cover_import',
      job_mode: 'audit_single',
      pipeline_action: 'auditing',
      cover_import_batch_id: state.batch.batch_id,
      cover_import_pair_id: pair.pair_id,
      local_inference_status: 'idle',
      finalization_status: 'SYNC_PENDING',
      finalization_attempts: 0,
      pipeline_version: options.pipelineVersion ?? 'audit_single_bulk_import_v1',
    };

    await savePremiumJob(job);
    jobIds.push(jobId);
    queuedCount += 1;
    nextPairs.push({
      ...pair,
      premium_job_id: jobId,
      status: 'queued',
      last_error: null,
      updated_at: nowIso,
    });
    nextEvents.push(eventRecord({
      batchId: state.batch.batch_id,
      pairId: pair.pair_id,
      jobId,
      action: 'auditing',
      createdAt: nowIso,
      idFactory: options.idFactory,
    }));
  }

  const nextBatch = {
    ...state.batch,
    status: queuedCount > 0 ? 'processing' as const : state.batch.status,
    updated_at: nowIso,
  };
  const nextState: CoverImportBatchState = {
    batch: nextBatch,
    items: state.items,
    pairs: nextPairs,
    events: nextEvents,
  };

  await saveCoverImportBatchState(nextState);
  return {
    queuedCount,
    skippedCount,
    failedCount,
    jobIds,
    state: nextState,
  };
}

export const queueReadyCoverImportSinglesForGrading = queueReadyCoverImportSinglesForAudit;
