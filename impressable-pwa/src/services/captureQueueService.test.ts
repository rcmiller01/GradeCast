vi.mock('../auth/session', () => ({ sessionGeneration: () => 0, assertSession: vi.fn() }));
import { describe, expect, it, vi } from 'vitest';
import { CaptureReviewWriter, ReviewConflict, ReviewHttpError, ReviewTimeoutError, ReviewValidationError, getCaptureReviewDiagnostics, mergeQueueItems, portableDraft, queueLabels, sendReview, type CaptureQueueItem, type CaptureReview, type ReviewDraft, type ReviewMutation } from './captureQueueService';
import type { AuditCase } from '../types/audit';
import { authFetch, authFetchJson } from '../api/apiClient';

vi.mock('../api/apiClient', () => ({ authFetch: vi.fn(), authFetchJson: vi.fn() }));

it('labels a locked-in queue item', () => {
  expect(queueLabels.locked_in).toBe('Locked in');
});

const draft = (title = 'Comic A'): ReviewDraft => ({
  cases: [{ id: 'capture:1:front_flat', title, imageUrl: 'blob:local', submittedCoverImageUri: 'capture_asset:1:photo', proposals: [], auditLog: [] } as unknown as AuditCase],
  selected_case_id: 'capture:1:front_flat', review_everything: false, state: 'in_review',
});
const ack = (body: ReviewMutation): CaptureReview => ({ ...body, submission_id: '1', version: body.version + 1 });
const stored = () => ({ version: 0, job_id: 'job-1', draft: portableDraft(draft()), pending: null, dirty: false });

describe('capture audit queue outbox', () => {
  it('finishes once when restored draft fields have a different insertion order', async () => {
    const source = draft();
    const reordered = { state: source.state, review_everything: false, selected_case_id: source.selected_case_id, cases: source.cases };
    const send = vi.fn(async (_id: string, body: ReviewMutation) => {
      if (send.mock.calls.length > 1) throw new Error('Unexpected duplicate save');
      return ack(body);
    });
    const writer = new CaptureReviewWriter('owner:1', '1', { ...stored(), draft: reordered }, send, vi.fn(async () => {}));
    await writer.stage({ ...reordered, state: 'completed' });
    await writer.flush();
    expect(writer.completed).toBe(true);
    expect(send).toHaveBeenCalledTimes(1);
  });

  it('deduplicates queue rows by submission, not comic title', () => {
    const a = { submission_id: 'a', title: 'Same comic', state: 'processing' } as CaptureQueueItem;
    const b = { ...a, submission_id: 'b' };
    expect(mergeQueueItems([a, b], [{ ...a, state: 'ready' }])).toEqual([{ ...a, state: 'ready' }, b]);
  });

  it('never syncs a browser-local blob URL', () => {
    expect(portableDraft(draft()).cases[0].imageUrl).toBe('capture_asset:1:photo');
    expect(draft().cases[0].imageUrl).toBe('blob:local');
  });

  it('keeps the time spent and the editor used in a draft, and adds neither when they are absent', () => {
    const base = { cases: [], selected_case_id: null, review_everything: false, state: 'in_review' as const };
    expect(portableDraft({ ...base, active_seconds: 95, editor: 'guided' })).toEqual({ ...base, active_seconds: 95, editor: 'guided' });
    expect(Object.keys(portableDraft(base))).toEqual(['cases', 'selected_case_id', 'review_everything', 'state']);
  });

  it('is done after one save when the draft carries the time spent', async () => {
    // The sent draft was once compared field by field against a fixed list; a new field kept it "unsent" for ever.
    const send = vi.fn(async (_id: string, body: ReviewMutation) => { if (send.mock.calls.length > 3) throw new Error('saved again and again'); return ack(body); });
    const writer = new CaptureReviewWriter('owner:1', '1', stored(), send, vi.fn(async () => {}));
    await writer.stage({ ...draft(), selected_case_id: null, active_seconds: 42, editor: 'guided' });
    await writer.flush();
    expect(send).toHaveBeenCalledTimes(1);
    expect(writer.hasPending).toBe(false);
    expect(send.mock.calls[0][1]).toMatchObject({ active_seconds: 42, editor: 'guided' });
  });

  it('does not write a new version just for opening a saved review', async () => {
    const send = vi.fn(async (_id, body) => ack(body));
    const persist = vi.fn(async () => {});
    const writer = new CaptureReviewWriter('owner:1', '1', stored(), send, persist);
    await writer.stage(draft());
    await writer.flush();
    expect(send).not.toHaveBeenCalled();
    expect(persist).not.toHaveBeenCalled();
  });

  it('isolates durable drafts by signed-in account and restores pending work after reopen', async () => {
    vi.mocked(authFetchJson).mockResolvedValue({ ...draft(), submission_id: 'isolated', job_id: 'job-1', version: 0, state: 'ready' });
    const first = await CaptureReviewWriter.open('account-a', 'isolated');
    await first.stage({ ...first.draft, cases: first.draft.cases.map(c => ({ ...c, title: 'Private draft A' })) });
    const second = await CaptureReviewWriter.open('account-b', 'isolated');
    expect(second.draft.cases[0].title).toBe('Comic A');
    expect(second.hasPending).toBe(false);
    const reopened = await CaptureReviewWriter.open('account-a', 'isolated');
    expect(reopened.draft.cases[0].title).toBe('Private draft A');
    expect(reopened.hasPending).toBe(true);
  });

  it('saves local state before network and preserves edits arriving in flight', async () => {
    let release!: (result: CaptureReview) => void;
    const bodies: ReviewMutation[] = [];
    const send = vi.fn(async (_id: string, body: ReviewMutation) => {
      bodies.push(body);
      if (bodies.length === 1) return new Promise<CaptureReview>(resolve => { release = resolve; });
      return ack(body);
    });
    const persist = vi.fn(async () => {});
    const writer = new CaptureReviewWriter('owner:1', '1', stored(), send, persist);
    await writer.stage(draft('First decision'));
    const saving = writer.flush();
    await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(persist).toHaveBeenCalled();
    await writer.stage(draft('Newer decision'));
    release(ack(bodies[0]));
    await saving;
    expect(bodies.map(body => body.version)).toEqual([0, 1]);
    expect(bodies[1].cases[0].title).toBe('Newer decision');
    expect(writer.draft.cases[0].title).toBe('Newer decision');
    expect(writer.hasPending).toBe(false);
  });

  it('replays the exact mutation after a lost response, including after reload', async () => {
    let savedLocal = stored() as Parameters<typeof CaptureReviewWriter.prototype.stage>[0] | unknown;
    let submitted: ReviewMutation | undefined;
    const send = vi.fn(async (_id: string, body: ReviewMutation) => {
      if (!submitted) { submitted = body; throw new TypeError('Failed to fetch'); }
      expect(body).toEqual(submitted); return ack(body);
    });
    const persist = vi.fn(async (_key, value) => { savedLocal = structuredClone(value); });
    const writer = new CaptureReviewWriter('owner:1', '1', stored(), send, persist);
    await writer.stage({ ...draft(), state: 'completed' });
    await expect(writer.flush()).rejects.toThrow('Failed to fetch');
    expect(writer.completed).toBe(false);
    expect(writer.diagnostics).toMatchObject({ failure_count: 1, consecutive_failures: 1 });
    expect(writer.diagnostics.recent_failures[0]).toMatchObject({ category: 'network', http_status: null, retry_count: 1 });
    const resumed = new CaptureReviewWriter('owner:1', '1', savedLocal as ReturnType<typeof stored>, send, persist);
    await resumed.flush();
    expect(resumed.completed).toBe(true);
    expect(resumed.diagnostics).toMatchObject({ failure_count: 1, consecutive_failures: 0 });
    expect(resumed.diagnostics.last_success_at).not.toBeNull();
    expect(resumed.diagnostics.recent_failures[0].mutation_id).toBe(submitted?.mutation_id);
    await expect(resumed.stage(draft())).rejects.toThrow('already completed');
  });

  it('turns a stalled review save into a retryable timeout instead of waiting forever', async () => {
    // 2026-10-25: a save that never got a response left "Saving review..." up for good, because every
    // later flush (Finish included) awaited the same in-flight request.
    vi.mocked(authFetch).mockImplementationOnce((_url, init) => new Promise((_resolve, reject) => {
      init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
    }));
    const saving = sendReview('submission', { ...draft(), version: 0, job_id: 'job', mutation_id: 'mutation' }, {}, 20);
    await expect(saving).rejects.toBeInstanceOf(ReviewTimeoutError);
    await expect(saving).rejects.toThrow('Retry save');
    expect(vi.mocked(authFetch).mock.calls.at(-1)?.[1]?.signal).toBeInstanceOf(AbortSignal);
  });

  it('keeps the exact pending save after a timeout and finishes on retry', async () => {
    let calls = 0; const sent: ReviewMutation[] = [];
    const send = vi.fn(async (_id: string, body: ReviewMutation) => {
      calls += 1; sent.push(body);
      if (calls === 1) throw new ReviewTimeoutError();
      return ack(body);
    });
    const writer = new CaptureReviewWriter('owner:1', '1', stored(), send, vi.fn(async () => {}));
    await writer.stage({ ...draft('Finished'), state: 'completed' });
    await expect(writer.flush()).rejects.toThrow('Retry save');
    expect(writer.hasPending).toBe(true);
    expect(writer.diagnostics.recent_failures[0]).toMatchObject({ category: 'timeout', http_status: null });
    await writer.flush();
    expect(writer.completed).toBe(true);
    expect(sent[1].mutation_id).toBe(sent[0].mutation_id);
  });

  it('classifies HTTP failures with retry and Cloudflare correlation details', async () => {
    vi.mocked(authFetch).mockResolvedValue(new Response(JSON.stringify({ detail: 'Forbidden' }), {
      status: 403,
      headers: { 'Content-Type': 'application/json', 'Retry-After': '15', 'CF-Ray': 'edge-ray-ATL' },
    }));
    await expect(sendReview('submission', { ...draft(), version: 0, job_id: 'job', mutation_id: 'mutation' }))
      .rejects.toMatchObject({ status: 403, retryAfterSeconds: 15, edgeRequestId: 'edge-ray-ATL' });
  });

  it('retains account-scoped diagnostics after an HTTP failure', async () => {
    const owner = `diagnostic-owner-${crypto.randomUUID()}`;
    const submission = crypto.randomUUID();
    const send = vi.fn(async () => { throw new ReviewHttpError('Forbidden', 403, null, 'edge-ray-ATL'); });
    const writer = new CaptureReviewWriter(JSON.stringify([owner, submission]), submission, stored(), send);
    await writer.stage(draft('Changed'));
    await expect(writer.flush()).rejects.toThrow('Forbidden');
    const diagnostics = await getCaptureReviewDiagnostics(owner);
    expect(diagnostics).toHaveLength(1);
    expect(diagnostics[0]).toMatchObject({ submission_id: submission, has_pending: true });
    expect(diagnostics[0].diagnostics.recent_failures[0]).toMatchObject({
      category: 'authorization', http_status: 403, edge_request_id: 'edge-ray-ATL', retry_count: 1,
    });
    expect(await getCaptureReviewDiagnostics(`${owner}-other`)).toEqual([]);
  });

  it('does not overwrite another browser on conflict', async () => {
    const send = vi.fn(async () => { throw new ReviewConflict('Stale version'); });
    const writer = new CaptureReviewWriter('owner:1', '1', stored(), send, vi.fn(async () => {}));
    await writer.stage(draft('My unsynced work'));
    await expect(writer.flush()).rejects.toThrow('Stale version');
    await expect(writer.flush()).rejects.toThrow('saved elsewhere');
    expect(send).toHaveBeenCalledTimes(1);
    expect(writer.hasPending).toBe(true);
    expect(writer.draft.cases[0].title).toBe('My unsynced work');
  });

  it('unlocks a rejected completion without losing the editable draft', async () => {
    const send = vi.fn(async (_id: string, body: ReviewMutation) => {
      if (body.state === 'completed') throw new ReviewValidationError('A severity is missing');
      return ack(body);
    });
    const writer = new CaptureReviewWriter('owner:1', '1', stored(), send, vi.fn(async () => {}));
    await writer.stage({ ...draft('Keep my work'), state: 'completed' });
    await expect(writer.flush()).rejects.toThrow('A severity is missing');
    expect(writer.completed).toBe(false);
    expect(writer.draft.state).toBe('in_review');
    expect(writer.draft.cases[0].title).toBe('Keep my work');
    await writer.stage(draft('Corrected work'));
    await writer.flush();
    expect(send.mock.calls[1][1].version).toBe(0);
    expect(send.mock.calls[1][1].mutation_id).not.toBe(send.mock.calls[0][1].mutation_id);
    expect(writer.hasPending).toBe(false);
  });

  it('does not send before durable local persistence succeeds', async () => {
    const send = vi.fn(async (_id, body) => ack(body));
    const persist = vi.fn(async () => { throw new Error('Quota exceeded'); });
    const writer = new CaptureReviewWriter('owner:1', '1', stored(), send, persist);
    await expect(writer.stage(draft('Changed'))).rejects.toThrow('Quota exceeded');
    await expect(writer.flush()).rejects.toThrow('Quota exceeded');
    expect(send).not.toHaveBeenCalled();
    persist.mockImplementation(async () => {});
    await writer.flush();
    expect(send).toHaveBeenCalledTimes(1);
  });
});
