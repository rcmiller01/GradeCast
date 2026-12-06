// "Report a problem" on a comic's result (alpha plan M2.11). The tester writes what went wrong; the
// page sends it with the comic, and the server adds the job. The tester gets a reference to quote and,
// when one is set, the support address.
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ProblemReport } from './ProblemReport';
import { authFetchJson } from '../api/apiClient';

const support = vi.hoisted(() => ({ email: null as string | null }));
vi.mock('../api/apiClient', () => ({ authFetchJson: vi.fn() }));
vi.mock('../hooks/useAccountCapabilities', () => ({ useAccountCapabilities: () => ({ dealerImport: false, supportEmail: support.email }) }));

const RECEIPT = { reference: 'PR-ABCD2345', received_at: '2026-11-11T22:00:00+00:00', support_email: null as string | null };
const sentBodies = () => vi.mocked(authFetchJson).mock.calls.map(([, init]) => JSON.parse(String((init as RequestInit).body)));
function open(state: 'ready' | 'failed' | 'processing' | 'needs_audit' = 'ready') {
    render(<ProblemReport submissionId="sub-1" state={state} />);
    fireEvent.click(screen.getByRole('button', { name: 'Report a problem' }));
}
const write = (words: string) => fireEvent.change(screen.getByLabelText('What happened?'), { target: { value: words } });

beforeEach(() => { vi.clearAllMocks(); support.email = null; vi.mocked(authFetchJson).mockResolvedValue({ ...RECEIPT } as never); });

describe('reporting a problem with a comic', () => {
    it('is one button until it is pressed', () => {
        render(<ProblemReport submissionId="sub-1" state="ready" />);
        expect(screen.getByRole('button', { name: 'Report a problem' })).toBeInTheDocument();
        expect(screen.queryByLabelText('What happened?')).toBeNull();
        expect(authFetchJson).not.toHaveBeenCalled();
    });

    it('asks what kind of problem it is and what happened, and sends nothing empty', () => {
        open();
        const kind = screen.getByLabelText('What kind of problem?') as HTMLSelectElement;
        expect([...kind.options].map(option => option.value)).toEqual(['grade', 'defects', 'comic', 'stuck', 'cost', 'other']);
        expect(screen.getByLabelText('What happened?')).toHaveAttribute('maxlength', '2000');
        expect(screen.getByRole('button', { name: 'Send report' })).toBeDisabled();
        write('   ');
        expect(screen.getByRole('button', { name: 'Send report' })).toBeDisabled();
        expect(screen.getByRole('region', { name: 'Report a problem' })).toHaveTextContent('sent with this comic');     // says what goes with it
    });

    it('starts on "stuck" for a comic that failed or is still being assessed, and on "other" otherwise', () => {
        open('failed');
        expect(screen.getByLabelText('What kind of problem?')).toHaveValue('stuck');
    });

    it('sends the words with the comic and what the page was showing, and gives back a reference', async () => {
        open();
        expect(screen.getByLabelText('What kind of problem?')).toHaveValue('other');
        fireEvent.change(screen.getByLabelText('What kind of problem?'), { target: { value: 'grade' } });
        write('  The grade looks far too low.  ');
        fireEvent.click(screen.getByRole('button', { name: 'Send report' }));
        const done = await screen.findByRole('status');
        expect(done).toHaveTextContent('Your report was sent');
        expect(done).toHaveTextContent('PR-ABCD2345');
        expect(authFetchJson).toHaveBeenCalledTimes(1);
        const [path, init] = vi.mocked(authFetchJson).mock.calls[0];
        expect(path).toBe('/capture-submissions/sub-1/problem-report');
        expect(init).toMatchObject({ method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' } });
        const [body] = sentBodies();
        expect(body).toMatchObject({ category: 'grade', message: 'The grade looks far too low.', page_state: 'ready' });
        expect(body.client_report_id).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
        expect(Object.keys(body).sort()).toEqual(['category', 'client_report_id', 'message', 'page_state']);     // no job id: the server finds it
        expect(screen.queryByLabelText('What happened?')).toBeNull();
    });

    it('shows the server\'s own sentence when a report is refused, keeps the words, and sends the same report again', async () => {
        vi.mocked(authFetchJson).mockRejectedValueOnce(Object.assign(new Error('You have sent 20 reports in the last 24 hours, which is the most we take. Try again later.'), { status: 429 }));
        open();
        write('It is stuck.');
        fireEvent.click(screen.getByRole('button', { name: 'Send report' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('the most we take');
        expect(screen.getByLabelText('What happened?')).toHaveValue('It is stuck.');
        fireEvent.click(screen.getByRole('button', { name: 'Send report' }));
        await screen.findByRole('status');
        const [first, second] = sentBodies();
        expect(second.client_report_id).toBe(first.client_report_id);          // the server keeps one, not two
    });

    it('says so when the report could not be sent at all', async () => {
        vi.mocked(authFetchJson).mockRejectedValueOnce(new Error('Failed to fetch'));
        open();
        write('It is stuck.');
        fireEvent.click(screen.getByRole('button', { name: 'Send report' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('could not be sent');
        expect(screen.getByLabelText('What happened?')).toHaveValue('It is stuck.');
    });

    it('lets a second problem be reported, as a new report', async () => {
        open();
        write('First.');
        fireEvent.click(screen.getByRole('button', { name: 'Send report' }));
        fireEvent.click(await screen.findByRole('button', { name: 'Report another problem' }));
        expect(screen.getByLabelText('What happened?')).toHaveValue('');
        write('Second.');
        fireEvent.click(screen.getByRole('button', { name: 'Send report' }));
        await waitFor(() => expect(authFetchJson).toHaveBeenCalledTimes(2));
        const [first, second] = sentBodies();
        expect(second.client_report_id).not.toBe(first.client_report_id);
    });
});

describe('the support address', () => {
    it('is offered beside the form, with the comic already in the subject', () => {
        support.email = 'help@gradecast.example';
        open();
        const link = screen.getByRole('link', { name: 'help@gradecast.example' });
        expect(link.getAttribute('href')).toBe('mailto:help@gradecast.example?subject=' + encodeURIComponent('GradeCast problem with comic sub-1'));
    });

    it('is given with the reference once a report is sent', async () => {
        vi.mocked(authFetchJson).mockResolvedValue({ ...RECEIPT, support_email: 'help@gradecast.example' } as never);
        open();
        write('It is stuck.');
        fireEvent.click(screen.getByRole('button', { name: 'Send report' }));
        const done = await screen.findByRole('status');
        expect(done).toHaveTextContent('quote PR-ABCD2345');
        expect(screen.getByRole('link', { name: 'help@gradecast.example' }).getAttribute('href'))
            .toBe('mailto:help@gradecast.example?subject=' + encodeURIComponent('GradeCast problem report PR-ABCD2345'));
    });

    it('is not mentioned when none is set', async () => {
        open();
        expect(screen.queryByRole('link')).toBeNull();
        write('It is stuck.');
        fireEvent.click(screen.getByRole('button', { name: 'Send report' }));
        await screen.findByRole('status');
        expect(screen.queryByRole('link')).toBeNull();
    });
});
