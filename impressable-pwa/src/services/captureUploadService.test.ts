vi.mock('../auth/session', () => ({ sessionGeneration: () => 0, assertSession: vi.fn() }));
import { File as NodeFile, Blob as NodeBlob } from 'node:buffer';
import { webcrypto } from 'node:crypto';
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { authFetchJson } from '../api/apiClient';
import { switchUploadDraft, loadUploadDraft, newUploadDraft, readUploadPlan, requiredUploadSlots, saveUploadDraft, selectUploadPhoto, submitUploadDraft, type UploadPlan } from './captureUploadService';
vi.mock('../api/apiClient', () => ({ authFetchJson: vi.fn() }));
class FormFields { values = new Map<string, unknown>(); append(name: string, value: unknown) { this.values.set(name, value); } get(name: string) { return this.values.get(name); } }
const testPlan: UploadPlan = { name: 'five_view_acquisition_v1', version: 1, capture_api_enabled: true, slots: [{ id: 'front_flat', order: 1, required_for_capture: true, required_for_finalization: true }, { id: 'back_flat', order: 2, required_for_capture: false, required_for_finalization: false }] };
const bytes = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 0, 0, 0xff, 0xd9]);
async function draftFor(owner: string) {
  const photo = await selectUploadPhoto(new NodeFile([bytes], 'old-photo.jpg', { type: 'image/jpeg', lastModified: 0 }) as unknown as File);
  return { ...newUploadDraft(owner), sameComic: true, photos: [{ ...photo, slot: 'front_flat', quality: { verdict: 'pass' as const, allowed: true, enforcement_mode: 'enforced', recommendations: [], issues: [] } }] };
}
describe('collector original-photo intake', () => {
  beforeEach(() => { vi.stubGlobal('Blob', NodeBlob); vi.stubGlobal('crypto', webcrypto); vi.stubGlobal('FormData', FormFields); vi.mocked(authFetchJson).mockReset(); });
  afterEach(() => vi.unstubAllGlobals());
  it('loads the exact served plan through the gateway catalog and retains required-view metadata', async () => {
    const served = { ...testPlan, capture_submission_required_slots: ['front_flat', 'back_flat'] };
    vi.mocked(authFetchJson).mockResolvedValue({ plans: [{ ...testPlan, name: 'another-plan' }, served] });
    expect(await readUploadPlan(testPlan.name)).toEqual(served);
    expect(authFetchJson).toHaveBeenCalledExactlyOnceWith('/grading-pipeline/slot-plans', { cache: 'no-store' });
    expect(requiredUploadSlots(served)).toEqual(['front_flat', 'back_flat']);
  });
  it.each(['missing', 'disabled', 'ambiguous'])('does not substitute a plan when the saved plan is %s', async kind => {
    const plans = kind === 'missing' ? [] : kind === 'disabled' ? [{ ...testPlan, capture_api_enabled: false }] : [testPlan, testPlan];
    vi.mocked(authFetchJson).mockResolvedValue({ plans });
    await expect(readUploadPlan(testPlan.name)).rejects.toThrow('not available');
    expect(authFetchJson).toHaveBeenCalledTimes(1);
  });
  it('keeps old JPEG bytes without EXIF and persists account-isolated selection and assignment', async () => {
    const draft = await draftFor('preservation'); await saveUploadDraft(draft);
    const restored = await loadUploadDraft('preservation');
    expect(new Uint8Array(await restored!.photos[0].blob.arrayBuffer())).toEqual(bytes);
    expect(restored!.photos[0].slot).toBe('front_flat');
    expect(restored!.photos[0].sha256).toHaveLength(64);
    expect(restored!.photos[0]).not.toHaveProperty('capturedAt');
    expect(await loadUploadDraft('another-account')).toBeUndefined();
  });
  it('rejects non-JPEG originals without converting them', async () => {
    await expect(selectUploadPhoto(new NodeFile(['png'], 'cover.png') as unknown as File)).rejects.toThrow('original JPEG');
  });
  it('obeys served required and optional views instead of assuming a fixed count', () => {
    const plan: UploadPlan = { name: 'plan', version: 1, capture_api_enabled: true, capture_submission_required_slots: ['front_flat'], slots: [{ id: 'front_flat', order: 1, required_for_capture: true, required_for_finalization: true }, { id: 'centerfold', order: 2, required_for_capture: false, required_for_finalization: false }] };
    expect(requiredUploadSlots(plan)).toEqual(['front_flat']);
  });
  it('sends exact originals with truthful selection source, verifies receipts and queues canonical assessment', async () => {
    const draft = await draftFor('upload'); const photo = draft.photos[0];
    vi.mocked(authFetchJson).mockResolvedValueOnce({ submission_id: 'sub', client_submission_id: draft.clientId, capture_plan: draft.planName, jobs: [] })
      .mockResolvedValueOnce({ submission_id: 'sub', client_asset_id: photo.id, slot: photo.slot, sha256: photo.sha256, byte_size: bytes.length })
      .mockResolvedValueOnce({ submission_id: 'sub', job_id: 'job' });
    const result = await submitUploadDraft(draft, new AbortController().signal, vi.fn(), testPlan);
    const calls = vi.mocked(authFetchJson).mock.calls;
    expect(JSON.parse(calls[0][1]!.body as string)).toMatchObject({ dataset_use_allowed: false, capture_plan: 'five_view_acquisition_v1' });
    const body = calls[1][1]!.body as unknown as FormFields;
    expect(new Uint8Array(await (body.get('file') as Blob).arrayBuffer())).toEqual(bytes);
    expect(body.get('captured_at')).toBeUndefined();
    expect(JSON.parse(body.get('metadata_json') as string)).toMatchObject({ capture_source: 'web_photo_library', selected_at: photo.selectedAt });
    expect(calls[2][0]).toBe('/capture-submissions/sub/complete'); expect(result.jobId).toBe('job');
  });
  it('rejects direct submission without owner confirmation or a complete served assignment', async () => {
    const draft = await draftFor('invalid');
    await expect(submitUploadDraft({ ...draft, sameComic: false }, new AbortController().signal, vi.fn(), testPlan)).rejects.toThrow('same-comic');
    await expect(submitUploadDraft({ ...draft, photos: [{ ...draft.photos[0], slot: '' }] }, new AbortController().signal, vi.fn(), testPlan)).rejects.toThrow('required view');
    expect(authFetchJson).not.toHaveBeenCalled();
  });
  it('does not complete when archived bytes differ', async () => {
    const draft = await draftFor('mismatch');
    vi.mocked(authFetchJson).mockResolvedValueOnce({ submission_id: 'sub', client_submission_id: draft.clientId, capture_plan: draft.planName, jobs: [] })
      .mockResolvedValueOnce({ submission_id: 'sub', client_asset_id: draft.photos[0].id, slot: 'front_flat', sha256: 'bad', byte_size: bytes.length });
    await expect(submitUploadDraft(draft, new AbortController().signal, vi.fn(), testPlan)).rejects.toThrow('receipt mismatch');
    expect(authFetchJson).toHaveBeenCalledTimes(2); expect((await loadUploadDraft('mismatch'))?.locked).toBe(true);
  });
  it('resumes after an interrupted second upload without uploading the verified first photo again', async () => {
    const draft = await draftFor('partial');
    const second = { ...draft.photos[0], id: 'second', name: 'back.jpg', slot: 'back_flat' };
    draft.photos.push(second);
    const server = { submission_id: 'sub', client_submission_id: draft.clientId, capture_plan: draft.planName, jobs: [] };
    const receipt = (index: number) => ({ submission_id: 'sub', client_asset_id: draft.photos[index].id, slot: draft.photos[index].slot, sha256: draft.photos[index].sha256, byte_size: bytes.length });
    vi.mocked(authFetchJson).mockResolvedValueOnce(server).mockResolvedValueOnce(receipt(0)).mockRejectedValueOnce(new Error('Offline'));
    await expect(submitUploadDraft(draft, new AbortController().signal, vi.fn(), testPlan)).rejects.toThrow('Offline');
    const saved = (await loadUploadDraft('partial'))!;
    expect(saved.photos[0].receipt).toBeDefined(); expect(saved.photos[1].receipt).toBeUndefined();
    vi.mocked(authFetchJson).mockReset();
    vi.mocked(authFetchJson).mockResolvedValueOnce(server).mockResolvedValueOnce(receipt(1)).mockResolvedValueOnce({ submission_id: 'sub', job_id: 'job' });
    expect((await submitUploadDraft(saved, new AbortController().signal, vi.fn(), testPlan)).jobId).toBe('job');
    expect(vi.mocked(authFetchJson).mock.calls.map(call => call[0])).toEqual(['/capture-submissions/sub', '/capture-submissions/sub/slots/back_flat', '/capture-submissions/sub/complete']);
  });
  it('retains IDs after cancellation and reconciles a lost completion response without duplicate upload', async () => {
    const draft = await draftFor('resume'); const controller = new AbortController(); controller.abort();
    await expect(submitUploadDraft(draft, controller.signal, vi.fn(), testPlan)).rejects.toThrow('paused');
    expect(authFetchJson).not.toHaveBeenCalled();
    const saved = (await loadUploadDraft('resume'))!;
    expect(saved.clientId).toBe(draft.clientId); expect(saved.photos[0].id).toBe(draft.photos[0].id);
    vi.mocked(authFetchJson).mockResolvedValueOnce({ submission_id: 'sub', client_submission_id: draft.clientId, capture_plan: draft.planName, jobs: [{ job_id: 'already-queued' }] });
    const result = await submitUploadDraft({ ...saved, submissionId: 'sub' }, new AbortController().signal, vi.fn(), testPlan);
    expect(result.jobId).toBe('already-queued'); expect(authFetchJson).toHaveBeenCalledTimes(1);
  });
  it('lets a refused selection be corrected only after the server confirms absence', async () => {
    const draft = await draftFor('refused');
    for (let retry = 0; retry < 2; retry += 1) {
      vi.mocked(authFetchJson).mockRejectedValueOnce(Object.assign(new Error('Refused'), { status: 422 }))
        .mockResolvedValueOnce({ client_submission_id: draft.clientId, submission_id: null });
      await expect(submitUploadDraft(draft, new AbortController().signal, vi.fn(), testPlan)).rejects.toThrow('Refused');
      expect(vi.mocked(authFetchJson).mock.calls.at(-1)?.[0]).toBe(`/capture-submissions?client_submission_id=${draft.clientId}`);
      const saved = (await loadUploadDraft(draft.owner))!;
      expect(saved).toMatchObject({ locked: false, refused: true, clientId: draft.clientId });
      expect(new Uint8Array(await saved.photos[0].blob.arrayBuffer())).toEqual(bytes);
    }
    const saved = (await loadUploadDraft(draft.owner))!;
    const blank = await switchUploadDraft(saved);
    expect(blank.photos).toHaveLength(0);
    expect(blank.clientId).not.toBe(draft.clientId);
    const restored = await switchUploadDraft((await loadUploadDraft(draft.owner))!);
    expect(restored.clientId).toBe(draft.clientId);
    expect(new Uint8Array(await restored.photos[0].blob.arrayBuffer())).toEqual(bytes);
  });
  it.each(['unreachable', 'wrong-id', 'exists', 'malformed'])('keeps drafts locked on %s reconciliation', async (kind) => {
    const draft = await draftFor(kind);
    const api = vi.mocked(authFetchJson);
    api.mockRejectedValueOnce(Object.assign(new Error('refused'), { status: 422 }));
    if (kind === 'unreachable') api.mockRejectedValueOnce(new Error('Offline'));
    else api.mockResolvedValueOnce({ client_submission_id: kind === 'wrong-id' ? 'different' : draft.clientId,
      submission_id: kind === 'exists' ? 'sub' : kind === 'malformed' ? undefined : null });
    await expect(submitUploadDraft(draft, new AbortController().signal, vi.fn(), testPlan)).rejects.toThrow();
    const saved = (await loadUploadDraft(kind))!;
    expect(saved.locked).toBe(true);
    expect(saved.submissionId).toBe(kind === 'exists' ? 'sub' : undefined);
    await expect(switchUploadDraft(saved)).rejects.toThrow();
  });
  it('reconciles a lost create reply using the same ID without a second create', async () => {
    const draft = await draftFor('lost-create');
    const api = vi.mocked(authFetchJson);
    api.mockRejectedValueOnce(new Error('connection reset'));
    await expect(submitUploadDraft(draft, new AbortController().signal, vi.fn(), testPlan)).rejects.toThrow();
    const saved = (await loadUploadDraft(draft.owner))!;
    expect(saved).toMatchObject({ locked: true, clientId: draft.clientId });
    api.mockResolvedValueOnce({ client_submission_id: saved.clientId, submission_id: 'sub' })
      .mockResolvedValueOnce({ client_submission_id: saved.clientId, submission_id: 'sub', capture_plan: saved.planName, jobs: [{ job_id: 'one' }] });
    const resumed = await submitUploadDraft(saved, new AbortController().signal, vi.fn(), testPlan);
    expect(resumed.jobId).toBe('one');
    expect(api.mock.calls.filter(([, config]) => config?.method === 'POST')).toHaveLength(1);
  });
});
