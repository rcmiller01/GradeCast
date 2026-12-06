import { renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { useCollection } from './useCollection';
import { getAllCollectionItems } from '../storage/collectionDB';
import type { CollectionItem } from '../types/collection';

vi.mock('../storage/collectionDB', async original => ({
  ...await original<typeof import('../storage/collectionDB')>(), getAllCollectionItems: vi.fn(),
}));

describe('capture collection account changes', () => {
  it('does not let a slow previous-account response repopulate the new account', async () => {
    let resolveOld!: (items: CollectionItem[]) => void;
    vi.mocked(getAllCollectionItems).mockImplementation(owner => owner === 'alice'
      ? new Promise(resolve => { resolveOld = resolve; }) : Promise.resolve([]));
    const { result, rerender } = renderHook(({ owner }) => useCollection(owner), { initialProps: { owner: 'alice' } });
    rerender({ owner: 'bob' });
    await waitFor(() => expect(result.current.loading).toBe(false));
    resolveOld([{ id: 'capture:alice:one', dateAdded: 1 } as CollectionItem]);
    await waitFor(() => expect(result.current.items).toEqual([]));
    expect(getAllCollectionItems).toHaveBeenCalledWith('bob');
  });
});
