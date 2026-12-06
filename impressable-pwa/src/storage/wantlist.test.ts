// The wantlist is kept on the server for the account (alpha plan M2.5). Until now it lived in this
// browser's own database and showed nowhere else.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import 'fake-indexeddb/auto';
import { initDB } from '../db/db';
import { addToWantlist, listWantlist, type CatalogIssue } from './collectionWorkflowDB';
import { addWanted, gotWanted, listWanted, moveBrowserWantlistToAccount } from './wantlist';
import { getAllCollectionItems } from './collectionDB';
import type { CollectionItem } from '../types/collection';

const api = vi.hoisted(() => {
    class CollectionEditRefused extends Error {
        code: string;
        constructor(code: string, message: string) { super(message); this.code = code; }
    }
    return {
        CollectionEditRefused,
        collectionApi: { isOnline: vi.fn(), list: vi.fn(), get: vi.fn(), edit: vi.fn(), listWanted: vi.fn(), addWanted: vi.fn() },
    };
});
vi.mock('../api/collectionApi', () => api);

const wantedComic = (id: string, over: Partial<CollectionItem> = {}): CollectionItem => ({
    id, issue: `Wanted ${id} #1`, title: `Wanted ${id}`, issueNumber: '1', collectionState: 'wishlist',
    currentGrade: '', potentialGrade: '', defects: [], pressabilityScore: 0, estimatedProfit: 0, recommendation: 'unknown',
    dateAdded: 1, lastAnalyzed: 1, images: [], notes: '',
    roi: { currentValue: 0, potentialValue: 0, estimatedProfit: 0, priceSource: 'none', recommendation: 'unknown', isStale: false },
    ...over,
} as CollectionItem);
// "year" in a catalogue entry is the year the series began (1963); the issue came out in 1988.
const gcdIssue = (id: string, title: string): CatalogIssue =>
    ({ gcd_id: id, title, issue_number: '300', publisher: 'Marvel', year: 1963, publication_date: 'May 1988', variant: 'Newsstand', source: 'gcd' });

beforeEach(async () => {
    vi.clearAllMocks();
    await (await initDB()).clear('collection');
    api.collectionApi.isOnline.mockResolvedValue(true);
    api.collectionApi.list.mockResolvedValue([]);
});

describe('the wantlist on the server', () => {
    it('reads the account\'s wanted comics from the server', async () => {
        api.collectionApi.listWanted.mockResolvedValue([wantedComic('a'), wantedComic('b')]);
        const list = await listWanted('alice');
        expect(list.fresh).toBe(true);
        expect(list.rows.map(row => row.id)).toEqual(['a', 'b']);
    });

    it('shows the last copy it saw when the server does not answer, and says it is not fresh', async () => {
        api.collectionApi.listWanted.mockResolvedValueOnce([wantedComic('a')]);
        await listWanted('alice');
        api.collectionApi.listWanted.mockRejectedValue(new TypeError('Failed to fetch'));
        const list = await listWanted('alice');
        expect(list.fresh).toBe(false);
        expect(list.rows.map(row => row.id)).toEqual(['a']);
    });

    it('fails with the reason when the server does not answer and there is no copy', async () => {
        api.collectionApi.listWanted.mockRejectedValue(new Error('Sign in required before syncing collection data.'));
        await expect(listWanted('alice')).rejects.toThrow('Sign in required');
    });

    it('adds a wanted comic through the server and says whether it was already there', async () => {
        api.collectionApi.addWanted.mockResolvedValue({ item: wantedComic('new'), created: true });
        const comic = { title: 'The Amazing Spider-Man', issueNumber: '300', publisher: 'Marvel', year: 1988, gcdIssueId: 44700 };
        expect(await addWanted('alice', comic)).toMatchObject({ created: true, item: { id: 'new' } });
        expect(api.collectionApi.addWanted).toHaveBeenCalledWith(comic);
        await expect(addWanted('', comic)).rejects.toThrow(/Sign in/);
    });

    it('moves a comic into the collection with the ordinary saved edit', async () => {
        api.collectionApi.listWanted.mockResolvedValue([wantedComic('a')]);
        await listWanted('alice');
        api.collectionApi.edit.mockResolvedValue(wantedComic('a', { collectionState: 'owned' }));
        const result = await gotWanted('a', 'alice');
        expect(result.saved).toBe(true);
        expect(api.collectionApi.edit.mock.calls[0][0]).toBe('a');
        expect(api.collectionApi.edit.mock.calls[0][1]).toEqual({ state: 'owned' });
    });

    it('keeps "I have it" when the server did not get it: off the wantlist, in the collection as not saved', async () => {
        api.collectionApi.listWanted.mockResolvedValue([wantedComic('a'), wantedComic('b')]);
        await listWanted('alice');
        api.collectionApi.edit.mockRejectedValue(new TypeError('Failed to fetch'));
        const result = await gotWanted('a', 'alice');
        expect(result).toMatchObject({ saved: false, refused: false });

        expect((await listWanted('alice')).rows.map(row => row.id)).toEqual(['b']);        // the server still says wanted
        api.collectionApi.list.mockResolvedValue([wantedComic('a'), wantedComic('b')]);
        const all = await getAllCollectionItems('alice');
        const mine = all.find(row => row.id === 'a');
        expect(mine?.collectionState).toBe('owned');
        expect(mine?.pendingEdit?.fields).toEqual({ state: 'owned' });
    });
});

describe('a wantlist left in this browser by the earlier version', () => {
    it('is moved to the account, once, with the catalogue number as a number', async () => {
        const owner = crypto.randomUUID();
        await addToWantlist(owner, gcdIssue('44700', 'The Amazing Spider-Man'));
        await addToWantlist(owner, gcdIssue('501', 'Hulk'));
        await addToWantlist('someone-else', gcdIssue('9', 'Not Mine'));
        api.collectionApi.addWanted.mockImplementation(async comic => ({ item: wantedComic(String(comic.gcdIssueId)), created: true }));

        expect(await moveBrowserWantlistToAccount(owner)).toEqual({ moved: 2, left: 0 });
        expect(api.collectionApi.addWanted).toHaveBeenCalledWith({
            title: 'The Amazing Spider-Man', issueNumber: '300', publisher: 'Marvel', year: 1988, variant: 'Newsstand', gcdIssueId: 44700 });
        expect(await listWantlist(owner)).toEqual([]);                             // nothing left in the browser
        expect(await listWantlist('someone-else')).toHaveLength(1);                // another account's stays put
        expect(await moveBrowserWantlistToAccount(owner)).toEqual({ moved: 0, left: 0 });
        expect(api.collectionApi.addWanted).toHaveBeenCalledTimes(2);
    });

    it('keeps what the server did not take, for the next try', async () => {
        const owner = crypto.randomUUID();
        await addToWantlist(owner, gcdIssue('1', 'Saved'));
        await addToWantlist(owner, gcdIssue('2', 'Not Saved'));
        api.collectionApi.addWanted.mockImplementation(async comic => {
            if (comic.title === 'Not Saved') throw new TypeError('Failed to fetch');
            return { item: wantedComic('1'), created: true };
        });
        expect(await moveBrowserWantlistToAccount(owner)).toEqual({ moved: 1, left: 1 });
        expect((await listWantlist(owner)).map(row => row.issue.title)).toEqual(['Not Saved']);
    });
});
