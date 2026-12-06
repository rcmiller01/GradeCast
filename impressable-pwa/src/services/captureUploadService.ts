import { openDB } from 'idb';
import { authFetchJson, type AuthRequestInit } from '../api/apiClient';
import { assertSession, sessionGeneration } from '../auth/session';

export interface UploadSlot { id: string; order: number; required_for_capture: boolean; required_for_finalization: boolean; guide?: { title: string; body: string } }
export interface UploadPlan { name: string; version: number; capture_api_enabled: boolean; slots: UploadSlot[]; capture_submission_required_slots?: string[] }
export interface PhotoQuality { verdict: 'pass' | 'warn' | 'block'; allowed: boolean; enforcement_mode: string; recommendations: string[]; issues: { message: string }[] }
export interface UploadPhoto { id: string; name: string; blob: Blob; sha256: string; selectedAt: string; slot: string; quality?: PhotoQuality; receipt?: ArchiveReceipt }
export interface UploadDraft { owner: string; clientId: string; planName: string; photos: UploadPhoto[]; locked: boolean; submissionId?: string; jobId?: string; sameComic: boolean }
interface ArchiveReceipt { submission_id: string; client_asset_id: string; slot: string; sha256: string; byte_size: number }
interface Submission { submission_id: string; client_submission_id: string; capture_plan: string; state: string; jobs: { job_id: string }[] }
const database = () => openDB('impressable.capture-upload.v1', 1, { upgrade(db) { db.createObjectStore('drafts'); } });
export async function loadUploadDraft(owner: string): Promise<UploadDraft | undefined> { const db = await database(); return db.get('drafts', owner); }
export async function saveUploadDraft(draft: UploadDraft): Promise<void> { const db = await database(); await db.put('drafts', draft, draft.owner); }
export function newUploadDraft(owner: string): UploadDraft { return { owner, clientId: `web_${crypto.randomUUID()}`, planName: 'five_view_acquisition_v1', photos: [], locked: false, sameComic: false }; }
export async function readUploadPlan(name: string): Promise<UploadPlan> {
  // The public capture gateway serves the catalog; individual-plan URLs are
  // not exposed. Use its authoritative required views instead of a fallback.
  const catalog = await authFetchJson<{ plans: UploadPlan[] }>('/grading-pipeline/slot-plans', { cache: 'no-store' });
  const matches = catalog.plans.filter(plan => plan.name === name);
  if (matches.length !== 1 || !matches[0].capture_api_enabled) {
    throw new Error('This saved upload plan is not available. Your selected photos are retained.');
  }
  return matches[0];
}
export function requiredUploadSlots(plan: UploadPlan): string[] {
  return [...new Set([...(plan.capture_submission_required_slots ?? []), ...plan.slots.filter(s => s.required_for_capture || s.required_for_finalization).map(s => s.id)])];
}
export async function selectUploadPhoto(file: File): Promise<UploadPhoto> {
  if (file.size > 50 * 1024 * 1024) throw new Error(`${file.name}: JPEG must be 50 MB or smaller.`);
  const bytes = await file.arrayBuffer();
  const signature = new Uint8Array(bytes, 0, Math.min(3, bytes.byteLength));
  if (signature[0] !== 0xff || signature[1] !== 0xd8 || signature[2] !== 0xff) throw new Error(`${file.name}: choose an original JPEG (.jpg). HEIC, PNG and other formats are not supported yet.`);
  const hash = await crypto.subtle.digest('SHA-256', bytes);
  return { id: crypto.randomUUID(), name: file.name, blob: new Blob([bytes], { type: 'image/jpeg' }), sha256: Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join(''), selectedAt: new Date().toISOString(), slot: '' };
}
export async function checkUploadPhoto(photo: UploadPhoto, signal: AbortSignal): Promise<PhotoQuality> {
  const body = new FormData(); body.append('view', photo.slot); body.append('file', photo.blob, photo.name);
  return authFetchJson('/capture-submissions/quality-check', { method: 'POST', body, signal });
}
function checkCancelled(signal: AbortSignal) { if (signal.aborted) throw new DOMException('Upload paused', 'AbortError'); }
/** Original blobs and stable ids are retained before the first request. A retry
 * reconciles server completion and uses idempotent create/archive operations. */
export async function submitUploadDraft(draft: UploadDraft, signal: AbortSignal, progress: (draft: UploadDraft, message: string) => void, plan: UploadPlan): Promise<UploadDraft> {
  const expectedSession = sessionGeneration();
  const expectedOwner = draft.owner;
  assertSession(expectedSession, expectedOwner);
  const request = <T>(endpoint: string, options: AuthRequestInit) =>
    authFetchJson<T>(endpoint, { ...options, expectedSession, expectedOwner });
  const slots = draft.photos.map(photo => photo.slot);
  if (!draft.sameComic || !plan.capture_api_enabled || plan.name !== draft.planName || !slots.length
    || slots.some(slot => !plan.slots.some(defined => defined.id === slot))
    || new Set(slots).size !== slots.length
    || requiredUploadSlots(plan).some(slot => !slots.includes(slot))) {
    throw new Error('Review the same-comic confirmation and assign every required view before submitting.');
  }
  if (draft.photos.some(photo => !photo.quality || (photo.quality.verdict === 'block' && photo.quality.enforcement_mode === 'enforced'))) {
    throw new Error('Check photo quality and replace blocked photos before submitting.');
  }
  let current = { ...draft, locked: true };
  const persist = async (message: string) => { assertSession(expectedSession, expectedOwner); await saveUploadDraft(current); assertSession(expectedSession, expectedOwner); progress(current, message); checkCancelled(signal); };
  await persist('Preparing upload…');
  const submission = current.submissionId
    ? await request<Submission>(`/capture-submissions/${encodeURIComponent(current.submissionId)}`, { cache: 'no-store', signal })
    : await request<Submission>('/capture-submissions', { method: 'POST', headers: { 'Content-Type': 'application/json' }, signal, body: JSON.stringify({ client_submission_id: current.clientId, capture_plan: current.planName, contract_version: 'capture_v1', dataset_use_allowed: false, device_metadata: { capture_source: 'web_photo_library' } }) });
  if (submission.client_submission_id !== current.clientId || submission.capture_plan !== current.planName) throw new Error('Submission identity mismatch. Your selected photos are retained.');
  current = { ...current, submissionId: submission.submission_id };
  await persist('Account submission saved.');
  if (submission.jobs.length) {
    current = { ...current, jobId: submission.jobs[submission.jobs.length - 1].job_id };
    await persist('Submission already queued.'); return current;
  }
  for (const photo of current.photos) {
    checkCancelled(signal);
    if (photo.receipt) continue;
    progress(current, `Uploading ${photo.name}…`);
    const body = new FormData();
    body.append('client_asset_id', photo.id); body.append('file', photo.blob, photo.name);
    body.append('metadata_json', JSON.stringify({ capture_source: 'web_photo_library', selected_at: photo.selectedAt, original_filename: photo.name, sha256: photo.sha256 }));
    // File.lastModified/selection time are never evidence of capture time.
    const receipt = await request<ArchiveReceipt>(`/capture-submissions/${encodeURIComponent(submission.submission_id)}/slots/${encodeURIComponent(photo.slot)}`, { method: 'PUT', body, signal });
    if (receipt.submission_id !== submission.submission_id || receipt.client_asset_id !== photo.id || receipt.slot !== photo.slot || receipt.sha256 !== photo.sha256 || receipt.byte_size !== photo.blob.size) throw new Error(`Original-file receipt mismatch for ${photo.name}. Submission was not completed.`);
    current = { ...current, photos: current.photos.map(p => p.id === photo.id ? { ...p, receipt } : p) };
    await persist(`${photo.name} original verified.`);
  }
  checkCancelled(signal);
  const complete = await request<{ submission_id: string; job_id: string }>(`/capture-submissions/${encodeURIComponent(submission.submission_id)}/complete`, { method: 'POST', signal });
  if (complete.submission_id !== submission.submission_id || !complete.job_id) throw new Error('Submission completion was not confirmed. Retry to check its account status.');
  current = { ...current, jobId: complete.job_id };
  await persist('Queued for assessment.'); return current;
}
