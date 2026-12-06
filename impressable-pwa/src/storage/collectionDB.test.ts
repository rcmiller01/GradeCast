import { describe, it, expect, beforeEach, vi } from 'vitest';
import {
    addCollectionItem,
    getCollectionItem,
    updateCollectionItem,
    deleteCollectionItem,
    getAllCollectionItems,
    clearCollection
} from './collectionDB';
import type { CollectionItem } from '../types/collection';
import 'fake-indexeddb/auto';

const apiMock = vi.hoisted(() => ({
    isOnline: vi.fn().mockResolvedValue(false),
    delete: vi.fn(),
    listDeleted: vi.fn(),
    restoreDeleted: vi.fn(),
    purgeDeleted: vi.fn(),
    emptyDeleted: vi.fn(),
}));
vi.mock('../api/collectionApi', () => ({ collectionApi: apiMock }));

// Mock data
const mockItem: CollectionItem = {
    id: 'test-id-1',
    issue: 'Test Comic #1',
    currentGrade: '9.0',
    potentialGrade: '9.8',
    defects: [],
    pressabilityScore: 90,
    roi: {
        currentValue: 100,
        potentialValue: 200,
        estimatedProfit: 80,
        priceSource: 'static',
        recommendation: 'slab_candidate',
        isStale: false
    },
    estimatedProfit: 80,
    recommendation: 'slab_candidate',
    dateAdded: 1000,
    lastAnalyzed: 1000,
    images: ['data:image/png;base64,fake'],
    notes: 'Test note'
};

describe('collectionDB', () => {
    beforeEach(async () => {
        await clearCollection();
    });

    it('should add and get a collection item', async () => {
        await addCollectionItem(mockItem);
        const retrieved = await getCollectionItem(mockItem.id);
        expect(retrieved).toEqual(mockItem);
    });

    it('should update a collection item', async () => {
        await addCollectionItem(mockItem);
        const updatedItem = { ...mockItem, notes: 'Updated note' };
        await updateCollectionItem(updatedItem);
        const retrieved = await getCollectionItem(mockItem.id);
        expect(retrieved?.notes).toBe('Updated note');
    });

    it('should delete a collection item (server copy: needs the node, which keeps it for 30 days)', async () => {
        await addCollectionItem(mockItem);
        apiMock.isOnline.mockResolvedValue(true);
        apiMock.delete.mockResolvedValue({ deletedAt: 5, expiresAt: 5 + 30 * 86400000 });
        // The online check is cached for 30 s; jump past it.
        vi.useFakeTimers({ toFake: ['Date'] });
        vi.setSystemTime(Date.now() + 60_000);
        await deleteCollectionItem(mockItem.id);
        vi.useRealTimers();
        expect(apiMock.delete).toHaveBeenCalledWith(mockItem.id);
        expect(await getCollectionItem(mockItem.id)).toBeUndefined();
        apiMock.isOnline.mockResolvedValue(false);
    });

    it('should get all collection items sorted by dateAdded', async () => {
        const item1 = { ...mockItem, id: '1', dateAdded: 100 };
        const item2 = { ...mockItem, id: '2', dateAdded: 200 };

        await addCollectionItem(item2);
        await addCollectionItem(item1);

        const all = await getAllCollectionItems();
        expect(all).toHaveLength(2);
        // IndexedDB indexes are ascending by default
        expect(all[0].id).toBe('1');
        expect(all[1].id).toBe('2');
    });
});
