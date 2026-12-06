import { createHash } from 'node:crypto';
import { waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { getCoverImportBatchState, updateCoverImportPair } from '../db/coverImportDB';
import { clearAllData } from '../db/db';
import { getPremiumJob, savePremiumJob } from '../db/premiumJobDB';
import { clearCoverBlobs, getCoverBlob } from './coverBlobStore';
import { createCoverImportBatch } from './coverImportService';
import {
  queueReadyCoverImportPairsForGrading,
  queueReadyCoverImportSinglesForAudit,
} from './coverImportGradingService';
import premiumSyncWorker from './premiumSyncWorker';
import type { FinalPremiumResult, PremiumJobRecord } from '../types/premiumJob';

const apiMocks = vi.hoisted(() => ({
  presignUploads: vi.fn(),
  uploadImageToPresignedUrl: vi.fn(),
  finalizeJob: vi.fn(),
  fetchUploadedObjectBlob: vi.fn(),
  getJobStatus: vi.fn(),
}));

vi.mock('../api/premiumJobsApi', () => apiMocks);

function makeBlob(value: number[], type: string): Blob {
  const blob = new Blob([new Uint8Array(value)], { type });
  Object.defineProperty(blob, 'arrayBuffer', {
    configurable: true,
    value: async () => new Uint8Array(value).buffer,
  });
  return blob;
}

function requestKey(input: RequestInfo | URL): string {
  if (typeof input === 'string') return input;
  if (input instanceof URL) return input.toString();
  return input.url;
}

function idFactory() {
  let index = 0;
  return () => `${++index}`;
}

function finalResult(jobId: string): FinalPremiumResult {
  return {
    schema_version: '1.0',
    job_id: jobId,
    pipeline: 'premium_stub',
    pipeline_version: 'grading_bulk_import_v1',
    generated_at: 1_780_000_000,
    comic_title: 'images batman 118',
    issue_number: '',
    slots_processed: ['front_cover', 'back_cover'],
    current_grade: 9.2,
    potential_grade: 9.4,
    grade_confidence: 0.8,
    grade_label: 'NM-',
    defects: [],
    defect_count: 0,
    pressable_defect_count: 0,
    vlm_assessment: {
      overall_impression: 'Clean imported copy.',
      page_quality: 'white',
      grade_modifier: 0,
      missed_defects: [],
      severity_overrides: [],
    },
    pressing_analysis: {
      recommendation: 'uncertain',
      pressable_defects: 0,
      non_pressable_defects: 0,
      grade_lift_estimate: 0,
    },
    bouncer_health: {
      m2f_selected: 0,
      m2f_kept: 0,
      m2f_rejected: 0,
      rejection_rate: 0,
    },
    is_stub: true,
  };
}

function premiumJob(overrides: Partial<PremiumJobRecord> = {}): PremiumJobRecord {
  const jobId = overrides.job_id ?? 'premium_stale_job_1';
  return {
    job_id: jobId,
    created_at: 1_780_000_000,
    updated_at: 1_780_000_000,
    comic_title: 'stale import',
    issue_number: '',
    comic_key: 'stale_import_#unknown',
    slots: {
      front_cover: {
        slot: 'front_cover',
        opfs_filename: 'front.jpg',
        storage_source: 'cover_blob',
        cover_blob_id: 'missing-cover-blob',
        hash: 'hash-front',
        captured_at: 1_780_000_000,
        uploaded: false,
        content_type: 'image/jpeg',
        size_bytes: 3,
      },
    },
    source: 'cover_import',
    job_mode: 'audit_single',
    pipeline_action: 'auditing',
    cover_import_batch_id: 'old-batch',
    cover_import_pair_id: 'old-pair',
    local_inference_status: 'idle',
    finalization_status: 'SYNC_PENDING',
    finalization_attempts: 0,
    pipeline_version: 'audit_single_bulk_import_v1',
    ...overrides,
  };
}

describe('premiumSyncWorker cover imports', () => {
  const cacheBuckets = new Map<string, Map<string, Response>>();

  beforeEach(async () => {
    Object.defineProperty(navigator, 'onLine', { configurable: true, value: true });
    Object.defineProperty(globalThis.crypto, 'subtle', {
      configurable: true,
      value: {
        digest: vi.fn(async (_algorithm: AlgorithmIdentifier, data: BufferSource) =>
          createHash('sha256').update(Buffer.from(data as ArrayBuffer)).digest(),
        ),
      },
    });

    vi.stubGlobal('caches', {
      open: vi.fn(async (cacheName: string) => {
        if (!cacheBuckets.has(cacheName)) {
          cacheBuckets.set(cacheName, new Map());
        }
        const bucket = cacheBuckets.get(cacheName);
        if (!bucket) throw new Error(`Missing cache bucket ${cacheName}`);
        return {
          put: vi.fn(async (input: RequestInfo | URL, response: Response) => {
            bucket.set(requestKey(input), response.clone());
          }),
          match: vi.fn(async (input: RequestInfo | URL) => {
            const response = bucket.get(requestKey(input));
            return response ? response.clone() : undefined;
          }),
          delete: vi.fn(async (input: RequestInfo | URL) => bucket.delete(requestKey(input))),
          keys: vi.fn(async () => Array.from(bucket.keys()).map((key) => new Request(key))),
        };
      }),
    });

    cacheBuckets.clear();
    apiMocks.presignUploads.mockReset();
    apiMocks.uploadImageToPresignedUrl.mockReset();
    apiMocks.finalizeJob.mockReset();
    apiMocks.getJobStatus.mockReset();
    apiMocks.uploadImageToPresignedUrl.mockResolvedValue(undefined);
    apiMocks.finalizeJob.mockResolvedValue({ job_id: 'premium_bulk_job_1', status: 'accepted' });
    await clearCoverBlobs();
    await clearAllData();
  });

  afterEach(() => {
    premiumSyncWorker.stop();
    vi.unstubAllGlobals();
  });

  it('uploads imported cover blobs and advances the source pair to audit ready', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-sync',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const jobId = 'premium_bulk_job_1';
    apiMocks.presignUploads.mockResolvedValue({
      job_id: jobId,
      comic_key: 'images batman 118_#unknown',
      required_slots: ['front_cover', 'back_cover'],
      presigned_urls: {
        front_cover: {
          url: 'https://uploads.test/front',
          s3_key: 's3://comic-covers/import/front.jpg',
          method: 'PUT',
          content_type: 'image/jpeg',
          expires_in: 900,
        },
        back_cover: {
          url: 'https://uploads.test/back',
          s3_key: 's3://comic-covers/import/back.jpg',
          method: 'PUT',
          content_type: 'image/jpeg',
          expires_in: 900,
        },
      },
    });
    apiMocks.getJobStatus.mockResolvedValue({
      job_id: jobId,
      user_id: 'test-user',
      status_final: 'FINAL_COMPLETE',
      stage_final: 'complete',
      progress_final: 1,
      error: '',
      comic_title: 'images batman 118',
      issue_number: '',
      image_s3_keys: {
        front_cover: 's3://comic-covers/import/front.jpg',
        back_cover: 's3://comic-covers/import/back.jpg',
      },
      result_s3_key: 's3://comic-covers/import/result.json',
      pipeline_version: 'grading_bulk_import_v1',
      job_mode: 'premium_grade',
      pipeline_action: 'grading',
      created_at: 1_780_000_000,
      updated_at: 1_780_000_001,
      final_result: finalResult(jobId),
    });

    await premiumSyncWorker.triggerSync(jobId);

    expect(apiMocks.presignUploads).toHaveBeenCalledWith(expect.objectContaining({
      job_id: jobId,
      slots: ['front_cover', 'back_cover'],
    }));
    expect(apiMocks.uploadImageToPresignedUrl).toHaveBeenCalledTimes(2);
    expect(apiMocks.finalizeJob).toHaveBeenCalledWith(expect.objectContaining({
      job_id: jobId,
      image_s3_keys: {
        front_cover: 's3://comic-covers/import/front.jpg',
        back_cover: 's3://comic-covers/import/back.jpg',
      },
    }));

    await waitFor(async () => {
      const storedState = await getCoverImportBatchState('batch-sync');
      expect(storedState?.pairs[0].status).toBe('audit_ready');
    });

    const job = await getPremiumJob(jobId);
    expect(job?.finalization_status).toBe('FINAL_COMPLETE');
    expect(job?.slots.front_cover?.uploaded).toBe(true);
    expect(job?.slots.back_cover?.uploaded).toBe(true);

    const frontBlob = await getCoverBlob(job?.slots.front_cover?.cover_blob_id ?? '');
    const backBlob = await getCoverBlob(job?.slots.back_cover?.cover_blob_id ?? '');
    expect(frontBlob).toMatchObject({
      status: 'uploaded',
      uploaded_object_uri: 's3://comic-covers/import/front.jpg',
    });
    expect(backBlob).toMatchObject({
      status: 'uploaded',
      uploaded_object_uri: 's3://comic-covers/import/back.jpg',
    });
  });

  it('uploads imported singles with audit_single finalization mode', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-single-sync',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      importMode: 'singles',
      files: [
        {
          name: 'back.jpg',
          relativePath: 'workflow/singles/batman-118/back.jpg',
          blob: makeBlob([7, 8, 9], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportSinglesForAudit(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const jobId = 'premium_single_job_1';
    apiMocks.presignUploads.mockResolvedValue({
      job_id: jobId,
      comic_key: 'singles batman 118_#unknown',
      required_slots: ['back_cover'],
      presigned_urls: {
        back_cover: {
          url: 'https://uploads.test/back',
          s3_key: 's3://comic-covers/import/back-single.jpg',
          method: 'PUT',
          content_type: 'image/jpeg',
          expires_in: 900,
        },
      },
    });
    apiMocks.getJobStatus.mockResolvedValue({
      job_id: jobId,
      user_id: 'test-user',
      status_final: 'FINAL_COMPLETE',
      stage_final: 'complete',
      progress_final: 1,
      error: '',
      comic_title: 'singles batman 118',
      issue_number: '',
      image_s3_keys: {
        back_cover: 's3://comic-covers/import/back-single.jpg',
      },
      result_s3_key: 's3://comic-covers/import/result.json',
      pipeline_version: 'audit_single_bulk_import_v1',
      job_mode: 'audit_single',
      pipeline_action: 'auditing',
      created_at: 1_780_000_000,
      updated_at: 1_780_000_001,
      final_result: {
        ...finalResult(jobId),
        pipeline_action: 'auditing',
        grade_scope: 'audit_only',
        grading_status: 'not_requested',
        pipeline_version: 'audit_single_bulk_import_v1',
        slots_processed: ['back_cover'],
      },
    });

    await premiumSyncWorker.triggerSync(jobId);

    expect(apiMocks.presignUploads).toHaveBeenCalledWith(expect.objectContaining({
      job_id: jobId,
      slots: ['back_cover'],
    }));
    expect(apiMocks.uploadImageToPresignedUrl).toHaveBeenCalledTimes(1);
    expect(apiMocks.finalizeJob).toHaveBeenCalledWith(expect.objectContaining({
      job_id: jobId,
      job_mode: 'audit_single',
      pipeline_action: 'auditing',
      pipeline_version: 'audit_single_bulk_import_v1',
      image_s3_keys: {
        back_cover: 's3://comic-covers/import/back-single.jpg',
      },
      local_summary: expect.objectContaining({
        cover_import_source_refs: {
          back_cover: expect.objectContaining({
            relative_path: 'workflow/singles/batman-118/back.jpg',
            original_filename: 'back.jpg',
            sha256: expect.stringMatching(/^[a-f0-9]{64}$/),
            s3_key: 's3://comic-covers/import/back-single.jpg',
          }),
        },
      }),
    }));

    await waitFor(async () => {
      const storedState = await getCoverImportBatchState('batch-single-sync');
      expect(storedState?.pairs[0].status).toBe('audit_ready');
    });
  });

  it('reconciles a stale submitted cover import job from a terminal sibling job', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-stale-sync',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      importMode: 'singles',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/singles/batman-118/front.jpg',
          blob: makeBlob([10, 11, 12], 'image/jpeg'),
        },
      ],
    });
    const queued = await queueReadyCoverImportSinglesForAudit(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });
    const pairId = queued.state.pairs[0].pair_id;
    const staleJobId = 'premium_single_job_1';
    const terminalJobId = 'premium_single_job_terminal';
    const staleJob = await getPremiumJob(staleJobId);
    expect(staleJob).toBeDefined();

    await savePremiumJob({
      ...staleJob!,
      finalization_status: 'SYNC_SUBMITTED',
    });
    await updateCoverImportPair(pairId, {
      status: 'auditing',
      premium_job_id: staleJobId,
    });
    await savePremiumJob({
      ...staleJob!,
      job_id: terminalJobId,
      finalization_status: 'FINAL_COMPLETE',
      final_result: {
        ...finalResult(terminalJobId),
        pipeline_action: 'auditing',
        grade_scope: 'audit_only',
        grading_status: 'not_requested',
        pipeline_version: 'audit_single_bulk_import_v1',
        slots_processed: ['front_cover'],
      },
      updated_at: staleJob!.updated_at + 1,
    });
    apiMocks.getJobStatus.mockRejectedValue(new Error('Job not found'));

    await premiumSyncWorker.triggerSync(staleJobId);

    await waitFor(async () => {
      const storedState = await getCoverImportBatchState('batch-stale-sync');
      expect(storedState?.pairs[0]).toMatchObject({
        status: 'audit_ready',
        premium_job_id: terminalJobId,
        last_error: null,
      });
    });

  const reconciledStaleJob = await getPremiumJob(staleJobId);
  expect(reconciledStaleJob?.finalization_status).toBe('FINAL_COMPLETE');
  });

  it('parks deleted backend cover import jobs as sync stale', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-deleted-backend-job',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      importMode: 'singles',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/singles/batman-119/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
      ],
    });
    const queued = await queueReadyCoverImportSinglesForAudit(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });
    const jobId = 'premium_single_job_1';
    const job = await getPremiumJob(jobId);
    expect(job).toBeDefined();

    await savePremiumJob({
      ...job!,
      finalization_status: 'SYNC_SUBMITTED',
    });
    await updateCoverImportPair(queued.state.pairs[0].pair_id, {
      status: 'auditing',
      premium_job_id: jobId,
    });
    apiMocks.getJobStatus.mockRejectedValue(new Error(`Job '${jobId}' not found`));

    await premiumSyncWorker.triggerSync(jobId);

    await waitFor(async () => {
      const storedJob = await getPremiumJob(jobId);
      const storedState = await getCoverImportBatchState('batch-deleted-backend-job');
      expect(storedJob?.finalization_status).toBe('SYNC_STALE');
      expect(storedJob?.last_error).toContain('Backend job was removed');
      expect(storedState?.pairs[0].status).toBe('failed');
    });
  });

  it('parks retry-exhausted pending jobs as sync stale', async () => {
    const jobId = 'premium_retry_budget_job';
    await savePremiumJob(premiumJob({
      job_id: jobId,
      finalization_attempts: 4,
    }));
    apiMocks.presignUploads.mockRejectedValue(new Error('presign service unavailable'));

    await premiumSyncWorker.triggerSync(jobId);

    const parked = await getPremiumJob(jobId);
    expect(apiMocks.presignUploads).toHaveBeenCalledTimes(1);
    expect(parked?.finalization_status).toBe('SYNC_STALE');
    expect(parked?.finalization_attempts).toBe(5);
    expect(parked?.last_error).toContain('Sync parked after 5 attempts');
    expect(parked?.last_error).toContain('presign service unavailable');
  });

  it('skips sync stale jobs when triggered again', async () => {
    const jobId = 'premium_already_stale_job';
    await savePremiumJob(premiumJob({
      job_id: jobId,
      finalization_status: 'SYNC_STALE',
      finalization_attempts: 5,
      last_error: 'Dismissed as stale from Bulk Import diagnostics.',
    }));

    await premiumSyncWorker.triggerSync(jobId);

    const stored = await getPremiumJob(jobId);
    expect(apiMocks.presignUploads).not.toHaveBeenCalled();
    expect(apiMocks.finalizeJob).not.toHaveBeenCalled();
    expect(stored?.finalization_status).toBe('SYNC_STALE');
    expect(stored?.last_error).toBe('Dismissed as stale from Bulk Import diagnostics.');
  });
});
