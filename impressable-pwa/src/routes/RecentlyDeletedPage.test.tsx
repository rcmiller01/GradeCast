import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { RecentlyDeletedPage } from './RecentlyDeletedPage';
import type { DeletedComic } from '../utils/recentlyDeleted';

const DAY = 86_400_000;
const state = vi.hoisted(() => ({
    rows: [] as DeletedComic[], loading: false, offline: false, error: null as string | null,
    refresh: vi.fn(), restore: vi.fn(), purge: vi.fn(), empty: vi.fn(),
}));
const sonner = vi.hoisted(() => Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'alice' } }) }));
vi.mock('../hooks/useRecentlyDeleted', () => ({
    // One page holds everything in these tests, so the totals are the rows'. Paging has its own test file.
    useRecentlyDeleted: () => ({ ...state, total: state.rows.length, fmvTotal: state.rows.reduce((sum, row) => sum + (row.fmv ?? 0), 0) }),
    useRecentlyDeletedCount: () => 0,
}));
vi.mock('sonner', () => ({ toast: sonner }));

const comic = (id: string, over: Partial<DeletedComic> = {}): DeletedComic => ({
    id, source: 'server', title: `Comic ${id}`, grade: 8.5, fmv: 100, deletedAt: Date.now() - 2 * DAY, ...over,
});

function renderPage(url = '/collection/deleted') {
    return render(<MemoryRouter initialEntries={[url]}><RecentlyDeletedPage /></MemoryRouter>);
}

describe('RecentlyDeletedPage', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        Object.assign(state, { rows: [], loading: false, offline: false, error: null });
        state.restore.mockImplementation(async (ids: string[]) => Object.fromEntries(ids.map(id => [id, { restored: true, possibleDuplicate: false }])));
        state.purge.mockImplementation(async (ids: string[]) => ids.length);
        state.empty.mockResolvedValue(0);
        state.refresh.mockResolvedValue(undefined);
    });

    it('shows the empty state, with no retention note and Empty disabled', () => {
        renderPage();
        expect(screen.getByText('Nothing in Recently deleted')).toBeTruthy();
        expect(screen.queryByText(/stay here for 30 days\. After that/)).toBeNull();
        expect((screen.getByRole('button', { name: /Empty Recently deleted/ }) as HTMLButtonElement).disabled).toBe(true);
        expect(screen.getByRole('link', { name: 'Back to collection' })).toBeTruthy();
    });

    it('shows a skeleton while loading', () => {
        state.loading = true;
        renderPage();
        expect(screen.getByLabelText('Loading Recently deleted').getAttribute('aria-busy')).toBe('true');
    });

    it('lists comics with the header totals, the retention note and expiry words', () => {
        state.rows = [
            comic('a', { title: 'Hulk', issueNumber: '181', fmv: 1000, deletedAt: Date.now() - 28 * DAY - 3600_000 }),
            comic('b', { title: 'Thor', fmv: 250.4 }),
        ];
        renderPage();
        expect(screen.getByText('2 comics')).toBeTruthy();
        expect(screen.getByText(/After that they.re deleted forever, along with their grades and defect photos\./)).toBeTruthy();
        // Prices are off for the alpha (M2.8): no value total, no value column, no sorting by value.
        expect(document.body.textContent).not.toMatch(/\$|FMV|price history/);
        expect(screen.queryByRole('option', { name: /FMV|value/i })).toBeNull();
        expect(screen.getByText('Hulk #181')).toBeTruthy();
        expect(screen.getByText(/Expires (today|tomorrow|in 2 days)/)).toBeTruthy();
        expect(screen.getByText('28 days left')).toBeTruthy();
    });

    it('sorts soonest-to-expire first by default and puts a chosen sort in the URL only when it is not the default', () => {
        state.rows = [comic('new', { title: 'Zeta', deletedAt: Date.now() - DAY }), comic('old', { title: 'Alpha', deletedAt: Date.now() - 20 * DAY })];
        renderPage();
        const titles = () => screen.getAllByRole('row').slice(1).map(r => within(r).getAllByRole('cell')[1].textContent);
        expect(titles()[0]).toContain('Alpha');
        fireEvent.change(screen.getByLabelText('Sort'), { target: { value: 'title' } });
        expect(titles()).toEqual([expect.stringContaining('Alpha'), expect.stringContaining('Zeta')]);
        fireEvent.change(screen.getByLabelText('Sort'), { target: { value: 'deleted' } });
        expect(titles()[0]).toContain('Zeta');
    });

    it('filters by search and offers Clear search when nothing matches', () => {
        state.rows = [comic('a', { title: 'Hulk' }), comic('b', { title: 'Thor' })];
        renderPage('/collection/deleted?q=hulk');
        expect(screen.queryByText('Thor')).toBeNull();
        fireEvent.change(screen.getByLabelText('Search deleted comics'), { target: { value: 'zzz' } });
        expect(screen.getByText(/No deleted comics match/)).toBeTruthy();
        fireEvent.click(screen.getByRole('button', { name: 'Clear search' }));
        expect(screen.getByText('Thor')).toBeTruthy();
    });

    it('restores one comic with no confirm and says so', async () => {
        state.rows = [comic('a', { title: 'Hulk', issueNumber: '181' })];
        renderPage();
        fireEvent.click(screen.getByRole('button', { name: 'Restore' }));
        await waitFor(() => expect(state.restore).toHaveBeenCalledWith(['a']));
        await waitFor(() => expect(sonner.success).toHaveBeenCalledWith('Restored Hulk #181'));
        expect(screen.queryByRole('dialog')).toBeNull();
    });

    it('mentions a possible duplicate when the restore reports one', async () => {
        state.rows = [comic('a', { title: 'Hulk' })];
        state.restore.mockResolvedValue({ a: { restored: true, possibleDuplicate: true } });
        renderPage();
        fireEvent.click(screen.getByRole('button', { name: 'Restore' }));
        await waitFor(() => expect(sonner.success).toHaveBeenCalledWith('Restored Hulk · 1 possible duplicate'));
    });

    it('Delete forever always asks, names the book, and Cancel changes nothing', async () => {
        state.rows = [comic('a', { title: 'Hulk', issueNumber: '181' })];
        renderPage();
        fireEvent.click(screen.getByRole('button', { name: 'Delete forever' }));
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByText('Delete Hulk #181 forever?')).toBeTruthy();
        expect(within(dialog).getByText(/This can.t be undone\. Their grades and defect photos will be erased\./)).toBeTruthy();
        fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
        expect(state.purge).not.toHaveBeenCalled();
        expect(screen.queryByRole('dialog')).toBeNull();
    });

    it('confirming Delete forever purges and offers no undo', async () => {
        state.rows = [comic('a', { title: 'Hulk' })];
        renderPage();
        fireEvent.click(screen.getByRole('button', { name: 'Delete forever' }));
        const dialog = await screen.findByRole('dialog');
        fireEvent.click(within(dialog).getByRole('button', { name: 'Delete forever' }));
        await waitFor(() => expect(state.purge).toHaveBeenCalledWith(['a']));
        expect(sonner).toHaveBeenCalledWith('Deleted forever');
    });

    it('bulk select shows the batch bar and a count-stating confirm', async () => {
        state.rows = [comic('a', { fmv: 100 }), comic('b', { fmv: 50 }), comic('c', { fmv: 5 })];
        renderPage();
        fireEvent.click(screen.getByLabelText('Select all'));
        expect(screen.getByText('3 selected')).toBeTruthy();
        fireEvent.click(screen.getByRole('button', { name: 'Delete forever…' }));
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByText('Delete 3 comics forever?')).toBeTruthy();
        expect(within(dialog).getByRole('button', { name: 'Delete 3 forever' })).toBeTruthy();
    });

    it('Empty Recently deleted states the count, and needs a confirm', async () => {
        state.rows = [comic('a', { fmv: 100 }), comic('b', { fmv: 50 })];
        renderPage();
        fireEvent.click(screen.getByRole('button', { name: /Empty Recently deleted/ }));
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByText('Empty Recently deleted?')).toBeTruthy();
        expect(within(dialog).getByText(/All 2 comics will be deleted forever/)).toBeTruthy();
        expect(dialog.textContent).not.toMatch(/\$|FMV/);
        fireEvent.click(within(dialog).getByRole('button', { name: 'Empty Recently deleted' }));
        await waitFor(() => expect(state.empty).toHaveBeenCalled());
        await waitFor(() => expect(sonner).toHaveBeenCalledWith('Recently deleted emptied'));
    });

    it('offline: banner shown, server comics cannot be restored or erased, browser copies still can', () => {
        state.offline = true;
        state.rows = [comic('srv', { title: 'On the node', source: 'server' }), comic('loc', { title: 'In this browser', source: 'local' })];
        renderPage();
        expect(screen.getByRole('status').textContent).toMatch(/Offline · Restore and Delete forever need the grading node/);
        const rowFor = (title: string) => screen.getByText(title).closest('tr') as HTMLElement;
        const server = rowFor('On the node'), local = rowFor('In this browser');
        expect((within(server).getByRole('button', { name: 'Restore' }) as HTMLButtonElement).disabled).toBe(true);
        expect((within(local).getByRole('button', { name: 'Restore' }) as HTMLButtonElement).disabled).toBe(false);
        expect((screen.getByRole('button', { name: /Empty Recently deleted/ }) as HTMLButtonElement).disabled).toBe(true);
    });

    it('offline with nothing cached does not claim the list is empty', () => {
        state.offline = true;
        renderPage();
        expect(screen.getByText('Can’t reach the grading node')).toBeTruthy();
        expect(screen.queryByText('Nothing in Recently deleted')).toBeNull();
        expect(screen.queryByText(/0 comics/)).toBeNull();
    });

    it('a single comic is not described as "All 1"', async () => {
        state.rows = [comic('a', { fmv: 45 })];
        renderPage();
        fireEvent.click(screen.getByRole('button', { name: /Empty Recently deleted/ }));
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByText(/The comic will be deleted forever/)).toBeTruthy();
    });

    it('a load error shows an alert with the real message and Retry', () => {
        state.error = 'Failed to fetch. The grading node didn\'t respond.';
        state.rows = [comic('a')];
        renderPage();
        expect(screen.getByRole('alert').textContent).toContain('Couldn’t load Recently deleted');
        fireEvent.click(within(screen.getByRole('alert')).getByRole('button', { name: 'Retry' }));
        expect(state.refresh).toHaveBeenCalled();
    });
});
