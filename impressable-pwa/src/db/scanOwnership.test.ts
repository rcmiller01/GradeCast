import { beforeEach, expect, it } from 'vitest';
import { clearScans, deleteScan, getScan, getScans, initDB, saveScan } from './db';
import type { AnalysisRecord } from '../types/dbTypes';
import { saveBatchState, getBatchState, getAllBatchStates, clearBatchState } from './db';
import * as dbModule from './db';

const scan = (id: string): AnalysisRecord => ({ id, timestamp: 1, imageThumbnail: 'synthetic',
  result: { defects: [] } as unknown as AnalysisRecord['result'], source: 'single', filename: null });
// Invoke the legacy-compatible boundary; the optional owner is the new contract.
const owned = {
  save: saveScan as (scan: AnalysisRecord, owner?: string) => Promise<void>,
  list: getScans as (owner?: string) => Promise<AnalysisRecord[]>,
  get: getScan as (id: string, owner?: string) => Promise<AnalysisRecord | undefined>,
  remove: deleteScan as (id: string, owner?: string) => Promise<void>,
  clear: clearScans as (owner?: string) => Promise<void>,
};
beforeEach(async () => { await (await initDB()).clear('scans'); });

it('scopes history listing and direct-ID reads, keeping legacy scans quarantined', async () => {
  await (await initDB()).put('scans', scan('legacy'));
  await owned.save(scan('alice'), 'alice'); await owned.save(scan('bob'), 'bob');
  expect((await owned.list('alice')).map(s => s.id)).toEqual(['alice']);
  expect((await owned.list('bob')).map(s => s.id)).toEqual(['bob']);
  expect(await owned.list()).toEqual([]);
  expect(await owned.get('alice', 'bob')).toBeUndefined();
  expect(await owned.get('legacy', 'alice')).toBeUndefined();
  expect(await (await initDB()).get('scans', 'legacy')).toBeDefined();
});

it('refuses deletion and overwrite of another owner and clears only the caller history', async () => {
  await (await initDB()).put('scans', scan('legacy'));
  await owned.save(scan('alice'), 'alice'); await owned.save(scan('bob'), 'bob');
  await expect(owned.remove('alice', 'bob')).rejects.toThrow('another account');
  await expect(owned.save(scan('alice'), 'bob')).rejects.toThrow('another account');
  await owned.clear('bob');
  expect(await owned.get('alice', 'alice')).toBeDefined();
  expect(await owned.list('bob')).toEqual([]);
  expect(await (await initDB()).get('scans', 'legacy')).toBeDefined();
});

it('requires an explicit owner for new history and destructive operations', async () => {
  await expect(owned.save(scan('unowned'))).rejects.toThrow('Sign in');
  await expect(owned.remove('any')).rejects.toThrow('Sign in');
  await expect(owned.clear()).rejects.toThrow('Sign in');
});

it('isolates the adjacent batch-history cache and preserves its unowned legacy rows', async () => {
  const db = await initDB(); await db.clear('batch_state');
  await db.put('batch_state', { id: 'current_batch', results: [], timestamp: 1 });
  const save = saveBatchState as (id: string, rows: never[], owner?: string) => Promise<void>;
  const get = getBatchState as (id: string, owner?: string) => ReturnType<typeof getBatchState>;
  const all = getAllBatchStates as (owner?: string) => ReturnType<typeof getAllBatchStates>;
  const clear = clearBatchState as (id: string, owner?: string) => Promise<void>;
  await save('current_batch', [], 'alice'); await save('current_batch', [], 'bob');
  expect(await get('current_batch')).toBeUndefined();
  expect(await all()).toEqual([]);
  await clear('current_batch', 'bob');
  expect(await get('current_batch', 'alice')).toBeDefined();
  expect(await get('current_batch', 'bob')).toBeUndefined();
  expect(await db.get('batch_state', 'current_batch')).toBeDefined();
});

it('lets a signed-in owner explicitly claim legacy unowned scans and batch rows', async () => {
  const db = await initDB(); await db.clear('batch_state');
  const { countUnownedHistory, claimUnownedHistory } = dbModule as typeof dbModule & {
    countUnownedHistory: () => Promise<{ scans: number; batches: number }>;
    claimUnownedHistory: (owner?: string) => Promise<{ scans: number; batches: number }>;
  };
  await db.put('scans', scan('legacy'));
  await db.put('batch_state', { id: 'current_batch', results: [], timestamp: 1 });
  await owned.save(scan('bob'), 'bob');
  expect(await countUnownedHistory()).toEqual({ scans: 1, batches: 1 });
  await expect(claimUnownedHistory()).rejects.toThrow('Sign in');
  expect(await claimUnownedHistory('alice')).toEqual({ scans: 1, batches: 1 });
  expect((await owned.list('alice')).map(s => s.id)).toEqual(['legacy']);
  expect(await getBatchState('current_batch', 'alice')).toBeDefined();
  expect(await db.get('batch_state', 'current_batch')).toBeUndefined();
  expect((await owned.list('bob')).map(s => s.id)).toEqual(['bob']);
  expect(await countUnownedHistory()).toEqual({ scans: 0, batches: 0 });
});

it('clears only the caller batch rows', async () => {
  const db = await initDB(); await db.clear('batch_state');
  const { clearBatchStates } = dbModule as typeof dbModule & { clearBatchStates: (owner?: string) => Promise<void> };
  await db.put('batch_state', { id: 'current_batch', results: [], timestamp: 1 });
  await saveBatchState('a', [], 'alice'); await saveBatchState('b', [], 'bob');
  await clearBatchStates('alice');
  expect(await getAllBatchStates('alice')).toEqual([]);
  expect(await getAllBatchStates('bob')).toHaveLength(1);
  expect(await db.get('batch_state', 'current_batch')).toBeDefined();
});
