import { beforeEach, describe, expect, it, vi } from 'vitest';
import { collectionApi } from '../api/collectionApi';
import { savePremiumJobToCollection } from '../api/premiumJobsApi';
import { getPremiumJob } from '../db/premiumJobDB';
import { syncJobToCollection, isFinalCollectionGrade } from './collectionSyncService';
import type { PremiumJobRecord } from '../types/premiumJob';
import type { CollectionItem } from '../types/collection';

const db = vi.hoisted(() => ({ get: vi.fn(), transaction: vi.fn(), store: { put: vi.fn(), delete: vi.fn() } }));
vi.mock('../api/collectionApi', () => ({ collectionApi: { get: vi.fn() } }));
vi.mock('../api/premiumJobsApi', () => ({ savePremiumJobToCollection: vi.fn() }));
vi.mock('../db/premiumJobDB', () => ({ getPremiumJob: vi.fn() }));
vi.mock('../db/db', () => ({ initDB: async () => db }));

beforeEach(() => {
    vi.resetAllMocks();
    db.transaction.mockReturnValue({ store: db.store, done: Promise.resolve() });
});
describe('confirmed collection synchronization', () => {
    it('rejects provisional and invalid grades, including completed pipeline envelopes', () => {
        expect(isFinalCollectionGrade({ grading_status: 'complete', grade_report: { grading_status: 'pending_audit', current_grade: 8 } })).toBe(false);
        expect(isFinalCollectionGrade({ grading_status: 'final', current_grade: 'NaN' })).toBe(false);
        expect(isFinalCollectionGrade({ grading_status: 'complete', grade_report: { grading_status: 'complete', current_grade: 8 } })).toBe(false);
        expect(isFinalCollectionGrade({ grading_status: 'final', grade_report: { grading_status: 'final', current_grade: 8 } })).toBe(true);
        expect(isFinalCollectionGrade({ grading_status: 'final', grade_report: { grading_status: 'final', current_grade: 8, audit_lock_required: true } })).toBe(false);
    });
    it('never writes a provisional grade or invokes generic collection creation', async () => {
        vi.mocked(getPremiumJob).mockResolvedValue({ finalization_status: 'FINAL_COMPLETE', final_result: { grading_status: 'pending_audit', current_grade: 8 } } as PremiumJobRecord);
        expect(await syncJobToCollection('job')).toBeNull();
        expect(savePremiumJobToCollection).not.toHaveBeenCalled();
        expect(db.transaction).not.toHaveBeenCalled();
    });
    it('uses the owner-verified canonical ID and preserves local notes on retries', async () => {
        vi.mocked(getPremiumJob).mockResolvedValue({ finalization_status: 'FINAL_COMPLETE', final_result: { grading_status: 'final', current_grade: 8 } } as PremiumJobRecord);
        vi.mocked(savePremiumJobToCollection).mockResolvedValue({ collection_item_id: 'server-id', user_id: 'owner' });
        vi.mocked(collectionApi.get).mockResolvedValue({ id: 'server-id', notes: '' } as CollectionItem);
        db.get.mockResolvedValue({ notes: 'My notes' });
        const item = await syncJobToCollection('job');
        expect(item).toMatchObject({ id: 'server-id', notes: 'My notes', premiumJob: { owner: 'owner', jobId: 'job' } });
        expect(db.store.delete).toHaveBeenCalledWith('premium:job');
    });
    it('does not claim a successful save on backend failure', async () => {
        vi.mocked(getPremiumJob).mockResolvedValue({ finalization_status: 'FINAL_COMPLETE', final_result: { grading_status: 'final', current_grade: 8 } } as PremiumJobRecord);
        vi.mocked(savePremiumJobToCollection).mockRejectedValue(new Error('unavailable'));
        await expect(syncJobToCollection('job')).rejects.toThrow('unavailable');
        expect(db.transaction).not.toHaveBeenCalled();
    });
});
