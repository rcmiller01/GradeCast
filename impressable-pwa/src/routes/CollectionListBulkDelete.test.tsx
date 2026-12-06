import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { CollectionListPage } from './CollectionListPage';
import type { CollectionItem } from '../types/collection';

const refresh = vi.hoisted(() => vi.fn());
const state = vi.hoisted(() => ({ items: [] as unknown[] }));
const storage = vi.hoisted(() => ({
    deleteCollectionItem: vi.fn(), deleteCollectionItems: vi.fn(), restoreComics: vi.fn(),
}));
const sonner = vi.hoisted(() => Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }));

vi.mock('sonner', () => ({ toast: sonner }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'alice' } }) }));
vi.mock('../components/CompletedCaptureReviews', () => ({ CompletedCaptureReviews: () => null }));
vi.mock('../hooks/useCollection', () => ({
    useCollection: () => ({ items: state.items, loading: false, error: null, refresh, addItem: vi.fn(), updateGrade: vi.fn(), updatePurchaseInfo: vi.fn() }),
}));
vi.mock('../storage/collectionDB', () => storage);

const item = (id: string, issue: string, value: number): CollectionItem => ({
    id, issue, currentGrade: '9.0', potentialGrade: '9.4', defects: [], pressabilityScore: 50,
    roi: { currentValue: value, potentialValue: value, estimatedProfit: 0, priceSource: 'static', recommendation: 'hold', isStale: false },
    estimatedProfit: 0, recommendation: 'hold', dateAdded: 1, lastAnalyzed: 1, images: [], notes: '',
} as unknown as CollectionItem);

const renderPage = () => render(<MemoryRouter><CollectionListPage /></MemoryRouter>);
// Each row also has its own Delete button, so find the one in the batch bar.
const batchDelete = () => within(screen.getByRole('region', { name: 'Selected comics' })).getByRole('button', { name: /^Delete/ });
const toastAction = () => (sonner.mock.calls.at(-1)?.[1] as { action: { onClick: () => void } }).action;

describe('Collection list bulk delete', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        refresh.mockResolvedValue(undefined);
        state.items = [item('a', 'Hulk #181', 9000), item('b', 'Thor #337', 250), item('c', 'Batman #404', 45)];
        storage.deleteCollectionItems.mockImplementation(async (ids: string[]) => ({ deleted: ids, skipped: [], deletedAt: 1, expiresAt: 2 }));
        storage.restoreComics.mockImplementation(async (ids: string[]) => Object.fromEntries(ids.map(id => [id, { restored: true, possibleDuplicate: false }])));
    });

    it('shows no batch bar until something is selected, then the count and no value', () => {
        renderPage();
        expect(screen.queryByRole('region', { name: 'Selected comics' })).toBeNull();
        fireEvent.click(screen.getByLabelText('Select Hulk #181'));
        fireEvent.click(screen.getByLabelText('Select Thor #337'));
        const bar = screen.getByRole('region', { name: 'Selected comics' });
        expect(within(bar).getByText('2 selected')).toBeTruthy();
        expect(bar.textContent).not.toMatch(/\$|FMV/);                         // prices are off for the alpha (M2.8)
    });

    it('two or more rows ask first, in words, and Cancel deletes nothing', async () => {
        renderPage();
        fireEvent.click(screen.getByLabelText('Select all'));
        fireEvent.click(screen.getByRole('button', { name: 'Delete…' }));
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByText('Delete 3 comics?')).toBeTruthy();
        expect(within(dialog).getByText('You can undo for 10 seconds, or restore from Recently deleted for 30 days.')).toBeTruthy();
        expect(within(dialog).getByText('Hulk #181')).toBeTruthy();
        fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
        expect(storage.deleteCollectionItems).not.toHaveBeenCalled();
    });

    it('confirming deletes them in one call and offers a 10 second Undo that restores them all', async () => {
        renderPage();
        fireEvent.click(screen.getByLabelText('Select Hulk #181'));
        fireEvent.click(screen.getByLabelText('Select Thor #337'));
        fireEvent.click(screen.getByLabelText('Select Batman #404'));
        fireEvent.click(screen.getByRole('button', { name: 'Delete…' }));
        const dialog = await screen.findByRole('dialog');
        fireEvent.click(within(dialog).getByRole('button', { name: 'Delete 3 comics' }));
        await waitFor(() => expect(storage.deleteCollectionItems).toHaveBeenCalledWith(['a', 'b', 'c'], 'alice'));
        await waitFor(() => expect(sonner).toHaveBeenCalled());
        const [message, options] = sonner.mock.calls.at(-1)!;
        expect(message).toBe('3 comics deleted · Hulk #181, Thor #337 +1 more');
        expect(options.duration).toBe(10_000);
        toastAction().onClick();
        await waitFor(() => expect(storage.restoreComics).toHaveBeenCalledWith(['a', 'b', 'c'], 'alice'));
        await waitFor(() => expect(sonner.success).toHaveBeenCalledWith('Restored 3 comics'));
    });

    it('one selected row deletes at once with no dialog', async () => {
        renderPage();
        fireEvent.click(screen.getByLabelText('Select Thor #337'));
        fireEvent.click(batchDelete());
        expect(screen.queryByRole('dialog')).toBeNull();
        await waitFor(() => expect(storage.deleteCollectionItems).toHaveBeenCalledWith(['b'], 'alice'));
        await waitFor(() => expect(sonner).toHaveBeenCalledWith('Thor #337 deleted', expect.anything()));
    });

    it('clears the selection after deleting', async () => {
        renderPage();
        fireEvent.click(screen.getByLabelText('Select Thor #337'));
        fireEvent.click(batchDelete());
        await waitFor(() => expect(screen.queryByRole('region', { name: 'Selected comics' })).toBeNull());
    });

    it('a failed delete shows the real message and leaves the selection for a retry', async () => {
        storage.deleteCollectionItems.mockRejectedValue(new Error('Deleting needs the grading node. Reconnect and try again.'));
        renderPage();
        fireEvent.click(screen.getByLabelText('Select Thor #337'));
        fireEvent.click(batchDelete());
        await waitFor(() => expect(sonner.error).toHaveBeenCalledWith('Deleting needs the grading node. Reconnect and try again.'));
        expect(screen.getByRole('region', { name: 'Selected comics' })).toBeTruthy();
    });

    it('says so when some were not deleted', async () => {
        storage.deleteCollectionItems.mockResolvedValue({ deleted: ['a'], skipped: ['b'], deletedAt: 1, expiresAt: 2 });
        renderPage();
        fireEvent.click(screen.getByLabelText('Select all'));
        fireEvent.click(screen.getByRole('button', { name: 'Delete…' }));
        fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete 3 comics' }));
        await waitFor(() => expect(sonner.error).toHaveBeenCalledWith('1 could not be deleted'));
    });
});

describe('Collection list: Possible duplicate tag', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        refresh.mockResolvedValue(undefined);
    });

    it('Undo says when a restored comic is a possible duplicate', async () => {
        state.items = [item('a', 'Hulk #181', 9000)];
        storage.deleteCollectionItems.mockResolvedValue({ deleted: ['a'], skipped: [], deletedAt: 1, expiresAt: 2 });
        storage.restoreComics.mockResolvedValue({ a: { restored: true, possibleDuplicate: true } });
        renderPage();
        fireEvent.click(screen.getByLabelText('Select Hulk #181'));
        fireEvent.click(within(screen.getByRole('region', { name: 'Selected comics' })).getByRole('button', { name: /^Delete/ }));
        await waitFor(() => expect(sonner).toHaveBeenCalled());
        (sonner.mock.calls.at(-1)?.[1] as { action: { onClick: () => void } }).action.onClick();
        await waitFor(() => expect(sonner.success).toHaveBeenCalledWith('Restored Hulk #181 · possible duplicate'));
    });

    it('tags exactly the rows the node flagged, in words', () => {
        state.items = [
            { ...item('a', 'Hulk #181', 9000), possibleDuplicate: true },
            { ...item('b', 'Hulk #181', 9000), possibleDuplicate: true },
            item('c', 'Batman #404', 45),
        ];
        renderPage();
        expect(screen.getAllByText('Possible duplicate')).toHaveLength(2);
        const batman = screen.getByText('Batman #404').closest('tr') as HTMLElement;
        expect(within(batman).queryByText('Possible duplicate')).toBeNull();
        expect(screen.getAllByText('Possible duplicate')[0].getAttribute('title')).toMatch(/same cert number/);
    });
});
