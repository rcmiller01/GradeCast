import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { CaptureQueuePage } from './CaptureQueuePage';
import { listCaptureQueue, type CaptureQueueItem } from '../services/captureQueueService';
import { readRetakePlan } from '../services/captureRetakeService';

vi.mock('../contexts/AuthContext', () => { const user = { userId: 'owner' }; return { useAuth: () => ({ user }) }; });
vi.mock('../services/captureQueueService', async importOriginal => ({ ...await importOriginal<typeof import('../services/captureQueueService')>(), listCaptureQueue: vi.fn() }));
vi.mock('../api/apiClient', () => ({ authFetch: vi.fn(), authFetchJson: vi.fn() }));
import { authFetchJson } from '../api/apiClient';
vi.mock('../services/captureRetakeService', async importOriginal => ({ ...await importOriginal<typeof import('../services/captureRetakeService')>(), readRetakePlan: vi.fn() }));

const item = (id: string, state: CaptureQueueItem['state'] = 'ready'): CaptureQueueItem => ({
  submission_id: id, client_submission_id: `Phone-${id}`, job_id: `job-${id}`, state, title: `Comic ${id}`,
  created_at: '2026-08-28T12:00:00Z', updated_at: '2026-08-28T12:00:00Z', slots: ['front_flat', 'back_flat'],
  required_slots: ['front_flat', 'back_flat'], thumbnail_uri: null, reviewed: 1, total: 3, version: 0, failure: null,
});

describe('account capture queue', () => {
  beforeEach(() => { vi.mocked(listCaptureQueue).mockReset(); vi.mocked(readRetakePlan).mockReset(); });
  // Robert, 14 Nov: a book locked in has left the queue; it is in History and the collection.
  it('does not count a locked-in book as waiting', async () => {
    vi.mocked(listCaptureQueue).mockResolvedValue({ items: [item('a')], counts: { ready: 2, completed: 1, locked_in: 3 }, next_cursor: null });
    render(<MemoryRouter><CaptureQueuePage /></MemoryRouter>);
    expect(await screen.findByRole('button', { name: 'Waiting 2' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Completed 1' })).toBeInTheDocument();
  });

  it('keeps the issue details and starts recovery only when Retake is selected', async () => {
    const failed = { ...item('E', 'needs_attention'), failure: { message: 'Front angled: image is blurry', retryable: false, can_acknowledge: false, issues: [{ slot: 'front_angled' }] } };
    vi.mocked(listCaptureQueue).mockResolvedValue({ items: [failed], counts: { needs_attention: 1 }, next_cursor: null });
    vi.mocked(readRetakePlan).mockRejectedValue(new Error('Please reconnect'));
    render(<MemoryRouter><CaptureQueuePage /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: 'View issue' }));
    expect(screen.getByText('Front angled: image is blurry')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Close details' })).toBeInTheDocument();
    expect(readRetakePlan).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Retake', exact: true }));
    await waitFor(() => expect(readRetakePlan).toHaveBeenCalledWith('E', 'job-E'));
    expect(await screen.findByText('Please reconnect')).toBeInTheDocument();
    expect(screen.getByText('Front angled: image is blurry')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Close details' })).toBeInTheDocument();
  });
  // Alpha plan M2.10: a comic whose own-key grading stopped is paused, and its owner resumes it.
  it('shows a paused comic with its cause, a way to Settings and a Resume that starts it again', async () => {
    const paused = { ...item('P', 'needs_attention'), failure: { code: 'own_key_no_credit', retryable: true, can_acknowledge: false, issues: [],
      message: 'Paused: your model key\u2019s account ran out of credit. Add credit with the provider, then resume. Your photos are saved.' } };
    vi.mocked(listCaptureQueue).mockResolvedValue({ items: [paused], counts: { needs_attention: 1 }, next_cursor: null });
    vi.mocked(authFetchJson).mockResolvedValue({} as never);
    render(<MemoryRouter><CaptureQueuePage /></MemoryRouter>);
    expect(await screen.findByText('Paused')).toBeInTheDocument();                 // not "Needs attention"
    fireEvent.click(screen.getByRole('button', { name: 'View issue' }));
    expect(screen.getByText(/ran out of credit/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open Settings' })).toHaveAttribute('href', '/settings');
    expect(screen.queryByRole('button', { name: 'Retry processing' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Resume grading' }));
    await waitFor(() => expect(authFetchJson).toHaveBeenCalledWith('/capture-submissions/jobs/job-P/retry', expect.objectContaining({ method: 'POST' })));
  });
  it('describes a partial server draft without claiming the phone is still uploading or failed', async () => {
    vi.mocked(listCaptureQueue).mockResolvedValue({ items: [{ ...item('partial', 'uploading'), job_id: null }], counts: { uploading: 1 }, next_cursor: null });
    render(<MemoryRouter><CaptureQueuePage /></MemoryRouter>);
    expect(await screen.findByText('Comic partial')).toBeInTheDocument();
    expect(screen.getByText('Upload incomplete', { selector: 'span' })).toBeInTheDocument();
    expect(screen.getByText('Check or resume on the device used to upload')).toBeInTheDocument();
    expect(screen.queryByText('Uploading', { exact: true })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Start review' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
  });

  it('shows independent comics and start/resume actions without starting grading', async () => {
    vi.mocked(listCaptureQueue).mockResolvedValue({ items: [item('A'), item('B', 'in_review'), item('C', 'processing'), item('D', 'needs_attention')], counts: { ready: 1, in_review: 1, processing: 1, needs_attention: 1 }, next_cursor: null });
    render(<MemoryRouter><CaptureQueuePage /></MemoryRouter>);
    expect(await screen.findByText('Comic A')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Start review' })).toHaveAttribute('href', '/audit-queue/A');
    expect(screen.getByRole('link', { name: 'Resume' })).toHaveAttribute('href', '/audit-queue/B');
    fireEvent.click(screen.getByRole('button', { name: 'View issue' }));
    expect(screen.getByRole('region', { name: 'Capture recovery' })).toBeInTheDocument();
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Comic B' } });
    expect(screen.queryByText('Comic A')).not.toBeInTheDocument();
    expect(screen.getByText('Comic B')).toBeInTheDocument();
  });

  it('keeps useful existing rows visible on refresh failure', async () => {
    vi.mocked(listCaptureQueue).mockResolvedValueOnce({ items: [item('A')], counts: { ready: 1 }, next_cursor: null });
    render(<MemoryRouter><CaptureQueuePage /></MemoryRouter>);
    await screen.findByText('Comic A');
    vi.mocked(listCaptureQueue).mockRejectedValueOnce(new Error('Offline'));
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Offline');
    expect(screen.getByText('Comic A')).toBeInTheDocument();
  });

  it('loads another page without duplicating submissions', async () => {
    vi.mocked(listCaptureQueue).mockImplementation(async (_state, cursor) => cursor
      ? { items: [item('A'), item('B')], counts: { ready: 2 }, next_cursor: null }
      : { items: [item('A')], counts: { ready: 2 }, next_cursor: 'next' });
    render(<MemoryRouter><CaptureQueuePage /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: 'Load more comics' }));
    await waitFor(() => expect(screen.getByText('Comic B')).toBeInTheDocument());
    expect(screen.getAllByText('Comic A')).toHaveLength(1);
  });
  // Robert, 14 Nov 2026: test duplicates (two Werewolf by Night #40) could not leave the queue.
  it('removes a comic not yet audited after a confirm, and puts a removed one back from Removed', async () => {
    const extra = item('W');
    vi.mocked(listCaptureQueue).mockImplementation(async state => (state === 'retired'
      ? { items: [{ ...extra, can_put_back: true }, { ...item('R', 'completed'), can_put_back: false }], counts: {}, next_cursor: null }
      : { items: [extra, item('D', 'completed')], counts: { ready: 1, completed: 1 }, next_cursor: null }));
    vi.mocked(authFetchJson).mockResolvedValue({} as never);
    render(<MemoryRouter><CaptureQueuePage /></MemoryRouter>);
    const removeButtons = await screen.findAllByRole('button', { name: /^Remove Comic/ });
    expect(removeButtons).toHaveLength(1);                                        // a completed audit has none
    fireEvent.click(removeButtons[0]);
    expect(screen.getByText(/Its photos are kept, and you can put it back from Removed/)).toBeInTheDocument();
    expect(authFetchJson).not.toHaveBeenCalled();                                 // nothing until confirmed
    fireEvent.click(screen.getByRole('button', { name: 'Yes, remove it' }));
    await waitFor(() => expect(authFetchJson).toHaveBeenCalledWith('/capture-submissions/W/queue/remove', expect.objectContaining({ method: 'POST' })));

    fireEvent.click(screen.getByRole('button', { name: /^Removed/ }));
    await waitFor(() => expect(listCaptureQueue).toHaveBeenCalledWith('retired', undefined));
    expect(await screen.findByRole('button', { name: 'Put back Comic W' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Put back Comic R' })).toBeNull();   // retired another way: no undo here
    expect(screen.queryByRole('link', { name: 'Start review' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Put back Comic W' }));
    await waitFor(() => expect(authFetchJson).toHaveBeenCalledWith('/capture-submissions/W/queue/put-back', expect.objectContaining({ method: 'POST' })));
  });
  // Robert, 14 Nov 2026: rerun books with no audit answers through the new worker.
  it('grades a comic with no answers again after a confirm that says it is a new paid run', async () => {
    vi.mocked(listCaptureQueue).mockResolvedValue({ items: [item('G'), { ...item('S', 'in_review'), reviewed: 2 },
      { ...item('Z', 'in_review'), reviewed: 0 }, { ...item('C', 'completed'), grade: '5.5' }], counts: { ready: 1, in_review: 2, completed: 1 }, next_cursor: null });
    vi.mocked(authFetchJson).mockResolvedValue({} as never);
    render(<MemoryRouter><CaptureQueuePage /></MemoryRouter>);
    const buttons = await screen.findAllByRole('button', { name: /^Grade Comic .* again$/ });
    expect(buttons.map(b => b.getAttribute('aria-label'))).toEqual(['Grade Comic G again', 'Grade Comic Z again']);   // none with answers
    fireEvent.click(buttons[0]);
    expect(screen.getByText(/runs its photos through grading again, a new paid run, and replaces its current result/)).toBeInTheDocument();
    expect(authFetchJson).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Yes, grade it again' }));
    await waitFor(() => expect(authFetchJson).toHaveBeenCalledWith('/capture-submissions/G/grade-again', expect.objectContaining({ method: 'POST' })));
  });
  // Robert, 14 Nov 2026 ("Yes, those two"): a finished audit with no grade yet may be graded again, its answers set aside.
  it('grades a finished audit with no grade again only after a confirm that says its answers are set aside', async () => {
    vi.mocked(listCaptureQueue).mockResolvedValue({ items: [{ ...item('M', 'completed'), reviewed: 3, total: 3 }, { ...item('L', 'completed'), grade: '3.0' }],
      counts: { completed: 2 }, next_cursor: null });
    vi.mocked(authFetchJson).mockResolvedValue({} as never);
    render(<MemoryRouter><CaptureQueuePage /></MemoryRouter>);
    const buttons = await screen.findAllByRole('button', { name: /^Grade Comic .* again$/ });
    expect(buttons.map(b => b.getAttribute('aria-label'))).toEqual(['Grade Comic M again']);          // not one with a grade
    fireEvent.click(buttons[0]);
    expect(screen.getByText(/your 3 answers are set aside/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Yes, grade it again' }));
    await waitFor(() => expect(authFetchJson).toHaveBeenCalledWith('/capture-submissions/M/grade-again?replace_audit=true', expect.objectContaining({ method: 'POST' })));
  });
});
