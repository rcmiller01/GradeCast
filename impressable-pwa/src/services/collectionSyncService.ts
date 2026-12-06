import { collectionApi } from '../api/collectionApi';
import { savePremiumJobToCollection } from '../api/premiumJobsApi';
import { initDB } from '../db/db';
import { getPremiumJob } from '../db/premiumJobDB';
import type { CollectionItem } from '../types/collection';
import type { FinalPremiumResult } from '../types/premiumJob';

export function isFinalCollectionGrade(result: FinalPremiumResult | null | undefined): boolean {
    if (!result) return false;
    const report = result.grade_report;
    const grade = report?.current_grade ?? result.current_grade;
    const status = String(report?.grading_status ?? result.grading_status ?? '').toLowerCase();
    const completed = report
        ? status === 'final' && report.audit_lock_required !== true
        : status === 'final';
    return completed
        && grade !== null && grade !== undefined && grade !== ''
        && Number.isFinite(Number(grade)) && Number(grade) >= 0.5 && Number(grade) <= 10;
}

export async function syncJobToCollection(jobId: string): Promise<CollectionItem | null> {
    const job = await getPremiumJob(jobId);
    if (job?.finalization_status !== 'FINAL_COMPLETE' || !job.final_result) return null;
    if (job.job_mode === 'audit_single' || job.pipeline_action === 'auditing') return null;
    if (!isFinalCollectionGrade(job.final_result)) return null;

    // Completion of grading does not guarantee that the collection write
    // succeeded. Retry by job ID and use the server's canonical item ID.
    const saved = await savePremiumJobToCollection(jobId);
    const canonical = await collectionApi.get(saved.collection_item_id);
    if (!canonical) throw new Error('Saved collection item could not be loaded; retry is safe.');
    const db = await initDB();
    const existing = await db.get('collection', canonical.id);
    const item = {
        ...canonical,
        notes: existing?.notes ?? canonical.notes,
        premiumJob: { owner: saved.user_id, jobId },
    };
    const tx = db.transaction('collection', 'readwrite');
    await tx.store.put(item);
    await tx.store.delete(`premium:${jobId}`);
    await tx.done;
    return item;
}
