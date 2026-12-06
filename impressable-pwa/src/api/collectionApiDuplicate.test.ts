import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('./apiClient', () => ({ API_BASE_URL: 'http://node.test', getAuthHeaders: async () => ({ Authorization: 'Bearer t' }) }));

import { collectionApi } from './collectionApi';

const row = (id: string, extra: Record<string, unknown> = {}) => ({
    id, title: 'Hulk', issue_number: '181', publisher: 'Marvel', gcd_issue_id: null, state: 'owned', notes: null,
    created_at: '2026-10-01T00:00:00Z', ...extra,
});

afterEach(() => vi.unstubAllGlobals());

describe('collectionApi: possible_duplicate', () => {
    it('maps the node flag onto the item, and leaves it unset when false or absent', async () => {
        vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
            items: [row('a', { possible_duplicate: true }), row('b', { possible_duplicate: false }), row('c')],
            total: 3, offset: 0, limit: 100,
        }))));
        const items = await collectionApi.list();
        expect(items.map(i => i.possibleDuplicate)).toEqual([true, undefined, undefined]);
    });

    it('maps it on a single item too', async () => {
        vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(row('a', { possible_duplicate: true })))));
        expect((await collectionApi.get('a'))?.possibleDuplicate).toBe(true);
    });
});
