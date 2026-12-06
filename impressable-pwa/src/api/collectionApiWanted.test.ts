// The web's wantlist calls (alpha plan M2.5): GET /api/collection/?state=wishlist and POST /api/collection/wantlist.
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('./apiClient', () => ({ API_BASE_URL: 'http://node.test', getAuthHeaders: async () => ({ Authorization: 'Bearer t' }) }));

import { collectionApi } from './collectionApi';

const row = (extra: Record<string, unknown> = {}) => ({
    id: 'w1', title: 'The Amazing Spider-Man', issue_number: '300', publisher: 'Marvel', year: 1988, variant: 'Newsstand',
    gcd_issue_id: 44700, state: 'wishlist', notes: null, created_at: '2026-11-11T00:00:00Z', grade: null, ...extra,
});
const answer = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

afterEach(() => vi.unstubAllGlobals());

describe('collectionApi: the wantlist', () => {
    it('asks for the comics in the state wishlist', async () => {
        const fetchMock = vi.fn(async () => answer({ items: [row()], total: 1, offset: 0, limit: 1000 }));
        vi.stubGlobal('fetch', fetchMock);
        const [wanted] = await collectionApi.listWanted();
        expect((fetchMock.mock.calls[0] as unknown as [string])[0]).toBe('http://node.test/api/collection/?state=wishlist&limit=1000&offset=0');
        expect(wanted).toMatchObject({ id: 'w1', collectionState: 'wishlist', title: 'The Amazing Spider-Man', issueNumber: '300',
            publisher: 'Marvel', year: 1988, variant: 'Newsstand', gcdIssueId: '44700', issue: 'The Amazing Spider-Man #300' });
    });

    it('adds a wanted comic and says whether it was already on the list', async () => {
        const fetchMock = vi.fn(async () => answer({ item: row(), created: false }));
        vi.stubGlobal('fetch', fetchMock);
        const result = await collectionApi.addWanted({ title: 'The Amazing Spider-Man', issueNumber: '300', publisher: 'Marvel', year: 1988,
            variant: 'Newsstand', gcdIssueId: 44700 });
        const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
        expect(url).toBe('http://node.test/api/collection/wantlist');
        expect(init.method).toBe('POST');
        expect(JSON.parse(init.body as string)).toEqual({ title: 'The Amazing Spider-Man', issue_number: '300', publisher: 'Marvel',
            year: 1988, variant: 'Newsstand', gcd_issue_id: 44700 });
        expect(result.created).toBe(false);
        expect(result.item).toMatchObject({ id: 'w1', collectionState: 'wishlist' });
    });

    it('sends only what it was given, and fails with the server\'s reason', async () => {
        const fetchMock = vi.fn(async () => answer({ item: row({ issue_number: '', publisher: '' }), created: true }));
        vi.stubGlobal('fetch', fetchMock);
        await collectionApi.addWanted({ title: 'Typed By Hand' });
        expect(JSON.parse((fetchMock.mock.calls[0] as unknown as [string, RequestInit])[1].body as string)).toEqual({ title: 'Typed By Hand' });
        vi.stubGlobal('fetch', vi.fn(async () => answer({ detail: 'Not found' }, 404)));
        await expect(collectionApi.addWanted({ title: 'x' })).rejects.toThrow('Not found');
    });
});
