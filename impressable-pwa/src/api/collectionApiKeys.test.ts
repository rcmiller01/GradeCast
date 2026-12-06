// Key issues (alpha plan M2.13): the node says which comics are keys and why; the web keeps it as sent.
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('./apiClient', () => ({ API_BASE_URL: 'http://node.test', getAuthHeaders: async () => ({ Authorization: 'Bearer t' }) }));

import { collectionApi } from './collectionApi';

const row = (id: string, extra: Record<string, unknown> = {}) => ({
    id, title: 'Amazing Fantasy', issue_number: '15', publisher: 'Marvel', gcd_issue_id: null, state: 'owned', notes: null,
    created_at: '2026-10-01T00:00:00Z', ...extra,
});
const KEYS = [{ kind: 'first_appearance', names: ['Spider-Man', 'May Parker', 'Flash Thompson'], more: 4, tier: 'major' }];

afterEach(() => vi.unstubAllGlobals());

describe('collectionApi: keys', () => {
    it('keeps the keys the node sent, and none when it sent none', async () => {
        vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
            items: [row('a', { keys: KEYS }), row('b', { keys: [] }), row('c')], total: 3, offset: 0, limit: 100,
        }))));
        const items = await collectionApi.list();
        expect(items.map(i => i.keys)).toEqual([KEYS, undefined, undefined]);
    });
});
