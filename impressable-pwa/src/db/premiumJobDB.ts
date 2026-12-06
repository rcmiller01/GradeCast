/**
 * Premium Job — IndexedDB persistence.
 *
 * IMPORTANT — storage rules:
 *   This store is a TEMPORARY CACHE ONLY.
 *   - Job metadata, sync status, and small result summaries → here.
 *   - Image bytes → OPFS (captureBuffer.ts), referenced by opfs_filename.
 *   - Authoritative job history → cloud backend (PostgreSQL via API).
 *
 * When a job reaches FINAL_COMPLETE, its final_result is cached here for
 * quick display.  It must be re-fetched from the server if this cache is
 * cleared.
 */

import { initDB } from './db';
import type { PremiumJobRecord, SyncStatus, PremiumSlot, CapturedSlot, LocalPremiumResult, FinalPremiumResult } from '../types/premiumJob';

const STALE_DISMISSABLE_STATUSES = new Set<SyncStatus>(['SYNC_PENDING', 'SYNC_UPLOADING']);

// ---------------------------------------------------------------------------
// CRUD
// ---------------------------------------------------------------------------

export async function savePremiumJob(job: PremiumJobRecord): Promise<void> {
    const db = await initDB();
    await db.put('premiumJobs', { ...job, updated_at: Date.now() });
}

export async function getPremiumJob(jobId: string): Promise<PremiumJobRecord | undefined> {
    const db = await initDB();
    return db.get('premiumJobs', jobId);
}

export async function getAllPremiumJobs(): Promise<PremiumJobRecord[]> {
    const db = await initDB();
    // Returns most-recent first
    let jobs: PremiumJobRecord[];
    try {
        jobs = await db.getAllFromIndex('premiumJobs', 'by-createdAt');
    } catch (error) {
        // Older browser databases can have the premiumJobs store without this
        // later-added index. Falling back keeps existing local queues syncable.
        if (!(error instanceof DOMException) || error.name !== 'NotFoundError') {
            throw error;
        }
        jobs = await db.getAll('premiumJobs');
        jobs.sort((a, b) => a.created_at - b.created_at);
    }
    return jobs.reverse();
}

export async function deletePremiumJob(jobId: string): Promise<void> {
    const db = await initDB();
    await db.delete('premiumJobs', jobId);
}

export async function clearCoverImportPremiumJobs(): Promise<number> {
    const db = await initDB();
    const jobs = await db.getAll('premiumJobs');
    const coverImportJobs = jobs.filter((job) => job.source === 'cover_import');
    await Promise.all(coverImportJobs.map((job) => db.delete('premiumJobs', job.job_id)));
    return coverImportJobs.length;
}

function jobIdFromAuditSessionId(auditSessionId: string): string | null {
    const match = /^audit:(.+):[^:]+$/.exec(auditSessionId);
    return match?.[1] ?? null;
}

export async function markCoverImportPremiumJobsAuditConsumedForSessions(
    auditSessionIds: string[],
    collectionItemId: string,
): Promise<number> {
    const jobIds = new Set(
        auditSessionIds
            .map(jobIdFromAuditSessionId)
            .filter((jobId): jobId is string => Boolean(jobId)),
    );
    if (jobIds.size === 0) return 0;

    const db = await initDB();
    const now = Date.now();
    let updated = 0;

    await Promise.all(Array.from(jobIds).map(async (jobId) => {
        const job = await db.get('premiumJobs', jobId);
        if (!job || job.source !== 'cover_import') return;
        await db.put('premiumJobs', {
            ...job,
            audit_consumed_at: now,
            audit_collection_item_id: collectionItemId,
            updated_at: now,
        });
        updated += 1;
    }));

    return updated;
}

export async function markStaleCoverImportJobsNotInActiveBatch(
    activeBatchId: string,
    activeJobIds: string[],
    reason = 'Marked stale from Bulk Import diagnostics.',
): Promise<number> {
    const db = await initDB();
    const activeJobIdSet = new Set(activeJobIds);
    const jobs = await db.getAll('premiumJobs');
    const staleJobs = jobs.filter((job) =>
        job.source === 'cover_import' &&
        STALE_DISMISSABLE_STATUSES.has(job.finalization_status) &&
        job.cover_import_batch_id !== activeBatchId &&
        !activeJobIdSet.has(job.job_id),
    );
    const now = Date.now();
    await Promise.all(staleJobs.map((job) => db.put('premiumJobs', {
        ...job,
        finalization_status: 'SYNC_STALE',
        last_error: reason,
        updated_at: now,
    })));
    return staleJobs.length;
}

// ---------------------------------------------------------------------------
// Partial updates (avoid loading + re-saving the entire record every time)
// ---------------------------------------------------------------------------

async function _patch(jobId: string, patch: Partial<PremiumJobRecord>): Promise<void> {
    const db = await initDB();
    const existing = await db.get('premiumJobs', jobId);
    if (!existing) return;
    await db.put('premiumJobs', { ...existing, ...patch, updated_at: Date.now() });
}

export async function updateFinalizationStatus(
    jobId: string,
    status: SyncStatus,
    error?: string,
): Promise<void> {
    const db = await initDB();
    const existing = await db.get('premiumJobs', jobId);
    if (!existing) return;
    await db.put('premiumJobs', {
        ...existing,
        finalization_status: status,
        last_error: error ?? existing.last_error,
        finalization_attempts:
            status === 'SYNC_UPLOADING'
                ? existing.finalization_attempts + 1
                : existing.finalization_attempts,
        updated_at: Date.now(),
    });
}

export async function setSlotUploaded(
    jobId: string,
    slot: PremiumSlot,
    s3Key: string,
): Promise<void> {
    const db = await initDB();
    const existing = await db.get('premiumJobs', jobId);
    if (!existing) return;
    const updatedSlots = {
        ...existing.slots,
        [slot]: {
            ...existing.slots[slot]!,
            s3_key: s3Key,
            uploaded: true,
        } as CapturedSlot,
    };
    await db.put('premiumJobs', { ...existing, slots: updatedSlots, updated_at: Date.now() });
}

export async function setLocalResult(
    jobId: string,
    result: LocalPremiumResult,
): Promise<void> {
    await _patch(jobId, { local_result: result, local_inference_status: 'complete' });
}

export async function setLocalInferenceStatus(
    jobId: string,
    status: 'idle' | 'running' | 'complete' | 'failed',
): Promise<void> {
    await _patch(jobId, { local_inference_status: status });
}

export async function setFinalResult(
    jobId: string,
    result: FinalPremiumResult,
): Promise<void> {
    await _patch(jobId, {
        final_result: result,
        ...(result.pipeline_action ? { pipeline_action: result.pipeline_action } : {}),
        finalization_status: 'FINAL_COMPLETE',
    });
}

// ---------------------------------------------------------------------------
// Queue queries
// ---------------------------------------------------------------------------

/** Return all jobs that are pending sync (not yet submitted, stale, or failed). */
export async function getPendingJobs(): Promise<PremiumJobRecord[]> {
    const all = await getAllPremiumJobs();
    return all.filter((j) =>
        j.finalization_status === 'SYNC_PENDING' ||
        j.finalization_status === 'SYNC_UPLOADING' ||
        j.finalization_status === 'SYNC_SUBMITTED' ||
        j.finalization_status === 'FINAL_RUNNING',
    );
}

/** Return all jobs actively polling server (submitted / running). */
export async function getPollingJobs(): Promise<PremiumJobRecord[]> {
    const all = await getAllPremiumJobs();
    return all.filter((j) =>
        j.finalization_status === 'SYNC_SUBMITTED' ||
        j.finalization_status === 'FINAL_RUNNING',
    );
}
