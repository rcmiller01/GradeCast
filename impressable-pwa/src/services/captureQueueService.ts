import { openDB } from 'idb';
import { authFetch, authFetchJson, type AuthRequestInit } from '../api/apiClient';
import { assertSession, sessionGeneration } from '../auth/session';
import { normalizeImportedAuditCases } from './auditImportService';
import { restoreDuplicateLinkage } from '../utils/restoreDuplicateLinkage';
import type { AuditCase } from '../types/audit';
import type { AuditGuide } from '../types/auditGuide';
import type { ComicIdentity } from './comicIdentityService';

export type QueueState = 'uploading' | 'processing' | 'ready' | 'in_review' | 'needs_attention' | 'completed' | 'locked_in';
export interface CaptureQueueItem {
  submission_id: string; client_submission_id: string; job_id: string | null;
  title: string; state: QueueState; created_at: string; updated_at: string;
  slots: string[]; required_slots: string[]; thumbnail_uri: string | null;
  reviewed: number; total: number; version: number;
  failure: { code?: string; message: string; retryable: boolean; can_acknowledge: boolean; issues: unknown[] } | null;
  /** The grade locked from the owner's completed audit; null or absent until then. */
  grade?: string | null;
  /** On the Removed list: its owner took it off the queue, so Put back restores it (14 Nov 2026). */
  can_put_back?: boolean;
}
export interface CaptureQueueListing {
  items: CaptureQueueItem[]; counts: Partial<Record<QueueState, number>>; next_cursor: string | null;
}
export interface ReviewDraft {
  cases: AuditCase[]; selected_case_id: string | null; review_everything: boolean;
  state: 'in_review' | 'completed';
  /** Seconds the tester has been at work on this audit, as this and earlier browsers counted them. */
  active_seconds?: number;
  /** The editor the tester was in when this was saved. */
  editor?: 'guided' | 'full';
}
export interface CaptureReview extends Omit<ReviewDraft, 'state'> {
  submission_id: string; job_id: string; version: number; state: 'ready' | 'in_review' | 'completed';
  /** What each band looks like for each kind. Absent from an older server. */
  guide?: AuditGuide;
  /** What comic it is and who says so. Absent from an older server. */
  identity?: ComicIdentity;
  /** Each view's cover outline in canvas units, by case id, for the audit ruler. Absent from an older server. */
  cover_outlines?: Record<string, number[][]>;
}
export interface ReviewMutation extends ReviewDraft { version: number; job_id: string; mutation_id: string }
export type ReviewSaveFailureCategory =
  | 'offline' | 'network' | 'timeout' | 'authentication' | 'authorization'
  | 'rate_limited' | 'conflict' | 'validation' | 'server' | 'http' | 'unknown';
export interface ReviewSaveFailureDiagnostic {
  occurred_at: string; category: ReviewSaveFailureCategory; http_status: number | null;
  duration_ms: number; online: boolean; retry_count: number; mutation_id: string;
  error_name: string; retry_after_seconds: number | null; edge_request_id: string | null;
}
export interface ReviewSaveDiagnostics {
  failure_count: number; consecutive_failures: number; last_success_at: string | null;
  recent_failures: ReviewSaveFailureDiagnostic[];
}
export interface CaptureReviewDiagnosticRecord {
  submission_id: string; job_id: string; version: number; has_pending: boolean;
  diagnostics: ReviewSaveDiagnostics;
}
interface StoredReview {
  version: number; job_id: string; draft: ReviewDraft; pending: ReviewMutation | null; dirty: boolean;
  diagnostics?: ReviewSaveDiagnostics;
}
export type ReviewSaveStatus = 'saved' | 'pending' | 'saving' | 'conflict' | 'error';

export const queueLabels: Record<QueueState, string> = {
  uploading: 'Upload incomplete', processing: 'Processing', ready: 'Ready for audit',
  in_review: 'In review', needs_attention: 'Needs attention', completed: 'Completed', locked_in: 'Locked in',
};

/** The account's uploads. Oldest first for the audit queue; `order: 'newest'` is for History. */
export function listCaptureQueue(state = 'waiting', cursor?: string, order?: 'oldest' | 'newest'): Promise<CaptureQueueListing> {
  const query = new URLSearchParams({ state, limit: '50' });
  if (cursor) query.set('cursor', cursor);
  if (order === 'newest') query.set('order', 'newest');
  return authFetchJson(`/capture-submissions/audit-queue?${query}`, { cache: 'no-store' });
}

export function mergeQueueItems(current: CaptureQueueItem[], incoming: CaptureQueueItem[]): CaptureQueueItem[] {
  const byId = new Map(current.map(item => [item.submission_id, item]));
  incoming.forEach(item => byId.set(item.submission_id, item));
  return [...byId.values()];
}

class ReviewResponseError extends Error {
  constructor(message: string, readonly status: number, readonly retryAfterSeconds: number | null = null,
    readonly edgeRequestId: string | null = null) {
    super(message);
    this.name = new.target.name;
  }
}
export class ReviewConflict extends ReviewResponseError {
  constructor(message: string, edgeRequestId: string | null = null) { super(message, 409, null, edgeRequestId); }
}
export class ReviewValidationError extends ReviewResponseError {
  constructor(message: string, edgeRequestId: string | null = null) { super(message, 422, null, edgeRequestId); }
}
export class ReviewHttpError extends ReviewResponseError {}
/** A save that got no answer in time. Nothing is known about the server, so the exact pending body is replayed. */
export class ReviewTimeoutError extends Error {
  constructor(message = 'Saving took too long. Your changes are kept in this browser; tap Retry save.') {
    super(message);
    this.name = 'ReviewTimeoutError';
  }
}

/** Every save sends the whole review, so allow a slow phone upload, but never wait forever (2026-10-25). */
export const REVIEW_SAVE_TIMEOUT_MS = 60_000;

function boundedHeader(value: string | null, maxLength: number): string | null {
  if (!value) return null;
  const normalized = value.trim().slice(0, maxLength);
  return normalized && /^[a-zA-Z0-9_.:\- ]+$/.test(normalized) ? normalized : null;
}

function retryAfterSeconds(value: string | null): number | null {
  if (!value) return null;
  const seconds = Number(value);
  return Number.isFinite(seconds) && seconds >= 0 ? Math.min(seconds, 86_400) : null;
}

export async function sendReview(submissionId: string, body: ReviewMutation, scope: AuthRequestInit = {},
  timeoutMs = REVIEW_SAVE_TIMEOUT_MS): Promise<CaptureReview> {
  // The timer covers the response body too: a stalled download would hang the same way.
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await authFetch(`/capture-submissions/${encodeURIComponent(submissionId)}/review`, {
      ...scope, method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      signal: controller.signal,
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      const message = typeof payload.detail === 'string' ? payload.detail : 'Review save failed. Your local draft is retained.';
      const edgeRequestId = boundedHeader(response.headers.get('cf-ray') ?? response.headers.get('x-request-id'), 96);
      if (response.status === 409) throw new ReviewConflict(message, edgeRequestId);
      if (response.status === 422) throw new ReviewValidationError(message, edgeRequestId);
      throw new ReviewHttpError(message, response.status, retryAfterSeconds(response.headers.get('retry-after')), edgeRequestId);
    }
    return await response.json();
  } catch (error) {
    if (controller.signal.aborted) throw new ReviewTimeoutError();
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

const draftDB = () => openDB('impressable.capture-review.v1', 1, {
  upgrade(db) { db.createObjectStore('drafts'); },
});
const keyFor = (owner: string, submission: string) => JSON.stringify([owner, submission]);
const readStored = async (key: string): Promise<StoredReview | undefined> => (await draftDB()).get('drafts', key);
const writeStored = async (key: string, value: StoredReview) => { await (await draftDB()).put('drafts', value, key); };
const emptyDiagnostics = (): ReviewSaveDiagnostics => ({
  failure_count: 0, consecutive_failures: 0, last_success_at: null, recent_failures: [],
});

function ownerAndSubmission(key: IDBValidKey): [string, string] | null {
  if (typeof key !== 'string') return null;
  try {
    const parsed = JSON.parse(key) as unknown;
    return Array.isArray(parsed) && parsed.length === 2 && parsed.every(value => typeof value === 'string')
      ? parsed as [string, string] : null;
  } catch { return null; }
}

/** Privacy-safe diagnostics only: never exports review content, tokens, URLs, or image pointers. */
export async function getCaptureReviewDiagnostics(owner: string): Promise<CaptureReviewDiagnosticRecord[]> {
  const db = await draftDB();
  const transaction = db.transaction('drafts', 'readonly');
  const [keys, values] = await Promise.all([transaction.store.getAllKeys(), transaction.store.getAll() as Promise<StoredReview[]>]);
  await transaction.done;
  return values.flatMap((record, index) => {
    const identity = ownerAndSubmission(keys[index]);
    if (!identity || identity[0] !== owner || !record.diagnostics
      || record.diagnostics.failure_count === 0 || record.diagnostics.recent_failures.length === 0) return [];
    return [{ submission_id: identity[1], job_id: record.job_id, version: record.version,
      has_pending: record.dirty || Boolean(record.pending), diagnostics: structuredClone(record.diagnostics) }];
  }).sort((a, b) => (b.diagnostics.recent_failures[b.diagnostics.recent_failures.length - 1]?.occurred_at ?? '')
    .localeCompare(a.diagnostics.recent_failures[a.diagnostics.recent_failures.length - 1]?.occurred_at ?? ''));
}

// Blob URLs are browser-local. Only stable, authenticated capture pointers cross devices.
/**
 * A draft's own fields, in one fixed order. Every comparison of two drafts goes through this, so a field
 * added here is compared everywhere: a field one side lacked would leave the outbox "unsent" for ever.
 * The optional ones are added only when present, so a draft saved before they existed still equals itself.
 */
function draftFields(draft: ReviewDraft, cases: AuditCase[] = draft.cases): ReviewDraft {
  return { cases, selected_case_id: draft.selected_case_id, review_everything: draft.review_everything, state: draft.state,
    ...(typeof draft.active_seconds === 'number' ? { active_seconds: draft.active_seconds } : {}),
    ...(draft.editor ? { editor: draft.editor } : {}) };
}

export function portableDraft(draft: ReviewDraft): ReviewDraft {
  // Stable field order matters for outbox comparisons, including restored drafts.
  return draftFields(draft, draft.cases.map(c => ({ ...restoreDuplicateLinkage(c), imageUrl: c.submittedCoverImageUri ?? '' })));
}

/** Serial, durable outbox. Lost responses replay the exact same mutation ID/body. */
export class CaptureReviewWriter {
  private record: StoredReview;
  private send: typeof sendReview;
  private inFlight: Promise<void> | null = null;
  private writes: Promise<void> = Promise.resolve();
  private revision = 0;
  private conflict = false;
  private listener: (status: ReviewSaveStatus, message?: string) => void = () => {};

  constructor(private key: string, private submissionId: string, stored: StoredReview,
    send: typeof sendReview | undefined = undefined, private persist = writeStored) {
    const expectedSession = sessionGeneration();
    // Production keys are always the JSON tuple produced by keyFor.
    this.send = send ?? ((id, body) => {
      const [expectedOwner] = JSON.parse(key) as [string, string];
      assertSession(expectedSession, expectedOwner);
      return sendReview(id, body, { expectedSession, expectedOwner });
    });
    // Never rewrite pending: a lost response must replay its exact original body.
    this.record = { ...stored, draft: portableDraft(stored.draft),
      diagnostics: structuredClone(stored.diagnostics ?? emptyDiagnostics()) };
  }

  static async open(owner: string, submissionId: string): Promise<CaptureReviewWriter> {
    const expectedSession = sessionGeneration();
    assertSession(expectedSession, owner);
    const scope = { expectedSession, expectedOwner: owner };
    const key = keyFor(owner, submissionId);
    const local = await readStored(key);
    let remote: CaptureReview;
    try {
      remote = await authFetchJson(`/capture-submissions/${encodeURIComponent(submissionId)}/review`, { ...scope, cache: 'no-store' });
      assertSession(expectedSession, owner);
    } catch (error) {
      // Only allow an offline cached draft while the caller still has this account.
      assertSession(expectedSession, owner);
      if (!navigator.onLine && local) return new CaptureReviewWriter(key, submissionId, local);
      throw error;
    }
    const draft: ReviewDraft = { cases: normalizeImportedAuditCases(remote.cases), selected_case_id: remote.selected_case_id,
      review_everything: remote.review_everything, state: remote.state === 'completed' ? 'completed' : 'in_review',
      ...(typeof remote.active_seconds === 'number' ? { active_seconds: remote.active_seconds } : {}),
      ...(remote.editor ? { editor: remote.editor } : {}) };
    if (local?.dirty || local?.pending) {
      const writer = new CaptureReviewWriter(key, submissionId, local);
      writer.guide = remote.guide; writer.identity = remote.identity; writer.coverOutlines = remote.cover_outlines ?? {};
      if (local.job_id !== remote.job_id || (!local.pending && local.version !== remote.version)) writer.conflict = true;
      return writer;
    }
    const stored = { version: remote.version, job_id: remote.job_id, draft, pending: null, dirty: false,
      diagnostics: structuredClone(local?.diagnostics ?? emptyDiagnostics()) };
    await writeStored(key, stored);
    assertSession(expectedSession, owner);
    const writer = new CaptureReviewWriter(key, submissionId, stored);
    writer.guide = remote.guide; writer.identity = remote.identity; writer.coverOutlines = remote.cover_outlines ?? {};
    return writer;
  }

  /** The audit guide the server sent with this review, when it sent one. Not kept in the local draft. */
  guide?: AuditGuide;
  /** What comic it is, as the server said when this review was opened. Not kept in the local draft. */
  identity?: ComicIdentity;
  /** Each view's cover outline, by case id, as the server said when this review was opened (the ruler's scale). */
  coverOutlines: Record<string, number[][]> = {};

  get draft() { return this.record.draft; }
  get completed() { return this.record.draft.state === 'completed' && !this.record.dirty && !this.record.pending; }
  get hasPending() { return this.record.dirty || Boolean(this.record.pending); }
  get hasConflict() { return this.conflict; }
  get diagnostics() { return structuredClone(this.record.diagnostics ?? emptyDiagnostics()); }
  subscribe(listener: typeof this.listener) { this.listener = listener; listener(this.conflict ? 'conflict' : this.hasPending ? 'pending' : 'saved'); }
  detach() { this.listener = () => {}; }

  private saveLocal() {
    const value = structuredClone(this.record);
    // A rejected storage write must not poison all subsequent retries.
    this.writes = this.writes.catch(() => {}).then(() => this.persist(this.key, value));
    return this.writes;
  }

  private recordFailure(error: unknown, mutationId: string, startedAt: number) {
    const diagnostics = this.record.diagnostics ?? emptyDiagnostics();
    const online = typeof navigator === 'undefined' ? true : navigator.onLine;
    const status = error instanceof ReviewResponseError ? error.status : null;
    let category: ReviewSaveFailureCategory = 'unknown';
    if (!online) category = 'offline';
    else if (error instanceof ReviewConflict) category = 'conflict';
    else if (error instanceof ReviewValidationError) category = 'validation';
    else if (status === 401) category = 'authentication';
    else if (status === 403) category = 'authorization';
    else if (status === 408 || status === 504 || error instanceof ReviewTimeoutError
      || (error instanceof DOMException && ['AbortError', 'TimeoutError'].includes(error.name))) category = 'timeout';
    else if (status === 429) category = 'rate_limited';
    else if (status !== null && status >= 500) category = 'server';
    else if (status !== null) category = 'http';
    else if (error instanceof Error && error.message === 'Sign in required before syncing app data.') category = 'authentication';
    else if (error instanceof TypeError || (error instanceof DOMException && error.name === 'NetworkError')) category = 'network';
    const previousForMutation = diagnostics.recent_failures.filter(item => item.mutation_id === mutationId).length;
    const failure: ReviewSaveFailureDiagnostic = {
      occurred_at: new Date().toISOString(), category, http_status: status,
      duration_ms: Math.max(0, Math.round(performance.now() - startedAt)), online,
      retry_count: previousForMutation + 1, mutation_id: mutationId,
      error_name: error instanceof Error ? error.name.slice(0, 80) : 'UnknownError',
      retry_after_seconds: error instanceof ReviewResponseError ? error.retryAfterSeconds : null,
      edge_request_id: error instanceof ReviewResponseError ? error.edgeRequestId : null,
    };
    this.record.diagnostics = {
      failure_count: diagnostics.failure_count + 1,
      consecutive_failures: diagnostics.consecutive_failures + 1,
      last_success_at: diagnostics.last_success_at,
      recent_failures: [...diagnostics.recent_failures, failure].slice(-20),
    };
  }

  private recordSuccess() {
    const diagnostics = this.record.diagnostics ?? emptyDiagnostics();
    this.record.diagnostics = { ...diagnostics, consecutive_failures: 0, last_success_at: new Date().toISOString() };
  }

  async stage(draft: ReviewDraft) {
    if (this.completed) throw new Error('This audit is already completed.');
    const portable = portableDraft(draft);
    // Simply opening a saved review must not write a new version or conflict
    // with an editor on another device. Only actual changes enter the outbox.
    if (JSON.stringify(portable) === JSON.stringify(this.record.draft)) return;
    this.record.draft = portable;
    this.record.dirty = true;
    this.revision += 1;
    this.listener(this.conflict ? 'conflict' : 'pending');
    try { await this.saveLocal(); }
    catch (error) { this.listener('error', 'Browser storage failed. Keep this page open and export your draft.'); throw error; }
  }

  flush(): Promise<void> {
    if (this.inFlight) return this.inFlight;
    this.inFlight = this.drain().finally(() => { this.inFlight = null; });
    return this.inFlight;
  }

  private async drain() {
    if (this.conflict) throw new ReviewConflict('This comic was saved elsewhere. Keep your changes, or use the saved version.');
    while (this.hasPending) {
      const revision = this.revision;
      if (!this.record.pending) this.record.pending = { ...this.record.draft, version: this.record.version,
        job_id: this.record.job_id, mutation_id: crypto.randomUUID() };
      const pending = this.record.pending;
      let requestStartedAt: number | null = null;
      try {
        await this.saveLocal();
        this.listener('saving');
        requestStartedAt = performance.now();
        const saved = await this.send(this.submissionId, pending);
        this.record.version = saved.version;
        this.record.pending = null;
        this.recordSuccess();
        // Newer edits made during the request are never replaced by its response.
        this.record.dirty = revision !== this.revision
          || JSON.stringify(this.record.draft) !== JSON.stringify(draftFields(pending));
        await this.saveLocal();
        this.listener(this.hasPending ? 'pending' : 'saved');
      } catch (error) {
        if (requestStartedAt !== null) this.recordFailure(error, pending.mutation_id, requestStartedAt);
        // A definitive validation rejection was not committed. Preserve the
        // edits, but release the completion lock so the user can correct them.
        // Network failures keep the exact pending mutation for safe replay.
        if (error instanceof ReviewValidationError) {
          this.record.pending = null;
          this.record.draft = { ...this.record.draft, state: 'in_review' };
          this.record.dirty = true;
          await this.saveLocal();
        } else if (requestStartedAt !== null) {
          // The exact pending mutation was already durable before transmission.
          // Persist diagnostics best-effort without masking the original failure.
          await this.saveLocal().catch(() => {});
        }
        this.conflict = error instanceof ReviewConflict;
        this.listener(this.conflict ? 'conflict' : 'error', error instanceof Error ? error.message : 'Save failed');
        throw error;
      }
    }
  }

  /** Resolve a conflict for this browser: take the account's current version as the base and save this draft
   *  over it. Refused when the comic was graded again or its audit was completed elsewhere. */
  async keepLocalOverServer(read?: () => Promise<Pick<CaptureReview, 'version' | 'job_id' | 'state'>>) {
    if (this.inFlight) throw new Error('Wait for the active save before resolving.');
    const remote = await (read ?? (() => {
      const [expectedOwner] = JSON.parse(this.key) as [string, string];
      return authFetchJson<CaptureReview>(`/capture-submissions/${encodeURIComponent(this.submissionId)}/review`,
        { expectedSession: sessionGeneration(), expectedOwner, cache: 'no-store' });
    }))();
    if (remote.job_id !== this.record.job_id) throw new Error('This comic was graded again. Use the saved version.');
    if (remote.state === 'completed') throw new Error('This audit was completed elsewhere. Use the saved version.');
    this.record.version = remote.version; this.record.pending = null; this.record.dirty = true;
    this.conflict = false; this.revision += 1;
    await this.saveLocal();
    this.listener('pending');
    await this.flush();
  }

  async discardLocalAfterExport() {
    if (this.inFlight) throw new Error('Wait for the active save before reloading.');
    await this.writes;
    await (await draftDB()).delete('drafts', this.key);
  }
}
