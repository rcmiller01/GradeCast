// Recently deleted: pages past the first, and page/size in the address (alpha plan M2.4, gap G11).
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { RecentlyDeletedPage } from './RecentlyDeletedPage';
import type { DeletedComic } from '../utils/recentlyDeleted';

const DAY = 86_400_000;
const state = vi.hoisted(() => ({
    rows: [] as DeletedComic[], total: 0, fmvTotal: 0, loading: false, offline: false, error: null as string | null,
    refresh: vi.fn(), restore: vi.fn(), purge: vi.fn(), empty: vi.fn(), asked: [] as unknown[],
}));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'alice' } }) }));
vi.mock('../hooks/useRecentlyDeleted', () => ({
    useRecentlyDeleted: (_owner: string, query: unknown) => { state.asked.push(query); return state; },
    useRecentlyDeletedCount: () => 0,
}));
vi.mock('sonner', () => ({ toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }) }));

const comic = (id: string): DeletedComic => ({ id, source: 'server', title: `Comic ${id}`, grade: 8.5, fmv: 100, deletedAt: Date.now() - 2 * DAY });
function Where() { const { pathname, search } = useLocation(); return <output data-testid="where">{pathname}{search}</output>; }
const open = (url = '/collection/deleted') => render(<MemoryRouter initialEntries={[url]}><RecentlyDeletedPage /><Where /></MemoryRouter>);
const where = () => screen.getByTestId('where').textContent;
const lastAsked = () => state.asked.at(-1);

beforeEach(() => {
    vi.clearAllMocks();
    Object.assign(state, { rows: [comic('a'), comic('b')], total: 120, fmvTotal: 9850, loading: false, offline: false, error: null, asked: [] });
});

describe('Recently deleted with more than one page', () => {
    it('asks for the page, size, order and search that the address names', () => {
        open('/collection/deleted?q=hulk&sort=title&dir=desc&page=2&size=25');
        expect(lastAsked()).toEqual({ q: 'hulk', sort: 'title', dir: 'desc', page: 2, size: 25 });
    });

    it('asks for the first page of 50, soonest to expire first, at the plain address', () => {
        open();
        expect(lastAsked()).toEqual({ q: '', sort: 'expires', dir: 'asc', page: 1, size: 50 });
    });

    it('gives the totals of the whole list, not of the page', () => {
        open();
        expect(screen.getByText('120 comics')).toBeInTheDocument();
    });

    it('says which page this is and moves between pages, keeping the plain address for page one', async () => {
        open();
        const pages = screen.getByRole('navigation', { name: 'Pages' });
        expect(pages).toHaveTextContent('Page 1 of 3');
        expect(screen.getByRole('button', { name: 'Previous page' })).toBeDisabled();
        fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
        await waitFor(() => expect(where()).toBe('/collection/deleted?page=2'));
        expect(lastAsked()).toMatchObject({ page: 2, size: 50 });
        expect(screen.getByRole('navigation', { name: 'Pages' })).toHaveTextContent('Page 2 of 3');
        fireEvent.click(screen.getByRole('button', { name: 'Previous page' }));
        await waitFor(() => expect(where()).toBe('/collection/deleted'));
    });

    it('stops at the last page', () => {
        open('/collection/deleted?page=3');
        expect(screen.getByRole('button', { name: 'Next page' })).toBeDisabled();
        expect(screen.getByRole('button', { name: 'Previous page' })).toBeEnabled();
    });

    it('shows no page controls when everything fits on one page', () => {
        state.total = 2;
        open();
        expect(screen.queryByRole('navigation', { name: 'Pages' })).toBeNull();
    });

    it('goes back to the first page when the order or the search changes', async () => {
        open('/collection/deleted?page=3');
        fireEvent.change(screen.getByLabelText('Sort'), { target: { value: 'title' } });
        await waitFor(() => expect(where()).toBe('/collection/deleted?sort=title'));
        fireEvent.change(screen.getByLabelText('Search deleted comics'), { target: { value: 'hulk' } });
        await waitFor(() => expect(where()).toBe('/collection/deleted?q=hulk&sort=title'));
        expect(lastAsked()).toMatchObject({ q: 'hulk', sort: 'title', page: 1 });
    });

    it('keeps a chosen page size in the address and out of it when it is the usual one', () => {
        open('/collection/deleted?size=50&page=1');
        expect(lastAsked()).toMatchObject({ page: 1, size: 50 });
        fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
        expect(where()).toBe('/collection/deleted?page=2');
    });

    it.each([['page=abc&size=9999', { page: 1, size: 200 }], ['page=0&size=-5', { page: 1, size: 50 }], ['page=2.5', { page: 1, size: 50 }]])(
        'reads %s as something the server will take', (query, expected) => {
            open(`/collection/deleted?${query}`);
            expect(lastAsked()).toMatchObject(expected);
        });

    it('moves to the last page when the address names a page past the end', async () => {
        state.rows = [];
        open('/collection/deleted?page=9');
        await waitFor(() => expect(where()).toBe('/collection/deleted?page=3'));
    });

    it('counts every deleted comic when asking before emptying, not just this page', () => {
        open();
        fireEvent.click(screen.getByRole('button', { name: /Empty Recently deleted/ }));
        expect(screen.getByText(/All 120 comics will be deleted forever/)).toBeInTheDocument();
        expect(screen.getByText('+ 118 more')).toBeInTheDocument();
    });
});
