// Covers in the collection list (15 Nov). Robert, 14 Nov: "none of the images carry over". A comic from a
// capture has no image of its own on the list, so its row shows a small copy of the owner's front photo.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { CollectionListPage } from './CollectionListPage';
import type { CollectionItem } from '../types/collection';

const hook = vi.hoisted(() => ({
    items: [] as unknown[], refresh: vi.fn(), saveEdit: vi.fn(), retryEdit: vi.fn(), retryAll: vi.fn(), discardEdit: vi.fn(),
}));
const api = vi.hoisted(() => ({ frontCover: vi.fn(), list: vi.fn() }));
vi.mock('sonner', () => ({ toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn(), info: vi.fn() }) }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'alice' } }) }));
vi.mock('../hooks/useCollection', () => ({
    useCollection: () => ({ ...hook, loading: false, error: null, addItem: vi.fn(), updateGrade: vi.fn(), updatePurchaseInfo: vi.fn() }),
}));
vi.mock('../storage/collectionDB', () => ({ deleteCollectionItem: vi.fn(), deleteCollectionItems: vi.fn(), restoreComics: vi.fn() }));
vi.mock('../api/collectionApi', () => ({ collectionApi: { exportFile: vi.fn() } }));
vi.mock('../hooks/useAccountCapabilities', () => ({ useAccountCapabilities: () => ({ dealerImport: false }) }));
vi.mock('../api/marketValueApi', () => ({ marketValueApi: api }));

const item = (id: string, issue: string, over: Partial<CollectionItem> = {}): CollectionItem => ({
    id, issue, currentGrade: '9.0', potentialGrade: '9.0', defects: [], pressabilityScore: 0,
    roi: { currentValue: 0, potentialValue: 0, estimatedProfit: 0, priceSource: 'none', recommendation: 'unknown', isStale: false },
    estimatedProfit: 0, recommendation: 'unknown', dateAdded: 1, lastAnalyzed: 1, images: [], notes: '', ...over,
} as unknown as CollectionItem);
const rowOf = (name: string) => screen.getByRole('link', { name }).closest('tr') as HTMLElement;

beforeEach(() => {
    vi.clearAllMocks();
    api.list.mockResolvedValue(null);              // not an account that sees PriceCharting values
    api.frontCover.mockImplementation(async (id: string) => `blob:${id}`);
});

describe('covers on the collection list', () => {
    it('shows the owner\'s front photo for a captured comic and the comic\'s own image otherwise', async () => {
        hook.items = [
            item('cap', 'Marvel Age #116', { captureSubmissionId: 'sub-1' }),
            item('own', 'Thor #337', { images: ['data:image/png;base64,AAA'] }),
            item('typed', 'Hulk #340'),
        ];
        render(<MemoryRouter><CollectionListPage /></MemoryRouter>);
        expect(await within(rowOf('Marvel Age #116')).findByAltText('Marvel Age #116')).toHaveAttribute('src', 'blob:cap');
        expect(within(rowOf('Thor #337')).getByAltText('Thor #337')).toHaveAttribute('src', 'data:image/png;base64,AAA');
        expect(within(rowOf('Hulk #340')).queryByRole('img')).toBeNull();
        expect(api.frontCover).toHaveBeenCalledTimes(1);
        expect(api.frontCover).toHaveBeenCalledWith('cap', 'thumb');
    });
});
