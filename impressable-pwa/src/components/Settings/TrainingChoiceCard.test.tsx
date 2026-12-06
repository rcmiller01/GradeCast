import { beforeEach, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { TrainingChoiceCard } from './TrainingChoiceCard';
import { authFetchJson } from '../../api/apiClient';

vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'sam' } }) }));
vi.mock('../../api/apiClient', () => ({ authFetchJson: vi.fn() }));
beforeEach(() => vi.clearAllMocks());

it('is off unless the person turns it on, and saves each change', async () => {
  vi.mocked(authFetchJson).mockResolvedValueOnce({ opted_in: false, recorded_at: null, operator: false })
    .mockResolvedValueOnce({ opted_in: true, recorded_at: '2026-11-10T00:00:00+00:00', operator: false });
  render(<MemoryRouter><TrainingChoiceCard /></MemoryRouter>);
  const box = await screen.findByRole('checkbox', { name: 'Use my photos and corrections for training' });
  expect(box).not.toBeChecked();
  expect(screen.getByRole('status')).toHaveTextContent('Off. Nothing of yours is used for training.');
  await userEvent.setup().click(box);
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('On.'));
  expect(authFetchJson).toHaveBeenLastCalledWith('/account-settings/training-choice',
    expect.objectContaining({ method: 'PUT', body: JSON.stringify({ opted_in: true }) }));
});

it('keeps showing the saved choice when a change fails', async () => {
  vi.mocked(authFetchJson).mockResolvedValueOnce({ opted_in: false, recorded_at: null, operator: false })
    .mockRejectedValueOnce(new Error('offline'));
  render(<MemoryRouter><TrainingChoiceCard /></MemoryRouter>);
  await userEvent.setup().click(await screen.findByRole('checkbox'));
  expect(await screen.findByRole('alert')).toHaveTextContent('The change was not saved');
  expect(screen.getByRole('checkbox')).not.toBeChecked();
});
