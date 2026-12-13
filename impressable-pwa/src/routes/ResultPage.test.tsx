import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ResultPage } from './ResultPage';
import { lockIn, lockResult, readResult, reopenAudit, type CaptureResult } from '../services/captureResultService';
import { correctIdentity, type ComicIdentity } from '../services/comicIdentityService';

vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'owner' } }) }));
vi.mock('../services/captureResultService', () => ({ readResult: vi.fn(), lockResult: vi.fn(), reopenAudit: vi.fn(), lockIn: vi.fn() }));
vi.mock('../components/ProblemReport', () => ({
  ProblemReport: ({ submissionId, state }: { submissionId: string; state: string }) => <p>Report a problem with {submissionId} while {state}</p>,
}));
vi.mock('../services/comicIdentityService', async original => ({
  ...await original<typeof import('../services/comicIdentityService')>(), correctIdentity: vi.fn(),
}));

const at = (state: CaptureResult['state'], more: Partial<CaptureResult> = {}): CaptureResult =>
  ({ submission_id: 'one', job_id: 'job', state, ...more });
const ready = at('ready', {
  title: 'Amazing Fantasy #15', grade: '6.0', ai_grade: '8.5', locked_at: '2026-11-11T15:00:00Z',
  counts: { kept: 2, rejected: 1, added: 1, severity_changed: 1, type_changed: 0, noted: 0 },
  defects: [
    { id: 'corner', view: 'front_flat', type: 'corner_wear', label: 'Top right corner wear', status: 'kept', severity: 'Major', ai_severity: 'Minor', ai_type: null, rejected_because: null, note: null },
    { id: 'stain', view: 'front_flat', type: 'stain', label: 'Center stain', status: 'added', severity: 'Moderate', ai_severity: null, ai_type: null, rejected_because: null, note: null },
    { id: 'tear', view: 'front_flat', type: 'tear_chip', label: 'Middle left tear or chip', status: 'rejected', severity: null, ai_severity: null, ai_type: null, rejected_because: 'artwork', note: null },
    { id: 'crease', view: 'back_flat', type: 'crease_bend', label: 'Center crease or bend', status: 'kept', severity: 'Minor', ai_severity: null, ai_type: null, rejected_because: null, note: null },
  ],
  check_by_eye: ['stains', 'foxing', 'surface wear', 'fading', 'water damage'],
  not_checked: ['the interior beyond the centerfold', 'restoration', 'missing pages or coupons'],
  disclaimer: 'Decision support, not a certified grade.',
});

function open() {
  return render(<MemoryRouter initialEntries={['/results/one']}><Routes>
    <Route path="/results/:submissionId" element={<ResultPage />} />
    <Route path="/audit-queue/:submissionId" element={<h1>The audit</h1>} />
    <Route path="/audit-queue" element={<h1>Audit queue</h1>} />
    <Route path="/scan" element={<h1>Upload</h1>} />
    <Route path="/collection/list" element={<h1>Your collection</h1>} />
  </Routes></MemoryRouter>);
}

describe('the result a tester ends on', () => {
  beforeEach(() => { vi.mocked(readResult).mockReset(); vi.mocked(lockResult).mockReset(); });
  afterEach(() => { vi.useRealTimers(); });

  it('shows the locked grade and what the tester changed, and no AI grade from before the audit', async () => {
    vi.mocked(readResult).mockResolvedValue(ready); open();
    expect(await screen.findByRole('heading', { name: 'Amazing Fantasy #15' })).toBeInTheDocument();
    expect(screen.getByLabelText('Your grade')).toHaveTextContent('6.0');
    // Robert, 12 Nov (plan decision 14): no AI grade before the audit, even from a server that still sends one.
    expect(screen.queryByText(/AI grade/)).toBeNull();
    expect(document.body.textContent).not.toContain('8.5');
    expect(screen.getByText('1 rejected · 1 added · 1 severity changed')).toBeInTheDocument();
    expect(readResult).toHaveBeenCalledWith('one', expect.anything());
    expect(lockResult).not.toHaveBeenCalled();
  });

  it('lists the defects as audited: rejected rows stay, changed rows show both severities', async () => {
    vi.mocked(readResult).mockResolvedValue(ready); open();
    const front = within(await screen.findByRole('region', { name: 'Front cover' }));
    expect(front.getByText('Top right corner wear')).toBeInTheDocument();
    expect(front.getByText('Major (AI: Minor)')).toBeInTheDocument();
    expect(front.getByText('Center stain')).toBeInTheDocument();
    expect(front.getByText('Added by you · Moderate')).toBeInTheDocument();
    expect(front.getByText('Middle left tear or chip')).toBeInTheDocument();
    expect(front.getByText('Rejected: artwork')).toBeInTheDocument();
    const back = within(screen.getByRole('region', { name: 'Back cover' }));
    expect(back.getByText('Center crease or bend')).toBeInTheDocument();
    expect(back.getByText('Minor')).toBeInTheDocument();
  });

  it('says how many defects a box held and how far off a detached cover was', async () => {
    vi.mocked(readResult).mockResolvedValue({ ...ready, defects: [
      { id: 'crease', view: 'front_flat', type: 'crease_bend', label: 'Center crease or bend', status: 'kept', severity: 'Minor', ai_severity: null, ai_type: null, rejected_because: null, note: null, count: 3, state: null },
      { id: 'cover', view: 'back_flat', type: 'detached_cover', label: 'Center detached cover', status: 'added', severity: null, ai_severity: null, ai_type: null, rejected_because: null, note: null, count: null, state: 'Off one staple' },
    ] }); open();
    expect(await screen.findByText('Minor · 3 in this box')).toBeInTheDocument();
    expect(screen.getByText('Added by you · Off one staple')).toBeInTheDocument();
  });

  it('says what to check by eye and what was not checked', async () => {
    vi.mocked(readResult).mockResolvedValue(ready); open();
    const eye = within(await screen.findByRole('region', { name: 'Check by eye' }));
    expect(eye.getByText("These can be easy to miss, even when the app suggests some.")).toBeInTheDocument();
    for (const item of ready.check_by_eye!) expect(eye.getByText(item)).toBeInTheDocument();
    const notice = screen.getByRole('note', { name: 'Not checked' });
    expect(notice).toHaveTextContent('Not checked: the interior beyond the centerfold, restoration, missing pages or coupons.');
    expect(notice).toHaveTextContent('Decision support, not a certified grade.');
  });

  it('shows no price, no pressing advice and no confidence figure', async () => {
    vi.mocked(readResult).mockResolvedValue(ready); const page = open();
    await screen.findByLabelText('Your grade');
    expect(page.container.textContent).not.toMatch(/\$|value|price|press|confidence|roi|pro member|worth/i);
  });

  it('locks a completed audit once and then shows the grade', async () => {
    vi.mocked(readResult).mockResolvedValue(at('needs_lock', { title: 'Amazing Fantasy #15' }));
    vi.mocked(lockResult).mockResolvedValue(ready); open();
    expect(await screen.findByLabelText('Your grade')).toHaveTextContent('6.0');
    expect(lockResult).toHaveBeenCalledTimes(1); expect(lockResult).toHaveBeenCalledWith('one');
  });

  it('sends a tester whose audit is not finished to the audit, with no grade', async () => {
    vi.mocked(readResult).mockResolvedValue(at('needs_audit', { reviewed: 2, total: 5 })); open();
    expect(await screen.findByRole('heading', { name: 'Your audit comes first' })).toBeInTheDocument();
    expect(screen.getByText('2 of 5 findings checked so far.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Continue your audit' })).toHaveAttribute('href', '/audit-queue/one');
    expect(screen.queryByLabelText('Your grade')).not.toBeInTheDocument();
    expect(lockResult).not.toHaveBeenCalled();
  });

  it('waits while the book is assessed and shows the next step when it is done', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.mocked(readResult).mockResolvedValueOnce(at('processing')).mockResolvedValue(at('needs_audit', { reviewed: null, total: null })); open();
    expect(await screen.findByRole('heading', { name: 'Your comic is being assessed' })).toBeInTheDocument();
    expect(readResult).toHaveBeenCalledTimes(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
    expect(await screen.findByRole('heading', { name: 'Your audit comes first' })).toBeInTheDocument();
    expect(readResult).toHaveBeenCalledTimes(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
    expect(readResult).toHaveBeenCalledTimes(2);     // nothing to wait for once the audit is the next step
  });

  it('says so when the assessment failed and points at the audit queue', async () => {
    vi.mocked(readResult).mockResolvedValue(at('failed', { failure: { message: 'Front cover is too blurred to assess.', retryable: false } })); open();
    expect(await screen.findByRole('heading', { name: 'This comic could not be assessed' })).toBeInTheDocument();
    expect(screen.getByText('Front cover is too blurred to assess.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'See what to do in your audit queue' })).toHaveAttribute('href', '/audit-queue');
  });

  it('points back to the upload when photos are still missing', async () => {
    vi.mocked(readResult).mockResolvedValue(at('uploading', { job_id: null })); open();
    expect(await screen.findByRole('link', { name: 'Finish uploading this comic' })).toHaveAttribute('href', '/scan');
  });

  it('keeps the audit reachable when the grade cannot be locked', async () => {
    vi.mocked(readResult).mockResolvedValue(at('needs_lock'));
    vi.mocked(lockResult).mockRejectedValue(new Error('This audit cannot be locked yet: one accepted finding has no severity')); open();
    expect(await screen.findByRole('alert')).toHaveTextContent('This audit cannot be locked yet: one accepted finding has no severity');
    expect(screen.getByRole('link', { name: 'Open the audit' })).toHaveAttribute('href', '/audit-queue/one');
    await waitFor(() => expect(lockResult).toHaveBeenCalledTimes(1));
  });

  it('offers a retry when the result cannot be loaded', async () => {
    vi.mocked(readResult).mockRejectedValueOnce(new Error('submission not found')).mockResolvedValue(ready); open();
    expect(await screen.findByRole('alert')).toHaveTextContent('submission not found');
    screen.getByRole('button', { name: 'Try again' }).click();
    expect(await screen.findByLabelText('Your grade')).toHaveTextContent('6.0');
  });

  it('says an email will follow when one will, so the tester can close the page', async () => {
    vi.mocked(readResult).mockResolvedValue(at('processing', { email_when_ready: true })); open();
    await screen.findByRole('heading', { name: 'Your comic is being assessed' });
    expect(screen.getByRole('status')).toHaveTextContent('we will email you when your comic is ready to check');
  });

  it('promises no email when none will be sent', async () => {
    vi.mocked(readResult).mockResolvedValue(at('processing', { email_when_ready: false })); open();
    await screen.findByRole('heading', { name: 'Your comic is being assessed' });
    expect(screen.getByRole('status')).toHaveTextContent('You can leave it and come back');
    expect(screen.getByRole('status')).not.toHaveTextContent('email');
  });
  // What comic it is (alpha M2.7): shown as read from the cover, and fixed in one step.
  const readFromCover: ComicIdentity = { title: 'Amazing Fantasy', issue_number: '15', publisher: 'Marvel', year: 1962,
    gcd_issue_id: null, name: 'Amazing Fantasy #15', source: 'cover', read: null };
  const unread: ComicIdentity = { title: null, issue_number: null, publisher: null, year: null, gcd_issue_id: null,
    name: 'Unidentified comic', source: 'none', read: null };

  it('says what the cover was read as while the audit is still to do', async () => {
    vi.mocked(readResult).mockResolvedValue(at('needs_audit', { identity: readFromCover })); open();
    const card = within(await screen.findByRole('region', { name: 'This comic' }));
    expect(card.getByText('Amazing Fantasy #15')).toBeInTheDocument();
    expect(card.getByRole('button', { name: 'Not the right comic? Fix it' })).toBeInTheDocument();
  });

  it('shows the new name at once when the owner names a comic the cover could not', async () => {
    const named: ComicIdentity = { ...unread, title: 'Sea Devils', issue_number: '12', name: 'Sea Devils #12', source: 'you' };
    vi.mocked(readResult).mockResolvedValue({ ...ready, title: 'Unidentified comic', identity: unread });
    vi.mocked(correctIdentity).mockResolvedValue(named);
    open();
    expect(await screen.findByRole('heading', { level: 1, name: 'Unidentified comic' })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Sea Devils' } });
    fireEvent.change(screen.getByLabelText('Issue'), { target: { value: '12' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save this name' }));
    await waitFor(() => expect(correctIdentity).toHaveBeenCalledWith('one', { title: 'Sea Devils', issue_number: '12' }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Sea Devils #12' })).toBeInTheDocument();
    expect(screen.getByLabelText('Your grade')).toHaveTextContent('6.0');        // the grade is not touched by a name
  });

  // What a comic cost (alpha M2.10): shown for a comic graded on the owner's own model key, with the
  // models and providers that ran. A comic on GradeCast's key cost its owner nothing and shows no figure.
  const ownCost = { paid_by: 'you' as const, cost_usd: 0.4325, cost_complete: true, calls: 31, models: [
    { model: 'google/gemini-3.8-flash', providers: ['Google AI Studio'], calls: 29, cost_usd: 0.4 },
    { model: 'anthropic/claude-sonnet-5', providers: ['Anthropic'], calls: 2, cost_usd: 0.0325 }] };

  it('says what a comic graded on your own key cost, and which models ran', async () => {
    vi.mocked(readResult).mockResolvedValue({ ...ready, cost: ownCost }); open();
    const cost = await screen.findByRole('region', { name: 'What this comic cost' });
    expect(cost).toHaveTextContent('$0.43 on your own model key');
    expect(cost).toHaveTextContent('31 model calls');
    expect(cost).toHaveTextContent('google/gemini-3.8-flash (Google AI Studio)');
    expect(cost).toHaveTextContent('anthropic/claude-sonnet-5 (Anthropic)');
    expect(cost.textContent).not.toMatch(/at least/);
  });

  it('says "at least" when the provider did not report the cost of every call', async () => {
    vi.mocked(readResult).mockResolvedValue({ ...ready, cost: { ...ownCost, cost_complete: false } }); open();
    expect(await screen.findByRole('region', { name: 'What this comic cost' })).toHaveTextContent('at least $0.43');
  });

  it('says a comic graded on our key cost its owner nothing, with no figure', async () => {
    vi.mocked(readResult).mockResolvedValue({ ...ready, cost: { paid_by: 'gradecast', calls: 31, models: ownCost.models.map(({ model, providers, calls }) => ({ model, providers, calls })) } }); open();
    const cost = await screen.findByRole('region', { name: 'What this comic cost' });
    expect(cost).toHaveTextContent('at no cost to you');
    expect(cost.textContent).not.toMatch(/\$/);
    expect(cost).toHaveTextContent('google/gemini-3.8-flash (Google AI Studio)');       // the models are still named
  });

  it('shows the cost as soon as the comic is assessed, before the audit', async () => {
    vi.mocked(readResult).mockResolvedValue(at('needs_audit', { cost: ownCost })); open();
    expect(await screen.findByRole('region', { name: 'What this comic cost' })).toHaveTextContent('$0.43');
  });

  it('shows no cost section for a result that carries none', async () => {
    vi.mocked(readResult).mockResolvedValue(ready); open();
    await screen.findByLabelText('Your grade');
    expect(screen.queryByRole('region', { name: 'What this comic cost' })).toBeNull();
  });

  // Alpha plan M2.11: "report a problem" on each result. It is there wherever the comic is, because a
  // comic that is stuck or failed is the likeliest one to report.
  it.each(['ready', 'needs_audit', 'needs_lock', 'processing', 'failed', 'uploading'] as const)('offers "Report a problem" on a comic that is %s', async (state) => {
    vi.mocked(readResult).mockResolvedValue(state === 'ready' ? ready : at(state));
    vi.mocked(lockResult).mockRejectedValue(new Error('not now'));
    open();
    expect(await screen.findByText(`Report a problem with one while ${state}`)).toBeInTheDocument();
  });

  it('does not offer it before the comic has loaded', () => {
    vi.mocked(readResult).mockReturnValue(new Promise(() => {}));
    open();
    expect(screen.queryByText(/Report a problem with/)).toBeNull();
  });

  it('calls a comic whose own key failed paused, and says how to carry on', async () => {
    vi.mocked(readResult).mockResolvedValue(at('failed', { failure: { code: 'own_key_no_credit', retryable: true,
      message: 'Paused: your model key\u2019s account ran out of credit. Add credit with the provider, then resume. Your photos are saved.' } })); open();
    expect(await screen.findByRole('heading', { name: 'This comic is paused' })).toBeInTheDocument();
    expect(screen.getByText(/ran out of credit/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open Settings' })).toHaveAttribute('href', '/settings');
    expect(screen.getByRole('link', { name: 'Resume it from your audit queue' })).toHaveAttribute('href', '/audit-queue');
    expect(screen.queryByRole('heading', { name: 'This comic could not be assessed' })).toBeNull();
  });

  it('shows no card for a comic that has not been read yet', async () => {
    vi.mocked(readResult).mockResolvedValue(at('processing')); open();
    await screen.findByRole('heading', { name: 'Your comic is being assessed' });
    expect(screen.queryByRole('region', { name: 'This comic' })).toBeNull();
  });

  it('reopens a locked audit when the owner confirms, and takes them to it', async () => {
    vi.mocked(readResult).mockResolvedValue(ready); vi.mocked(reopenAudit).mockResolvedValue(undefined);
    const ask = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
    open();
    const button = await screen.findByRole('button', { name: 'Reopen the audit' });
    fireEvent.click(button);                                                    // said no: nothing happens
    expect(reopenAudit).not.toHaveBeenCalled();
    fireEvent.click(button);
    expect(ask).toHaveBeenLastCalledWith(expect.stringMatching(/answers stay|replaces this grade/i));
    expect(await screen.findByRole('heading', { name: 'The audit' })).toBeInTheDocument();
    expect(reopenAudit).toHaveBeenCalledWith('one');
  });

  // Robert, 14 Nov: no upload button here; "Lock it in" in place of "View in your collection".
  it('offers Lock it in, See your audit and Reopen, and no upload or collection link, before it is locked in', async () => {
    vi.mocked(readResult).mockResolvedValue({ ...ready, locked_in: false }); open();
    expect(await screen.findByRole('button', { name: 'Lock it in and remove from queue' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'See your audit' })).toHaveAttribute('href', '/audit-queue/one');
    expect(screen.getByRole('button', { name: 'Reopen the audit' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Upload another comic' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'View in your collection' })).toBeNull();
  });

  it('locks it in when asked, then says it is in History and the collection', async () => {
    vi.mocked(readResult).mockResolvedValue({ ...ready, locked_in: false });
    vi.mocked(lockIn).mockResolvedValue(undefined);
    open();
    fireEvent.click(await screen.findByRole('button', { name: 'Lock it in and remove from queue' }));
    expect(lockIn).toHaveBeenCalledWith('one');
    expect(await screen.findByText(/Locked in/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Lock it in and remove from queue' })).toBeNull();
    expect(screen.getByRole('link', { name: 'View in your collection' })).toHaveAttribute('href', '/collection/list');
    expect(screen.getByRole('link', { name: 'History' })).toHaveAttribute('href', '/history');
    expect(screen.getByRole('button', { name: 'Reopen the audit' })).toBeInTheDocument();
  });

  it('says so when locking in fails, and keeps the button', async () => {
    vi.mocked(readResult).mockResolvedValue({ ...ready, locked_in: false });
    vi.mocked(lockIn).mockRejectedValue(new Error('Only a graded comic can be locked in; finish its audit first'));
    open();
    fireEvent.click(await screen.findByRole('button', { name: 'Lock it in and remove from queue' }));
    expect(await screen.findByText(/Only a graded comic can be locked in/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Lock it in and remove from queue' })).toBeEnabled();
  });

  it('shows a book already locked in as locked in', async () => {
    vi.mocked(readResult).mockResolvedValue({ ...ready, locked_in: true }); open();
    expect(await screen.findByText(/Locked in/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Lock it in and remove from queue' })).toBeNull();
  });

  it('offers no reopen before there is a grade', async () => {
    vi.mocked(readResult).mockResolvedValue(at('needs_audit', { reviewed: 2, total: 5 })); open();
    await screen.findByRole('heading', { name: 'Your audit comes first' });
    expect(screen.queryByRole('button', { name: 'Reopen the audit' })).toBeNull();
  });
});

it('distinguishes a count edit from unchanged boxes and explains a once-only pair', async () => {
  vi.mocked(readResult).mockResolvedValue({
    ...ready, counts: { kept: 2, added: 0, rejected: 0, noted: 0, severity_changed: 0, type_changed: 0 },
    review_summary: { compared_to: 'prior_review', observed_boxes: 2, linked_pairs: 1, counted_boxes: 1,
      page: 'light_tan', changes: ['Front cover · corner wear · Count 2 → 20'] },
    defects: [{ ...ready.defects![0], counted: true, grade_note: 'Matched pair counted once at Major' }],
  });
  open();
  expect(await screen.findByText(/Count 2 → 20/)).toBeInTheDocument();
  expect(screen.getByText(/Matched pair counted once at Major/)).toBeInTheDocument();
  expect(screen.getByText(/2 observations · 1 pair · 1 counted box/)).toBeInTheDocument();
  expect(screen.getByText(/Light tan/)).toBeInTheDocument();
  expect(screen.queryByText(/kept every finding/)).toBeNull();
});
