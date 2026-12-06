import { createHash } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  clearCoverImportRunCache,
  deleteCoverImportBatchState,
  getCoverImportBatchState,
  listCoverImportItems,
} from '../db/coverImportDB';
import { clearAllData } from '../db/db';
import { clearCoverBlobs } from './coverBlobStore';
import {
  CoverImportSelectionError,
  coverImportReferencesFromCoverImportItems,
  coverImportReferencesFromPremiumJobs,
  coverImportReferencesFromServerJobHistory,
  createCoverImportBatch,
  filterPreviouslyImportedCoverFiles,
  inferCoverSide,
  pairGroupKeyFor,
  prepareCoverImportSelection,
} from './coverImportService';
import type { PremiumJobRecord } from '../types/premiumJob';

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

describe('coverImportService', () => {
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

  it('infers sides and pair keys from filenames and side folders', () => {
    expect(inferCoverSide('Amazing Spider-Man 300 front.jpg')).toBe('front');
    expect(inferCoverSide('Amazing Spider-Man 300 back.jpg')).toBe('back');
    expect(inferCoverSide('Batman 118/front/IMG_1001.JPG')).toBe('front');
    expect(inferCoverSide('Batman 118/back/IMG_1002.JPG')).toBe('back');
    expect(inferCoverSide('Silver Surfer 4 front cover.jpg')).toBe('front');
    expect(inferCoverSide('Silver Surfer 4 back cover.jpg')).toBe('back');
    expect(pairGroupKeyFor('Batman 118/front/IMG_1001.JPG')).toBe('batman-118');
    expect(pairGroupKeyFor('Batman 118/back/IMG_1002.JPG')).toBe('batman-118');
    expect(pairGroupKeyFor('Silver Surfer 4 front cover.jpg')).toBe('silver-surfer-4');
    expect(pairGroupKeyFor('Silver Surfer 4 back cover.jpg')).toBe('silver-surfer-4');
    expect(pairGroupKeyFor('images/Fantastic Four 18/front.jpg')).toBe('fantastic-four-18');
    expect(pairGroupKeyFor('images/Fantastic Four 18/back.jpg')).toBe('fantastic-four-18');
    expect(pairGroupKeyFor('workflow/images/Fantastic Four 18/front.jpg')).toBe('fantastic-four-18');
  });

  it('creates a ready batch when each group has one front and one back', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-1',
      now: '2026-06-04T15:00:00.000Z',
      idFactory: idFactory(),
      files: [
        {
          name: 'Batman 118 front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'Batman 118 back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });

    expect(state.batch).toMatchObject({
      batch_id: 'batch-1',
      status: 'ready',
      imported_count: 2,
      paired_count: 1,
      failed_count: 0,
      needs_review_count: 0,
      storage_bytes: 6,
    });
    expect(state.items.map((item) => item.pair_status)).toEqual(['paired', 'paired']);
    expect(state.pairs).toHaveLength(1);
    expect(state.pairs[0]).toMatchObject({
      status: 'ready',
      pair_group_key: 'batman-118',
    });
    expect(state.pairs[0].front_item_id).toBeTruthy();
    expect(state.pairs[0].back_item_id).toBeTruthy();

    const stored = await getCoverImportBatchState('batch-1');
    expect(stored?.items).toHaveLength(2);
    expect(stored?.pairs[0].status).toBe('ready');
  });

  it('persists per-image quality and isolates blocked rows for re-shoot', async () => {
    const pass = {
      overall_score: 95,
      passed: true,
      issues: [],
      recommendations: [],
      metadata: {},
      verdict: 'pass' as const,
      allowed: true,
    };
    const block = {
      overall_score: 20,
      passed: false,
      issues: [{
        issue: 'glare',
        severity: 'severe' as const,
        score: 20,
        message: 'Severe glare.',
        details: {},
      }],
      recommendations: ['Re-shoot without glare.'],
      metadata: {},
      verdict: 'block' as const,
      allowed: false,
    };
    const state = await createCoverImportBatch({
      batchId: 'batch-quality-isolation',
      now: '2026-07-23T12:00:00.000Z',
      idFactory: idFactory(),
      files: [
        { name: 'Batman 1 front.jpg', blob: makeBlob([1], 'image/jpeg'), qualityGate: block },
        { name: 'Batman 1 back.jpg', blob: makeBlob([2], 'image/jpeg'), qualityGate: pass },
        { name: 'Batman 2 front.jpg', blob: makeBlob([3], 'image/jpeg'), qualityGate: pass },
        { name: 'Batman 2 back.jpg', blob: makeBlob([4], 'image/jpeg'), qualityGate: pass },
      ],
    });

    expect(state.batch).toMatchObject({
      status: 'needs_review',
      paired_count: 1,
      needs_review_count: 1,
      quality_pass_count: 3,
      quality_block_count: 1,
    });
    expect(state.pairs.map((pair) => pair.status).sort()).toEqual([
      'needs_review',
      'ready',
    ]);
    expect(state.pairs.find((pair) => pair.status === 'needs_review')?.last_error)
      .toContain('Re-shoot required');
    expect(state.items.find((item) => item.original_filename.includes('1 front'))?.quality_gate)
      .toMatchObject({ verdict: 'block', allowed: false });
  });

  it('keeps mixed raw and slab folder pairs separate', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-mixed-raw-slab',
      now: '2026-07-09T15:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'raw_asm300_front.jpg',
          relativePath: 'mixed/images/raw_asm300_front.jpg',
          blob: makeBlob([1], 'image/jpeg'),
        },
        {
          name: 'raw_asm300_back.jpg',
          relativePath: 'mixed/images/raw_asm300_back.jpg',
          blob: makeBlob([2], 'image/jpeg'),
        },
        {
          name: 'slab_action168_front.jpg',
          relativePath: 'mixed/images/slab_action168_front.jpg',
          blob: makeBlob([3], 'image/jpeg'),
        },
        {
          name: 'slab_action168_back.jpg',
          relativePath: 'mixed/images/slab_action168_back.jpg',
          blob: makeBlob([4], 'image/jpeg'),
        },
      ],
    });

    expect(state.batch).toMatchObject({
      status: 'ready',
      imported_count: 4,
      paired_count: 2,
      needs_review_count: 0,
    });
    expect(state.items.map((item) => item.pair_status)).toEqual([
      'paired',
      'paired',
      'paired',
      'paired',
    ]);
    expect(state.pairs.map((pair) => pair.pair_group_key).sort()).toEqual([
      'asm300',
      'slab-action168',
    ]);
  });

  it('pairs camera-style folder imports by parent comic folder', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-camera',
      now: '2026-06-04T15:05:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'IMG_1001.JPG',
          relativePath: 'Batman 118/front/IMG_1001.JPG',
          blob: makeBlob([1], 'image/jpeg'),
        },
        {
          name: 'IMG_1002.JPG',
          relativePath: 'Batman 118/back/IMG_1002.JPG',
          blob: makeBlob([2], 'image/jpeg'),
        },
      ],
    });

    expect(state.batch.status).toBe('ready');
    expect(state.items.map((item) => item.side)).toEqual(['front', 'back']);
    expect(state.items.map((item) => item.pair_group_key)).toEqual(['batman-118', 'batman-118']);
    expect(state.pairs[0]).toMatchObject({ status: 'ready', pair_group_key: 'batman-118' });
  });

  it('marks duplicate or ambiguous groups for review', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-review',
      now: '2026-06-04T15:10:00.000Z',
      idFactory: idFactory(),
      files: [
        { name: 'X-Men 1 front.jpg', blob: makeBlob([1], 'image/jpeg') },
        { name: 'X-Men 1 front retry.jpg', blob: makeBlob([2], 'image/jpeg') },
        { name: 'X-Men 1 back.jpg', blob: makeBlob([3], 'image/jpeg') },
      ],
    });

    expect(state.batch.status).toBe('needs_review');
    expect(state.batch.paired_count).toBe(0);
    expect(state.batch.needs_review_count).toBe(1);
    expect(state.items.map((item) => item.pair_status)).toEqual(['ambiguous', 'ambiguous', 'ambiguous']);
    expect(state.pairs.map((pair) => pair.status)).toEqual(['needs_review']);
  });

  it('fails cleanly when no importable cover images are present', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-empty',
      now: '2026-06-04T15:15:00.000Z',
      idFactory: idFactory(),
      files: [
        {
          name: 'notes.txt',
          blob: makeBlob([1, 2, 3], 'text/plain'),
        },
      ],
    });

    expect(state.batch).toMatchObject({
      status: 'failed',
      imported_count: 0,
      paired_count: 0,
      failed_count: 1,
      needs_review_count: 0,
      storage_bytes: 0,
    });
    expect(state.items).toHaveLength(0);
    expect(state.pairs).toHaveLength(0);
  });

  it('plans imports after skipping non-images so folder control files do not consume the cap', () => {
    const plan = prepareCoverImportSelection({
      sourceType: 'folder',
      cap: 2,
      files: [
        { name: 'README.md', relativePath: 'workflow_evidence_pairs/README.md', blob: makeBlob([1], 'text/markdown') },
        { name: 'manifest.json', relativePath: 'workflow_evidence_pairs/manifest.json', blob: makeBlob([2], 'application/json') },
        { name: 'front.jpg', relativePath: 'workflow_evidence_pairs/images/batman-118/front.jpg', blob: makeBlob([3], 'image/jpeg') },
        { name: 'back.jpg', relativePath: 'workflow_evidence_pairs/images/batman-118/back.jpg', blob: makeBlob([4], 'image/jpeg') },
      ],
    });

    expect(plan.files.map((file) => file.name)).toEqual(['front.jpg', 'back.jpg']);
    expect(plan.summary).toMatchObject({
      totalFiles: 4,
      skippedNonImages: 2,
      selectedFiles: 2,
      readyPairs: 1,
      reviewGroups: 0,
    });
  });

  it('filters files whose relative paths were already imported', () => {
    const files = [
      { name: 'unknown-a.jpg', relativePath: 'singles/batman-118/unknown-a.jpg', blob: makeBlob([1], 'image/jpeg') },
      { name: 'unknown-b.jpg', relativePath: 'singles/action-94/unknown-b.jpg', blob: makeBlob([2], 'image/jpeg') },
      { name: 'unknown-c.jpg', relativePath: 'singles/superman-91/unknown-c.jpg', blob: makeBlob([3], 'image/jpeg') },
    ];

    const result = filterPreviouslyImportedCoverFiles(files, [
      {
        original_filename: 'unknown-a.jpg',
        relative_path: 'singles/batman-118/unknown-a.jpg',
      },
      {
        original_filename: 'unknown-b.jpg',
        relative_path: 'singles\\action-94\\unknown-b.jpg',
      },
    ]);

    expect(result.skippedCount).toBe(2);
    expect(result.files.map((file) => file.relativePath)).toEqual([
      'singles/superman-91/unknown-c.jpg',
    ]);
  });

  it('filters staged files across different selected folder roots', () => {
    const files = [
      { name: 'unknown-a.jpg', relativePath: 'singles/batman-118/unknown-a.jpg', blob: makeBlob([1], 'image/jpeg') },
      { name: 'unknown-b.jpg', relativePath: 'incoming/singles/action-94/unknown-b.jpg', blob: makeBlob([2], 'image/jpeg') },
      { name: 'unknown-c.jpg', relativePath: 'incoming/singles/superman-91/unknown-c.jpg', blob: makeBlob([3], 'image/jpeg') },
      { name: 'front.jpg', relativePath: 'images/fantastic-four-18/front.jpg', blob: makeBlob([4], 'image/jpeg') },
    ];

    const result = filterPreviouslyImportedCoverFiles(files, [
      {
        original_filename: 'unknown-a.jpg',
        relative_path: 'v2_highres_pairs/singles/batman-118/unknown-a.jpg',
      },
      {
        original_filename: 'unknown-b.jpg',
        relative_path: 'singles/action-94/unknown-b.jpg',
      },
      {
        original_filename: 'front.jpg',
        relative_path: 'workflow_evidence_pairs/images/fantastic-four-18/front.jpg',
      },
    ]);

    expect(result.skippedPaths).toEqual([
      'singles/batman-118/unknown-a.jpg',
      'incoming/singles/action-94/unknown-b.jpg',
      'images/fantastic-four-18/front.jpg',
    ]);
    expect(result.files.map((file) => file.relativePath)).toEqual([
      'incoming/singles/superman-91/unknown-c.jpg',
    ]);
  });

  it('builds local item references only from successful cover-import pair states', () => {
    const items = [
      {
        item_id: 'item-failed',
        relative_path: 'singles/failed.jpg',
        original_filename: 'failed.jpg',
        sha256: 'aaaaaaaaaaaa0000000000000000000000000000000000000000000000000000',
      },
      {
        item_id: 'item-queued',
        relative_path: 'singles/queued.jpg',
        original_filename: 'queued.jpg',
        sha256: 'bbbbbbbbbbbb0000000000000000000000000000000000000000000000000000',
      },
      {
        item_id: 'item-audit-ready',
        relative_path: 'singles/audit-ready.jpg',
        original_filename: 'audit-ready.jpg',
        sha256: 'cccccccccccc0000000000000000000000000000000000000000000000000000',
      },
      {
        item_id: 'item-complete',
        relative_path: 'singles/complete.jpg',
        original_filename: 'complete.jpg',
        sha256: 'dddddddddddd0000000000000000000000000000000000000000000000000000',
      },
    ];

    const references = coverImportReferencesFromCoverImportItems(items, [
      {
        status: 'failed',
        single_item_id: 'item-failed',
        front_item_id: null,
        back_item_id: null,
      },
      {
        status: 'queued',
        single_item_id: 'item-queued',
        front_item_id: null,
        back_item_id: null,
      },
      {
        status: 'audit_ready',
        single_item_id: 'item-audit-ready',
        front_item_id: null,
        back_item_id: null,
      },
      {
        status: 'complete',
        single_item_id: 'item-complete',
        front_item_id: null,
        back_item_id: null,
      },
    ]);

    expect(references.map((reference) => reference.relative_path)).toEqual([
      'singles/audit-ready.jpg',
      'singles/complete.jpg',
    ]);

    const result = filterPreviouslyImportedCoverFiles([
      { name: 'failed.jpg', relativePath: 'singles/failed.jpg', blob: makeBlob([1], 'image/jpeg') },
      { name: 'queued.jpg', relativePath: 'singles/queued.jpg', blob: makeBlob([2], 'image/jpeg') },
      { name: 'audit-ready.jpg', relativePath: 'singles/audit-ready.jpg', blob: makeBlob([3], 'image/jpeg') },
      { name: 'complete.jpg', relativePath: 'singles/complete.jpg', blob: makeBlob([4], 'image/jpeg') },
    ], references);

    expect(result.skippedPaths).toEqual([
      'singles/audit-ready.jpg',
      'singles/complete.jpg',
    ]);
    expect(result.files.map((file) => file.relativePath)).toEqual([
      'singles/failed.jpg',
      'singles/queued.jpg',
    ]);
  });

  it('filters staged files only from completed premium cover-import job history', () => {
    const files = [
      {
        name: '2019_01_27_13_19_41_unknown_75f91e81ad3d.jpg',
        relativePath: 'incoming/singles/2019_01_27_13_19_41_unknown_75f91e81ad3d.jpg',
        blob: makeBlob([1], 'image/jpeg'),
      },
      {
        name: '2019_06_01_21_10_02_unknown_499319fc6104.jpg',
        relativePath: 'incoming/singles/2019_06_01_21_10_02_unknown_499319fc6104.jpg',
        blob: makeBlob([2], 'image/jpeg'),
      },
      {
        name: '2019_06_01_21_05_59_unknown_1bf4d1763a5f.jpg',
        relativePath: 'incoming/singles/2019_06_01_21_05_59_unknown_1bf4d1763a5f.jpg',
        blob: makeBlob([3], 'image/jpeg'),
      },
      {
        name: '2019_07_04_10_00_00_unknown_deadbeefcafe.jpg',
        relativePath: 'incoming/singles/2019_07_04_10_00_00_unknown_deadbeefcafe.jpg',
        blob: makeBlob([4], 'image/jpeg'),
      },
    ];
    const jobHistory = coverImportReferencesFromPremiumJobs([
      {
        source: 'cover_import',
        finalization_status: 'FINAL_COMPLETE',
        slots: {
          front_cover: {
            slot: 'front_cover',
            opfs_filename: 'cover_blob:old',
            storage_source: 'cover_blob',
            hash: '75f91e81ad3d0000000000000000000000000000000000000000000000000000',
            captured_at: 1781288182000,
            uploaded: true,
            content_type: 'image/jpeg',
            size_bytes: 100,
            s3_key: 'uploads/user/job/2019_01_27_13_19_41_unknown_75f91e81ad3d_#unknown_issue__front_cover__1781288182.jpg',
          },
        },
      } as PremiumJobRecord,
      {
        source: 'cover_import',
        finalization_status: 'FINAL_FAILED',
        slots: {
          front_cover: {
            slot: 'front_cover',
            opfs_filename: 'cover_blob:old-2',
            storage_source: 'cover_blob',
            hash: '499319fc61040000000000000000000000000000000000000000000000000000',
            captured_at: 1781288182000,
            uploaded: true,
            content_type: 'image/jpeg',
            size_bytes: 100,
            s3_key: 'uploads/user/job/2019_06_01_21_10_02_unknown_499319fc6104_#unknown_issue__front_cover__1781288182.jpg',
          },
        },
      } as PremiumJobRecord,
      {
        source: 'cover_import',
        finalization_status: 'FINAL_RUNNING',
        slots: {
          front_cover: {
            slot: 'front_cover',
            opfs_filename: 'cover_blob:old-3',
            storage_source: 'cover_blob',
            hash: 'deadbeefcafe0000000000000000000000000000000000000000000000000000',
            captured_at: 1781288182000,
            uploaded: true,
            content_type: 'image/jpeg',
            size_bytes: 100,
            s3_key: 'uploads/user/job/2019_07_04_10_00_00_unknown_deadbeefcafe_#unknown_issue__front_cover__1781288182.jpg',
          },
        },
      } as PremiumJobRecord,
      {
        source: 'premium_upload',
        finalization_status: 'FINAL_COMPLETE',
        slots: {
          front_cover: {
            slot: 'front_cover',
            opfs_filename: 'manual-premium-upload',
            hash: '1bf4d1763a5f0000000000000000000000000000000000000000000000000000',
            captured_at: 1781288182000,
            uploaded: true,
            content_type: 'image/jpeg',
            size_bytes: 100,
          },
        },
      } as PremiumJobRecord,
    ]);

    const result = filterPreviouslyImportedCoverFiles(files, jobHistory);

    expect(result.skippedPaths).toEqual([
      'incoming/singles/2019_01_27_13_19_41_unknown_75f91e81ad3d.jpg',
    ]);
    expect(result.files.map((file) => file.relativePath)).toEqual([
      'incoming/singles/2019_06_01_21_10_02_unknown_499319fc6104.jpg',
      'incoming/singles/2019_06_01_21_05_59_unknown_1bf4d1763a5f.jpg',
      'incoming/singles/2019_07_04_10_00_00_unknown_deadbeefcafe.jpg',
    ]);
  });

  it('filters v2_highres_singles files already present in server import history', () => {
    const files = [
      {
        name: 'unknown-75f91e81ad3d.jpg',
        relativePath: 'v2_highres_singles/singles/2019-01-27-13-19-41/unknown-75f91e81ad3d.jpg',
        blob: makeBlob([1], 'image/jpeg'),
      },
      {
        name: 'unknown-499319fc6104.jpg',
        relativePath: 'v2_highres_singles/singles/2019-06-01-21-10-02/unknown-499319fc6104.jpg',
        blob: makeBlob([2], 'image/jpeg'),
      },
      {
        name: 'unknown-1bf4d1763a5f.jpg',
        relativePath: 'v2_highres_singles/singles/2019-06-01-21-05-59/unknown-1bf4d1763a5f.jpg',
        blob: makeBlob([3], 'image/jpeg'),
      },
    ];
    const serverHistory = coverImportReferencesFromServerJobHistory([
      {
        status_final: 'FINAL_COMPLETE',
        image_s3_keys: {
          front_cover: 'uploads/user/job-a/2019_01_27_13_19_41_unknown_75f91e81ad3d_#unknown_issue__front_cover__1781301915.jpg',
        },
      },
      {
        status_final: 'FINAL_COMPLETE',
        image_s3_keys: {
          front_cover: 'uploads/user/job-b/2019_06_01_21_10_02_unknown_499319fc6104_#unknown_issue__front_cover__1781301915.jpg',
        },
      },
      {
        status_final: 'FINAL_FAILED',
        image_s3_keys: {
          front_cover: 'uploads/user/job-c/2019_06_01_21_05_59_unknown_1bf4d1763a5f_#unknown_issue__front_cover__1781301915.jpg',
        },
      },
    ]);

    const result = filterPreviouslyImportedCoverFiles(files, serverHistory);

    expect(result.skippedPaths).toEqual([
      'v2_highres_singles/singles/2019-01-27-13-19-41/unknown-75f91e81ad3d.jpg',
      'v2_highres_singles/singles/2019-06-01-21-10-02/unknown-499319fc6104.jpg',
    ]);
    expect(result.files.map((file) => file.relativePath)).toEqual([
      'v2_highres_singles/singles/2019-06-01-21-05-59/unknown-1bf4d1763a5f.jpg',
    ]);
  });

  it('filters server history by persisted source refs when upload keys are regenerated', () => {
    const sourceName = 'comic scraper 2026 6 13 comedy comics 1948 marvel 3 gd 1 8 41.jpg';
    const files = [
      {
        name: sourceName,
        relativePath: `incoming/singles/${sourceName}`,
        blob: makeBlob([1], 'image/jpeg'),
      },
      {
        name: 'comic scraper 2026 6 13 superman 91 gd 2 0 11.jpg',
        relativePath: 'incoming/singles/comic scraper 2026 6 13 superman 91 gd 2 0 11.jpg',
        blob: makeBlob([2], 'image/jpeg'),
      },
    ];
    const serverHistory = coverImportReferencesFromServerJobHistory([
      {
        status_final: 'FINAL_COMPLETE',
        image_s3_keys: {
          front_cover: 'uploads/user/job-a/comic_scraper_2026_6_13_comedy_comics_1948_marvel__#unknown_issue__front_cover__1781997930.jpg',
        },
        source_image_refs: {
          front_cover: {
            relative_path: sourceName,
            original_filename: sourceName,
            sha256: 'aaaaaaaaaaaa0000000000000000000000000000000000000000000000000000',
          },
        },
      },
    ]);

    const result = filterPreviouslyImportedCoverFiles(files, serverHistory);

    expect(result.skippedPaths).toEqual([`incoming/singles/${sourceName}`]);
    expect(result.files.map((file) => file.relativePath)).toEqual([
      'incoming/singles/comic scraper 2026 6 13 superman 91 gd 2 0 11.jpg',
    ]);
  });

  it('preserves item metadata without treating bare rows as skip history when clearing a visible batch', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-clear-history',
      now: '2026-06-07T18:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      importMode: 'singles',
      files: [
        {
          name: 'unknown-a.jpg',
          relativePath: 'v2_highres_pairs/singles/batman-118/unknown-a.jpg',
          blob: makeBlob([1], 'image/jpeg'),
        },
      ],
    });

    await deleteCoverImportBatchState(state.batch.batch_id, { preserveItemsForSkipHistory: true });

    expect(await getCoverImportBatchState(state.batch.batch_id)).toBeUndefined();
    const importedItems = await listCoverImportItems();
    const result = filterPreviouslyImportedCoverFiles([
      {
        name: 'unknown-a.jpg',
        relativePath: 'singles/batman-118/unknown-a.jpg',
        blob: makeBlob([1], 'image/jpeg'),
      },
    ], importedItems);

    expect(importedItems).toHaveLength(1);
    expect(result.skippedCount).toBe(0);
    expect(result.files).toHaveLength(1);
  });

  it('preserves item metadata without treating bare rows as skip history when clearing import run cache', async () => {
    await createCoverImportBatch({
      batchId: 'batch-clear-run-cache-history',
      now: '2026-06-07T18:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      importMode: 'singles',
      files: [
        {
          name: 'unknown-a.jpg',
          relativePath: 'v2_highres_pairs/singles/batman-118/unknown-a.jpg',
          blob: makeBlob([1], 'image/jpeg'),
        },
      ],
    });

    await clearCoverImportRunCache();

    expect(await getCoverImportBatchState('batch-clear-run-cache-history')).toBeUndefined();
    const importedItems = await listCoverImportItems();
    const result = filterPreviouslyImportedCoverFiles([
      {
        name: 'unknown-a.jpg',
        relativePath: 'singles/batman-118/unknown-a.jpg',
        blob: makeBlob([1], 'image/jpeg'),
      },
    ], importedItems);

    expect(importedItems).toHaveLength(1);
    expect(result.skippedCount).toBe(0);
    expect(result.files).toHaveLength(1);
  });

  it('rejects a staging root that includes paired images and singles', () => {
    expect(() => prepareCoverImportSelection({
      sourceType: 'folder',
      cap: 'all',
      files: [
        { name: 'front.jpg', relativePath: 'unique_db_seed/images/batman-118/front.jpg', blob: makeBlob([1], 'image/jpeg') },
        { name: 'back.jpg', relativePath: 'unique_db_seed/images/batman-118/back.jpg', blob: makeBlob([2], 'image/jpeg') },
        { name: 'unknown-a.jpg', relativePath: 'unique_db_seed/singles/batman-119/unknown-a.jpg', blob: makeBlob([3], 'image/jpeg') },
      ],
    })).toThrow(CoverImportSelectionError);
  });

  it('rejects folders with no ready front/back pairs', () => {
    expect(() => prepareCoverImportSelection({
      sourceType: 'folder',
      files: [
        { name: 'IMG_1001.JPG', relativePath: 'camera-roll/IMG_1001.JPG', blob: makeBlob([1], 'image/jpeg') },
        { name: 'IMG_1002.JPG', relativePath: 'camera-roll/IMG_1002.JPG', blob: makeBlob([2], 'image/jpeg') },
      ],
    })).toThrow('No ready front/back pairs were found');
  });

  it('imports staged singles as single-ready audit records', async () => {
    const plan = prepareCoverImportSelection({
      sourceType: 'folder',
      importMode: 'singles',
      cap: 2,
      files: [
        { name: 'README.md', relativePath: 'v2_highres_pairs/singles/README.md', blob: makeBlob([0], 'text/markdown') },
        { name: 'unknown-a.jpg', relativePath: 'v2_highres_pairs/singles/batman-118/unknown-a.jpg', blob: makeBlob([1], 'image/jpeg') },
        { name: 'unknown-b.jpg', relativePath: 'v2_highres_pairs/singles/action-94/unknown-b.jpg', blob: makeBlob([2], 'image/jpeg') },
        { name: 'unknown-c.jpg', relativePath: 'v2_highres_pairs/singles/superman-91/unknown-c.jpg', blob: makeBlob([3], 'image/jpeg') },
      ],
    });

    expect(plan.files.map((file) => file.name)).toEqual(['unknown-a.jpg', 'unknown-b.jpg']);
    expect(plan.summary).toMatchObject({
      skippedNonImages: 1,
      selectedFiles: 2,
      readyPairs: 0,
      readySingles: 2,
      cappedFiles: 1,
    });

    const state = await createCoverImportBatch({
      batchId: 'batch-singles',
      now: '2026-06-07T18:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      importMode: 'singles',
      files: plan.files,
    });

    expect(state.batch).toMatchObject({
      batch_id: 'batch-singles',
      import_mode: 'singles',
      status: 'ready',
      imported_count: 2,
      paired_count: 0,
      single_count: 2,
      needs_review_count: 0,
    });
    expect(state.items.map((item) => item.pair_status)).toEqual(['single', 'single']);
    expect(state.pairs).toHaveLength(2);
    expect(state.pairs.map((pair) => pair.status)).toEqual(['single_ready', 'single_ready']);
    expect(state.pairs.every((pair) => Boolean(pair.single_item_id))).toBe(true);
  });
});
