// Edits made on the web reach the server, and one that does not is kept and shown (alpha plan M2.4, G6).
// Before: an edit was written to the browser's database, a failed save only logged a warning, and the
// next list fetch replaced the row, so the edit vanished.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import 'fake-indexeddb/auto';
import {
    clearCollection, discardCollectionEdit, getAllCollectionItems, loadCollectionItem, retryCollectionEdits,
    saveCollectionEdit,
} from './collectionDB';
import { initDB } from '../db/db';
import type { CollectionItem } from '../types/collection';

const api = vi.hoisted(() => {
    class CollectionEditRefused extends Error {
        code: string;
        constructor(code: string, message: string) { super(message); this.code = code; }
    }
    return {
        CollectionEditRefused,
        collectionApi: { isOnline: vi.fn(), list: vi.fn(), get: vi.fn(), edit: vi.fn() },
    };
});
vi.mock('../api/collectionApi', () => api);

const comic = (over: Partial<CollectionItem> = {}): CollectionItem => ({
    id: 'c1', issue: 'Hulk #181', title: 'Hulk', issueNumber: '181', currentGrade: '8.0', potentialGrade: '8.0',
    defects: [], pressabilityScore: 0, estimatedProfit: 0, recommendation: 'unknown', dateAdded: 1, lastAnalyzed: 1,
    images: [], notes: 'as bought',
    roi: { currentValue: 0, potentialValue: 0, estimatedProfit: 0, priceSource: 'none', recommendation: 'unknown', isStale: false },
    ...over,
} as CollectionItem);
const cached = async () => (await initDB()).get('collection', 'c1');

describe('edits to a comic', () => {
    beforeEach(async () => {
        vi.clearAllMocks();
        await clearCollection();
        api.collectionApi.isOnline.mockResolvedValue(true);
        api.collectionApi.list.mockResolvedValue([comic()]);
        api.collectionApi.get.mockResolvedValue(comic());
        await getAllCollectionItems('alice');          // the row is in the browser's cache, as after opening the list
    });

    it('sends only what changed, with an id for the change, and keeps what the server answered', async () => {
        api.collectionApi.edit.mockResolvedValue(comic({ purchasePrice: 40, notes: 'signed', location: 'Box 2' }));
        const result = await saveCollectionEdit('c1', { purchasePrice: 40, notes: 'signed', location: 'Box 2' }, 'alice');
        expect(result.saved).toBe(true);
        const [id, fields, opId, editedAt] = api.collectionApi.edit.mock.calls[0];
        expect(id).toBe('c1');
        expect(fields).toEqual({ purchase_price: 40, notes: 'signed', location: 'Box 2' });
        expect(opId).toMatch(/^web-/);
        expect(typeof editedAt).toBe('number');
        expect(await cached()).toMatchObject({ purchasePrice: 40, notes: 'signed', location: 'Box 2' });
        expect((await cached())?.pendingEdit).toBeUndefined();
    });

    it('keeps an edit the server did not get, and the next list fetch does not wipe it', async () => {
        api.collectionApi.edit.mockRejectedValue(new TypeError('Failed to fetch'));
        const result = await saveCollectionEdit('c1', { purchasePrice: 40 }, 'alice');
        expect(result).toMatchObject({ saved: false, refused: false });
        expect(result.error).toMatch(/could not be reached/i);

        const [row] = await getAllCollectionItems('alice');       // the server still has the old row
        expect(row.purchasePrice).toBe(40);                      // what the person typed is still shown
        expect(row.pendingEdit).toMatchObject({ fields: { purchase_price: 40 }, refused: false });
        expect((await loadCollectionItem('c1', 'alice'))?.purchasePrice).toBe(40);
    });

    it('sends a kept edit again with the same id, so the server applies it once', async () => {
        api.collectionApi.edit.mockRejectedValueOnce(new TypeError('Failed to fetch'));
        await saveCollectionEdit('c1', { notes: 'kept' }, 'alice');
        const firstId = api.collectionApi.edit.mock.calls[0][2];
        api.collectionApi.edit.mockResolvedValue(comic({ notes: 'kept' }));
        expect(await retryCollectionEdits('alice')).toEqual({ saved: 1, failed: 0 });
        expect(api.collectionApi.edit.mock.calls[1][2]).toBe(firstId);
        expect(api.collectionApi.edit.mock.calls[1][3]).toBe(api.collectionApi.edit.mock.calls[0][3]);   // when it was made, not when it was resent
        expect((await cached())?.pendingEdit).toBeUndefined();
        expect(await retryCollectionEdits('alice')).toEqual({ saved: 0, failed: 0 });                    // nothing left
    });

    it('adds a second edit to one still waiting, as one change', async () => {
        api.collectionApi.edit.mockRejectedValue(new TypeError('Failed to fetch'));
        await saveCollectionEdit('c1', { purchasePrice: 40 }, 'alice');
        await saveCollectionEdit('c1', { notes: 'and a note' }, 'alice');
        const waiting = (await cached())?.pendingEdit;
        expect(waiting?.fields).toEqual({ purchase_price: 40, notes: 'and a note' });
        expect(api.collectionApi.edit.mock.calls[1][1]).toEqual({ purchase_price: 40, notes: 'and a note' });
        expect(api.collectionApi.edit.mock.calls[1][2]).not.toBe(api.collectionApi.edit.mock.calls[0][2]);  // a different change
    });

    it('says when the server refused, and discarding shows the saved value again', async () => {
        api.collectionApi.edit.mockRejectedValue(new api.CollectionEditRefused('deleted', 'This comic is in Recently deleted. Restore it to change it.'));
        const result = await saveCollectionEdit('c1', { notes: 'too late' }, 'alice');
        expect(result).toMatchObject({ saved: false, refused: true, error: 'This comic is in Recently deleted. Restore it to change it.' });
        expect(await retryCollectionEdits('alice')).toEqual({ saved: 0, failed: 0 });      // a refused change is not sent again by itself
        expect(api.collectionApi.edit).toHaveBeenCalledTimes(1);

        const back = await discardCollectionEdit('c1', 'alice');
        expect(back?.notes).toBe('as bought');
        expect(back?.pendingEdit).toBeUndefined();
    });

    it('clears a price or a location with an empty value', async () => {
        api.collectionApi.edit.mockResolvedValue(comic());
        await saveCollectionEdit('c1', { purchasePrice: null, location: null, notes: '' }, 'alice');
        expect(api.collectionApi.edit.mock.calls[0][1]).toEqual({ purchase_price: null, location: null, notes: null });
    });

    it('will not change a comic that belongs to another account', async () => {
        const db = await initDB();
        await db.put('collection', comic({ id: 'capture:bob:s1', localCapture: { owner: 'bob', submissionId: 's1' } }));
        await expect(saveCollectionEdit('capture:bob:s1', { notes: 'mine now' }, 'alice')).rejects.toThrow(/another account/);
        expect(api.collectionApi.edit).not.toHaveBeenCalled();
    });

    it('opens a comic from the server when it can, with a waiting edit still on top', async () => {
        api.collectionApi.get.mockResolvedValue(comic({ notes: 'changed on the phone', location: 'Shelf' }));
        expect(await loadCollectionItem('c1', 'alice')).toMatchObject({ notes: 'changed on the phone', location: 'Shelf' });
        api.collectionApi.isOnline.mockResolvedValue(false);
        vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(Date.now() + 60_000);      // past the cached online check
        expect((await loadCollectionItem('c1', 'alice'))?.location).toBe('Shelf');           // offline: the last copy seen
        vi.useRealTimers();
    });
});
