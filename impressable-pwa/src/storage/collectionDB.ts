/**
 * Collection Storage Layer
 * 
 * Hybrid storage: uses backend API (PostgreSQL) when online,
 * falls back to IndexedDB when offline. Keeps local cache for performance.
 */

import { initDB } from '../db/db';
import { CollectionEditRefused, collectionApi, type DeleteResult, type RestoreResult } from '../api/collectionApi';
import type { CollectionEditFields, CollectionItem, PendingCollectionEdit } from '../types/collection';
import { expiresAt, isLocalOnlyId, type DeletedComic } from '../utils/recentlyDeleted';

// Cache the online status to avoid frequent checks
let isOnlineCache: boolean | null = null;
let lastOnlineCheck = 0;
const ONLINE_CHECK_INTERVAL = 30000; // 30 seconds

function captureCopyId(owner: string, submissionId: string): string {
    if (!owner.trim() || !submissionId.trim()) throw new Error('A signed-in owner and capture are required');
    return `capture:${encodeURIComponent(owner)}:${encodeURIComponent(submissionId)}`;
}

export function isCaptureCollectionItem(item: CollectionItem): boolean {
    return Boolean(item.localCapture) || item.id.startsWith('capture:');
}

export function collectionItemVisibleTo(item: CollectionItem, owner?: string): boolean {
    if (item.premiumJob) return Boolean(owner) && item.premiumJob.owner === owner;
    if (item.id.startsWith('premium:')) return false; // unowned legacy auto-save copy
    if (!isCaptureCollectionItem(item)) return true;
    if (!owner) return false;
    if (item.localCapture) return item.localCapture.owner === owner;
    // Retain preview copies made before localCapture was added, without adopting
    // another account's records or sending them through legacy synchronization.
    return item.id.startsWith(`capture:${encodeURIComponent(owner)}:`);
}

/** Atomic, idempotent browser-only copy. Repeated saves preserve local edits. */
export async function saveCaptureCollectionCopy(owner: string, submissionId: string, item: CollectionItem): Promise<void> {
    const id = captureCopyId(owner, submissionId);
    const db = await initDB();
    const tx = db.transaction('collection', 'readwrite');
    if (!await tx.store.get(id)) {
        await tx.store.add({ ...item, id, localCapture: { owner, submissionId } });
    }
    await tx.done;
}

async function checkOnline(): Promise<boolean> {
    const now = Date.now();
    if (isOnlineCache !== null && now - lastOnlineCheck < ONLINE_CHECK_INTERVAL) {
        return isOnlineCache;
    }

    try {
        isOnlineCache = await collectionApi.isOnline();
        lastOnlineCheck = now;
        return isOnlineCache;
    } catch {
        isOnlineCache = false;
        lastOnlineCheck = now;
        return false;
    }
}

/**
 * Add item to collection.
 * Tries backend first, falls back to local IndexedDB.
 */
export async function addCollectionItem(item: CollectionItem): Promise<void> {
    if (isCaptureCollectionItem(item)) throw new Error('Use the account-scoped capture copy operation');
    // Always save to local DB for offline support
    const db = await initDB();
    await db.put('collection', item);

    // Try to sync to backend
    if (await checkOnline()) {
        try {
            await collectionApi.add(item);
        } catch (error) {
            console.warn('Failed to sync to backend, item saved locally:', error);
            // TODO: Add to sync queue for later retry
        }
    }
}

/**
 * Update collection item.
 * Tries backend first, falls back to local IndexedDB.
 */
export async function updateCollectionItem(item: CollectionItem, owner?: string): Promise<void> {
    if (!collectionItemVisibleTo(item, owner)) throw new Error('Capture copy belongs to another account');
    // Always save to local DB
    const db = await initDB();
    await db.put('collection', item);

    if (isCaptureCollectionItem(item)) return;

    // Try to sync to backend
    if (await checkOnline()) {
        try {
            await collectionApi.update(item);
        } catch (error) {
            console.warn('Failed to sync update to backend:', error);
        }
    }
}

function isLocalOnlyItem(item: CollectionItem | undefined, id: string): boolean {
    return isLocalOnlyId(id) || Boolean(item && (isCaptureCollectionItem(item) || item.localCapture));
}

// --- edits that reach the server (alpha plan M2.4, gap G6) -------------------------------------------
//
// An edit is written to the cached row first, with a record of it (``pendingEdit``), and then sent.
// When the server takes it the record goes. When it does not, the record stays: the list keeps
// showing what the person typed, says it is not saved, and can send it again with the same id, so the
// server applies it once. A list fetch never wipes a waiting edit.

/** What a person can change about their own comic. A missing key is left alone; null or '' clears. */
export interface CollectionEdit {
    purchasePrice?: number | null;
    notes?: string;
    location?: string | null;
    /** Owned, wanted or gone. "I have it now" on the wantlist sets owned. */
    state?: 'owned' | 'wishlist' | 'disposed';
}
export interface SaveEditResult {
    saved: boolean;
    item: CollectionItem;
    /** The server answered and said no; sending it again will not help. */
    refused?: boolean;
    error?: string;
}

const NOT_REACHED = 'The server could not be reached. Your change is kept on this device.';

function serverFields(edit: CollectionEdit): CollectionEditFields {
    const fields: CollectionEditFields = {};
    if ('purchasePrice' in edit) fields.purchase_price = edit.purchasePrice ?? null;
    if ('notes' in edit) fields.notes = edit.notes?.trim() ? edit.notes : null;
    if ('location' in edit) fields.location = edit.location?.trim() ? edit.location.trim() : null;
    if (edit.state) fields.state = edit.state;
    return fields;
}

function fieldsOf(item: CollectionItem, like: CollectionEditFields): CollectionEditFields {
    const fields: CollectionEditFields = {};
    if ('purchase_price' in like) fields.purchase_price = item.purchasePrice ?? null;
    if ('notes' in like) fields.notes = item.notes || null;
    if ('location' in like) fields.location = item.location ?? null;
    if ('state' in like && item.collectionState) fields.state = item.collectionState;
    return fields;
}

function withFields(item: CollectionItem, fields: CollectionEditFields): CollectionItem {
    const next = { ...item };
    if ('purchase_price' in fields) next.purchasePrice = fields.purchase_price ?? undefined;
    if ('notes' in fields) next.notes = fields.notes ?? '';
    if ('location' in fields) next.location = fields.location ?? undefined;
    if (fields.state) next.collectionState = fields.state;
    return next;
}

/** A row from the server with this browser's waiting edit, if there is one, still on top. */
export function withPending(serverItem: CollectionItem, pending?: PendingCollectionEdit): CollectionItem {
    return pending ? { ...withFields(serverItem, pending.fields), pendingEdit: pending } : serverItem;
}

async function sendPending(db: Awaited<ReturnType<typeof initDB>>, item: CollectionItem): Promise<SaveEditResult> {
    const pending = item.pendingEdit as PendingCollectionEdit;
    try {
        const saved = await collectionApi.edit(item.id, pending.fields, pending.opId, pending.editedAt);
        await db.put('collection', saved);
        return { saved: true, item: saved };
    } catch (error) {
        const refused = error instanceof CollectionEditRefused;
        const message = refused ? (error as Error).message : NOT_REACHED;
        const kept: CollectionItem = { ...item, pendingEdit: { ...pending, error: message, refused } };
        await db.put('collection', kept);
        return { saved: false, item: kept, refused, error: message };
    }
}

/** Save an edit. It is kept on this device first, so a closed tab or a dead connection does not lose it. */
export async function saveCollectionEdit(id: string, edit: CollectionEdit, owner?: string): Promise<SaveEditResult> {
    const db = await initDB();
    const item = await db.get('collection', id);
    if (!item) throw new Error('This comic is not on this device. Open your collection and try again.');
    if (!collectionItemVisibleTo(item, owner)) throw new Error('Capture copy belongs to another account');
    const fields = serverFields(edit);
    if (isLocalOnlyItem(item, id)) {            // a browser-only copy: there is no server row to change
        const local = withFields(item, fields);
        await db.put('collection', local);
        return { saved: true, item: local };
    }
    const earlier = item.pendingEdit;
    const merged = { ...(earlier?.fields ?? {}), ...fields };
    const waiting: CollectionItem = {
        ...withFields(item, fields),
        pendingEdit: {
            opId: `web-${crypto.randomUUID()}`,      // a changed edit is a new change
            editedAt: Date.now(),
            fields: merged,
            before: { ...fieldsOf(item, fields), ...(earlier?.before ?? {}) },
            error: '',
            refused: false,
        },
    };
    await db.put('collection', waiting);
    return sendPending(db, waiting);
}

/** Send one waiting edit again, with the id it had. */
export async function retryCollectionEdit(id: string, owner?: string): Promise<SaveEditResult> {
    const db = await initDB();
    const item = await db.get('collection', id);
    if (!item || !collectionItemVisibleTo(item, owner)) throw new Error('This comic is not on this device.');
    if (!item.pendingEdit) return { saved: true, item };
    return sendPending(db, item);
}

/** Send every waiting edit again. One the server refused is left for the person to look at. */
export async function retryCollectionEdits(owner?: string): Promise<{ saved: number; failed: number }> {
    const db = await initDB();
    let saved = 0;
    let failed = 0;
    for (const item of await db.getAll('collection')) {
        if (!item.pendingEdit || item.pendingEdit.refused || item.deletedAt || !collectionItemVisibleTo(item, owner)) continue;
        if ((await sendPending(db, item)).saved) saved++; else failed++;
    }
    return { saved, failed };
}

/** Drop a waiting edit and show what the fields held before it. Needs no connection. */
export async function discardCollectionEdit(id: string, owner?: string): Promise<CollectionItem | undefined> {
    const db = await initDB();
    const item = await db.get('collection', id);
    if (!item || !collectionItemVisibleTo(item, owner)) return undefined;
    if (!item.pendingEdit) return item;
    const { pendingEdit, ...rest } = item;
    const restored = withFields(rest as CollectionItem, pendingEdit.before);
    await db.put('collection', restored);
    return restored;
}

/**
 * One comic for its own page: from the server when it answers (so a change made on the phone shows),
 * else the last copy this browser saw. A waiting edit stays on top either way.
 */
export async function loadCollectionItem(id: string, owner?: string): Promise<CollectionItem | undefined> {
    const db = await initDB();
    const local = await db.get('collection', id);
    if (local && (!collectionItemVisibleTo(local, owner) || local.deletedAt)) return undefined;
    if (isLocalOnlyItem(local, id)) return local;
    if (await checkOnline()) {
        const fresh = await collectionApi.get(id);
        if (fresh) {
            const merged = withPending(fresh, local?.pendingEdit);
            await db.put('collection', merged);
            return merged;
        }
    }
    return local;
}

/**
 * Delete item from collection: it moves to Recently deleted for 30 days.
 *
 * Browser-only copies (capture:/premium:) are soft-deleted in IndexedDB. Everything else
 * lives on the grading node, so deleting needs it online; the server keeps the row.
 */
export async function deleteCollectionItem(id: string, owner?: string): Promise<DeleteResult> {
    const db = await initDB();
    const item = await db.get('collection', id);
    if (item && !collectionItemVisibleTo(item, owner)) throw new Error('Capture copy belongs to another account');

    if (isLocalOnlyItem(item, id)) {
        const deletedAt = Date.now();
        if (item) await db.put('collection', { ...item, deletedAt });
        return { deletedAt, expiresAt: expiresAt(deletedAt) };
    }

    if (!(await checkOnline())) throw new Error('Deleting needs the grading node. Reconnect and try again.');
    const result = await collectionApi.delete(id);
    await db.delete('collection', id); // the server copy is the one that can be restored
    return result;
}

export interface BulkDeleteResult {
    deleted: string[];
    /** Ids that were not deleted (another account's copy, or already gone). */
    skipped: string[];
    deletedAt: number;
    expiresAt: number;
}

/**
 * Delete several comics at once: browser-only copies are soft-deleted here, the rest on the node in one request.
 * Server comics need the node online; nothing is hidden locally if it is not.
 */
export async function deleteCollectionItems(ids: string[], owner?: string): Promise<BulkDeleteResult> {
    const db = await initDB();
    const localIds: string[] = [];
    const serverIds: string[] = [];
    const skipped: string[] = [];
    for (const id of ids) {
        const item = await db.get('collection', id);
        if (item && !collectionItemVisibleTo(item, owner)) { skipped.push(id); continue; }
        (isLocalOnlyItem(item, id) ? localIds : serverIds).push(id);
    }
    if (serverIds.length && !(await checkOnline())) {
        throw new Error('Deleting needs the grading node. Reconnect and try again.');
    }
    const deletedAt = Date.now();
    const deleted: string[] = [];
    for (const id of localIds) {
        const item = await db.get('collection', id);
        if (!item) { skipped.push(id); continue; }
        await db.put('collection', { ...item, deletedAt });
        deleted.push(id);
    }
    if (serverIds.length) {
        const done = new Set(await collectionApi.deleteMany(serverIds));
        for (const id of serverIds) {
            if (done.has(id)) { deleted.push(id); await db.delete('collection', id); } else skipped.push(id);
        }
    }
    return { deleted, skipped, deletedAt, expiresAt: expiresAt(deletedAt) };
}

function toDeletedComic(item: CollectionItem): DeletedComic {
    const grade = Number.parseFloat(item.currentGrade);
    return {
        id: item.id,
        source: 'local',
        title: item.title || item.issue,
        issueNumber: item.issueNumber,
        publisher: item.publisher,
        year: item.year,
        grade: Number.isFinite(grade) ? grade : null,
        fmv: item.roi?.currentValue ?? null,
        deletedAt: item.deletedAt ?? 0,
    };
}

/** Remove browser-only copies whose 30 days are up. Returns how many were removed. */
export async function sweepExpiredLocalDeleted(now: number = Date.now()): Promise<number> {
    const db = await initDB();
    const tx = db.transaction('collection', 'readwrite');
    let removed = 0;
    for (const item of await tx.store.getAll()) {
        if (item.deletedAt && expiresAt(item.deletedAt) <= now) {
            await tx.store.delete(item.id);
            removed++;
        }
    }
    await tx.done;
    return removed;
}

export type DeletedSort = 'expires' | 'deleted' | 'title' | 'fmv';
/** Which part of Recently deleted to read. The server pages, orders and searches its own rows. */
export interface DeletedQuery { q?: string; sort?: DeletedSort; dir?: 'asc' | 'desc'; page?: number; size?: number }
export const DELETED_PAGE_SIZE = 50;
export const DELETED_PAGE_SIZE_MAX = 200;

export interface RecentlyDeletedSnapshot {
    /** The rows of this page. This browser's own deleted copies are listed on the first page. */
    rows: DeletedComic[];
    /** Every deleted comic the search matches, on all pages. */
    total: number;
    fmvTotal: number;
    /** False when the grading node could not be reached; local rows are still listed. */
    serverReachable: boolean;
    serverError?: string;
}

/**
 * One page of Recently deleted: server comics (when reachable) plus this browser's own copies.
 * Until alpha M2.4 this asked once for the first 200 rows and showed nothing beyond them (G11).
 */
export async function listRecentlyDeleted(owner?: string, query: DeletedQuery = {}): Promise<RecentlyDeletedSnapshot> {
    const asked = { q: (query.q ?? '').trim(), sort: query.sort ?? 'expires', dir: query.dir ?? 'asc' as const,
        page: query.page ?? 1, size: query.size ?? DELETED_PAGE_SIZE };
    await sweepExpiredLocalDeleted();
    const db = await initDB();
    const needle = asked.q.toLowerCase();
    const local: DeletedComic[] = (await db.getAll('collection'))
        .filter(item => item.deletedAt && collectionItemVisibleTo(item, owner))
        .map(toDeletedComic)
        .filter(row => !needle || `${row.title} #${row.issueNumber ?? ''}`.toLowerCase().includes(needle));
    const rows: DeletedComic[] = asked.page === 1 ? [...local] : [];
    let total = local.length;
    let fmvTotal = local.reduce((sum, row) => sum + (row.fmv ?? 0), 0);

    let serverReachable = false;
    let serverError: string | undefined;
    try {
        const response = await collectionApi.listDeleted(asked);
        serverReachable = true;
        total += response.count;
        fmvTotal += response.fmv_total ?? 0;
        for (const item of response.items) {
            rows.push({
                id: item.id,
                source: 'server',
                title: item.title,
                issueNumber: item.issue_number ?? undefined,
                publisher: item.publisher ?? undefined,
                year: item.year ?? undefined,
                grade: item.grade,
                fmv: item.fmv_value,
                deletedAt: Date.parse(item.deleted_at),
            });
        }
    } catch (error) {
        serverError = error instanceof Error ? error.message : 'The grading node did not respond.';
    }
    return { rows, total, fmvTotal, serverReachable, serverError };
}

async function clearLocalDeleted(db: Awaited<ReturnType<typeof initDB>>, ids: string[], mode: 'restore' | 'purge') {
    const restored: string[] = [];
    for (const id of ids) {
        const item = await db.get('collection', id);
        if (!item?.deletedAt) continue;
        if (mode === 'purge') await db.delete('collection', id);
        else {
            const { deletedAt: _gone, ...rest } = item;
            void _gone;
            await db.put('collection', rest);
        }
        restored.push(id);
    }
    return restored;
}

/** Restore comics with all their data. Server comics need the grading node. */
export async function restoreComics(ids: string[], owner?: string): Promise<Record<string, RestoreResult>> {
    const db = await initDB();
    const results: Record<string, RestoreResult> = {};
    const localIds: string[] = [];
    const serverIds: string[] = [];
    for (const id of ids) {
        const item = await db.get('collection', id);
        if (item && !collectionItemVisibleTo(item, owner)) continue;
        (isLocalOnlyItem(item, id) ? localIds : serverIds).push(id);
    }
    for (const id of await clearLocalDeleted(db, localIds, 'restore')) results[id] = { restored: true, possibleDuplicate: false };
    if (serverIds.length) Object.assign(results, await collectionApi.restoreDeleted(serverIds));
    return results;
}

/** Delete forever. Returns how many comics were erased. */
export async function purgeComics(ids: string[], owner?: string): Promise<number> {
    const db = await initDB();
    const localIds: string[] = [];
    const serverIds: string[] = [];
    for (const id of ids) {
        const item = await db.get('collection', id);
        if (item && !collectionItemVisibleTo(item, owner)) continue;
        (isLocalOnlyItem(item, id) ? localIds : serverIds).push(id);
    }
    let count = (await clearLocalDeleted(db, localIds, 'purge')).length;
    if (serverIds.length) count += await collectionApi.purgeDeleted(serverIds);
    return count;
}

/** Empty Recently deleted (permanent). */
export async function emptyRecentlyDeleted(owner?: string): Promise<number> {
    const db = await initDB();
    const localIds = (await db.getAll('collection'))
        .filter(item => item.deletedAt && collectionItemVisibleTo(item, owner)).map(item => item.id);
    let count = (await clearLocalDeleted(db, localIds, 'purge')).length;
    count += await collectionApi.emptyDeleted();
    return count;
}

/** How many comics are in Recently deleted (for the sidebar count). Never throws. */
export async function recentlyDeletedCount(owner?: string): Promise<number> {
    try {
        const db = await initDB();
        let count = (await db.getAll('collection')).filter(item => item.deletedAt && collectionItemVisibleTo(item, owner)).length;
        try { count += (await collectionApi.listDeleted({ size: 1 })).count; } catch { /* offline: local count only */ }
        return count;
    } catch {
        return 0;
    }
}

/**
 * Get single collection item by ID.
 * Prefers local cache, fetches from backend if not found.
 */
export async function getCollectionItem(id: string, owner?: string): Promise<CollectionItem | undefined> {
    // Check local cache first
    const db = await initDB();
    const localItem = await db.get('collection', id);

    if (localItem) {
        if (localItem.deletedAt) return undefined; // in Recently deleted
        return collectionItemVisibleTo(localItem, owner) ? localItem : undefined;
    }

    if (id.startsWith('capture:')) return undefined;

    // Try backend if online
    if (await checkOnline()) {
        try {
            const backendItem = await collectionApi.get(id);
            if (backendItem) {
                // Cache locally
                await db.put('collection', backendItem);
                return backendItem;
            }
        } catch (error) {
            console.warn('Failed to fetch from backend:', error);
        }
    }

    return undefined;
}

/**
 * Get all collection items.
 * Uses backend when online, local cache when offline.
 */
export async function getAllCollectionItems(owner?: string): Promise<CollectionItem[]> {
    const db = await initDB();

    // Try backend first when online
    if (await checkOnline()) {
        try {
            const fromServer = await collectionApi.list(1000, 0);

            // Update the local cache with the server's rows. An edit that has not reached the server
            // stays on top of its row, so a list fetch never wipes what the person typed (G6).
            const waiting = new Map((await db.getAll('collection'))
                .filter(item => item.pendingEdit).map(item => [item.id, item.pendingEdit]));
            const backendItems = fromServer.map(item => withPending(item, waiting.get(item.id)));
            for (const item of backendItems) {
                await db.put('collection', item);
            }

            const serverCaptures = new Set(backendItems.map(item => item.captureSubmissionId).filter(Boolean));
            const captures = (await db.getAll('collection')).filter(item =>
                isCaptureCollectionItem(item) && collectionItemVisibleTo(item, owner) && !item.deletedAt
                && !serverCaptures.has(item.localCapture?.submissionId));
            return [...backendItems.filter(item => !isCaptureCollectionItem(item)), ...captures];
        } catch (error) {
            console.warn('Failed to fetch from backend, using local cache:', error);
        }
    }

    // Fallback to local IndexedDB
    return (await db.getAllFromIndex('collection', 'by-dateAdded'))
        .filter(item => collectionItemVisibleTo(item, owner) && !item.deletedAt);
}

/**
 * Clear all collection items.
 */
export async function clearCollection(): Promise<void> {
    const db = await initDB();
    await db.clear('collection');

    // Note: This only clears local cache
    // Backend collection is not affected
}
