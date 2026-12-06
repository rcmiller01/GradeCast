import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { AccountUploads } from './AccountUploads';
import { listCaptureQueue, type CaptureQueueItem } from '../services/captureQueueService';

vi.mock('../contexts/AuthContext', () => { const user = { userId: 'owner' }; return { useAuth: () => ({ user }) }; });
vi.mock('../services/captureQueueService', async importOriginal => ({ ...await importOriginal<typeof import('../services/captureQueueService')>(), listCaptureQueue: vi.fn() }));

const item = (id: string, state: CaptureQueueItem['state'], grade?: string): CaptureQueueItem => ({
  submission_id: id, client_submission_id: `Phone-${id}`, job_id: `job-${id}`, state, title: `Comic ${id}`,
  created_at: '2026-11-14T12:00:00Z', updated_at: '2026-11-14T12:00:00Z', slots: ['front_flat', 'back_flat'],
  required_slots: ['front_flat', 'back_flat'], thumbnail_uri: null, reviewed: 4, total: 4, version: 1, failure: null, grade,
});

// Robert, 14 Nov: a book locked in leaves the queue and is tracked in History.
describe('History', () => {
  it('shows a locked-in book with its grade and its audit', async () => {
    vi.mocked(listCaptureQueue).mockResolvedValue({ items: [item('done', 'locked_in', '5.5'), item('open', 'completed', '6.0')],
      counts: { locked_in: 1, completed: 1 }, next_cursor: null });
    render(<MemoryRouter><AccountUploads /></MemoryRouter>);
    expect(await screen.findByText('Locked in at 5.5')).toBeInTheDocument();
    expect(screen.getByText('Graded 6.0')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Audit of Comic done' })).toHaveAttribute('href', '/audit-queue/done');
  });
});
