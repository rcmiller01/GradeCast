import { openDB, DBSchema } from 'idb';
import { AnalysisRecord } from '../types/dbTypes';

import { BatchResult } from '../types/batch';
import { CollectionItem } from '../types/collection';
import { ListingDraft } from '../types/marketplace';
import type { PremiumJobRecord } from '../types/premiumJob';
import type { RecentComicSelection } from '../types/comicId';
import type {
  CoverBlobRecord,
  CoverImportBatchRecord,
  CoverImportEventRecord,
  CoverImportItemRecord,
  CoverImportPairRecord,
} from '../types/coverImport';
import type {
  AuditEvent,
  AuditProposalRecord,
  AuditSessionRecord,
  AuditSyncQueueEntry,
  AuditUndoStackRecord,
} from '../types/audit';
import type {
  PhysicalDefectInstance,
  PhysicalDefectLinkEventRecord,
  PhysicalDefectObservation,
  PhysicalDefectSyncQueueEntry,
} from '../types/physicalDefect';

interface GradeCastDB extends DBSchema {
  scans: {
    key: string;
    value: AnalysisRecord;
    indexes: { 'by-timestamp': number };
  };
  batch_state: {
    key: string;
    value: {
      id: string;
      results: BatchResult[];
      timestamp: number;
      ownerId?: string;
    };
  };
  collection: {
    key: string;
    value: CollectionItem;
    indexes: { 'by-dateAdded': number };
  };
  listingDrafts: {
    key: string;
    value: ListingDraft;
    indexes: { 'by-createdAt': number };
  };
  syncQueue: {
    key: string;
    value: {
      id: string;
      type: 'analyze' | 'save_collection';
      payload: unknown;
      timestamp: number;
      retryCount: number;
    };
    indexes: { 'by-timestamp': number };
  };
  /**
   * Premium job metadata cache.
   * TEMPORARY CACHE ONLY — not source of truth.
   * Images are stored in OPFS (captureBuffer.ts), not here.
   * Cloud (backend) is authoritative for job history.
   */
  premiumJobs: {
    key: string; // job_id
    value: PremiumJobRecord;
    indexes: { 'by-createdAt': number };
  };
  /**
   * Recent comic ID selections (catalog disambiguation).
   * Cache only — no images — max 50 entries (trimmed automatically).
   */
  recentComicSelections: {
    key: string; // id (UUID)
    value: RecentComicSelection;
    indexes: { 'by-selectedAt': number };
  };
  auditSessions: {
    key: string; // audit session id
    value: AuditSessionRecord;
    indexes: { 'by-updatedAt': string; 'by-syncState': string };
  };
  auditProposals: {
    key: string; // proposal id
    value: AuditProposalRecord;
    indexes: { 'by-sessionId': string; 'by-updatedAt': string };
  };
  auditEvents: {
    key: string; // event_id
    value: AuditEvent;
    indexes: {
      'by-sessionId': string;
      'by-createdAtClient': string;
      'by-clientEventId': string;
      'by-syncStatus': string;
    };
  };
  auditUndoStacks: {
    key: string; // undo step id
    value: AuditUndoStackRecord;
    indexes: { 'by-sessionId': string; 'by-createdAt': string };
  };
  auditSyncQueue: {
    key: string; // client_event_id
    value: AuditSyncQueueEntry;
    indexes: { 'by-createdAt': string; 'by-status': string; 'by-eventId': string };
  };
  physicalDefectInstances: {
    key: string;
    value: PhysicalDefectInstance;
    indexes: { 'by-physicalComicId': string; 'by-state': string; 'by-displayLabel': string };
  };
  physicalDefectObservations: {
    key: string;
    value: PhysicalDefectObservation;
    indexes: {
      'by-physicalComicId': string;
      'by-sessionProposal': string;
      'by-physicalDefectId': string;
      'by-membershipState': string;
    };
  };
  physicalDefectLinkEvents: {
    key: string;
    value: PhysicalDefectLinkEventRecord;
    indexes: {
      'by-physicalComicId': string;
      'by-clientEventId': string;
      'by-createdAtClient': string;
      'by-syncStatus': string;
    };
  };
  physicalDefectSyncQueue: {
    key: string;
    value: PhysicalDefectSyncQueueEntry;
    indexes: {
      'by-createdAt': string;
      'by-status': string;
      'by-eventId': string;
      'by-physicalComicId': string;
    };
  };
  coverBlobRefs: {
    key: string; // cover blob id
    value: CoverBlobRecord;
    indexes: {
      'by-batchId': string;
      'by-itemId': string;
      'by-status': string;
      'by-createdAt': string;
    };
  };
  coverImportBatches: {
    key: string; // batch_id
    value: CoverImportBatchRecord;
    indexes: { 'by-createdAt': string; 'by-status': string };
  };
  coverImportItems: {
    key: string; // item_id
    value: CoverImportItemRecord;
    indexes: {
      'by-batchId': string;
      'by-pairGroupKey': string;
      'by-pairStatus': string;
      'by-createdAt': string;
    };
  };
  coverImportPairs: {
    key: string; // pair_id
    value: CoverImportPairRecord;
    indexes: {
      'by-batchId': string;
      'by-status': string;
      'by-pairGroupKey': string;
      'by-createdAt': string;
    };
  };
  coverImportEvents: {
    key: string; // event_id
    value: CoverImportEventRecord;
    indexes: {
      'by-batchId': string;
      'by-createdAt': string;
      'by-syncStatus': string;
    };
  };
}

const DB_NAME = 'impressable-db';
const DB_VERSION = 10; // v10: add offline physical-defect identity graph and event queue

export const initDB = async () => {
  return openDB<GradeCastDB>(DB_NAME, DB_VERSION, {
    upgrade(db) {
      if (!db.objectStoreNames.contains('scans')) {
        const store = db.createObjectStore('scans', { keyPath: 'id' });
        store.createIndex('by-timestamp', 'timestamp');
      }
      if (!db.objectStoreNames.contains('batch_state')) {
        db.createObjectStore('batch_state', { keyPath: 'id' });
      }
      if (!db.objectStoreNames.contains('collection')) {
        const store = db.createObjectStore('collection', { keyPath: 'id' });
        store.createIndex('by-dateAdded', 'dateAdded');
      }
      if (!db.objectStoreNames.contains('listingDrafts')) {
        const store = db.createObjectStore('listingDrafts', { keyPath: 'id' });
        store.createIndex('by-createdAt', 'createdAt');
      }
      if (!db.objectStoreNames.contains('syncQueue')) {
        const store = db.createObjectStore('syncQueue', { keyPath: 'id' });
        store.createIndex('by-timestamp', 'timestamp');
      }
      if (!db.objectStoreNames.contains('premiumJobs')) {
        const store = db.createObjectStore('premiumJobs', { keyPath: 'job_id' });
        store.createIndex('by-createdAt', 'created_at');
      }
      if (!db.objectStoreNames.contains('recentComicSelections')) {
        const store = db.createObjectStore('recentComicSelections', { keyPath: 'id' });
        store.createIndex('by-selectedAt', 'selected_at');
      }
      if (!db.objectStoreNames.contains('auditSessions')) {
        const store = db.createObjectStore('auditSessions', { keyPath: 'id' });
        store.createIndex('by-updatedAt', 'updatedAt');
        store.createIndex('by-syncState', 'syncState');
      }
      if (!db.objectStoreNames.contains('auditProposals')) {
        const store = db.createObjectStore('auditProposals', { keyPath: 'id' });
        store.createIndex('by-sessionId', 'sessionId');
        store.createIndex('by-updatedAt', 'updatedAt');
      }
      if (!db.objectStoreNames.contains('auditEvents')) {
        const store = db.createObjectStore('auditEvents', { keyPath: 'event_id' });
        store.createIndex('by-sessionId', 'audit_session_id');
        store.createIndex('by-createdAtClient', 'created_at_client');
        store.createIndex('by-clientEventId', 'client_event_id');
        store.createIndex('by-syncStatus', 'sync_status');
      }
      if (!db.objectStoreNames.contains('auditUndoStacks')) {
        const store = db.createObjectStore('auditUndoStacks', { keyPath: 'id' });
        store.createIndex('by-sessionId', 'sessionId');
        store.createIndex('by-createdAt', 'createdAt');
      }
      if (!db.objectStoreNames.contains('auditSyncQueue')) {
        const store = db.createObjectStore('auditSyncQueue', { keyPath: 'id' });
        store.createIndex('by-createdAt', 'created_at');
        store.createIndex('by-status', 'status');
        store.createIndex('by-eventId', 'event_id');
      }
      if (!db.objectStoreNames.contains('physicalDefectInstances')) {
        const store = db.createObjectStore('physicalDefectInstances', { keyPath: 'physical_defect_id' });
        store.createIndex('by-physicalComicId', 'physical_comic_id');
        store.createIndex('by-state', 'state');
        store.createIndex('by-displayLabel', 'display_label');
      }
      if (!db.objectStoreNames.contains('physicalDefectObservations')) {
        const store = db.createObjectStore('physicalDefectObservations', { keyPath: 'observation_id' });
        store.createIndex('by-physicalComicId', 'physical_comic_id');
        store.createIndex('by-sessionProposal', 'session_proposal_key', { unique: true });
        store.createIndex('by-physicalDefectId', 'physical_defect_id');
        store.createIndex('by-membershipState', 'membership_state');
      }
      if (!db.objectStoreNames.contains('physicalDefectLinkEvents')) {
        const store = db.createObjectStore('physicalDefectLinkEvents', { keyPath: 'event_id' });
        store.createIndex('by-physicalComicId', 'physical_comic_id');
        store.createIndex('by-clientEventId', 'client_event_id', { unique: true });
        store.createIndex('by-createdAtClient', 'created_at_client');
        store.createIndex('by-syncStatus', 'sync_status');
      }
      if (!db.objectStoreNames.contains('physicalDefectSyncQueue')) {
        const store = db.createObjectStore('physicalDefectSyncQueue', { keyPath: 'id' });
        store.createIndex('by-createdAt', 'created_at');
        store.createIndex('by-status', 'status');
        store.createIndex('by-eventId', 'event_id', { unique: true });
        store.createIndex('by-physicalComicId', 'physical_comic_id');
      }
      if (!db.objectStoreNames.contains('coverBlobRefs')) {
        const store = db.createObjectStore('coverBlobRefs', { keyPath: 'id' });
        store.createIndex('by-batchId', 'batch_id');
        store.createIndex('by-itemId', 'item_id');
        store.createIndex('by-status', 'status');
        store.createIndex('by-createdAt', 'created_at');
      }
      if (!db.objectStoreNames.contains('coverImportBatches')) {
        const store = db.createObjectStore('coverImportBatches', { keyPath: 'batch_id' });
        store.createIndex('by-createdAt', 'created_at');
        store.createIndex('by-status', 'status');
      }
      if (!db.objectStoreNames.contains('coverImportItems')) {
        const store = db.createObjectStore('coverImportItems', { keyPath: 'item_id' });
        store.createIndex('by-batchId', 'batch_id');
        store.createIndex('by-pairGroupKey', 'pair_group_key');
        store.createIndex('by-pairStatus', 'pair_status');
        store.createIndex('by-createdAt', 'created_at');
      }
      if (!db.objectStoreNames.contains('coverImportPairs')) {
        const store = db.createObjectStore('coverImportPairs', { keyPath: 'pair_id' });
        store.createIndex('by-batchId', 'batch_id');
        store.createIndex('by-status', 'status');
        store.createIndex('by-pairGroupKey', 'pair_group_key');
        store.createIndex('by-createdAt', 'created_at');
      }
      if (!db.objectStoreNames.contains('coverImportEvents')) {
        const store = db.createObjectStore('coverImportEvents', { keyPath: 'event_id' });
        store.createIndex('by-batchId', 'batch_id');
        store.createIndex('by-createdAt', 'created_at');
        store.createIndex('by-syncStatus', 'sync_status');
      }
    },
  });
};

function requireHistoryOwner(owner?: string): string {
  if (!owner) throw new Error('Sign in before changing local history.');
  return owner;
}

export const saveScan = async (scan: AnalysisRecord, owner?: string) => {
  const ownerId = requireHistoryOwner(owner);
  const db = await initDB();
  const tx = db.transaction('scans', 'readwrite');
  const existing = await tx.store.get(scan.id);
  if (existing && existing.ownerId !== ownerId) {
    tx.abort();
    await tx.done.catch(() => undefined);
    throw new Error('This scan belongs to another account or has unknown ownership.');
  }
  await tx.store.put({ ...scan, ownerId });
  await tx.done;
};

export const getScans = async (owner?: string): Promise<AnalysisRecord[]> => {
  if (!owner) return [];
  const db = await initDB();
  return (await db.getAllFromIndex('scans', 'by-timestamp')).filter(scan => scan.ownerId === owner);
};

export const getScan = async (id: string, owner?: string): Promise<AnalysisRecord | undefined> => {
  if (!owner) return undefined;
  const scan = await (await initDB()).get('scans', id);
  return scan?.ownerId === owner ? scan : undefined;
};

export const deleteScan = async (id: string, owner?: string) => {
  const ownerId = requireHistoryOwner(owner);
  const tx = (await initDB()).transaction('scans', 'readwrite');
  const scan = await tx.store.get(id);
  if (scan && scan.ownerId !== ownerId) {
    tx.abort();
    await tx.done.catch(() => undefined);
    throw new Error('This scan belongs to another account or has unknown ownership.');
  }
  await tx.store.delete(id);
  await tx.done;
};

export const clearScans = async (owner?: string) => {
  const ownerId = requireHistoryOwner(owner);
  const tx = (await initDB()).transaction('scans', 'readwrite');
  let cursor = await tx.store.openCursor();
  while (cursor) {
    if (cursor.value.ownerId === ownerId) await cursor.delete();
    cursor = await cursor.continue();
  }
  await tx.done;
};

// Unknown legacy rows remain in storage, outside every account partition.
const batchKey = (id: string, owner: string) => JSON.stringify(['account-batch', owner, id]);
export const saveBatchState = async (id: string, results: BatchResult[], owner?: string) => {
  const ownerId = requireHistoryOwner(owner);
  await (await initDB()).put('batch_state', { id: batchKey(id, ownerId), ownerId, results, timestamp: Date.now() });
};
export const getBatchState = async (id: string, owner?: string) => {
  if (!owner) return undefined;
  return (await initDB()).get('batch_state', batchKey(id, owner));
};
export const getAllBatchStates = async (owner?: string) => {
  if (!owner) return [];
  return (await (await initDB()).getAll('batch_state')).filter(row => row.ownerId === owner);
};
export const clearBatchState = async (id: string, owner?: string) => {
  const ownerId = requireHistoryOwner(owner);
  await (await initDB()).delete('batch_state', batchKey(id, ownerId));
};
export const clearBatchStates = async (owner?: string) => {
  const ownerId = requireHistoryOwner(owner);
  const tx = (await initDB()).transaction('batch_state', 'readwrite');
  let cursor = await tx.store.openCursor();
  while (cursor) {
    if (cursor.value.ownerId === ownerId) await cursor.delete();
    cursor = await cursor.continue();
  }
  await tx.done;
};

// Scans and batch rows saved before history was partitioned have no owner and are hidden from
// every account. The signed-in user can claim them explicitly (History page); they are never
// assigned automatically, so on a shared browser the next account does not silently inherit them.
export const countUnownedHistory = async (): Promise<{ scans: number; batches: number }> => {
  const db = await initDB();
  const [scans, batches] = await Promise.all([db.getAll('scans'), db.getAll('batch_state')]);
  return { scans: scans.filter(s => !s.ownerId).length, batches: batches.filter(b => !b.ownerId).length };
};
export const claimUnownedHistory = async (owner?: string): Promise<{ scans: number; batches: number }> => {
  const ownerId = requireHistoryOwner(owner);
  const tx = (await initDB()).transaction(['scans', 'batch_state'], 'readwrite');
  const claimed = { scans: 0, batches: 0 };
  for (const scan of await tx.objectStore('scans').getAll()) {
    if (scan.ownerId) continue;
    await tx.objectStore('scans').put({ ...scan, ownerId });
    claimed.scans += 1;
  }
  const batches = tx.objectStore('batch_state');
  for (const row of await batches.getAll()) {
    if (row.ownerId) continue;
    const key = batchKey(row.id, ownerId);
    if (!(await batches.get(key))) {  // an account's own newer batch wins; the legacy row stays hidden
      await batches.put({ ...row, id: key, ownerId });
      await batches.delete(row.id);
      claimed.batches += 1;
    }
  }
  await tx.done;
  return claimed;
};

// Cache Management Functions

/**
 * Get estimated storage usage for IndexedDB
 * Returns size in bytes (approximate)
 */
export const getStorageUsage = async (): Promise<{
  scans: number;
  batchStates: number;
  collection: number;
  listingDrafts: number;
  premiumJobs: number;
  catalogCache: number;
  auditWorkspace: number;
  auditSyncQueue: number;
  physicalDefectGraph: number;
  physicalDefectSyncQueue: number;
  coverBlobRefs: number;
  coverBlobBytes: number;
  coverImport: number;
  total: number;
}> => {
  const db = await initDB();

  const scans = await db.getAll('scans');
  const batchStates = await db.getAll('batch_state');
  const collection = await db.getAll('collection');
  const listingDrafts = await db.getAll('listingDrafts');
  const premiumJobs = await db.getAll('premiumJobs');
  const recentComicSelections = await db.getAll('recentComicSelections');
  const auditSessions = await db.getAll('auditSessions');
  const auditProposals = await db.getAll('auditProposals');
  const auditEvents = await db.getAll('auditEvents');
  const auditUndoStacks = await db.getAll('auditUndoStacks');
  const auditSyncQueue = await db.getAll('auditSyncQueue');
  const physicalDefectInstances = await db.getAll('physicalDefectInstances');
  const physicalDefectObservations = await db.getAll('physicalDefectObservations');
  const physicalDefectLinkEvents = await db.getAll('physicalDefectLinkEvents');
  const physicalDefectSyncQueue = await db.getAll('physicalDefectSyncQueue');
  const coverBlobRefs = await db.getAll('coverBlobRefs');
  const coverImportBatches = await db.getAll('coverImportBatches');
  const coverImportItems = await db.getAll('coverImportItems');
  const coverImportPairs = await db.getAll('coverImportPairs');
  const coverImportEvents = await db.getAll('coverImportEvents');

  // Rough size estimation (JSON.stringify gives byte count approximation)
  const scansSize = JSON.stringify(scans).length;
  const batchStatesSize = JSON.stringify(batchStates).length;
  const collectionSize = JSON.stringify(collection).length;
  const listingDraftsSize = JSON.stringify(listingDrafts).length;
  const premiumJobsSize = JSON.stringify(premiumJobs).length;
  const catalogCacheSize = JSON.stringify(recentComicSelections).length;
  const auditWorkspaceSize = JSON.stringify([
    auditSessions,
    auditProposals,
    auditEvents,
    auditUndoStacks,
  ]).length;
  const auditSyncQueueSize = JSON.stringify(auditSyncQueue).length;
  const physicalDefectGraphSize = JSON.stringify([
    physicalDefectInstances,
    physicalDefectObservations,
    physicalDefectLinkEvents,
  ]).length;
  const physicalDefectSyncQueueSize = JSON.stringify(physicalDefectSyncQueue).length;
  const coverBlobRefsSize = JSON.stringify(coverBlobRefs).length;
  const coverBlobBytesSize = coverBlobRefs
    .filter((record) => record.status !== 'deleted')
    .reduce((total, record) => total + record.size_bytes, 0);
  const coverImportSize = JSON.stringify([
    coverImportBatches,
    coverImportItems,
    coverImportPairs,
    coverImportEvents,
  ]).length;

  return {
    scans: scansSize,
    batchStates: batchStatesSize,
    collection: collectionSize,
    listingDrafts: listingDraftsSize,
    premiumJobs: premiumJobsSize,
    catalogCache: catalogCacheSize,
    auditWorkspace: auditWorkspaceSize,
    auditSyncQueue: auditSyncQueueSize,
    physicalDefectGraph: physicalDefectGraphSize,
    physicalDefectSyncQueue: physicalDefectSyncQueueSize,
    coverBlobRefs: coverBlobRefsSize,
    coverBlobBytes: coverBlobBytesSize,
    coverImport: coverImportSize,
    total:
      scansSize +
      batchStatesSize +
      collectionSize +
      listingDraftsSize +
      premiumJobsSize +
      catalogCacheSize +
      auditWorkspaceSize +
      auditSyncQueueSize +
      physicalDefectGraphSize +
      physicalDefectSyncQueueSize +
      coverBlobRefsSize +
      coverBlobBytesSize +
      coverImportSize,
  };
};

/**
 * Get count of items in each store
 */
export const getStorageCounts = async (): Promise<{
  scans: number;
  batchStates: number;
  collection: number;
  listingDrafts: number;
  premiumJobs: number;
  catalogCache: number;
  auditSessions: number;
  auditProposals: number;
  auditEvents: number;
  auditSyncQueue: number;
  physicalDefectInstances: number;
  physicalDefectObservations: number;
  physicalDefectLinkEvents: number;
  physicalDefectSyncQueue: number;
  coverBlobRefs: number;
  coverImportBatches: number;
  coverImportItems: number;
  coverImportPairs: number;
  coverImportEvents: number;
}> => {
  const db = await initDB();

  const scansCount = await db.count('scans');
  const batchStatesCount = await db.count('batch_state');
  const collectionCount = await db.count('collection');
  const listingDraftsCount = await db.count('listingDrafts');
  const premiumJobsCount = await db.count('premiumJobs');
  const catalogCacheCount = await db.count('recentComicSelections');
  const auditSessionsCount = await db.count('auditSessions');
  const auditProposalsCount = await db.count('auditProposals');
  const auditEventsCount = await db.count('auditEvents');
  const auditSyncQueueCount = await db.count('auditSyncQueue');
  const physicalDefectInstancesCount = await db.count('physicalDefectInstances');
  const physicalDefectObservationsCount = await db.count('physicalDefectObservations');
  const physicalDefectLinkEventsCount = await db.count('physicalDefectLinkEvents');
  const physicalDefectSyncQueueCount = await db.count('physicalDefectSyncQueue');
  const coverBlobRefsCount = await db.count('coverBlobRefs');
  const coverImportBatchesCount = await db.count('coverImportBatches');
  const coverImportItemsCount = await db.count('coverImportItems');
  const coverImportPairsCount = await db.count('coverImportPairs');
  const coverImportEventsCount = await db.count('coverImportEvents');

  return {
    scans: scansCount,
    batchStates: batchStatesCount,
    collection: collectionCount,
    listingDrafts: listingDraftsCount,
    premiumJobs: premiumJobsCount,
    catalogCache: catalogCacheCount,
    auditSessions: auditSessionsCount,
    auditProposals: auditProposalsCount,
    auditEvents: auditEventsCount,
    auditSyncQueue: auditSyncQueueCount,
    physicalDefectInstances: physicalDefectInstancesCount,
    physicalDefectObservations: physicalDefectObservationsCount,
    physicalDefectLinkEvents: physicalDefectLinkEventsCount,
    physicalDefectSyncQueue: physicalDefectSyncQueueCount,
    coverBlobRefs: coverBlobRefsCount,
    coverImportBatches: coverImportBatchesCount,
    coverImportItems: coverImportItemsCount,
    coverImportPairs: coverImportPairsCount,
    coverImportEvents: coverImportEventsCount,
  };
};

/**
 * Clear all batch states
 */
export const clearAllBatchStates = async () => {
  const db = await initDB();
  await db.clear('batch_state');
};

/**
 * Clear all listing drafts
 */
export const clearAllListingDrafts = async () => {
  const db = await initDB();
  await db.clear('listingDrafts');
};

/**
 * Clear all data from all stores (nuclear option)
 */
export const clearAllData = async () => {
  const db = await initDB();
  await db.clear('scans');
  await db.clear('batch_state');
  await db.clear('collection');
  await db.clear('listingDrafts');
  await db.clear('syncQueue');
  await db.clear('premiumJobs');
  await db.clear('recentComicSelections');
  await db.clear('auditSessions');
  await db.clear('auditProposals');
  await db.clear('auditEvents');
  await db.clear('auditUndoStacks');
  await db.clear('auditSyncQueue');
  await db.clear('physicalDefectInstances');
  await db.clear('physicalDefectObservations');
  await db.clear('physicalDefectLinkEvents');
  await db.clear('physicalDefectSyncQueue');
  await db.clear('coverBlobRefs');
  await db.clear('coverImportBatches');
  await db.clear('coverImportItems');
  await db.clear('coverImportPairs');
  await db.clear('coverImportEvents');
};
