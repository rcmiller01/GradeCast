import { openDB } from 'idb';
import { authFetchJson, type AuthRequestInit } from '../api/apiClient';
import { assertSession, sessionGeneration } from '../auth/session';

export interface UploadSlot { id: string; order: number; required_for_capture: boolean; required_for_finalization: boolean; guide?: { title: string; body: string } }
export interface UploadPlan { name: string; version: number; capture_api_enabled: boolean; slots: UploadSlot[]; capture_submission_required_slots?: string[] }
export interface PhotoQuality { verdict: 'pass' | 'warn' | 'block'; allowed: boolean; enforcement_mode: string; recommendations: string[]; issues: { message: string }[] }
export interface UploadPhoto { id: string; name: string; blob: Blob; sha256: string; selectedAt: string; slot: string; quality?: PhotoQuality; receipt?: ArchiveReceipt }
export interface UploadDraft { owner: string; clientId: string; planName: string; photos: UploadPhoto[]; locked: boolean; refused?: boolean; parkedId?: string; submissionId?: string; jobId?: string; sameComic: boolean }
interface ArchiveReceipt { submission_id: string; client_asset_id: string; slot: string; sha256: string; byte_size: number }
interface Submission { submission_id: string; client_submission_id: string; capture_plan: string; state: string; jobs: { job_id: string }[] }
const database = () => openDB('impressable.capture-upload.v1', 1, { upgrade(db) { db.createObjectStore('drafts'); } });
export async function loadUploadDraft(owner: string): Promise<UploadDraft | undefined> { const db = await database(); return db.get('drafts', owner); }
export async function saveUploadDraft(draft: UploadDraft): Promise<void> { const db = await database(); await db.put('drafts', draft, draft.owner); }
export function newUploadDraft(owner: string): UploadDraft { return { owner, clientId: `web_${crypto.randomUUID()}`, planName: 'five_view_acquisition_v1', photos: [], locked: false, sameComic: false }; }
/** Swap the active selection and a saved one in one owner-scoped transaction. */
export async function switchUploadDraft(draft: UploadDraft): Promise<UploadDraft> {
  const generation = sessionGeneration();
  assertSession(generation, draft.owner);
  if ((draft.locked && !draft.jobId) || (!draft.refused && !draft.parkedId)) {
    throw new Error('Resume this submission to check its status first.');
  }
  const db = await database();
  const tx = db.transaction('drafts', 'readwrite');
  const active = await tx.store.get(draft.owner) as UploadDraft | undefined;
  if (!active || active.clientId !== draft.clientId || (active.locked && !active.jobId)
    || (!active.refused && !active.parkedId)) throw new Error('Draft changed. Reload before switching.');
  const next: UploadDraft | undefined = active.parkedId
    ? await tx.store.get([draft.owner, active.parkedId])
    : newUploadDraft(draft.owner);
  if (!next || next.owner !== draft.owner || next.locked) throw new Error('The saved selection is unavailable.');
  assertSession(generation, draft.owner);
  const restored = { ...next, parkedId: active.jobId ? undefined : active.clientId };
  if (!active.jobId) await tx.store.put({ ...active, parkedId: undefined }, [draft.owner, active.clientId]);
  await tx.store.put(restored, draft.owner);
  if (active.parkedId) await tx.store.delete([draft.owner, active.parkedId]);
  await tx.done;
  assertSession(generation, draft.owner);
  return restored;
}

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
  let current: UploadDraft = { ...draft, locked: true, refused: false };
  const persist = async (message: string) => { assertSession(expectedSession, expectedOwner); await saveUploadDraft(current); assertSession(expectedSession, expectedOwner); progress(current, message); checkCancelled(signal); };
  await persist('Preparing upload…');
  const lookup = async () => {
    const found = await request<{ client_submission_id: string; submission_id: string | null }>(
      `/capture-submissions?client_submission_id=${encodeURIComponent(current.clientId)}`,
      { cache: 'no-store', signal },
    );
    if (found.client_submission_id !== current.clientId
      || (found.submission_id !== null && (typeof found.submission_id !== 'string' || !found.submission_id))) {
      throw new Error('Could not verify this draft. Resume to check again.');
    }
    return found.submission_id;
  };
  if (draft.locked && !current.submissionId) {
    const bound = await lookup();
    if (bound) current = { ...current, submissionId: bound };
  }
  let submission: Submission;
  if (current.submissionId) {
    submission = await request<Submission>(`/capture-submissions/${encodeURIComponent(current.submissionId)}`, { cache: 'no-store', signal });
  } else {
    try {
      submission = await request<Submission>('/capture-submissions', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, signal,
        body: JSON.stringify({ client_submission_id: current.clientId, capture_plan: current.planName,
          contract_version: 'capture_v1', dataset_use_allowed: false, device_metadata: { capture_source: 'web_photo_library' } }),
      });
    } catch (error) {
      // A timeout or a 404 from a missing gateway route is never proof of absence.
      const status = (error as { status?: number } | null)?.status;
      if ([400, 413, 415, 422].includes(status ?? 0) && !signal.aborted && !current.jobId
        && current.photos.every(photo => !photo.receipt)) {
        const found = await lookup();
        current = found ? { ...current, submissionId: found }
          : { ...current, locked: false, refused: true, sameComic: false };
        await persist(found ? 'Submission found. Resume to finish it.'
          : 'No submission was created. Edit this selection or save it and start another draft.');
      }
      throw error;
    }
  }
  if (!submission.submission_id || (current.submissionId && submission.submission_id !== current.submissionId)
    || submission.client_submission_id !== current.clientId || submission.capture_plan !== current.planName) throw new Error('Submission identity mismatch. Your selected photos are retained.');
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
