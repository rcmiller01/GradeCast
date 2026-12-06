import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import { CompletedCaptureReviews } from './CompletedCaptureReviews';
import { listCaptureQueue, type CaptureQueueItem, type CaptureQueueListing } from '../services/captureQueueService';

const auth = vi.hoisted(() => ({ user: { userId: 'alice' } as { userId: string } | null }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => auth }));
vi.mock('../services/captureQueueService', async original => ({
  ...await original<typeof import('../services/captureQueueService')>(), listCaptureQueue: vi.fn(),
}));
const item = (id: string): CaptureQueueItem => ({ submission_id: id, client_submission_id: `scan-${id}`,
  title: id, job_id: 'job', state: 'completed', created_at: '2026-09-01T12:00:00Z', updated_at: '2026-09-02T12:00:00Z',
  slots: ['front_flat'], required_slots: ['front_flat'], thumbnail_uri: null, version: 1, reviewed: 0, total: 0, failure: null });
const listing = (ids: string[], cursor: string | null = null): CaptureQueueListing => ({ items: ids.map(item), counts: { completed: 3 }, next_cursor: cursor });
const ui = () => <MemoryRouter><CompletedCaptureReviews /></MemoryRouter>;
beforeEach(() => { vi.resetAllMocks(); auth.user = { userId: 'alice' }; });

it('loads later pages without duplicating entries and searches capture identities', async () => {
  vi.mocked(listCaptureQueue).mockResolvedValueOnce(listing(['Sea Devils', 'Green Lantern'], 'page2'))
    .mockResolvedValueOnce(listing(['Green Lantern', 'Tell it to the Marines']));
  render(ui());
  fireEvent.click(await screen.findByRole('button', { name: 'Load more completed audits' }));
  expect(await screen.findByRole('link', { name: 'Tell it to the Marines' })).toBeInTheDocument();
  expect(screen.getAllByRole('link', { name: 'Green Lantern' })).toHaveLength(1);
  expect(listCaptureQueue).toHaveBeenLastCalledWith('completed', 'page2');
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'scan-Sea' } });
  expect(screen.getByRole('link', { name: 'Sea Devils' })).toBeInTheDocument();
  expect(screen.queryByRole('link', { name: 'Green Lantern' })).not.toBeInTheDocument();
});

it('retains existing entries on refresh failure and distinguishes failure from an empty account', async () => {
  vi.mocked(listCaptureQueue).mockResolvedValueOnce(listing(['Saved comic'])).mockRejectedValueOnce(new Error('offline'));
  render(ui()); await screen.findByRole('link', { name: 'Saved comic' });
  fireEvent.click(screen.getByRole('button', { name: 'Refresh completed audits' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('could not be loaded');
  expect(screen.getByRole('link', { name: 'Saved comic' })).toBeInTheDocument();
  expect(screen.queryByText('No completed account audits yet.')).not.toBeInTheDocument();
});

it('drops an old account response after switching accounts and clears on sign out', async () => {
  let resolveOld!: (value: CaptureQueueListing) => void;
  vi.mocked(listCaptureQueue).mockReturnValueOnce(new Promise(resolve => { resolveOld = resolve; }))
    .mockResolvedValueOnce(listing(['Bob review']));
  const page = render(ui());
  await waitFor(() => expect(listCaptureQueue).toHaveBeenCalledTimes(1));
  auth.user = { userId: 'bob' }; page.rerender(ui());
  await screen.findByRole('link', { name: 'Bob review' });
  await act(async () => { resolveOld(listing(['Alice private review'])); });
  expect(screen.queryByRole('link', { name: 'Alice private review' })).not.toBeInTheDocument();
  auth.user = null; page.rerender(ui());
  expect(screen.queryByRole('link', { name: 'Bob review' })).not.toBeInTheDocument();
});
