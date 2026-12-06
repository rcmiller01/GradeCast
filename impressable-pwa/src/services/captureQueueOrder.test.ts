// The queue listing read newest first, for History (alpha plan M2.6).
import { beforeEach, expect, it, vi } from 'vitest';
import { authFetchJson } from '../api/apiClient';
import { listCaptureQueue } from './captureQueueService';

vi.mock('../api/apiClient', () => ({ authFetchJson: vi.fn(async () => ({ items: [], counts: {}, next_cursor: null })), authFetch: vi.fn() }));
beforeEach(() => vi.clearAllMocks());

it('asks for the newest first only when told to, and keeps the cursor', async () => {
    await listCaptureQueue('all', 'cursor-1', 'newest');
    expect(authFetchJson).toHaveBeenLastCalledWith('/capture-submissions/audit-queue?state=all&limit=50&cursor=cursor-1&order=newest', { cache: 'no-store' });
    await listCaptureQueue('waiting');
    expect(authFetchJson).toHaveBeenLastCalledWith('/capture-submissions/audit-queue?state=waiting&limit=50', { cache: 'no-store' });
});
