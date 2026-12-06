import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import { claimUnownedHistory, getScans, initDB } from '../db/db';
import type { AnalysisRecord } from '../types/dbTypes';

vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'alice', username: 'alice' } }) }));
// The account's uploads come from the server and have their own tests (HistoryPage.test.tsx).
vi.mock('../components/AccountUploads', () => ({ AccountUploads: () => null }));

const legacy: AnalysisRecord = { id: 'legacy', timestamp: 1, imageThumbnail: 'synthetic', source: 'single', filename: null,
  result: { defects: [], roi: { recommendation: 'list_raw', estimated_profit: 0 }, current_grade: '6.0', potential_grade: '6.0' } as unknown as AnalysisRecord['result'] };

beforeEach(async () => {
  const db = await initDB(); await db.clear('scans'); await db.clear('batch_state');
});

it('offers unowned legacy scans to the signed-in user and adds them only on request', async () => {
  await (await initDB()).put('scans', legacy);
  const { HistoryPage } = await import('./HistoryPage');
  render(<MemoryRouter><HistoryPage /></MemoryRouter>);
  expect(await screen.findByText(/1 saved item on this browser came from before/)).toBeInTheDocument();
  expect(await getScans('alice')).toEqual([]);
  fireEvent.click(screen.getByRole('button', { name: 'Add to my history' }));
  await vi.waitFor(async () => expect((await getScans('alice')).map(s => s.id)).toEqual(['legacy']));
  await vi.waitFor(() => expect(screen.queryByText(/came from before/)).not.toBeInTheDocument());
  expect(await claimUnownedHistory('alice')).toEqual({ scans: 0, batches: 0 });
});

it('shows no prompt when there is no legacy history', async () => {
  await (await initDB()).put('scans', { ...legacy, id: 'mine', ownerId: 'alice' });      // the section shows only when there is something in it
  const { HistoryPage } = await import('./HistoryPage');
  render(<MemoryRouter><HistoryPage /></MemoryRouter>);
  await screen.findByText('Browser scan history');
  expect(screen.queryByText(/came from before/)).not.toBeInTheDocument();
});
