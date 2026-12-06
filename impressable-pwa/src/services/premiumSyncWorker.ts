/**
 * Premium Sync Worker
 *
 * Background service that runs in the PWA main thread and handles:
 *   1. Listening for online events + periodic timer
 *   2. For each SYNC_PENDING job:
 *       a) Request presigned PUT URLs for all uncompleted slots
 *       b) Upload images from OPFS/Cache to S3 via presigned URLs
 *       c) Call POST /premium/jobs/finalize
 *   3. For each SYNC_SUBMITTED / FINAL_RUNNING job:
 *       d) Poll GET /jobs/{job_id} until terminal
 *       e) Write final_result to IndexedDB and notify subscribers
 *
 * Subscribers (React components) are notified via a simple event emitter
 * so they can refresh their display without polling IndexedDB themselves.
 *
 * Usage:
 *   import { premiumSyncWorker } from './premiumSyncWorker';
 *   premiumSyncWorker.start();
 *   premiumSyncWorker.subscribe(jobId, (job) => setJob(job));
 *   // cleanup:
 *   premiumSyncWorker.unsubscribe(jobId, handler);
 */

import {
    getPendingJobs,
    getPollingJobs,
    getAllPremiumJobs,
    updateFinalizationStatus,
    setSlotUploaded,
    setFinalResult,
    getPremiumJob,
    savePremiumJob,
} from '../db/premiumJobDB';
import { getCoverImportBatchState, updateCoverImportPair } from '../db/coverImportDB';
import { loadImageAsBlob } from './captureBuffer';
import {
    presignUploads,
    uploadImageToPresignedUrl,
    finalizeJob,
    getJobStatus,
} from '../api/premiumJobsApi';
import {
    loadCoverBlobAsBlob,
    markCoverBlobUploaded,
} from './coverBlobStore';
import type { CapturedSlot, PremiumJobRecord, PremiumSlot, SyncStatus } from '../types/premiumJob';
import type { CoverImportItemRecord, CoverImportPairStatus } from '../types/coverImport';
import { syncJobToCollection } from './collectionSyncService';
import { toast } from 'sonner';

// ---------------------------------------------------------------------------
// Event emitter for job updates
// ---------------------------------------------------------------------------

type JobUpdateHandler = (job: PremiumJobRecord) => void;

const _subscribers = new Map<string, Set<JobUpdateHandler>>();

function _emit(job: PremiumJobRecord): void {
    _subscribers.get(job.job_id)?.forEach((fn) => fn(job));
    _subscribers.get('*')?.forEach((fn) => fn(job));
}

export function subscribe(jobId: string | '*', handler: JobUpdateHandler): void {
    if (!_subscribers.has(jobId)) _subscribers.set(jobId, new Set());
    _subscribers.get(jobId)!.add(handler);
}

export function unsubscribe(jobId: string | '*', handler: JobUpdateHandler): void {
    _subscribers.get(jobId)?.delete(handler);
}

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------

let _running = false;
let _timer: ReturnType<typeof setInterval> | null = null;
const _pollingJobs = new Set<string>(); // job_ids currently being polled

const SYNC_INTERVAL_MS = 15_000;  // periodic check when online
const POLL_INTERVAL_MS = 2_000;   // how often to poll a running job
const MAX_UPLOAD_ATTEMPTS = 3;
const MAX_FINALIZATION_ATTEMPTS = 5;
const TERMINAL_STATUSES = new Set<SyncStatus>(['FINAL_COMPLETE', 'FINAL_FAILED']);

interface CoverImportSourceRef {
    relative_path?: string;
    original_filename?: string;
    sha256?: string;
    size_bytes?: number;
    mime_type?: string;
    side?: string;
    cover_blob_id?: string;
    s3_key?: string;
}

async function _loadSlotImageAsBlob(
    jobId: string,
    slot: PremiumSlot,
    slotInfo: CapturedSlot,
): Promise<Blob | null> {
    if (slotInfo.storage_source === 'cover_blob') {
        if (!slotInfo.cover_blob_id) {
            throw new Error(`Cover import blob ref missing for slot ${slot}`);
        }
        return loadCoverBlobAsBlob(slotInfo.cover_blob_id);
    }

    return loadImageAsBlob(jobId, slotInfo.opfs_filename, slotInfo.content_type);
}

async function _markSlotUploaded(slotInfo: CapturedSlot, s3Key: string): Promise<void> {
    if (slotInfo.storage_source === 'cover_blob' && slotInfo.cover_blob_id) {
        await markCoverBlobUploaded(slotInfo.cover_blob_id, s3Key);
    }
}

async function _coverImportSourceRefsForJob(
    job: PremiumJobRecord,
): Promise<Record<string, CoverImportSourceRef>> {
    if (job.source !== 'cover_import') return {};

    let itemByBlobRef = new Map<string, CoverImportItemRecord>();
    if (job.cover_import_batch_id) {
        const state = await getCoverImportBatchState(job.cover_import_batch_id);
        itemByBlobRef = new Map(state?.items.map((item) => [item.blob_ref_id, item]) ?? []);
    }

    const refs: Record<string, CoverImportSourceRef> = {};
    for (const [slot, slotInfo] of Object.entries(job.slots)) {
        if (!slotInfo) continue;
        const item = slotInfo.cover_blob_id ? itemByBlobRef.get(slotInfo.cover_blob_id) : undefined;
        refs[slot] = {
            ...(item?.relative_path ? { relative_path: item.relative_path } : {}),
            ...(item?.original_filename ? { original_filename: item.original_filename } : {}),
            ...(item?.sha256 || slotInfo.hash ? { sha256: item?.sha256 || slotInfo.hash } : {}),
            ...(item?.size_bytes || slotInfo.size_bytes ? { size_bytes: item?.size_bytes || slotInfo.size_bytes } : {}),
            ...(item?.mime_type || slotInfo.content_type ? { mime_type: item?.mime_type || slotInfo.content_type } : {}),
            ...(item?.side ? { side: item.side } : {}),
            ...(slotInfo.cover_blob_id ? { cover_blob_id: slotInfo.cover_blob_id } : {}),
            ...(slotInfo.s3_key ? { s3_key: slotInfo.s3_key } : {}),
        };
    }

    return refs;
}

async function _updateCoverImportPairForJob(
    job: PremiumJobRecord,
    status: CoverImportPairStatus,
    lastError?: string | null,
): Promise<void> {
    if (job.source !== 'cover_import' || !job.cover_import_pair_id) return;

    await updateCoverImportPair(job.cover_import_pair_id, {
        status,
        ...(lastError !== undefined ? { last_error: lastError } : {}),
    });
}

function _inProgressStatusForJob(job: PremiumJobRecord): CoverImportPairStatus {
    return job.pipeline_action === 'auditing' || job.job_mode === 'audit_single'
        ? 'auditing'
        : 'grading';
}

function _terminalPairStatusForJob(job: PremiumJobRecord): CoverImportPairStatus {
    return job.finalization_status === 'FINAL_COMPLETE' ? 'audit_ready' : 'failed';
}

function _isMissingServerJobError(error: unknown): boolean {
    const message = String(error).toLowerCase();
    return message.includes('job') && message.includes('not found');
}

function _slotBlobSignature(job: PremiumJobRecord): string {
    return Object.values(job.slots)
        .map((slot) => slot?.cover_blob_id || slot?.opfs_filename || slot?.hash || '')
        .filter(Boolean)
        .sort()
        .join('|');
}

function _sameCoverImportSource(a: PremiumJobRecord, b: PremiumJobRecord): boolean {
    if (a.source !== 'cover_import' || b.source !== 'cover_import') return false;
    if (a.job_id === b.job_id) return false;

    if (a.cover_import_pair_id && a.cover_import_pair_id === b.cover_import_pair_id) {
        return true;
    }

    const aSignature = _slotBlobSignature(a);
    const bSignature = _slotBlobSignature(b);
    return Boolean(
        a.cover_import_batch_id &&
        a.cover_import_batch_id === b.cover_import_batch_id &&
        aSignature &&
        aSignature === bSignature,
    );
}

async function _findTerminalSiblingJob(job: PremiumJobRecord): Promise<PremiumJobRecord | null> {
    if (job.source !== 'cover_import') return null;

    const candidates = (await getAllPremiumJobs())
        .filter((candidate) =>
            TERMINAL_STATUSES.has(candidate.finalization_status) &&
            _sameCoverImportSource(job, candidate) &&
            (candidate.finalization_status !== 'FINAL_COMPLETE' || Boolean(candidate.final_result)),
        )
        .sort((a, b) => {
            const completeRank = (b.finalization_status === 'FINAL_COMPLETE' ? 1 : 0) -
                (a.finalization_status === 'FINAL_COMPLETE' ? 1 : 0);
            if (completeRank !== 0) return completeRank;
            return b.updated_at - a.updated_at;
        });

    return candidates[0] ?? null;
}

async function _reconcileFromTerminalSibling(job: PremiumJobRecord): Promise<boolean> {
    if (TERMINAL_STATUSES.has(job.finalization_status) || job.finalization_status === 'SYNC_STALE') return false;

    const sibling = await _findTerminalSiblingJob(job);
    if (!sibling) return false;

    const status = _terminalPairStatusForJob(sibling);
    const lastError = sibling.finalization_status === 'FINAL_FAILED'
        ? sibling.last_error || 'Matched terminal sibling job failed.'
        : null;

    await savePremiumJob({
        ...job,
        finalization_status: sibling.finalization_status,
        final_result: sibling.final_result,
        pipeline_action: sibling.pipeline_action ?? job.pipeline_action,
        pipeline_version: sibling.pipeline_version ?? job.pipeline_version,
        last_error: lastError ?? undefined,
    });

    if (job.cover_import_pair_id) {
        await updateCoverImportPair(job.cover_import_pair_id, {
            premium_job_id: sibling.job_id,
            status,
            last_error: lastError,
        });
    }

    _emit(sibling);
    console.info(
        `[premiumSync] reconciled stale job ${job.job_id} from terminal sibling ${sibling.job_id}`,
    );
    return true;
}

// ---------------------------------------------------------------------------
// Start / stop
// ---------------------------------------------------------------------------

export function start(): void {
    if (_running) return;
    _running = true;

    window.addEventListener('online', _onOnline);
    _timer = setInterval(_tick, SYNC_INTERVAL_MS);

    // Run immediately so queue is processed on startup
    _tick();
}

export function stop(): void {
    _running = false;
    window.removeEventListener('online', _onOnline);
    if (_timer) {
        clearInterval(_timer);
        _timer = null;
    }
}

function _onOnline(): void {
    console.log('[premiumSync] online event — triggering sync');
    _tick();
}

async function _tick(): Promise<void> {
    if (!navigator.onLine) return;
    try {
        await _processPendingJobs();
        await _resumePollingJobs();
    } catch (e) {
        console.warn('[premiumSync] tick error:', e);
    }
}

// ---------------------------------------------------------------------------
// Process SYNC_PENDING → SYNC_UPLOADING → SYNC_SUBMITTED
// ---------------------------------------------------------------------------

async function _processPendingJobs(): Promise<void> {
    const jobs = await getPendingJobs();
    for (const job of jobs) {
        if (job.finalization_status === 'SYNC_STALE') {
            continue;
        }
        if (job.finalization_status === 'SYNC_SUBMITTED' ||
            job.finalization_status === 'FINAL_RUNNING') {
            _ensurePolling(job.job_id);
            continue;
        }
        if (job.finalization_status === 'SYNC_PENDING' ||
            job.finalization_status === 'SYNC_UPLOADING') {
            await _syncJob(job);
        }
    }
}

async function _parkOrRetryJob(
    job: PremiumJobRecord,
    message: string,
    retryPairStatus: CoverImportPairStatus,
): Promise<void> {
    const fresh = await getPremiumJob(job.job_id);
    const attempts = fresh?.finalization_attempts ?? job.finalization_attempts;
    if (attempts >= MAX_FINALIZATION_ATTEMPTS) {
        const staleMessage = `Sync parked after ${attempts} attempts: ${message}`;
        await updateFinalizationStatus(job.job_id, 'SYNC_STALE', staleMessage);
        await _updateCoverImportPairForJob(job, 'failed', staleMessage);
    } else {
        await updateFinalizationStatus(job.job_id, 'SYNC_PENDING', message);
        await _updateCoverImportPairForJob(job, retryPairStatus, message);
    }
    const updated = await getPremiumJob(job.job_id);
    if (updated) _emit(updated);
}

async function _resumePollingJobs(): Promise<void> {
    const jobs = await getPollingJobs();
    for (const job of jobs) {
        _ensurePolling(job.job_id);
    }
}

// ---------------------------------------------------------------------------
// Upload + finalize a single job
// ---------------------------------------------------------------------------

async function _syncJob(job: PremiumJobRecord): Promise<void> {
    if (job.finalization_status === 'SYNC_STALE') return;

    const { job_id, comic_title, issue_number, slots, local_result } = job;

    console.log(`[premiumSync] syncing job ${job_id}`);
    await updateFinalizationStatus(job_id, 'SYNC_UPLOADING');
    await _updateCoverImportPairForJob(job, _inProgressStatusForJob(job), null);
    let fresh = (await getPremiumJob(job_id))!;
    _emit(fresh);

    // --- Step 1: Request presigned URLs for unuploaded slots ---
    const slotsToUpload = (Object.keys(slots) as PremiumSlot[]).filter(
        (s) => !slots[s]?.uploaded,
    );

    if (slotsToUpload.length > 0) {
        let presignResp;
        try {
            presignResp = await presignUploads({
                job_id,
                comic_title,
                issue_number,
                slots: slotsToUpload,
            });
        } catch (err) {
            console.warn(`[premiumSync] presign failed for ${job_id}:`, err);
            const message = String(err);
            await _parkOrRetryJob(job, message, 'queued');
            return;
        }

        // Update job_id from server (in case server generated one)
        if (presignResp.job_id !== job_id) {
            console.warn(`[premiumSync] server returned different job_id — using client job_id`);
        }

        // --- Step 2: Upload each image ---
        let uploadFailed = false;
        for (const slot of slotsToUpload) {
            const slotInfo = slots[slot];
            if (!slotInfo) continue;
            const presign = presignResp.presigned_urls[slot];
            if (!presign) continue;

            let attempt = 0;
            while (attempt < MAX_UPLOAD_ATTEMPTS) {
                try {
                    const blob = await _loadSlotImageAsBlob(job_id, slot, slotInfo);
                    if (!blob) throw new Error(`Image ${slot} not found in local storage`);
                    await uploadImageToPresignedUrl(presign.url, blob);
                    await setSlotUploaded(job_id, slot, presign.s3_key);
                    await _markSlotUploaded(slotInfo, presign.s3_key);
                    console.log(`[premiumSync] uploaded ${slot} → ${presign.s3_key}`);
                    break;
                } catch (err) {
                    attempt++;
                    console.warn(`[premiumSync] upload ${slot} attempt ${attempt} failed:`, err);
                    if (attempt >= MAX_UPLOAD_ATTEMPTS) {
                        const message = `Upload failed for slot ${slot}: ${err}`;
                        uploadFailed = true;
                        await _parkOrRetryJob(
                            job,
                            message,
                            message.includes('not found in local storage') ? 'failed' : 'queued',
                        );
                    }
                }
            }
            if (uploadFailed) break;
        }
        if (uploadFailed) return;
    }

    // Refresh job to get up-to-date s3 keys
    fresh = (await getPremiumJob(job_id))!;
    const imageS3Keys: Record<string, string> = {};
    for (const [s, slotInfo] of Object.entries(fresh.slots)) {
        if (slotInfo?.s3_key) imageS3Keys[s] = slotInfo.s3_key;
    }
    const sourceRefs = await _coverImportSourceRefsForJob(fresh);
    const localSummary = {
        ...(local_result
            ? {
                current_grade_estimate: local_result.current_grade_estimate,
                potential_grade_estimate: local_result.potential_grade_estimate,
                defect_count: local_result.derived_defects.length,
                confidence: local_result.confidence,
            }
            : {}),
        ...(Object.keys(sourceRefs).length > 0 ? { cover_import_source_refs: sourceRefs } : {}),
    };

    // --- Step 3: Finalize ---
    try {
        await finalizeJob({
            job_id,
            comic_title,
            issue_number,
            image_s3_keys: imageS3Keys,
            job_mode: job.job_mode ?? 'premium_grade',
            pipeline_action: job.pipeline_action ?? (job.job_mode === 'audit_single' ? 'auditing' : 'grading'),
            pipeline_version: job.pipeline_version,
            quality_acknowledgments: Object.fromEntries(
                Object.entries(fresh.slots).map(([slot, capture]) => [
                    slot,
                    Boolean(capture?.quality_gate?.acknowledged),
                ]),
            ),
            local_summary: Object.keys(localSummary).length > 0 ? localSummary : undefined,
        });
        await updateFinalizationStatus(job_id, 'SYNC_SUBMITTED');
        await _updateCoverImportPairForJob(job, _inProgressStatusForJob(job), null);
        fresh = (await getPremiumJob(job_id))!;
        _emit(fresh);
        console.log(`[premiumSync] finalize submitted for ${job_id}`);
        _ensurePolling(job_id);
    } catch (err) {
        console.warn(`[premiumSync] finalize failed for ${job_id}:`, err);
        const message = String(err);
        await _parkOrRetryJob(job, message, 'queued');
    }
}

// ---------------------------------------------------------------------------
// Poll a submitted/running job
// ---------------------------------------------------------------------------

function _ensurePolling(jobId: string): void {
    if (_pollingJobs.has(jobId)) return;
    _pollingJobs.add(jobId);
    _pollJob(jobId).finally(() => _pollingJobs.delete(jobId));
}

async function _pollJob(jobId: string): Promise<void> {
    const MAX_POLLS = 90; // ~3 min
    for (let i = 0; i < MAX_POLLS; i++) {
        if (i > 0) await new Promise((r) => setTimeout(r, POLL_INTERVAL_MS));
        try {
            const status = await getJobStatus(jobId);
            const localJob = await getPremiumJob(jobId);
            if (!localJob) return; // job was deleted locally

            if (status.status_final === 'FINAL_COMPLETE' && status.final_result) {
                await setFinalResult(jobId, status.final_result);
                if (localJob.job_mode !== 'audit_single' && localJob.pipeline_action !== 'auditing') {
                    void syncJobToCollection(jobId).then((item) => {
                        if (item) toast.success('Added to your Collection');
                    }).catch((error) => console.warn('[premiumSync] collection auto-save failed:', error));
                }
                await _updateCoverImportPairForJob(localJob, 'audit_ready', null);
                const fresh = (await getPremiumJob(jobId))!;
                _emit(fresh);
                console.log(`[premiumSync] FINAL_COMPLETE for ${jobId}`);
                return;
            }

            if (status.status_final === 'FINAL_FAILED') {
                await updateFinalizationStatus(jobId, 'FINAL_FAILED', status.error);
                await _updateCoverImportPairForJob(localJob, 'failed', status.error);
                const fresh = (await getPremiumJob(jobId))!;
                _emit(fresh);
                console.warn(`[premiumSync] FINAL_FAILED for ${jobId}: ${status.error}`);
                return;
            }

            if (
                status.status_final !== 'FINAL_RUNNING' &&
                status.status_final !== 'SYNC_SUBMITTED' &&
                await _reconcileFromTerminalSibling(localJob)
            ) {
                return;
            }

            // Still running — update progress in local record
            await savePremiumJob({
                ...localJob,
                finalization_status: status.status_final as SyncStatus,
                pipeline_action: status.pipeline_action ?? localJob.pipeline_action,
                triage_stage: status.triage_stage ?? undefined,
                triage_candidates_total: status.triage_candidates_total ?? undefined,
                triage_candidates_remaining: status.triage_candidates_remaining ?? undefined,
                updated_at: Date.now(),
            });
            await _updateCoverImportPairForJob(localJob, _inProgressStatusForJob(localJob), null);
            _emit((await getPremiumJob(jobId))!);
        } catch (err) {
            console.warn(`[premiumSync] poll error for ${jobId}:`, err);
            const localJob = await getPremiumJob(jobId);
            if (localJob && await _reconcileFromTerminalSibling(localJob)) {
                return;
            }
            if (localJob?.source === 'cover_import' && _isMissingServerJobError(err)) {
                const message = 'Backend job was removed before finalization completed.';
                await updateFinalizationStatus(jobId, 'SYNC_STALE', message);
                await _updateCoverImportPairForJob(localJob, 'failed', message);
                const fresh = await getPremiumJob(jobId);
                if (fresh) _emit(fresh);
                return;
            }
        }
    }
    // Timed out — will retry on next tick
    _pollingJobs.delete(jobId);
}

// ---------------------------------------------------------------------------
// Manually trigger sync for a specific job (called by UI)
// ---------------------------------------------------------------------------

export async function triggerSync(jobId: string): Promise<void> {
    const job = await getPremiumJob(jobId);
    if (!job) return;
    if (job.finalization_status === 'SYNC_STALE') return;
    if (await _reconcileFromTerminalSibling(job)) {
        return;
    }
    if (job.finalization_status === 'SYNC_PENDING' ||
        job.finalization_status === 'SYNC_UPLOADING') {
        await _syncJob(job);
    } else {
        _ensurePolling(jobId);
    }
}

// Export singleton-style API
export const premiumSyncWorker = { start, stop, subscribe, unsubscribe, triggerSync };
export default premiumSyncWorker;
