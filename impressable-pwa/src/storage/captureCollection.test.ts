import { beforeEach, describe, expect, it, vi } from 'vitest';
import { initDB } from '../db/db';
import { collectionApi } from '../api/collectionApi';
import { addCollectionItem, deleteCollectionItem, getAllCollectionItems, getCollectionItem,
  saveCaptureCollectionCopy, updateCollectionItem } from './collectionDB';
import type { CollectionItem } from '../types/collection';

vi.mock('../api/collectionApi', () => ({ collectionApi: {
  isOnline: vi.fn(async () => true), list: vi.fn(async () => []), add: vi.fn(), update: vi.fn(), delete: vi.fn(), get: vi.fn(),
} }));
const item = { id: 'unused', issue: 'Synthetic #1', dateAdded: 1, notes: 'Review notes',
  currentGrade: '', potentialGrade: '', images: [], defects: [] } as unknown as CollectionItem;

describe('account-local capture collection copies with the server online', () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    vi.mocked(collectionApi.list).mockResolvedValue([]);
    await (await initDB()).clear('collection');
  });

  it('atomically deduplicates repeated saves and never POSTs capture copies', async () => {
    await Promise.all([saveCaptureCollectionCopy('alice', 'one', item), saveCaptureCollectionCopy('alice', 'one', item)]);
    await saveCaptureCollectionCopy('alice', 'two', item);
    const copies = await getAllCollectionItems('alice');
    expect(copies.map(copy => copy.id).sort()).toEqual(['capture:alice:one', 'capture:alice:two']);
    expect(collectionApi.add).not.toHaveBeenCalled();
    await expect(addCollectionItem(copies[0])).rejects.toThrow('account-scoped');
  });

  it('keeps local edits and account isolation across save and server refresh', async () => {
    await saveCaptureCollectionCopy('alice', 'one', item);
    await saveCaptureCollectionCopy('bob', 'one', item);
    const copy = (await getAllCollectionItems('alice'))[0];
    await updateCollectionItem({ ...copy, notes: 'Edited locally' }, 'alice');
    await saveCaptureCollectionCopy('alice', 'one', item);
    vi.mocked(collectionApi.list).mockResolvedValue([{ ...item, id: 'server-id' }]);
    const refreshed = await getAllCollectionItems('alice');      // a fetch of the server's rows
    expect(refreshed.map(copy => copy.id)).toEqual(['server-id', 'capture:alice:one']);
    expect(refreshed[1].notes).toBe('Edited locally');
    expect((await getAllCollectionItems('bob')).map(copy => copy.id)).toEqual(['server-id', 'capture:bob:one']);
    expect((await getAllCollectionItems()).map(copy => copy.id)).toEqual(['server-id']);
    expect(await getCollectionItem(copy.id, 'bob')).toBeUndefined();
    await expect(updateCollectionItem(copy, 'bob')).rejects.toThrow('another account');
    await expect(deleteCollectionItem(copy.id, 'bob')).rejects.toThrow('another account');
    expect(collectionApi.update).not.toHaveBeenCalled();
    await deleteCollectionItem(copy.id, 'alice');
    expect(collectionApi.delete).not.toHaveBeenCalled();
  });

  it('preserves and isolates earlier preview copies, and never sends them to the server', async () => {
    await (await initDB()).put('collection', { ...item, id: 'capture:alice:old' });
    expect(await getAllCollectionItems('bob')).toEqual([]);
    expect((await getAllCollectionItems('alice'))[0].id).toBe('capture:alice:old');
    expect(collectionApi.add).not.toHaveBeenCalled();
  });

  it('requires an owner and capture ID and avoids separator collisions', async () => {
    await expect(saveCaptureCollectionCopy('', 'one', item)).rejects.toThrow();
    await expect(saveCaptureCollectionCopy('alice', '', item)).rejects.toThrow();
    await saveCaptureCollectionCopy('alice:extra', 'one', item);
    await saveCaptureCollectionCopy('alice', 'extra:one', item);
    expect((await getAllCollectionItems('alice')).map(copy => copy.id)).toEqual(['capture:alice:extra%3Aone']);
  });
});
