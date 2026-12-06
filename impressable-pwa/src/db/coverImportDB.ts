import { initDB } from './db';
import type {
  CoverImportBatchRecord,
  CoverImportEventRecord,
  CoverImportItemRecord,
  CoverImportPairRecord,
} from '../types/coverImport';

export interface CoverImportBatchState {
  batch: CoverImportBatchRecord;
  items: CoverImportItemRecord[];
  pairs: CoverImportPairRecord[];
  events: CoverImportEventRecord[];
}

async function deleteBatchChildren(batchId: string, options: { preserveItems?: boolean } = {}): Promise<void> {
  const db = await initDB();
  const [items, pairs, events] = await Promise.all([
    db.getAllFromIndex('coverImportItems', 'by-batchId', batchId),
    db.getAllFromIndex('coverImportPairs', 'by-batchId', batchId),
    db.getAllFromIndex('coverImportEvents', 'by-batchId', batchId),
  ]);

  await Promise.all([
    ...(options.preserveItems ? [] : items.map((item) => db.delete('coverImportItems', item.item_id))),
    ...pairs.map((pair) => db.delete('coverImportPairs', pair.pair_id)),
    ...events.map((event) => db.delete('coverImportEvents', event.event_id)),
  ]);
}

export async function saveCoverImportBatchState(state: CoverImportBatchState): Promise<void> {
  const db = await initDB();
  await deleteBatchChildren(state.batch.batch_id);
  await db.put('coverImportBatches', state.batch);

  await Promise.all([
    ...state.items.map((item) => db.put('coverImportItems', item)),
    ...state.pairs.map((pair) => db.put('coverImportPairs', pair)),
    ...state.events.map((event) => db.put('coverImportEvents', event)),
  ]);
}

export async function getCoverImportBatchState(batchId: string): Promise<CoverImportBatchState | undefined> {
  const db = await initDB();
  const batch = await db.get('coverImportBatches', batchId);
  if (!batch) return undefined;

  const [items, pairs, events] = await Promise.all([
    db.getAllFromIndex('coverImportItems', 'by-batchId', batchId),
    db.getAllFromIndex('coverImportPairs', 'by-batchId', batchId),
    db.getAllFromIndex('coverImportEvents', 'by-batchId', batchId),
  ]);

  return {
    batch,
    items: items.sort((a, b) => a.created_at.localeCompare(b.created_at)),
    pairs: pairs.sort((a, b) => a.created_at.localeCompare(b.created_at)),
    events: events.sort((a, b) => a.created_at.localeCompare(b.created_at)),
  };
}

export async function listCoverImportBatches(): Promise<CoverImportBatchRecord[]> {
  const db = await initDB();
  const batches = await db.getAllFromIndex('coverImportBatches', 'by-createdAt');
  return batches.sort((a, b) => b.created_at.localeCompare(a.created_at));
}

export async function listCoverImportItems(): Promise<CoverImportItemRecord[]> {
  const db = await initDB();
  return db.getAll('coverImportItems');
}

export async function listCoverImportPairs(): Promise<CoverImportPairRecord[]> {
  const db = await initDB();
  return db.getAll('coverImportPairs');
}

export async function deleteCoverImportBatchState(
  batchId: string,
  options: { preserveItemsForSkipHistory?: boolean } = {},
): Promise<void> {
  const db = await initDB();
  await deleteBatchChildren(batchId, { preserveItems: options.preserveItemsForSkipHistory });
  await db.delete('coverImportBatches', batchId);
}

export async function clearCoverImportRunCache(
  options: { preserveItemsForSkipHistory?: boolean } = { preserveItemsForSkipHistory: true },
): Promise<void> {
  const db = await initDB();
  await db.clear('coverImportBatches');
  if (!options.preserveItemsForSkipHistory) {
    await db.clear('coverImportItems');
  }
  await db.clear('coverImportPairs');
  await db.clear('coverImportEvents');
}

export async function updateCoverImportPair(
  pairId: string,
  patch: Partial<CoverImportPairRecord>,
): Promise<void> {
  const db = await initDB();
  const existing = await db.get('coverImportPairs', pairId);
  if (!existing) return;
  await db.put('coverImportPairs', {
    ...existing,
    ...patch,
    updated_at: new Date().toISOString(),
  });
}

export async function getCoverImportPair(pairId: string): Promise<CoverImportPairRecord | undefined> {
  const db = await initDB();
  return db.get('coverImportPairs', pairId);
}

export async function markCoverImportPairsCompleteForAuditSessions(
  auditSessionIds: string[],
  collectionItemId: string,
): Promise<number> {
  const ids = new Set(auditSessionIds);
  if (ids.size === 0) return 0;

  const db = await initDB();
  const pairs = await db.getAll('coverImportPairs');
  const matchedPairs = pairs.filter((pair) =>
    pair.audit_session_ids.some((sessionId) => ids.has(sessionId)),
  );
  const updatedAt = new Date().toISOString();

  await Promise.all(matchedPairs.map((pair) =>
    db.put('coverImportPairs', {
      ...pair,
      collection_item_id: collectionItemId,
      status: 'complete',
      updated_at: updatedAt,
    }),
  ));

  return matchedPairs.length;
}
