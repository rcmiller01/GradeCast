import { describe, it, expect, beforeEach } from 'vitest';
import {
    addListingDraft,
    updateListingDraft,
    deleteListingDraft,
    getListingDraft,
    getAllListingDrafts,
    clearListingDrafts
} from './listingDB';
import type { ListingDraft } from '../types/marketplace';

describe('listingDB', () => {
    const createTestDraft = (overrides?: Partial<ListingDraft>): ListingDraft => ({
        id: 'draft-123',
        itemId: 'item-456',
        platform: 'ebay',
        title: 'Amazing Spider-Man #300 - Grade 9.0',
        description: 'Test description',
        images: ['image1.jpg'],
        price: 500,
        currency: 'USD',
        format: 'auction',
        durationDays: 7,
        createdAt: Date.now(),
        lastUpdated: Date.now(),
        status: 'draft',
        rawMeta: {},
        ...overrides
    });

    beforeEach(async () => {
        // Clear all drafts before each test
        await clearListingDrafts();
    });

    describe('addListingDraft', () => {
        it('should add a listing draft', async () => {
            const draft = createTestDraft();

            await addListingDraft(draft);

            const retrieved = await getListingDraft(draft.id);
            expect(retrieved).toEqual(draft);
        });

        it('should handle multiple drafts', async () => {
            const draft1 = createTestDraft({ id: 'draft-1' });
            const draft2 = createTestDraft({ id: 'draft-2' });

            await addListingDraft(draft1);
            await addListingDraft(draft2);

            const all = await getAllListingDrafts();
            expect(all).toHaveLength(2);
        });
    });

    describe('getListingDraft', () => {
        it('should get a listing draft by ID', async () => {
            const draft = createTestDraft();
            await addListingDraft(draft);

            const retrieved = await getListingDraft(draft.id);

            expect(retrieved).toEqual(draft);
        });

        it('should return undefined for non-existent ID', async () => {
            const retrieved = await getListingDraft('non-existent');

            expect(retrieved).toBeUndefined();
        });
    });

    describe('updateListingDraft', () => {
        it('should update an existing draft', async () => {
            const draft = createTestDraft();
            await addListingDraft(draft);

            const updated = { ...draft, price: 999, status: 'ready' as const };
            await updateListingDraft(updated);

            const retrieved = await getListingDraft(draft.id);
            expect(retrieved?.price).toBe(999);
            expect(retrieved?.status).toBe('ready');
        });

        it('should create draft if it does not exist', async () => {
            const draft = createTestDraft();

            await updateListingDraft(draft);

            const retrieved = await getListingDraft(draft.id);
            expect(retrieved).toEqual(draft);
        });
    });

    describe('deleteListingDraft', () => {
        it('should delete a draft', async () => {
            const draft = createTestDraft();
            await addListingDraft(draft);

            await deleteListingDraft(draft.id);

            const retrieved = await getListingDraft(draft.id);
            expect(retrieved).toBeUndefined();
        });

        it('should not error when deleting non-existent draft', async () => {
            await expect(deleteListingDraft('non-existent')).resolves.not.toThrow();
        });
    });

    describe('getAllListingDrafts', () => {
        it('should return all drafts', async () => {
            const draft1 = createTestDraft({ id: 'draft-1' });
            const draft2 = createTestDraft({ id: 'draft-2' });
            const draft3 = createTestDraft({ id: 'draft-3' });

            await addListingDraft(draft1);
            await addListingDraft(draft2);
            await addListingDraft(draft3);

            const all = await getAllListingDrafts();

            expect(all).toHaveLength(3);
        });

        it('should return empty array when no drafts exist', async () => {
            const all = await getAllListingDrafts();

            expect(all).toEqual([]);
        });

        it('should return drafts sorted by creation time', async () => {
            const draft1 = createTestDraft({ id: 'draft-1', createdAt: 1000 });
            const draft2 = createTestDraft({ id: 'draft-2', createdAt: 2000 });
            const draft3 = createTestDraft({ id: 'draft-3', createdAt: 1500 });

            await addListingDraft(draft1);
            await addListingDraft(draft2);
            await addListingDraft(draft3);

            const all = await getAllListingDrafts();

            expect(all[0].id).toBe('draft-1');
            expect(all[1].id).toBe('draft-3');
            expect(all[2].id).toBe('draft-2');
        });
    });

    describe('clearListingDrafts', () => {
        it('should clear all drafts', async () => {
            const draft1 = createTestDraft({ id: 'draft-1' });
            const draft2 = createTestDraft({ id: 'draft-2' });

            await addListingDraft(draft1);
            await addListingDraft(draft2);

            await clearListingDrafts();

            const all = await getAllListingDrafts();
            expect(all).toEqual([]);
        });

        it('should not error when clearing empty store', async () => {
            await expect(clearListingDrafts()).resolves.not.toThrow();
        });
    });
});
