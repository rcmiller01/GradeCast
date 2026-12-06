import { createHash } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { clearAllData } from '../db/db';
import { fetchUploadedObjectBlob } from '../api/premiumJobsApi';
import {
  clearCoverBlobs,
  deleteCoverBlob,
  getCoverBlob,
  getCoverBlobStorageSummary,
  listCoverBlobs,
  loadCoverBlob,
  loadCoverBlobAsBlob,
  markCoverBlobUploaded,
  storeCoverBlob,
} from './coverBlobStore';

vi.mock('../api/premiumJobsApi', () => ({
  fetchUploadedObjectBlob: vi.fn(),
}));

const CACHE_NAME = 'cover-import-v1';

function bytes(value: ArrayBuffer | null): number[] {
  return value ? Array.from(new Uint8Array(value)) : [];
}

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

describe('coverBlobStore', () => {
  const cacheBuckets = new Map<string, Map<string, Response>>();
  const mockedFetchUploadedObjectBlob = vi.mocked(fetchUploadedObjectBlob);

  beforeEach(async () => {
    mockedFetchUploadedObjectBlob.mockReset();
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

  it('stores imported cover bytes with resumable metadata', async () => {
    const record = await storeCoverBlob({
      batchId: 'batch 1',
      itemId: 'item 1',
      side: 'front',
      originalFilename: 'Amazing Spider-Man 300 front.JPG',
      blob: makeBlob([1, 2, 3, 4], 'image/jpeg'),
      now: '2026-06-04T12:00:00.000Z',
    });

    expect(record).toMatchObject({
      id: 'batch_1:item_1:front',
      batch_id: 'batch 1',
      item_id: 'item 1',
      side: 'front',
      original_filename: 'Amazing Spider-Man 300 front.JPG',
      storage_backend: 'cache',
      size_bytes: 4,
      mime_type: 'image/jpeg',
      status: 'local',
      created_at: '2026-06-04T12:00:00.000Z',
    });
    expect(record.storage_path).toContain('cover-import/batch_1/item_1/front-');

    expect(bytes(await loadCoverBlob(record.id))).toEqual([1, 2, 3, 4]);
    expect(await listCoverBlobs('batch 1')).toHaveLength(1);
    expect(await getCoverBlobStorageSummary()).toMatchObject({
      total: 1,
      local: 1,
      uploaded: 0,
      missing: 0,
      bytes: 4,
    });
  });

  it('replaces the same batch item side without leaving duplicate cache entries', async () => {
    const first = await storeCoverBlob({
      batchId: 'batch-1',
      itemId: 'item-1',
      side: 'back',
      originalFilename: 'book back.jpg',
      blob: makeBlob([10, 11], 'image/jpeg'),
      now: '2026-06-04T12:00:00.000Z',
    });

    const second = await storeCoverBlob({
      batchId: 'batch-1',
      itemId: 'item-1',
      side: 'back',
      originalFilename: 'book back retry.jpg',
      blob: makeBlob([20, 21, 22], 'image/jpeg'),
      now: '2026-06-04T12:05:00.000Z',
    });

    expect(second.id).toBe(first.id);
    expect(second.created_at).toBe(first.created_at);
    expect(second.updated_at).toBe('2026-06-04T12:05:00.000Z');
    expect(bytes(await loadCoverBlob(second.id))).toEqual([20, 21, 22]);
    expect(await listCoverBlobs('batch-1')).toHaveLength(1);
    expect(cacheBuckets.get(CACHE_NAME)?.size).toBe(1);
  });

  it('marks uploaded blobs and deletes local bytes when cleaned up', async () => {
    const record = await storeCoverBlob({
      batchId: 'batch-2',
      itemId: 'item-2',
      side: 'front',
      originalFilename: 'front.png',
      blob: makeBlob([42], 'image/png'),
    });

    await markCoverBlobUploaded(record.id, 's3://comic-covers/batch-2/item-2/front.png', '2026-06-04T13:00:00.000Z');

    expect(await getCoverBlob(record.id)).toMatchObject({
      status: 'uploaded',
      uploaded_object_uri: 's3://comic-covers/batch-2/item-2/front.png',
      uploaded_at: '2026-06-04T13:00:00.000Z',
    });

    await deleteCoverBlob(record.id);

    expect(await getCoverBlob(record.id)).toBeUndefined();
    expect(cacheBuckets.get(CACHE_NAME)?.size ?? 0).toBe(0);
  });

  it('marks metadata missing when local bytes disappear', async () => {
    const record = await storeCoverBlob({
      batchId: 'batch-3',
      itemId: 'item-3',
      side: 'front',
      originalFilename: 'front.jpg',
      blob: makeBlob([7, 8, 9], 'image/jpeg'),
    });
    cacheBuckets.get(CACHE_NAME)?.clear();

    expect(await loadCoverBlob(record.id)).toBeNull();
    expect(await getCoverBlob(record.id)).toMatchObject({ status: 'missing' });
  });

  it('recovers uploaded blobs from the object store when local bytes disappear', async () => {
    const record = await storeCoverBlob({
      batchId: 'batch-4',
      itemId: 'item-4',
      side: 'back',
      originalFilename: 'back.jpg',
      blob: makeBlob([1, 2, 3], 'image/jpeg'),
    });
    await markCoverBlobUploaded(record.id, 'uploads/dev-user/job-1/book__back_cover__100.jpg');
    cacheBuckets.get(CACHE_NAME)?.clear();
    mockedFetchUploadedObjectBlob.mockResolvedValue(makeBlob([9, 8, 7], 'image/jpeg'));

    const recovered = await loadCoverBlobAsBlob(record.id);

    expect(mockedFetchUploadedObjectBlob).toHaveBeenCalledWith('uploads/dev-user/job-1/book__back_cover__100.jpg');
    expect(recovered ? bytes(await recovered.arrayBuffer()) : []).toEqual([9, 8, 7]);
    expect(await getCoverBlob(record.id)).toMatchObject({
      status: 'uploaded',
      uploaded_object_uri: 'uploads/dev-user/job-1/book__back_cover__100.jpg',
    });
  });
});
