import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

describe('durable capture work belongs to its original account', () => {
  beforeEach(() => { vi.resetModules(); vi.stubEnv('VITE_BETA_AUTH_STRICT', 'true'); });
  afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs(); });
  async function login(owner: string) {
    const session = await import('../auth/session');
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ access_token: `${owner}-token`,
      user: { sub: owner, email: `${owner}@example.test` } }))));
    await session.loginWithPassword(`${owner}@example.test`, 'synthetic');
    return session;
  }

  it('rejects an Alice photo draft while Bob is signed in, before any request', async () => {
    await login('bob');
    const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher);
    const { newUploadDraft, submitUploadDraft } = await import('./captureUploadService');
    const draft = { ...newUploadDraft('alice'), sameComic: true, photos: [{ id: 'photo', name: 'original.jpg',
      blob: new Blob(['synthetic']), sha256: 'a'.repeat(64), selectedAt: '2026-10-06', slot: 'front_flat',
      quality: { verdict: 'pass' as const, allowed: true, enforcement_mode: 'enforced', recommendations: [], issues: [] } }] };
    await expect(submitUploadDraft(draft, new AbortController().signal, vi.fn(), {
      name: draft.planName, version: 1, capture_api_enabled: true,
      slots: [{ id: 'front_flat', order: 0, required_for_capture: true, required_for_finalization: true }],
    })).rejects.toThrow('Account changed');
    expect(fetcher).not.toHaveBeenCalled();
  });

  it('rejects opening another account review, including offline cached fallback', async () => {
    await login('bob');
    const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher);
    const { CaptureReviewWriter } = await import('./captureQueueService');
    await expect(CaptureReviewWriter.open('alice', 'synthetic-submission')).rejects.toThrow('Account changed');
    expect(fetcher).not.toHaveBeenCalled();
  });

  it('retains an old writer outbox without sending after an account change', async () => {
    const session = await login('alice');
    const remote = { submission_id: 'synthetic-submission', job_id: 'job', version: 0,
      cases: [], selected_case_id: null, review_everything: false, state: 'in_review' };
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(remote))));
    const { CaptureReviewWriter } = await import('./captureQueueService');
    const writer = await CaptureReviewWriter.open('alice', remote.submission_id);
    await writer.stage({ ...writer.draft, review_everything: true });
    session.setAccessToken('bob-token');
    const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher);
    await expect(writer.flush()).rejects.toThrow('Account changed');
    expect(writer.hasPending).toBe(true);
    expect(fetcher).not.toHaveBeenCalled();
  });
});
