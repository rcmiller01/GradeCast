import { afterEach, expect, it, vi } from 'vitest';
import { savePremiumJobToCollection } from './premiumJobsApi';

vi.mock('./apiClient', () => ({
    API_BASE_URL: 'https://capture.example.test',
    getAuthHeaders: async () => ({ Authorization: 'Bearer test-token' }),
}));

afterEach(() => vi.unstubAllGlobals());

it('saves through the mounted premium router with owner authentication', async () => {
    const saved = { collection_item_id: 'item-1', user_id: 'owner-1' };
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify(saved)));
    vi.stubGlobal('fetch', fetch);

    await expect(savePremiumJobToCollection('job-1')).resolves.toEqual(saved);
    expect(fetch).toHaveBeenCalledWith(
        'https://capture.example.test/premium/jobs/job-1/collection',
        { method: 'POST', headers: { Authorization: 'Bearer test-token' } },
    );
});
