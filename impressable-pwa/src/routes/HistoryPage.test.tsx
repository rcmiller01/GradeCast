// History (alpha plan M2.6): every comic the signed-in account uploaded, from the server, newest first.
// "Done when: two accounts on one browser see only their own."
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import 'fake-indexeddb/auto';
import { HistoryPage } from './HistoryPage';
import { initDB } from '../db/db';
import { listCaptureQueue, type CaptureQueueItem, type CaptureQueueListing } from '../services/captureQueueService';
import type { AnalysisRecord } from '../types/dbTypes';

const identity = vi.hoisted(() => ({ user: { userId: 'alice' } as { userId: string } | null }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => identity }));
vi.mock('../services/captureQueueService', async original => ({
    ...await original<typeof import('../services/captureQueueService')>(), listCaptureQueue: vi.fn(),
}));
vi.mock('sonner', () => ({ toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }) }));

const upload = (id: string, title: string, state: CaptureQueueItem['state'], more: Partial<CaptureQueueItem> = {}): CaptureQueueItem => ({
    submission_id: id, client_submission_id: `client-${id}`, job_id: `job-${id}`, title, state,
    created_at: '2026-11-11T15:00:00Z', updated_at: '2026-11-11T15:05:00Z', slots: ['front_flat', 'back_flat'], required_slots: [],
    thumbnail_uri: null, reviewed: 0, total: 0, version: 0, failure: null, grade: null, ...more,
});
const listing = (items: CaptureQueueItem[], next: string | null = null): CaptureQueueListing =>
    ({ items, counts: { completed: items.length }, next_cursor: next });
const browserScan = (id: string, ownerId: string | undefined, filename: string): AnalysisRecord => ({
    id, ownerId, timestamp: 1, imageThumbnail: 'synthetic', source: 'single', filename,
    result: { defects: [], roi: { recommendation: 'list_raw', estimated_profit: null }, current_grade: '6.0', potential_grade: '6.0' },
} as unknown as AnalysisRecord);
const open = () => render(<MemoryRouter><HistoryPage /></MemoryRouter>);
const uploads = () => screen.getByRole('region', { name: 'Your uploads' });

beforeEach(async () => {
    vi.clearAllMocks();
    identity.user = { userId: 'alice' };
    const db = await initDB(); await db.clear('scans'); await db.clear('batch_state');
    vi.mocked(listCaptureQueue).mockResolvedValue(listing([]));
});

describe('the account\'s history', () => {
    it('lists every upload newest first as the server gives them, each with its state in words and a way to open it', async () => {
        vi.mocked(listCaptureQueue).mockResolvedValue({ next_cursor: null, counts: { completed: 2, ready: 1, processing: 1, needs_attention: 1, uploading: 1 }, items: [
            upload('s6', 'Graded Comic #1', 'completed', { grade: '6.0' }),
            upload('s5', 'Audited Comic #2', 'completed'),
            upload('s4', 'Waiting Comic #3', 'ready'),
            upload('s3', '', 'processing'),
            upload('s2', 'Failed Comic #5', 'needs_attention', { failure: { message: 'front flat: blur', retryable: false, can_acknowledge: false, issues: [] } }),
            upload('s1', 'Half Uploaded #6', 'uploading', { job_id: null }),
        ] });
        open();
        const list = within(await screen.findByRole('region', { name: 'Your uploads' }));
        expect(listCaptureQueue).toHaveBeenCalledWith('all', undefined, 'newest');
        expect(await list.findByRole('heading', { name: 'Your uploads (6)' })).toBeInTheDocument();
        const rows = list.getAllByRole('listitem');
        expect(rows.map(row => within(row).getAllByRole('link')[0].textContent)).toEqual(
            ['Graded Comic #1', 'Audited Comic #2', 'Waiting Comic #3', 'Unidentified comic', 'Failed Comic #5', 'Half Uploaded #6']);
        expect(rows.map(row => within(row).getAllByRole('link')[0].getAttribute('href'))).toEqual(
            ['/results/s6', '/results/s5', '/results/s4', '/results/s3', '/results/s2', '/results/s1']);
        // The audit itself (its photos and the decisions made) opens from the row wherever there is one.
        expect(rows.map(row => within(row).queryByRole('link', { name: /^Audit of / })?.getAttribute('href') ?? null)).toEqual(
            ['/audit-queue/s6', '/audit-queue/s5', '/audit-queue/s4', null, null, null]);
        expect(rows[0]).toHaveTextContent('Graded 6.0');
        expect(rows[1]).toHaveTextContent('Audit complete');
        expect(rows[1]).not.toHaveTextContent('Graded');
        expect(rows[2]).toHaveTextContent('Waiting for your audit');
        expect(rows[3]).toHaveTextContent('Being assessed');
        expect(rows[4]).toHaveTextContent('Could not be assessed');
        expect(rows[5]).toHaveTextContent('Not fully uploaded');
        expect(rows[0]).toHaveTextContent('2026');                          // when it was uploaded
        expect(uploads()).not.toHaveTextContent('$');
    });

    it('loads older uploads on request, from where the first page ended', async () => {
        vi.mocked(listCaptureQueue)
            .mockResolvedValueOnce({ ...listing([upload('s2', 'Newer #2', 'ready')], 'cursor-1'), counts: { ready: 2 } })
            .mockResolvedValueOnce({ ...listing([upload('s1', 'Older #1', 'ready')]), counts: { ready: 2 } });
        open();
        fireEvent.click(await screen.findByRole('button', { name: 'Show older uploads' }));
        await waitFor(() => expect(listCaptureQueue).toHaveBeenLastCalledWith('all', 'cursor-1', 'newest'));
        await waitFor(() => expect(within(uploads()).getAllByRole('listitem').map(row => within(row).getAllByRole('link')[0].textContent))
            .toEqual(['Newer #2', 'Older #1']));
        expect(screen.queryByRole('button', { name: 'Show older uploads' })).toBeNull();
    });

    it('says so when nothing has been uploaded, and where to start', async () => {
        open();
        expect(await screen.findByText('No comics uploaded yet.')).toBeInTheDocument();
        expect(screen.getByRole('link', { name: 'Upload a comic' })).toHaveAttribute('href', '/scan');
    });

    it('says when the history could not be loaded, and does not call it empty', async () => {
        vi.mocked(listCaptureQueue).mockRejectedValueOnce(new Error('Failed to fetch')).mockResolvedValue(listing([upload('s1', 'Back Again #1', 'ready')]));
        open();
        expect(await screen.findByRole('alert')).toHaveTextContent('Your history could not be loaded');
        expect(screen.queryByText('No comics uploaded yet.')).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        expect(await screen.findByRole('link', { name: 'Back Again #1' })).toBeInTheDocument();
    });
});

describe('two accounts on one browser', () => {
    const forWhoeverIsSignedIn = () => vi.mocked(listCaptureQueue).mockImplementation(async () =>
        (identity.user?.userId === 'alice' ? listing([upload('a1', 'Alice Comic #1', 'ready')]) : listing([upload('b1', 'Bob Comic #1', 'completed', { grade: '9.2' })])));

    it('see only their own uploads and their own browser scans', async () => {
        const db = await initDB();
        await db.put('scans', browserScan('scan-a', 'alice', 'alice-scan.jpg'));
        await db.put('scans', browserScan('scan-b', 'bob', 'bob-scan.jpg'));
        forWhoeverIsSignedIn();

        const page = open();
        expect(await screen.findByRole('link', { name: 'Alice Comic #1' })).toBeInTheDocument();
        expect(await screen.findByText('alice-scan.jpg')).toBeInTheDocument();
        expect(screen.queryByText('Bob Comic #1')).toBeNull();
        expect(screen.queryByText('bob-scan.jpg')).toBeNull();

        identity.user = { userId: 'bob' };                                   // bob signs in on the same browser
        page.rerender(<MemoryRouter><HistoryPage /></MemoryRouter>);
        expect(screen.queryByText('Alice Comic #1')).toBeNull();             // gone at once, before bob's history has loaded
        expect(screen.queryByText('alice-scan.jpg')).toBeNull();
        expect(await screen.findByRole('link', { name: 'Bob Comic #1' })).toBeInTheDocument();
        expect(await screen.findByText('bob-scan.jpg')).toBeInTheDocument();
        expect(screen.queryByText('Alice Comic #1')).toBeNull();
        expect(screen.queryByText('alice-scan.jpg')).toBeNull();
    });

    it('show nothing of either once signed out', async () => {
        const db = await initDB();
        await db.put('scans', browserScan('scan-a', 'alice', 'alice-scan.jpg'));
        await db.put('scans', browserScan('old', undefined, 'before-accounts.jpg'));
        forWhoeverIsSignedIn();
        const page = open();
        await screen.findByRole('link', { name: 'Alice Comic #1' });

        identity.user = null;
        page.rerender(<MemoryRouter><HistoryPage /></MemoryRouter>);
        expect(screen.queryByText('Alice Comic #1')).toBeNull();
        expect(screen.queryByText('alice-scan.jpg')).toBeNull();
        expect(screen.queryByText('before-accounts.jpg')).toBeNull();
        expect(screen.getByRole('link', { name: 'Sign in to see your history' })).toHaveAttribute('href', '/auth');
        expect(vi.mocked(listCaptureQueue).mock.calls).toHaveLength(1);       // nothing was asked for no one
    });
});

describe('scans kept in this browser by the older quick scan', () => {
    it('are not shown as a section when the account has none', async () => {
        open();
        await screen.findByText('No comics uploaded yet.');
        expect(screen.queryByText('Browser scan history')).toBeNull();
    });

    it('are listed under their own heading when the account has some', async () => {
        await (await initDB()).put('scans', browserScan('scan-a', 'alice', 'alice-scan.jpg'));
        open();
        expect(await screen.findByRole('heading', { name: 'Browser scan history' })).toBeInTheDocument();
        expect(screen.getByText('alice-scan.jpg')).toBeInTheDocument();
        expect(screen.getByText(/kept in this browser only/i)).toBeInTheDocument();
    });

    // Prices are off for the alpha (M2.8): an old scan's profit figure is not shown, nor offered as a sort.
    it('show no profit figure, even when the old scan carries one', async () => {
        const scan = browserScan('scan-b', 'alice', 'alice-profit.jpg');
        (scan.result.roi as { estimated_profit: number | null }).estimated_profit = 80;
        await (await initDB()).put('scans', scan);
        open();
        const row = (await screen.findByText('alice-profit.jpg')).closest('li, tr, article, div') as HTMLElement;
        expect(screen.getByRole('heading', { name: 'Browser scan history' }).parentElement?.parentElement?.textContent).not.toMatch(/\$\s?80/);
        expect(row).toBeTruthy();
        expect(screen.queryByRole('option', { name: 'ROI' })).toBeNull();
    });
});
