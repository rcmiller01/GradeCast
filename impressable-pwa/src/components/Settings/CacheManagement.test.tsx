import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const db = vi.hoisted(() => ({
  getStorageUsage: vi.fn(),
  getStorageCounts: vi.fn(),
  getScans: vi.fn(),
  getAllBatchStates: vi.fn(),
  clearScans: vi.fn(),
  clearBatchStates: vi.fn(),
  clearAllBatchStates: vi.fn(),
  clearAllListingDrafts: vi.fn(),
  clearAllData: vi.fn(),
}));
vi.mock('../../db/db', () => db);
vi.mock('../../storage/collectionDB', () => ({ clearCollection: vi.fn() }));
vi.mock('../../services/coverBlobStore', () => ({ clearCoverBlobs: vi.fn() }));
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'alice', username: 'alice' } }) }));

beforeEach(() => {
  const zero = new Proxy({}, { get: () => 0 });
  db.getStorageUsage.mockResolvedValue(zero);
  db.getStorageCounts.mockResolvedValue(zero);
  db.getScans.mockResolvedValue([{ id: 's1' }, { id: 's2' }]);
  db.getAllBatchStates.mockResolvedValue([{ id: 'b1' }]);
  db.clearScans.mockResolvedValue(undefined);
  db.clearBatchStates.mockResolvedValue(undefined);
  vi.stubGlobal('confirm', vi.fn(() => true));
});
afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks(); });

it('clears the signed-in account scan history and batch states', async () => {
  const { CacheManagement } = await import('./CacheManagement');
  render(<CacheManagement />);
  fireEvent.click(await screen.findByRole('button', { name: /Clear Scan History \(2 items\)/ }));
  await vi.waitFor(() => expect(db.clearScans).toHaveBeenCalledWith('alice'));
  fireEvent.click(await screen.findByRole('button', { name: /Clear Batch States \(1 items\)/ }));
  await vi.waitFor(() => expect(db.clearBatchStates).toHaveBeenCalledWith('alice'));
  expect(db.clearAllBatchStates).not.toHaveBeenCalled();
});
