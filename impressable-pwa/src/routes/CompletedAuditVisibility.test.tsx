import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import { CollectionListPage } from './CollectionListPage';
import { HistoryPage } from './HistoryPage';
import { listCaptureQueue } from '../services/captureQueueService';

vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'owner' } }) }));
vi.mock('../hooks/useCollection', () => ({ useCollection: () => ({ items: [], loading: false, error: null }) }));
vi.mock('../hooks/useHistory', () => ({ useHistory: () => ({ scans: [], loading: false }) }));
vi.mock('../api/collectionApi', () => ({ collectionApi: {} }));
vi.mock('../services/captureQueueService', async original => ({
  ...await original<typeof import('../services/captureQueueService')>(), listCaptureQueue: vi.fn(),
}));

beforeEach(() => {
  vi.mocked(listCaptureQueue).mockResolvedValue({ counts: { completed: 1 }, next_cursor: null, items: [{
    submission_id: 'saved-review', client_submission_id: 'scan-one', job_id: 'job', state: 'completed',
    title: 'Sea Devils #12', created_at: '2026-09-01T12:00:00Z', updated_at: '2026-09-02T12:00:00Z',
    slots: ['front_flat', 'back_flat'], required_slots: ['front_flat', 'back_flat'],
    thumbnail_uri: null, version: 1, reviewed: 2, total: 2, failure: null,
  }] });
});

it('History retains completed account reviews', async () => {
  render(<MemoryRouter><HistoryPage /></MemoryRouter>);
  // Since alpha M2.6 the comic's name opens its result (the grade); the review itself, with its photos
  // and decisions, stays one press away on the same row.
  expect(await screen.findByRole('link', { name: 'Sea Devils #12' })).toHaveAttribute('href', '/results/saved-review');
  expect(screen.getByRole('link', { name: 'Audit of Sea Devils #12' })).toHaveAttribute('href', '/audit-queue/saved-review');
});
it.each([CollectionListPage])('Collection uses owned items rather than a completed-audit section', async Page => {
  render(<MemoryRouter><Page /></MemoryRouter>);
  expect(screen.queryByRole('region', {name:'Completed account audits'})).not.toBeInTheDocument();
});
