import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { fetchPrice } from './pricing';

describe('fetchPrice', () => {
    const mockFetch = vi.fn();

    beforeEach(() => {
        global.fetch = mockFetch;
        vi.stubGlobal('fetch', mockFetch);
    });

    afterEach(() => {
        vi.restoreAllMocks();
    });

    it('returns null when backend returns enabled: false', async () => {
        mockFetch.mockResolvedValue({
            ok: true,
            json: async () => ({ enabled: false })
        });

        const result = await fetchPrice('issue-1', '9.8');
        expect(result).toBeNull();
    });

    it('returns PriceData when backend returns valid payload', async () => {
        const mockData = {
            issue: 'issue-1',
            grade: '9.8',
            currentPrice: 100,
            source: 'live',
            last_updated: 1234567890,
            stale: false,
            sources: { ebay: 100 }
        };

        mockFetch.mockResolvedValue({
            ok: true,
            json: async () => mockData
        });

        const result = await fetchPrice('issue-1', '9.8');
        expect(result).toEqual({
            issue: 'issue-1',
            grade: '9.8',
            currentPrice: 100,
            source: 'live',
            lastUpdated: 1234567890,
            stale: false,
            sources: { ebay: 100 }
        });
    });

    it('returns null when backend returns 502 with NO_LIVE_PRICE', async () => {
        mockFetch.mockResolvedValue({
            ok: false,
            status: 502,
            statusText: 'Bad Gateway',
            json: async () => ({ error: 'NO_LIVE_PRICE' })
        });

        const result = await fetchPrice('issue-1', '9.8');
        expect(result).toBeNull();
    });

    it('returns null on network error', async () => {
        mockFetch.mockRejectedValue(new Error('Network error'));

        const result = await fetchPrice('issue-1', '9.8');
        expect(result).toBeNull();
    });

    it('returns null on other API errors', async () => {
        mockFetch.mockResolvedValue({
            ok: false,
            status: 500,
            statusText: 'Internal Server Error',
            json: async () => ({})
        });

        const result = await fetchPrice('issue-1', '9.8');
        expect(result).toBeNull();
    });
});
