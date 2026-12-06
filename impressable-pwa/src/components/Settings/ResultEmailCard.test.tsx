import { beforeEach, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { ResultEmailCard } from './ResultEmailCard';
import { authFetchJson } from '../../api/apiClient';

vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: { userId: 'sam' } }) }));
vi.mock('../../api/apiClient', () => ({ authFetchJson: vi.fn() }));
beforeEach(() => vi.clearAllMocks());

it('is on unless the person turns it off, and saves each change', async () => {
  vi.mocked(authFetchJson).mockResolvedValueOnce({ enabled: true, available: true })
    .mockResolvedValueOnce({ enabled: false, available: true });
  render(<MemoryRouter><ResultEmailCard /></MemoryRouter>);
  const box = await screen.findByRole('checkbox', { name: 'Email me when a comic is ready' });
  expect(box).toBeChecked();
  expect(screen.getByRole('status')).toHaveTextContent('On.');
  await userEvent.setup().click(box);
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Off.'));
  expect(authFetchJson).toHaveBeenLastCalledWith('/account-settings/result-email',
    expect.objectContaining({ method: 'PUT', body: JSON.stringify({ enabled: false }) }));
});

it('says so when this server does not send these emails, and offers no switch that would do nothing', async () => {
  vi.mocked(authFetchJson).mockResolvedValueOnce({ enabled: true, available: false });
  render(<MemoryRouter><ResultEmailCard /></MemoryRouter>);
  expect(await screen.findByRole('status')).toHaveTextContent('This server does not send these emails');
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
});

it('keeps showing the saved choice when a change fails', async () => {
  vi.mocked(authFetchJson).mockResolvedValueOnce({ enabled: true, available: true })
    .mockRejectedValueOnce(new Error('offline'));
  render(<MemoryRouter><ResultEmailCard /></MemoryRouter>);
  await userEvent.setup().click(await screen.findByRole('checkbox'));
  expect(await screen.findByRole('alert')).toHaveTextContent('The change was not saved');
  expect(screen.getByRole('checkbox')).toBeChecked();
});
