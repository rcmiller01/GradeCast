import { createHash } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { getCoverImportBatchState } from '../db/coverImportDB';
import { clearAllData } from '../db/db';
import { getPremiumJob } from '../db/premiumJobDB';
import { clearCoverBlobs, getCoverBlob } from './coverBlobStore';
import { createCoverImportBatch } from './coverImportService';
import {
  queueReadyCoverImportPairsForGrading,
  queueReadyCoverImportSinglesForAudit,
} from './coverImportGradingService';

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

describe('coverImportGradingService', () => {
  const cacheBuckets = new Map<string, Map<string, Response>>();

  beforeEach(async () => {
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
    await clearCoverBlobs();
    await clearAllData();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('creates front/back grading jobs from ready imported pairs', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-queue',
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

    const result = await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    expect(result.queuedCount).toBe(1);
    expect(result.failedCount).toBe(0);
    expect(result.state.batch.status).toBe('processing');
    expect(result.state.pairs[0]).toMatchObject({
      status: 'queued',
      premium_job_id: 'premium_bulk_job_1',
    });
    expect(result.state.events.at(-1)).toMatchObject({
      event_type: 'grading_job_created',
      pair_id: result.state.pairs[0].pair_id,
      after: { premium_job_id: 'premium_bulk_job_1', pipeline_action: 'grading' },
    });

    const storedState = await getCoverImportBatchState('batch-queue');
    expect(storedState?.pairs[0].status).toBe('queued');

    const job = await getPremiumJob('premium_bulk_job_1');
    expect(job).toMatchObject({
      job_id: 'premium_bulk_job_1',
      comic_title: 'batman 118',
      job_mode: 'premium_grade',
      pipeline_action: 'grading',
      finalization_status: 'SYNC_PENDING',
      pipeline_version: 'grading_bulk_import_v1',
    });
    expect(Object.keys(job?.slots ?? {}).sort()).toEqual(['back_cover', 'front_cover']);
    expect(job?.slots.front_cover).toMatchObject({
      slot: 'front_cover',
      storage_source: 'cover_blob',
      uploaded: false,
      content_type: 'image/jpeg',
      size_bytes: 3,
    });
    expect(job?.slots.back_cover).toMatchObject({
      slot: 'back_cover',
      storage_source: 'cover_blob',
      uploaded: false,
      content_type: 'image/jpeg',
      size_bytes: 3,
    });

    const frontBlob = await getCoverBlob(job?.slots.front_cover?.cover_blob_id ?? '');
    expect(frontBlob?.status).toBe('local');
  });

  it('creates audit-single audit jobs from imported singles', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-single-queue',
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

    const result = await queueReadyCoverImportSinglesForAudit(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    expect(result.queuedCount).toBe(1);
    expect(result.failedCount).toBe(0);
    expect(result.state.batch.status).toBe('processing');
    expect(result.state.pairs[0]).toMatchObject({
      status: 'queued',
      premium_job_id: 'premium_single_job_1',
    });
    expect(result.state.events.at(-1)).toMatchObject({
      event_type: 'audit_job_created',
      pair_id: result.state.pairs[0].pair_id,
      after: { premium_job_id: 'premium_single_job_1', pipeline_action: 'auditing' },
    });

    const job = await getPremiumJob('premium_single_job_1');
    expect(job).toMatchObject({
      job_id: 'premium_single_job_1',
      job_mode: 'audit_single',
      pipeline_action: 'auditing',
      finalization_status: 'SYNC_PENDING',
      pipeline_version: 'audit_single_bulk_import_v1',
    });
    expect(Object.keys(job?.slots ?? {})).toEqual(['back_cover']);
    expect(job?.slots.back_cover).toMatchObject({
      slot: 'back_cover',
      storage_source: 'cover_blob',
      uploaded: false,
      content_type: 'image/jpeg',
      size_bytes: 3,
    });
  });

  it('records retailer acknowledgment when queueing a warned image', async () => {
    const warning = {
      overall_score: 65,
      passed: false,
      issues: [{
        issue: 'shadow',
        severity: 'moderate' as const,
        score: 60,
        message: 'Uneven light.',
        details: {},
      }],
      recommendations: ['Use even light.'],
      metadata: {},
      verdict: 'warn' as const,
      allowed: false,
      requires_acknowledgment: true,
      acknowledged: false,
    };
    const state = await createCoverImportBatch({
      batchId: 'batch-warn-queue',
      now: '2026-07-23T12:00:00.000Z',
      idFactory: idFactory(),
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/x-men-1/front.jpg',
          blob: makeBlob([1], 'image/jpeg'),
          qualityGate: warning,
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/x-men-1/back.jpg',
          blob: makeBlob([2], 'image/jpeg'),
          qualityGate: { ...warning, verdict: 'pass' as const, allowed: true, issues: [] },
        },
      ],
    });

    const result = await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-07-23T12:01:00.000Z'),
      idFactory: idFactory(),
    });
    const job = await getPremiumJob(result.jobIds[0]);
    expect(job?.slots.front_cover?.quality_gate).toMatchObject({
      verdict: 'warn',
      allowed: true,
      acknowledged: true,
      acknowledgment_source: 'retailer_batch_queue',
    });
  });
});
