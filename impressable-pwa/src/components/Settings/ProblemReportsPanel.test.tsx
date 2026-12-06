// The owner's list of what testers reported (alpha plan M2.11): each report with enough to find its
// job, and a way to mark it read. Operator-only on the server; drawn only with the dealer switch on.
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ProblemReportsPanel } from './ProblemReportsPanel';
import { authFetchJson } from '../../api/apiClient';

vi.mock('../../api/apiClient', () => ({ authFetchJson: vi.fn() }));

const report = (id: string, more: Record<string, unknown> = {}) => ({
    id, reference: `PR-${id.toUpperCase()}2345`, created_at: '2026-11-11T22:00:00+00:00', read_at: null, emailed: false,
    category: 'stuck', category_label: 'It is stuck, or it did not finish', message: `Words about ${id}.`,
    account_email: `${id}@example.test`, user_id: `user-${id}`, submission_id: `sub-${id}`, job_id: `job-${id}`,
    job_state: 'failed', failure_code: 'pipeline_error', page_state: 'failed', comic: 'Green Lantern #36', ...more,
});
function server(first: unknown) {
    vi.mocked(authFetchJson).mockImplementation(async (path: string, init?: RequestInit) => {
        if (init?.method === 'POST') return { ...report(path.split('/')[3]), read_at: '2026-11-11T23:00:00+00:00' } as never;
        if (first instanceof Error) throw first;
        return first as never;
    });
}

beforeEach(() => vi.clearAllMocks());

describe('the owner\'s list of problem reports', () => {
    it('shows each unread report with the comic, the job and who sent it', async () => {
        server({ unread: 2, reports: [report('abcd'), report('efgh', { job_id: null, job_state: null, failure_code: null, comic: null, page_state: null })] });
        render(<ProblemReportsPanel />);
        const first = await screen.findByRole('article', { name: 'PR-ABCD2345' });
        expect(authFetchJson).toHaveBeenCalledWith('/admin/problem-reports', { cache: 'no-store' });
        expect(screen.getByText('2 unread')).toBeInTheDocument();
        for (const words of ['abcd@example.test', 'Green Lantern #36', 'It is stuck, or it did not finish', 'Words about abcd.',
            'job-abcd', 'sub-abcd', 'failed', 'pipeline_error'])
            expect(first).toHaveTextContent(words);
        const second = screen.getByRole('article', { name: 'PR-EFGH2345' });
        expect(second).toHaveTextContent('no job yet');
    });

    it('marks a report read, and it leaves the list', async () => {
        server({ unread: 2, reports: [report('abcd'), report('efgh')] });
        render(<ProblemReportsPanel />);
        const first = await screen.findByRole('article', { name: 'PR-ABCD2345' });
        fireEvent.click(within(first).getByRole('button', { name: 'Mark read' }));
        await waitFor(() => expect(screen.queryByRole('article', { name: 'PR-ABCD2345' })).toBeNull());
        expect(authFetchJson).toHaveBeenCalledWith('/admin/problem-reports/abcd/read', { method: 'POST', cache: 'no-store' });
        expect(screen.getByText('1 unread')).toBeInTheDocument();
        expect(screen.getByRole('article', { name: 'PR-EFGH2345' })).toBeInTheDocument();
    });

    it('says so when there is nothing to read', async () => {
        server({ unread: 0, reports: [] });
        render(<ProblemReportsPanel />);
        expect(await screen.findByText('No unread reports.')).toBeInTheDocument();
    });

    it('says the reports could not be loaded, rather than that there are none', async () => {
        server(new Error('Failed to fetch'));
        render(<ProblemReportsPanel />);
        expect(await screen.findByRole('alert')).toHaveTextContent('could not be loaded');
        expect(screen.queryByText('No unread reports.')).toBeNull();
    });

    it('shows a tester\'s words as text, never as markup', async () => {
        server({ unread: 1, reports: [report('abcd', { message: '<img src=x onerror=alert(1)> broken' })] });
        render(<ProblemReportsPanel />);
        const first = await screen.findByRole('article', { name: 'PR-ABCD2345' });
        expect(first).toHaveTextContent('<img src=x onerror=alert(1)> broken');
        expect(first.querySelector('img')).toBeNull();
    });
});
