// Recently deleted is read a page at a time (alpha plan M2.4, gap G11). Before, the browser asked for
// the first 200 rows and showed nothing beyond them.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import 'fake-indexeddb/auto';
import { initDB } from '../db/db';
import { collectionApi } from '../api/collectionApi';
import { deleteCollectionItem, listRecentlyDeleted, saveCaptureCollectionCopy } from './collectionDB';
import type { CollectionItem } from '../types/collection';

vi.mock('../api/collectionApi', () => ({ collectionApi: {
    isOnline: vi.fn(async () => true), list: vi.fn(async () => []), get: vi.fn(), delete: vi.fn(), deleteMany: vi.fn(),
    listDeleted: vi.fn(), restoreDeleted: vi.fn(), purgeDeleted: vi.fn(), emptyDeleted: vi.fn(),
} }));

const base = { issue: 'Hulk #181', dateAdded: 1, notes: '', currentGrade: '8.5', potentialGrade: '9.0',
    images: [], defects: [], roi: { currentValue: 120 } } as unknown as CollectionItem;
const serverRow = (id: string, title = 'Thor') => ({ id, title, issue_number: '337', publisher: 'Marvel', year: 1983, grade: 9.4,
    fmv_value: 50, deleted_at: '2026-10-01T00:00:00Z', expires_at: '2026-10-31T00:00:00Z', days_left: 21 });

async function deletedBrowserCopy(owner: string, name: string, title: string) {
    await saveCaptureCollectionCopy(owner, name, { ...base, title });
    await deleteCollectionItem(`capture:${owner}:${name}`, owner);
    return `capture:${owner}:${name}`;
}

describe('Recently deleted, a page at a time', () => {
    beforeEach(async () => {
        vi.clearAllMocks();
        vi.mocked(collectionApi.listDeleted).mockResolvedValue({ items: [serverRow('srv-1')], count: 340, fmv_total: 17000 });
        await (await initDB()).clear('collection');
    });

    it('asks the server for the page, the order and the search it was given', async () => {
        const page = await listRecentlyDeleted('alice', { q: 'thor', sort: 'title', dir: 'desc', page: 3, size: 25 });
        expect(collectionApi.listDeleted).toHaveBeenCalledWith({ q: 'thor', sort: 'title', dir: 'desc', page: 3, size: 25 });
        expect(page.total).toBe(340);                // every deleted comic that matches, not the 25 on this page
        expect(page.fmvTotal).toBe(17000);
        expect(page.rows.map(row => row.id)).toEqual(['srv-1']);
    });

    it('asks for the first page of 50 when nothing is said', async () => {
        await listRecentlyDeleted('alice');
        expect(collectionApi.listDeleted).toHaveBeenCalledWith({ q: '', sort: 'expires', dir: 'asc', page: 1, size: 50 });
    });

    it('shows this browser\'s own deleted copies on the first page only, and counts them on every page', async () => {
        const local = await deletedBrowserCopy('alice', 'one', 'Capture one');
        const first = await listRecentlyDeleted('alice', { page: 1 });
        expect(first.rows.map(row => row.id)).toEqual([local, 'srv-1']);
        expect(first.total).toBe(341);
        expect(first.fmvTotal).toBe(17120);
        const second = await listRecentlyDeleted('alice', { page: 2 });
        expect(second.rows.map(row => row.id)).toEqual(['srv-1']);
        expect(second.total).toBe(341);
    });

    it('applies the search to this browser\'s copies as well', async () => {
        await deletedBrowserCopy('alice', 'one', 'Capture one');
        const found = await listRecentlyDeleted('alice', { q: 'thor' });
        expect(found.rows.map(row => row.id)).toEqual(['srv-1']);
        expect(found.total).toBe(340);
    });

    it('still lists this browser\'s copies when the server does not answer', async () => {
        const local = await deletedBrowserCopy('alice', 'one', 'Capture one');
        vi.mocked(collectionApi.listDeleted).mockRejectedValue(new Error('Failed to fetch'));
        const down = await listRecentlyDeleted('alice', { page: 1 });
        expect(down).toMatchObject({ serverReachable: false, serverError: 'Failed to fetch', total: 1 });
        expect(down.rows.map(row => row.id)).toEqual([local]);
    });
});
