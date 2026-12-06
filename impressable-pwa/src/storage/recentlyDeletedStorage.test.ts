import { beforeEach, describe, expect, it, vi } from 'vitest';
import { initDB } from '../db/db';
import { collectionApi } from '../api/collectionApi';
import {
    deleteCollectionItem, deleteCollectionItems, emptyRecentlyDeleted, getAllCollectionItems, getCollectionItem, listRecentlyDeleted,
    purgeComics, recentlyDeletedCount, restoreComics, saveCaptureCollectionCopy, sweepExpiredLocalDeleted,
} from './collectionDB';
import type { CollectionItem } from '../types/collection';

vi.mock('../api/collectionApi', () => ({ collectionApi: {
    isOnline: vi.fn(async () => true), list: vi.fn(async () => []), add: vi.fn(), update: vi.fn(), get: vi.fn(),
    delete: vi.fn(), deleteMany: vi.fn(), listDeleted: vi.fn(), restoreDeleted: vi.fn(), purgeDeleted: vi.fn(), emptyDeleted: vi.fn(),
} }));

const DAY = 86_400_000;
const base = { issue: 'Hulk #181', dateAdded: 1, notes: '', currentGrade: '8.5', potentialGrade: '9.0',
    images: [], defects: [], roi: { currentValue: 120 } } as unknown as CollectionItem;

async function seedCapture(owner: string, name: string) {
    await saveCaptureCollectionCopy(owner, name, { ...base, title: `Capture ${name}` });
    return `capture:${owner}:${name}`;
}

describe('Recently deleted storage', () => {
    beforeEach(async () => {
        vi.clearAllMocks();
        vi.mocked(collectionApi.list).mockResolvedValue([]);
        vi.mocked(collectionApi.listDeleted).mockResolvedValue({ items: [], count: 0, fmv_total: 0 });
        await (await initDB()).clear('collection');
    });

    it('soft-deletes a browser-only copy: hidden from the collection, kept in IndexedDB for 30 days', async () => {
        const id = await seedCapture('alice', 'one');
        const before = Date.now();
        const result = await deleteCollectionItem(id, 'alice');
        expect(result.deletedAt).toBeGreaterThanOrEqual(before);
        expect(result.expiresAt - result.deletedAt).toBe(30 * DAY);
        expect(await getAllCollectionItems('alice')).toEqual([]);
        expect(await getCollectionItem(id, 'alice')).toBeUndefined();
        expect((await (await initDB()).get('collection', id))?.deletedAt).toBe(result.deletedAt);
        expect(collectionApi.delete).not.toHaveBeenCalled();
    });

    it('lists browser copies and server comics together, and survives the server being down', async () => {
        const id = await seedCapture('alice', 'one');
        await deleteCollectionItem(id, 'alice');
        vi.mocked(collectionApi.listDeleted).mockResolvedValueOnce({ count: 1, fmv_total: 50, items: [{
            id: 'srv-1', title: 'Thor', issue_number: '337', publisher: 'Marvel', year: 1983, grade: 9.4, fmv_value: 50,
            deleted_at: '2026-10-01T00:00:00Z', expires_at: '2026-10-31T00:00:00Z', days_left: 21 }] });
        const both = await listRecentlyDeleted('alice');
        expect(both.serverReachable).toBe(true);
        expect(both.rows.map(r => [r.id, r.source])).toEqual([[id, 'local'], ['srv-1', 'server']]);
        expect(both.rows[1]).toMatchObject({ title: 'Thor', issueNumber: '337', grade: 9.4, fmv: 50 });

        vi.mocked(collectionApi.listDeleted).mockRejectedValueOnce(new Error('Failed to fetch'));
        const down = await listRecentlyDeleted('alice');
        expect(down.serverReachable).toBe(false);
        expect(down.serverError).toBe('Failed to fetch');
        expect(down.rows.map(r => r.id)).toEqual([id]);
    });

    it('does not show another account\'s deleted copy', async () => {
        const mine = await seedCapture('alice', 'one');
        const theirs = await seedCapture('bob', 'one');
        await deleteCollectionItem(mine, 'alice');
        await deleteCollectionItem(theirs, 'bob');
        expect((await listRecentlyDeleted('alice')).rows.map(r => r.id)).toEqual([mine]);
        expect(await recentlyDeletedCount('bob')).toBe(1);
    });

    it('restores a browser copy with its data, and routes server ids to the node', async () => {
        const id = await seedCapture('alice', 'one');
        await deleteCollectionItem(id, 'alice');
        vi.mocked(collectionApi.restoreDeleted).mockResolvedValue({ 'srv-1': { restored: true, possibleDuplicate: true } });
        const results = await restoreComics([id, 'srv-1'], 'alice');
        expect(results[id]).toEqual({ restored: true, possibleDuplicate: false });
        expect(results['srv-1']).toEqual({ restored: true, possibleDuplicate: true });
        expect(collectionApi.restoreDeleted).toHaveBeenCalledWith(['srv-1']);
        const back = await getCollectionItem(id, 'alice');
        expect(back?.title).toBe('Capture one');
        expect(back?.deletedAt).toBeUndefined();
    });

    it('delete forever erases only comics already in Recently deleted', async () => {
        const live = await seedCapture('alice', 'live');
        const gone = await seedCapture('alice', 'gone');
        await deleteCollectionItem(gone, 'alice');
        vi.mocked(collectionApi.purgeDeleted).mockResolvedValue(0);
        expect(await purgeComics([live, gone], 'alice')).toBe(1);
        const db = await initDB();
        expect(await db.get('collection', live)).toBeDefined();
        expect(await db.get('collection', gone)).toBeUndefined();
    });

    it('empty clears this account\'s browser copies and asks the node to empty the rest', async () => {
        const a = await seedCapture('alice', 'a');
        const other = await seedCapture('bob', 'b');
        await deleteCollectionItem(a, 'alice');
        await deleteCollectionItem(other, 'bob');
        vi.mocked(collectionApi.emptyDeleted).mockResolvedValue(2);
        expect(await emptyRecentlyDeleted('alice')).toBe(3);
        const db = await initDB();
        expect(await db.get('collection', a)).toBeUndefined();
        expect(await db.get('collection', other)).toBeDefined();
    });

    it('sweeps browser copies at day 30 and not a second earlier', async () => {
        const db = await initDB();
        const old = await seedCapture('alice', 'old');
        const fresh = await seedCapture('alice', 'fresh');
        const t0 = 1_800_000_000_000;
        await db.put('collection', { ...(await db.get('collection', old))!, deletedAt: t0 });
        await db.put('collection', { ...(await db.get('collection', fresh))!, deletedAt: t0 + 1000 });
        expect(await sweepExpiredLocalDeleted(t0 + 30 * DAY)).toBe(1);
        expect(await db.get('collection', old)).toBeUndefined();
        expect(await db.get('collection', fresh)).toBeDefined();
    });

    it('server comics need the node: deleting offline fails and nothing is hidden', async () => {
        vi.mocked(collectionApi.isOnline).mockResolvedValue(false);
        vi.useFakeTimers({ toFake: ['Date'] });
        vi.setSystemTime(Date.now() + 120_000); // past the 30 s online-status cache
        await (await initDB()).put('collection', { ...base, id: 'srv-9' });
        await expect(deleteCollectionItem('srv-9')).rejects.toThrow('needs the grading node');
        expect(await getCollectionItem('srv-9')).toBeDefined();
        vi.useRealTimers();
        vi.mocked(collectionApi.isOnline).mockResolvedValue(true);
    });

    it('a server refresh keeps browser copies that are in Recently deleted', async () => {
        const db = await initDB();
        await db.put('collection', { ...base, id: 'premium:legacy', deletedAt: Date.now() });
        vi.useFakeTimers({ toFake: ['Date'] });
        vi.setSystemTime(Date.now() + 600_000); // past any cached offline status
        await getAllCollectionItems('alice');      // a fetch of the server's rows
        vi.useRealTimers();
        expect(await db.get('collection', 'premium:legacy')).toBeDefined();
    });
});

describe('bulk delete', () => {
    beforeEach(async () => {
        vi.clearAllMocks();
        vi.mocked(collectionApi.isOnline).mockResolvedValue(true);
        await (await initDB()).clear('collection');
    });

    it('soft-deletes browser copies and sends the rest to the node in one request', async () => {
        const local = await seedCapture('alice', 'one');
        await (await initDB()).put('collection', { ...base, id: 'srv-1' });
        await (await initDB()).put('collection', { ...base, id: 'srv-2' });
        vi.mocked(collectionApi.deleteMany).mockResolvedValue(['srv-1', 'srv-2']);
        vi.useFakeTimers({ toFake: ['Date'] });
        vi.setSystemTime(Date.now() + 900_000); // past the cached online status
        const result = await deleteCollectionItems([local, 'srv-1', 'srv-2'], 'alice');
        vi.useRealTimers();
        expect(collectionApi.deleteMany).toHaveBeenCalledTimes(1);
        expect(collectionApi.deleteMany).toHaveBeenCalledWith(['srv-1', 'srv-2']);
        expect(result.deleted.sort()).toEqual([local, 'srv-1', 'srv-2'].sort());
        expect(result.expiresAt - result.deletedAt).toBe(30 * DAY);
        expect((await (await initDB()).get('collection', local))?.deletedAt).toBe(result.deletedAt);
        expect(await (await initDB()).get('collection', 'srv-1')).toBeUndefined();
    });

    it('reports ids the node did not delete, and leaves their local copy alone', async () => {
        await (await initDB()).put('collection', { ...base, id: 'srv-1' });
        await (await initDB()).put('collection', { ...base, id: 'srv-2' });
        vi.mocked(collectionApi.deleteMany).mockResolvedValue(['srv-1']);
        vi.useFakeTimers({ toFake: ['Date'] });
        vi.setSystemTime(Date.now() + 1_800_000);
        const result = await deleteCollectionItems(['srv-1', 'srv-2']);
        vi.useRealTimers();
        expect(result.deleted).toEqual(['srv-1']);
        expect(result.skipped).toEqual(['srv-2']);
        expect(await (await initDB()).get('collection', 'srv-2')).toBeDefined();
    });

    it('skips another account\'s browser copy', async () => {
        const mine = await seedCapture('alice', 'one');
        const theirs = await seedCapture('bob', 'one');
        const result = await deleteCollectionItems([mine, theirs], 'alice');
        expect(result.deleted).toEqual([mine]);
        expect(result.skipped).toEqual([theirs]);
        expect((await (await initDB()).get('collection', theirs))?.deletedAt).toBeUndefined();
    });

    it('with the node offline, server comics block the whole delete and nothing is hidden', async () => {
        const local = await seedCapture('alice', 'one');
        await (await initDB()).put('collection', { ...base, id: 'srv-1' });
        vi.mocked(collectionApi.isOnline).mockResolvedValue(false);
        vi.useFakeTimers({ toFake: ['Date'] });
        vi.setSystemTime(Date.now() + 3_600_000);
        await expect(deleteCollectionItems([local, 'srv-1'], 'alice')).rejects.toThrow('needs the grading node');
        vi.useRealTimers();
        expect((await (await initDB()).get('collection', local))?.deletedAt).toBeUndefined();
    });
});
