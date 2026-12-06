// The collection list (alpha plan M2.4): the export comes from the server (G20), an edit that did not
// save is shown with a way to send it again (G6), and each comic opens its own page (G13).
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { CollectionListPage } from './CollectionListPage';
import type { CollectionItem } from '../types/collection';

const hook = vi.hoisted(() => ({
    items: [] as unknown[], refresh: vi.fn(), saveEdit: vi.fn(), retryEdit: vi.fn(), retryAll: vi.fn(), discardEdit: vi.fn(),
}));
const api = vi.hoisted(() => ({ exportFile: vi.fn() }));
const download = vi.hoisted(() => ({ downloadBlob: vi.fn(), downloadTextFile: vi.fn() }));
const sonner = vi.hoisted(() => Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn(), info: vi.fn() }));

vi.mock('sonner', () => ({ toast: sonner }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'alice' } }) }));
vi.mock('../hooks/useCollection', () => ({
    useCollection: () => ({ ...hook, loading: false, error: null, addItem: vi.fn(), updateGrade: vi.fn(), updatePurchaseInfo: vi.fn() }),
}));
vi.mock('../storage/collectionDB', () => ({ deleteCollectionItem: vi.fn(), deleteCollectionItems: vi.fn(), restoreComics: vi.fn() }));
vi.mock('../api/collectionApi', () => ({ collectionApi: api }));
vi.mock('../utils/download', () => download);
const dealer = vi.hoisted(() => ({ value: false }));
vi.mock('../hooks/useAccountCapabilities', () => ({ useAccountCapabilities: () => ({ dealerImport: dealer.value }) }));

const item = (id: string, issue: string, over: Partial<CollectionItem> = {}): CollectionItem => ({
    id, issue, currentGrade: '9.0', potentialGrade: '9.0', defects: [], pressabilityScore: 0,
    roi: { currentValue: 0, potentialValue: 0, estimatedProfit: 0, priceSource: 'none', recommendation: 'unknown', isStale: false },
    estimatedProfit: 0, recommendation: 'unknown', dateAdded: 1, lastAnalyzed: 1, images: [], notes: '', ...over,
} as unknown as CollectionItem);
const open = () => render(<MemoryRouter><CollectionListPage /></MemoryRouter>);
const rowOf = (name: string) => screen.getByRole('link', { name }).closest('tr') as HTMLElement;

beforeEach(() => {
    vi.clearAllMocks();
    dealer.value = false;
    hook.items = [item('a', 'Hulk #181'), item('b/2', 'Thor #337')];
    hook.saveEdit.mockResolvedValue({ saved: true });
    hook.retryEdit.mockResolvedValue({ saved: true });
    hook.retryAll.mockResolvedValue({ saved: 1, failed: 0 });
});

describe('the export', () => {
    it('saves the file the server made of the whole collection, not the rows on screen', async () => {
        const blob = new Blob(['id,title']);
        api.exportFile.mockResolvedValue({ blob, filename: 'gradecast-collection-20261111.csv' });
        open();
        fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }));
        await waitFor(() => expect(download.downloadBlob).toHaveBeenCalledWith('gradecast-collection-20261111.csv', blob));
        expect(api.exportFile).toHaveBeenCalledWith('csv');
        expect(download.downloadTextFile).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Export JSON' }));
        await waitFor(() => expect(api.exportFile).toHaveBeenLastCalledWith('json'));
    });

    it('says so when the export could not be made, and saves nothing', async () => {
        api.exportFile.mockRejectedValue(new Error('Failed to fetch'));
        open();
        fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }));
        await waitFor(() => expect(sonner.error).toHaveBeenCalledWith(expect.stringMatching(/export could not be made/i)));
        expect(download.downloadBlob).not.toHaveBeenCalled();
    });
});

describe('a comic in the list', () => {
    it('opens its own page from its title', () => {
        open();
        expect(screen.getByRole('link', { name: 'Hulk #181' })).toHaveAttribute('href', '/collection/a');
        expect(screen.getByRole('link', { name: 'Thor #337' })).toHaveAttribute('href', '/collection/b%2F2');
    });

    it('offers no grade box: a grade typed here was never saved', () => {
        open();
        expect(screen.queryByTitle('Edit Grade')).toBeNull();
    });

    it('saves the price paid through the server', async () => {
        open();
        fireEvent.click(within(rowOf('Hulk #181')).getByText('+ Add'));
        fireEvent.change(screen.getByLabelText('Price paid for Hulk #181'), { target: { value: '25' } });
        fireEvent.click(screen.getByRole('button', { name: 'Save' }));
        await waitFor(() => expect(hook.saveEdit).toHaveBeenCalledWith('a', { purchasePrice: 25 }));
        expect(sonner.success).toHaveBeenCalledWith('Saved');
    });

    it('refuses a price that is not a number before sending anything', async () => {
        open();
        fireEvent.click(within(rowOf('Hulk #181')).getByText('+ Add'));
        fireEvent.change(screen.getByLabelText('Price paid for Hulk #181'), { target: { value: 'a lot' } });
        fireEvent.click(screen.getByRole('button', { name: 'Save' }));
        expect(hook.saveEdit).not.toHaveBeenCalled();
        expect(sonner.error).toHaveBeenCalled();
    });
});

describe('an edit that did not save', () => {
    const waiting = { opId: 'web-1', editedAt: 1, fields: { purchase_price: 25 }, error: 'The server could not be reached.', refused: false };

    it('says so when the save fails, and keeps what was typed', async () => {
        hook.saveEdit.mockResolvedValue({ saved: false, refused: false, error: 'The server could not be reached.' });
        open();
        fireEvent.click(within(rowOf('Hulk #181')).getByText('+ Add'));
        fireEvent.change(screen.getByLabelText('Price paid for Hulk #181'), { target: { value: '25' } });
        fireEvent.click(screen.getByRole('button', { name: 'Save' }));
        await waitFor(() => expect(sonner.error).toHaveBeenCalledWith(expect.stringContaining('Not saved')));
        expect(sonner.success).not.toHaveBeenCalled();
    });

    it('marks the row in words and sends it again on Retry', async () => {
        hook.items = [item('a', 'Hulk #181', { purchasePrice: 25, pendingEdit: waiting }), item('b', 'Thor #337')];
        open();
        const row = within(rowOf('Hulk #181'));
        expect(row.getByText('Not saved')).toBeInTheDocument();
        expect(within(rowOf('Thor #337')).queryByText('Not saved')).toBeNull();
        fireEvent.click(row.getByRole('button', { name: 'Retry saving Hulk #181' }));
        await waitFor(() => expect(hook.retryEdit).toHaveBeenCalledWith('a'));
    });

    it('counts what is waiting above the list and sends it all again at once', async () => {
        hook.items = [item('a', 'Hulk #181', { pendingEdit: waiting }), item('b', 'Thor #337', { pendingEdit: { ...waiting, opId: 'web-2' } })];
        open();
        const notice = screen.getByRole('status', { name: 'Changes not saved' });
        expect(notice).toHaveTextContent('2 changes are not saved yet');
        fireEvent.click(within(notice).getByRole('button', { name: 'Retry now' }));
        await waitFor(() => expect(hook.retryAll).toHaveBeenCalled());
    });

    it('shows no notice when everything is saved', () => {
        open();
        expect(screen.queryByRole('status', { name: 'Changes not saved' })).toBeNull();
    });

    it('gives the reason when the server refused, and offers to drop the change', async () => {
        hook.items = [item('a', 'Hulk #181', { pendingEdit: { ...waiting, refused: true, error: 'This comic is in Recently deleted. Restore it to change it.' } })];
        open();
        const row = within(rowOf('Hulk #181'));
        expect(row.getByText('This comic is in Recently deleted. Restore it to change it.')).toBeInTheDocument();
        expect(row.queryByRole('button', { name: /Retry saving/ })).toBeNull();        // sending it again would be refused again
        fireEvent.click(row.getByRole('button', { name: 'Discard my change to Hulk #181' }));
        await waitFor(() => expect(hook.discardEdit).toHaveBeenCalledWith('a'));
    });
});

// Found by walking the page once "Paid" really saved: with no estimated value (prices are off for the
// alpha) the list showed a loss of the whole price paid, "$-40.00 (-100.0%)", for every comic.
describe('a comic with a price paid and no estimated value', () => {
    const valued = (id: string, issue: string, paid: number, worth: number) => item(id, issue, {
        purchasePrice: paid,
        roi: { currentValue: worth, potentialValue: worth, estimatedProfit: 0, priceSource: 'none', recommendation: 'unknown', isStale: false },
    } as Partial<CollectionItem>);

    it('shows no loss and no made-up totals', () => {
        hook.items = [valued('a', 'Hulk #181', 40, 0), valued('b', 'Thor #337', 25, 0)];
        open();
        expect(screen.getByText('Total Invested').nextElementSibling).toHaveTextContent('$65.00');
        expect(screen.queryByText('Gain/Loss')).toBeNull();
        expect(screen.queryByText('Est. Current Value')).toBeNull();
        expect(screen.queryByText('Est. Potential Value')).toBeNull();
        const row = within(rowOf('Hulk #181'));
        expect(row.queryByText(/-100/)).toBeNull();
        expect(row.queryByText('$0.00')).toBeNull();
        expect(row.getByText('$40.00')).toBeInTheDocument();
    });

    // Prices are off for the alpha (M2.8). A value can still sit on a row in this browser, from an older
    // release or from an imported file. It is not shown as a value, and nothing is worked out from it.
    it('shows no value and no gain even when a row carries one', () => {
        hook.items = [valued('a', 'Hulk #181', 40, 100), valued('b', 'Thor #337', 25, 0)];
        open();
        expect(screen.getByText('Total Invested').nextElementSibling).toHaveTextContent('$65.00');   // what the owner typed stays
        for (const words of ['Gain/Loss', 'FMV', 'Est. Current Value', 'Est. Potential Value']) expect(screen.queryByText(words)).toBeNull();
        const row = within(rowOf('Hulk #181'));
        expect(row.queryByText('$100.00')).toBeNull();
        expect(row.queryByText('+$60.00')).toBeNull();
        expect(row.getByText('$40.00')).toBeInTheDocument();
    });

    it('says "1 change" and "it" for one waiting change', () => {
        hook.items = [item('a', 'Hulk #181', { pendingEdit: { opId: 'web-1', editedAt: 1, fields: {}, before: {}, error: 'x', refused: false } })];
        open();
        expect(screen.getByRole('status', { name: 'Changes not saved' })).toHaveTextContent('1 change is not saved yet. It is kept on this device.');
    });
});

// Alpha plan M2.9: nothing a tester can reach is a stub. Each row had an "Add to inventory" button for
// the listing drafts, which are not part of the alpha and which an ordinary account can no longer open,
// and a "Recommendation" column of sell-or-press advice that reads "unknown" on every comic now that
// prices are off.
describe('what a row offers', () => {
    it('gives an ordinary account no inventory button and no recommendation column', () => {
        open();
        expect(screen.queryByRole('button', { name: /inventory/i })).toBeNull();
        expect(screen.queryByRole('columnheader', { name: 'Recommendation' })).toBeNull();
        expect(within(rowOf('Hulk #181')).queryByText('unknown')).toBeNull();
        expect(within(rowOf('Hulk #181')).getByRole('button', { name: 'Delete' })).toBeInTheDocument();
        const headers = screen.getAllByRole('columnheader').map(th => th.textContent);
        expect(headers.slice(1)).toEqual(['Cover', 'Issue', 'Grades', 'Paid', 'Date Added', 'Actions']);
    });

    it('keeps both for an account with the dealer switch on', () => {
        dealer.value = true;
        open();
        expect(within(rowOf('Hulk #181')).getByRole('button', { name: 'Add to inventory' })).toBeInTheDocument();
        expect(screen.getByRole('columnheader', { name: 'Recommendation' })).toBeInTheDocument();
    });
});
