import { createHash } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { getCoverImportBatchState } from '../db/coverImportDB';
import { clearAllData } from '../db/db';
import { clearCoverBlobs } from './coverBlobStore';
import { createCoverImportBatch } from './coverImportService';
import { projectCoverImportSinglesToAudit } from './coverImportSinglesAuditService';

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

describe('coverImportSinglesAuditService', () => {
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
    Object.defineProperty(URL, 'createObjectURL', {
      configurable: true,
      value: vi.fn(() => 'blob:single-cover'),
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

  it('projects single-ready imports into single-view audit cases', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-single-audit',
      now: '2026-06-07T18:30:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      importMode: 'singles',
      files: [
        {
          name: 'unknown-a.jpg',
          relativePath: 'v2_highres_pairs/singles/batman-118/unknown-a.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
      ],
    });

    const result = await projectCoverImportSinglesToAudit(state, [], {
      now: '2026-06-07T18:31:00.000Z',
      idFactory: idFactory(),
    });

    expect(result.importedSingleCount).toBe(1);
    expect(result.cases).toHaveLength(1);
    expect(result.cases[0]).toMatchObject({
      id: `audit-single:${state.pairs[0].pair_id}`,
      title: 'batman 118 unknown a',
      view: 'front_flat',
      imageUrl: 'blob:single-cover',
      submittedCoverImageUri: `cover_blob:${state.items[0].blob_ref_id}`,
      pipelineVersion: 'single_side_audit_v1',
      proposals: [],
    });

    const stored = await getCoverImportBatchState('batch-single-audit');
    expect(stored?.pairs[0]).toMatchObject({
      status: 'audit_ready',
      audit_session_ids: [result.cases[0].id],
    });
    expect(stored?.events.at(-1)).toMatchObject({
      event_type: 'single_audit_case_created',
      after: { audit_session_id: result.cases[0].id },
    });
  });
});
