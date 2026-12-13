// A comic's own page (alpha plan M2.4, gap G13): what it is, its grade and where the grade came from,
// what the owner entered, and Delete with Undo. Until now the web had only the list.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { CollectionDetailPage } from './CollectionDetailPage';
import type { CollectionItem } from '../types/collection';

const storage = vi.hoisted(() => ({
    loadCollectionItem: vi.fn(), saveCollectionEdit: vi.fn(), retryCollectionEdit: vi.fn(), discardCollectionEdit: vi.fn(),
    deleteCollectionItem: vi.fn(), restoreComics: vi.fn(),
}));
const announce = vi.hoisted(() => vi.fn());
const sonner = vi.hoisted(() => Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }));
vi.mock('sonner', () => ({ toast: sonner }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'alice' } }) }));
vi.mock('../storage/collectionDB', () => storage);
vi.mock('../hooks/useRecentlyDeleted', () => ({ announceRecentlyDeletedChange: announce }));
const covers = vi.hoisted(() => ({ frontCover: vi.fn(), get: vi.fn(), list: vi.fn() }));
vi.mock('../api/marketValueApi', () => ({ marketValueApi: covers }));

const comic = (over: Partial<CollectionItem> = {}): CollectionItem => ({
    id: 'c1', issue: 'The Incredible Hulk #181', title: 'The Incredible Hulk', issueNumber: '181', publisher: 'Marvel', year: 1974,
    currentGrade: '6.5', potentialGrade: '6.5', gradeSource: 'ai_premium', captureSubmissionId: 'sub-9',
    defects: [], pressabilityScore: 0, estimatedProfit: 0, recommendation: 'unknown', dateAdded: Date.parse('2026-11-02T10:00:00Z'),
    lastAnalyzed: 1, images: [], notes: 'bought at the show', purchasePrice: 40, location: 'Box 2',
    roi: { currentValue: 0, potentialValue: 0, estimatedProfit: 0, priceSource: 'none', recommendation: 'unknown', isStale: false },
    ...over,
} as CollectionItem);

function open(id = 'c1') {
    return render(<MemoryRouter initialEntries={[`/collection/${encodeURIComponent(id)}`]}><Routes>
        <Route path="/collection/:id" element={<CollectionDetailPage />} />
        <Route path="/collection/list" element={<h1>The list</h1>} />
        <Route path="/collection/deleted" element={<h1>Recently deleted</h1>} />
        <Route path="/results/:submissionId" element={<h1>The result</h1>} />
    </Routes></MemoryRouter>);
}
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => {
    vi.clearAllMocks();
    storage.loadCollectionItem.mockResolvedValue(comic());
    covers.frontCover.mockResolvedValue(null);
    covers.get.mockResolvedValue(null);          // not an account that sees PriceCharting values
});

describe('a comic\'s own page', () => {
    it('shows what the comic is, its grade and where the grade came from', async () => {
        open();
        expect(await screen.findByRole('heading', { level: 1, name: 'The Incredible Hulk #181' })).toBeInTheDocument();
        expect(storage.loadCollectionItem).toHaveBeenCalledWith('c1', 'alice');
        expect(screen.getByText('Marvel · 1974')).toBeInTheDocument();
        expect(screen.getByLabelText('Grade')).toHaveTextContent('6.5');
        expect(screen.getByText('From your audit')).toBeInTheDocument();
        expect(screen.getByRole('link', { name: 'See the grade and the damage list' })).toHaveAttribute('href', '/results/sub-9');
        expect(screen.getByText('Added').nextElementSibling).toHaveTextContent('Nov 2, 2026');
        expect(screen.getByLabelText('What you paid')).toHaveValue('40');
        expect(screen.getByLabelText('Where you keep it')).toHaveValue('Box 2');
        expect(screen.getByLabelText('Notes')).toHaveValue('bought at the show');
        expect(screen.queryByText(/FMV|value/i)).toBeNull();                       // prices are off for the alpha
    });

    it('shows the old grade only as previous and keeps its price off the open review', async () => {
        storage.loadCollectionItem.mockResolvedValue(comic({ previousGrade: '6.5', currentGrade: '', potentialGrade: '' }));
        open();
        const grade = await screen.findByLabelText('Grade');
        expect(grade).toHaveTextContent('Previous grade 6.5');
        expect(grade).toHaveTextContent('Review in progress');
        expect(screen.getByRole('link', { name: 'View review' })).toHaveAttribute('href', '/audit-queue/sub-9');
        expect(covers.get).not.toHaveBeenCalled();
    });

    it('says so when there is no grade yet, without a link that leads nowhere', async () => {
        storage.loadCollectionItem.mockResolvedValue(comic({ currentGrade: '', gradeSource: undefined, captureSubmissionId: undefined }));
        open();
        expect(await screen.findByLabelText('Grade')).toHaveTextContent('Not graded yet');
        expect(screen.queryByRole('link', { name: 'See the grade and the damage list' })).toBeNull();
    });

    it('marks a possible duplicate in words', async () => {
        storage.loadCollectionItem.mockResolvedValue(comic({ possibleDuplicate: true, certNumber: '4001-555-001' }));
        open();
        expect(await screen.findByText('Possible duplicate')).toBeInTheDocument();
        expect(screen.getByText(/another comic in your collection has the same certification number/i)).toBeInTheDocument();
        expect(screen.getByText('4001-555-001')).toBeInTheDocument();
    });

    it('opens a comic whose id needs escaping in an address', async () => {
        open('capture:alice:s1');
        await screen.findByRole('heading', { level: 1 });
        expect(storage.loadCollectionItem).toHaveBeenCalledWith('capture:alice:s1', 'alice');
    });
});

describe('changing what you entered', () => {
    it('has nothing to save until something changes, then saves only what changed', async () => {
        storage.saveCollectionEdit.mockResolvedValue({ saved: true, item: comic({ purchasePrice: 55, notes: '' }) });
        open();
        const save = await screen.findByRole('button', { name: 'Save changes' });
        expect(save).toBeDisabled();
        type('What you paid', '55');
        type('Notes', '');
        expect(save).toBeEnabled();
        fireEvent.click(save);
        await waitFor(() => expect(storage.saveCollectionEdit).toHaveBeenCalledWith('c1', { purchasePrice: 55, notes: '' }, 'alice'));
        expect(await screen.findByRole('status')).toHaveTextContent('Saved');
        expect(screen.getByRole('button', { name: 'Save changes' })).toBeDisabled();
    });

    it('clears a price with an empty box, and will not send one that is not a number', async () => {
        storage.saveCollectionEdit.mockResolvedValue({ saved: true, item: comic({ purchasePrice: undefined }) });
        open();
        await screen.findByRole('button', { name: 'Save changes' });
        type('What you paid', 'forty');
        fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('Enter the price as a number');
        expect(storage.saveCollectionEdit).not.toHaveBeenCalled();
        type('What you paid', '');
        fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
        await waitFor(() => expect(storage.saveCollectionEdit).toHaveBeenCalledWith('c1', { purchasePrice: null }, 'alice'));
    });

    it('keeps what was typed when the save fails, says why, and saves on Retry', async () => {
        const waiting = comic({ location: 'Shelf A', pendingEdit: { opId: 'web-1', editedAt: 1, fields: { location: 'Shelf A' },
            before: { location: 'Box 2' }, error: 'The server could not be reached. Your change is kept on this device.', refused: false } });
        storage.saveCollectionEdit.mockResolvedValue({ saved: false, refused: false, item: waiting, error: waiting.pendingEdit?.error });
        storage.retryCollectionEdit.mockResolvedValue({ saved: true, item: comic({ location: 'Shelf A' }) });
        open();
        await screen.findByRole('button', { name: 'Save changes' });
        type('Where you keep it', 'Shelf A');
        fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent('Not saved');
        expect(alert).toHaveTextContent('The server could not be reached');
        expect(screen.getByLabelText('Where you keep it')).toHaveValue('Shelf A');
        fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
        await waitFor(() => expect(storage.retryCollectionEdit).toHaveBeenCalledWith('c1', 'alice'));
        expect(await screen.findByRole('status')).toHaveTextContent('Saved');
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('shows a change that was already waiting when the page opens', async () => {
        storage.loadCollectionItem.mockResolvedValue(comic({ notes: 'typed on the train', pendingEdit: { opId: 'web-1', editedAt: 1,
            fields: { notes: 'typed on the train' }, before: { notes: 'bought at the show' }, error: 'The server could not be reached.', refused: false } }));
        open();
        expect(await screen.findByRole('alert')).toHaveTextContent('Not saved');
        expect(screen.getByLabelText('Notes')).toHaveValue('typed on the train');
    });

    it('offers to drop a change the server refused, and shows the saved values again', async () => {
        storage.loadCollectionItem.mockResolvedValue(comic({ notes: 'too late', pendingEdit: { opId: 'web-1', editedAt: 1, fields: { notes: 'too late' },
            before: { notes: 'bought at the show' }, error: 'This comic is in Recently deleted. Restore it to change it.', refused: true } }));
        storage.discardCollectionEdit.mockResolvedValue(comic());
        open();
        expect(await screen.findByRole('alert')).toHaveTextContent('This comic is in Recently deleted');
        expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: 'Discard my change' }));
        await waitFor(() => expect(storage.discardCollectionEdit).toHaveBeenCalledWith('c1', 'alice'));
        await waitFor(() => expect(screen.getByLabelText('Notes')).toHaveValue('bought at the show'));
        expect(screen.queryByRole('alert')).toBeNull();
    });
});

describe('deleting from the page', () => {
    it('moves the comic to Recently deleted, offers Undo for ten seconds and goes back to the list', async () => {
        storage.deleteCollectionItem.mockResolvedValue({ deletedAt: 1, expiresAt: 2 });
        storage.restoreComics.mockResolvedValue({ c1: { restored: true, possibleDuplicate: false } });
        open();
        fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));
        await waitFor(() => expect(storage.deleteCollectionItem).toHaveBeenCalledWith('c1', 'alice'));
        expect(await screen.findByRole('heading', { name: 'The list' })).toBeInTheDocument();
        expect(announce).toHaveBeenCalled();
        const [message, options] = sonner.mock.calls.at(-1) as [string, { duration: number; action: { label: string; onClick: () => void } }];
        expect(message).toBe('The Incredible Hulk #181 deleted');
        expect(options.duration).toBe(10_000);
        expect(options.action.label).toBe('Undo');
        options.action.onClick();
        await waitFor(() => expect(storage.restoreComics).toHaveBeenCalledWith(['c1'], 'alice'));
    });

    it('stays on the page and says why when the delete fails', async () => {
        storage.deleteCollectionItem.mockRejectedValue(new Error('Deleting needs the grading node. Reconnect and try again.'));
        open();
        fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));
        await waitFor(() => expect(sonner.error).toHaveBeenCalledWith('Deleting needs the grading node. Reconnect and try again.'));
        expect(screen.getByRole('heading', { level: 1, name: 'The Incredible Hulk #181' })).toBeInTheDocument();
    });
});

describe('a comic that is not there', () => {
    it('says so and points to the collection and to Recently deleted', async () => {
        storage.loadCollectionItem.mockResolvedValue(undefined);
        open('gone');
        expect(await screen.findByRole('heading', { name: 'This comic is not in your collection' })).toBeInTheDocument();
        expect(screen.getByRole('link', { name: 'Back to your collection' })).toHaveAttribute('href', '/collection/list');
        expect(screen.getByRole('link', { name: 'Look in Recently deleted' })).toHaveAttribute('href', '/collection/deleted');
    });

    it('says when it could not be loaded and tries again', async () => {
        storage.loadCollectionItem.mockRejectedValueOnce(new Error('database blocked')).mockResolvedValue(comic());
        open();
        expect(await screen.findByRole('alert')).toHaveTextContent('database blocked');
        fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        expect(await screen.findByRole('heading', { level: 1, name: 'The Incredible Hulk #181' })).toBeInTheDocument();
    });

    it('shows the owner\'s own front photo when the comic came from a capture', async () => {
        covers.frontCover.mockResolvedValue('blob:front');
        open();
        expect(await screen.findByAltText('Cover of The Incredible Hulk #181')).toHaveAttribute('src', 'blob:front');
        expect(covers.frontCover).toHaveBeenCalledWith('c1');
    });

    it('asks for no front photo when the comic was not captured', async () => {
        storage.loadCollectionItem.mockResolvedValue(comic({ captureSubmissionId: undefined }));
        open();
        expect(await screen.findByText('No cover photo')).toBeInTheDocument();
        expect(covers.frontCover).not.toHaveBeenCalled();
    });
});
