// Wanted comics are rows of the same collection on the server (alpha plan M2.5). They belong on the
// wantlist page, not among the comics a person owns.
import { expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { useCollection } from './useCollection';
import type { CollectionItem } from '../types/collection';

const comic = (id: string, collectionState: CollectionItem['collectionState']): CollectionItem =>
    ({ id, issue: `Comic ${id}`, collectionState, dateAdded: 1, notes: '', images: [] } as unknown as CollectionItem);

vi.mock('../storage/collectionDB', () => ({
    getAllCollectionItems: vi.fn(async () => [comic('owned', 'owned'), comic('wanted', 'wishlist'), comic('sold', 'disposed'), comic('old', undefined)]),
    collectionItemVisibleTo: () => true,
}));

it('leaves wanted comics out of the collection a person owns', async () => {
    const { result } = renderHook(() => useCollection('alice'));
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.items.map(item => item.id).sort()).toEqual(['old', 'owned', 'sold']);
});
