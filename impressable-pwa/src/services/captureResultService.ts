// The result a tester ends on for one captured comic (alpha plan M2.1). The server decides where the
// comic is; a grade exists only once the tester's audit is complete and locked. See
// impressable-node/app/services/capture_result.py.
import { authFetchJson } from '../api/apiClient';
import type { ComicIdentity } from './comicIdentityService';
import type { ModelCost } from './modelCost';

export type ResultState = 'uploading' | 'processing' | 'failed' | 'needs_audit' | 'needs_lock' | 'ready';
export interface ResultDefect {
  id: string; view: string; type: string; label: string;
  status: 'kept' | 'rejected' | 'added' | 'noted';
  severity: string | null; ai_severity: string | null; ai_type: string | null;
  rejected_because: string | null; note: string | null;
  /** More than one defect in the box. */
  count?: number | null;
  /** How far off a detached cover is, in words. */
  state?: string | null;
  counted?: boolean;
  grade_note?: string;
}
export interface ResultCounts {
  kept: number; rejected: number; added: number; severity_changed: number; type_changed: number; noted: number;
}
export interface ReviewSummary {
  compared_to: 'worker' | 'prior_review' | 'unavailable';
  changes: string[];
  page: string;
  observed_boxes: number;
  linked_pairs: number;
  counted_boxes: number;
}
export interface CaptureResult {
  review_summary?: ReviewSummary;
  submission_id: string; job_id: string | null; state: ResultState;
  title?: string | null;
  grade?: string; locked_at?: string | null;
  locked_in?: boolean;     // its owner is done with it: out of the queue, in History and the collection (14 Nov 2026)     // no AI grade from before the audit (plan decision 14, 12 Nov)
  counts?: ResultCounts; defects?: ResultDefect[];
  check_by_eye?: string[]; not_checked?: string[]; disclaimer?: string;
  reviewed?: number | null; total?: number | null;
  /** A code starting `own_key_` means the comic is paused on its owner's model key and can be resumed (M2.10). */
  failure?: { code?: string; message: string; retryable: boolean } | null;
  email_when_ready?: boolean;      // while the comic is being assessed: an email follows when it is done (M2.3)
  /** What comic it is and who says so, once the photos have been assessed (M2.7). */
  identity?: ComicIdentity;
  /** The model calls made for this comic and, on the owner's own key, what they cost (M2.10). */
  cost?: ModelCost | null;
}

const path = (submissionId: string) => `/capture-submissions/${encodeURIComponent(submissionId)}/result`;

export function readResult(submissionId: string, signal?: AbortSignal): Promise<CaptureResult> {
  return authFetchJson<CaptureResult>(path(submissionId), { cache: 'no-store', signal });
}

/** Reopens the owner's completed audit, answers kept; its locked grade stops showing until it is locked again. */
export async function reopenAudit(submissionId: string): Promise<void> {
  await authFetchJson(`/capture-submissions/${encodeURIComponent(submissionId)}/review/reopen`, { method: 'POST', cache: 'no-store' });
}

/** The owner is done with a graded comic: it leaves the queue's Completed list and stays in History and the collection. */
export async function lockIn(submissionId: string): Promise<void> {
  await authFetchJson(`/capture-submissions/${encodeURIComponent(submissionId)}/lock-in`, { method: 'POST', cache: 'no-store' });
}

/** Locks a completed audit into a grade, once. Before the audit is complete it locks nothing. */
export function lockResult(submissionId: string): Promise<CaptureResult> {
  return authFetchJson<CaptureResult>(path(submissionId), { method: 'POST', cache: 'no-store' });
}
