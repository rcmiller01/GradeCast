import { beforeEach, describe, expect, it, vi } from 'vitest';
import { authFetchJson } from '../api/apiClient';
import { relaunchCurrentPhotos, type RetakePlan } from './captureRetakeService';

vi.mock('../api/apiClient', () => ({ authFetchJson: vi.fn() }));
const plan = {
  source_job_id: 'job', current_policy_version: 'current-policy', required_block_slots: [],
  warning_slots: ['front_angled'], issues: [{ slot: 'front_angled', verdict: 'warn', sha256: 'current-image-hash' }],
} as unknown as RetakePlan;

describe('saved-photo relaunch consent', () => {
  beforeEach(() => vi.mocked(authFetchJson).mockReset());
  it('refuses hard blocks and unaccepted warnings before making a request', () => {
    expect(() => relaunchCurrentPhotos({ ...plan, required_block_slots: ['back_flat'] }, true)).toThrow('Retake');
    expect(() => relaunchCurrentPhotos(plan, false)).toThrow('accept');
    expect(authFetchJson).not.toHaveBeenCalled();
  });
  it('binds explicit acceptance to the current image and policy', async () => {
    await relaunchCurrentPhotos(plan, true);
    const [url, request] = vi.mocked(authFetchJson).mock.calls[0];
    expect(url).toBe('/capture-submissions/jobs/job/retry');
    expect(JSON.parse(request!.body as string)).toEqual({
      recheck_current_quality: true,
      acknowledged_warnings: { front_angled: { sha256: 'current-image-hash', policy_version: 'current-policy' } },
    });
  });
});
