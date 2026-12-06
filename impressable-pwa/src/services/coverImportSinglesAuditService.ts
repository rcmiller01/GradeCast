import {
  type CoverImportBatchState,
  saveCoverImportBatchState,
} from '../db/coverImportDB';
import { loadCoverBlobAsObjectURL } from './coverBlobStore';
import type { AuditCase, AuditSourceModels, AuditView } from '../types/audit';
import type {
  CoverImportEventRecord,
  CoverImportItemRecord,
  CoverImportPairRecord,
} from '../types/coverImport';

export interface CoverImportSinglesAuditProjectionResult {
  cases: AuditCase[];
  importedSingleCount: number;
  importedSessionCount: number;
  skippedSingleCount: number;
  state: CoverImportBatchState;
}

const COVER_BLOB_URI_PREFIX = 'cover_blob:';

const singleSourceModels: AuditSourceModels = {
  detector: 'manual_single_import',
  dino: 'none',
  vlm: 'none',
  policy_version: 'single_side_audit_v1',
  pipeline: 'single_side_manual_audit',
};

function makeId(prefix: string, idFactory?: () => string): string {
  if (idFactory) return `${prefix}_${idFactory()}`;
  const uuid = typeof crypto !== 'undefined' && crypto.randomUUID
    ? crypto.randomUUID()
    : Math.random().toString(36).slice(2);
  return `${prefix}_${uuid}`;
}

function coverBlobUri(id: string): string {
  return `${COVER_BLOB_URI_PREFIX}${id}`;
}

function titleFromItem(item: CoverImportItemRecord, pair: CoverImportPairRecord): string {
  const explicit = pair.title?.trim();
  if (explicit) return explicit;

  const raw = item.pair_group_key || pair.pair_group_key || item.original_filename;
  return raw
    .replace(/(?:^|[-_\s])unknown[-_\s][a-f0-9]{8,}$/i, '')
    .replace(/[-_]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim() || 'Imported Single Cover';
}

function viewFromItem(item: CoverImportItemRecord): AuditView {
  return item.side === 'back' ? 'back_flat' : 'front_flat';
}

function eventRecord(input: {
  batchId: string;
  pairId: string;
  itemId: string;
  auditSessionId: string;
  createdAt: string;
  idFactory?: () => string;
}): CoverImportEventRecord {
  return {
    event_id: makeId('cover_import_event', input.idFactory),
    batch_id: input.batchId,
    pair_id: input.pairId,
    item_id: input.itemId,
    event_type: 'single_audit_case_created',
    before: null,
    after: { audit_session_id: input.auditSessionId },
    created_at: input.createdAt,
    sync_status: 'local',
  };
}

function caseFromSingle(input: {
  item: CoverImportItemRecord;
  pair: CoverImportPairRecord;
  index: number;
  batch: CoverImportBatchState['batch'];
  imageUrl: string;
  createdAt: string;
}): AuditCase {
  const { item, pair, index, batch, imageUrl, createdAt } = input;
  const view = viewFromItem(item);
  const sideLabel = item.side === 'unknown' ? 'side unknown' : `${item.side} cover`;
  return {
    id: `audit-single:${pair.pair_id}`,
    title: titleFromItem(item, pair),
    issue: pair.issue?.trim() || '-',
    view,
    imageUrl,
    referenceLabel: `Single-side source: ${sideLabel}`,
    pipelineVersion: singleSourceModels.policy_version,
    sourceModels: singleSourceModels,
    pageColor: 'unknown',
    createdAt,
    updatedAt: createdAt,
    collectionItemId: null,
    gcdIssueId: pair.gcd_issue_id ?? null,
    submittedCoverImageUri: coverBlobUri(item.blob_ref_id),
    cleanReferenceImageUri: null,
    rlGroupId: batch.batch_id,
    rlGroupIndex: index,
    rlGroupSize: batch.single_count ?? batch.imported_count,
    reviewerId: 'local-pwa-reviewer',
    proposals: [],
    auditLog: [],
  };
}

export async function projectCoverImportSinglesToAudit(
  state: CoverImportBatchState,
  existingCases: AuditCase[] = [],
  options: { now?: string; idFactory?: () => string } = {},
): Promise<CoverImportSinglesAuditProjectionResult> {
  const now = options.now ?? new Date().toISOString();
  const itemById = new Map(state.items.map((item) => [item.item_id, item]));
  const existingById = new Map(existingCases.map((auditCase) => [auditCase.id, auditCase]));
  const nextPairs: CoverImportPairRecord[] = [];
  const nextEvents: CoverImportEventRecord[] = [...state.events];
  let importedSingleCount = 0;
  let skippedSingleCount = 0;

  for (const [index, pair] of state.pairs.entries()) {
    if (pair.status !== 'single_ready') {
      skippedSingleCount += 1;
      nextPairs.push(pair);
      continue;
    }

    const itemId = pair.single_item_id ?? pair.front_item_id ?? pair.back_item_id;
    const item = itemId ? itemById.get(itemId) : undefined;
    if (!item) {
      skippedSingleCount += 1;
      nextPairs.push({
        ...pair,
        status: 'failed',
        last_error: 'Single audit item is missing from the local batch.',
        updated_at: now,
      });
      continue;
    }

    const auditSessionId = `audit-single:${pair.pair_id}`;
    if (existingById.has(auditSessionId)) {
      skippedSingleCount += 1;
      nextPairs.push({
        ...pair,
        status: 'audit_ready',
        audit_session_ids: [auditSessionId],
        updated_at: now,
      });
      continue;
    }

    const imageUrl = await loadCoverBlobAsObjectURL(item.blob_ref_id);
    if (!imageUrl) {
      skippedSingleCount += 1;
      nextPairs.push({
        ...pair,
        status: 'failed',
        last_error: 'Single cover image bytes are missing from local storage.',
        updated_at: now,
      });
      continue;
    }

    const auditCase = caseFromSingle({
      item,
      pair,
      index,
      batch: state.batch,
      imageUrl,
      createdAt: now,
    });
    existingById.set(auditCase.id, auditCase);
    importedSingleCount += 1;
    nextPairs.push({
      ...pair,
      status: 'audit_ready',
      audit_session_ids: [auditCase.id],
      last_error: null,
      updated_at: now,
    });
    nextEvents.push(eventRecord({
      batchId: state.batch.batch_id,
      pairId: pair.pair_id,
      itemId: item.item_id,
      auditSessionId: auditCase.id,
      createdAt: now,
      idFactory: options.idFactory,
    }));
  }

  const nextState: CoverImportBatchState = {
    batch: {
      ...state.batch,
      status: importedSingleCount > 0 ? 'processing' : state.batch.status,
      updated_at: now,
    },
    items: state.items,
    pairs: nextPairs,
    events: nextEvents,
  };
  await saveCoverImportBatchState(nextState);

  const cases = Array.from(existingById.values()).sort((a, b) => a.createdAt.localeCompare(b.createdAt));
  return {
    cases,
    importedSingleCount,
    importedSessionCount: importedSingleCount,
    skippedSingleCount,
    state: nextState,
  };
}
