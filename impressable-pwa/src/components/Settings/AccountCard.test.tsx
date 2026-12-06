import { beforeEach, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { AccountCard } from './AccountCard';
import { accountHasPassword, deleteAccount, deleteAccountWithoutPassword, signOutEverywhere } from '../../api/accountApi';

const auth = { user: { userId: 'sam', username: 'sam' } as { userId: string; username: string } | null, email: 'sam@example.test',
  signOut: vi.fn(async () => undefined), getAccessToken: vi.fn(async () => 'access-token') };
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => auth }));
vi.mock('../../api/accountApi', () => ({ accountHasPassword: vi.fn(), deleteAccount: vi.fn(), deleteAccountWithoutPassword: vi.fn(), signOutEverywhere: vi.fn() }));
beforeEach(() => { vi.clearAllMocks(); auth.user = { userId: 'sam', username: 'sam' }; vi.mocked(accountHasPassword).mockResolvedValue(true); });
const open = () => { render(<MemoryRouter><AccountCard /></MemoryRouter>); return userEvent.setup(); };

it('signs out here, or everywhere', async () => {
  vi.mocked(signOutEverywhere).mockResolvedValue({ message: 'ok' });
  const user = open();
  expect(screen.getByText('sam@example.test')).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Sign out' }));
  await waitFor(() => expect(auth.signOut).toHaveBeenCalledTimes(1));
  expect(signOutEverywhere).not.toHaveBeenCalled();
  await user.click(screen.getByRole('button', { name: 'Sign out everywhere' }));
  await waitFor(() => expect(signOutEverywhere).toHaveBeenCalledWith('access-token'));
  await waitFor(() => expect(auth.signOut).toHaveBeenCalledTimes(2));
});

it('deletes the account only after a second step and the password', async () => {
  vi.mocked(deleteAccount).mockRejectedValueOnce(new Error('That password is not right.')).mockResolvedValueOnce({ message: 'deleted' });
  const user = open();
  expect(screen.queryByLabelText('Your password')).not.toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Delete my account…' }));
  expect(screen.getByRole('button', { name: 'Delete everything' })).toBeDisabled();       // nothing typed yet
  await user.type(screen.getByLabelText('Your password'), 'wrong-password');
  await user.click(screen.getByRole('button', { name: 'Delete everything' }));
  expect(await screen.findByText('That password is not right.')).toBeInTheDocument();
  expect(auth.signOut).not.toHaveBeenCalled();                                            // still signed in
  expect(screen.getByLabelText('Your password')).toHaveValue('');                         // the password is not kept
  await user.type(screen.getByLabelText('Your password'), 'right-password');
  await user.click(screen.getByRole('button', { name: 'Delete everything' }));
  await waitFor(() => expect(deleteAccount).toHaveBeenLastCalledWith('right-password', 'access-token'));
  await waitFor(() => expect(auth.signOut).toHaveBeenCalledTimes(1));
});

it('lets a change of mind back out, and offers sign-in when nobody is signed in', async () => {
  const user = open();
  await user.click(screen.getByRole('button', { name: 'Delete my account…' }));
  await user.click(screen.getByRole('button', { name: 'Keep my account' }));
  expect(screen.queryByLabelText('Your password')).not.toBeInTheDocument();
  expect(deleteAccount).not.toHaveBeenCalled();
});

it('offers sign-in when nobody is signed in', () => {
  auth.user = null;
  open();
  expect(screen.getByRole('link', { name: 'Sign in' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Delete my account…' })).not.toBeInTheDocument();
});

// M5b: an account made with Google or Apple has no password; it confirms by typing DELETE.
it('asks an account without a password to type DELETE, and sends confirm DELETE', async () => {
  vi.mocked(accountHasPassword).mockResolvedValue(false);
  vi.mocked(deleteAccountWithoutPassword).mockRejectedValueOnce(new Error('Type DELETE to confirm.')).mockResolvedValueOnce({ message: 'deleted' });
  const user = open();
  await waitFor(() => expect(accountHasPassword).toHaveBeenCalledWith('access-token'));
  await user.click(screen.getByRole('button', { name: 'Delete my account…' }));
  const field = await screen.findByLabelText('Type DELETE to confirm');
  expect(screen.queryByLabelText('Your password')).not.toBeInTheDocument();
  expect(field).toHaveAttribute('type', 'text');
  const button = screen.getByRole('button', { name: 'Delete everything' });
  expect(button).toBeDisabled();
  await user.type(field, 'DELET');
  expect(button).toBeDisabled();                                                          // not DELETE yet
  await user.type(field, 'E');
  expect(button).toBeEnabled();
  await user.click(button);
  expect(await screen.findByText('Type DELETE to confirm.')).toBeInTheDocument();         // the server's own words
  expect(auth.signOut).not.toHaveBeenCalled();
  expect(deleteAccount).not.toHaveBeenCalled();
  await user.type(screen.getByLabelText('Type DELETE to confirm'), 'DELETE');
  await user.click(screen.getByRole('button', { name: 'Delete everything' }));
  await waitFor(() => expect(deleteAccountWithoutPassword).toHaveBeenLastCalledWith('access-token'));
  await waitFor(() => expect(auth.signOut).toHaveBeenCalledTimes(1));
});

it('keeps the password step when the server does not say whether there is a password', async () => {
  vi.mocked(accountHasPassword).mockResolvedValue(null);
  const user = open();
  await waitFor(() => expect(accountHasPassword).toHaveBeenCalled());
  await user.click(screen.getByRole('button', { name: 'Delete my account…' }));
  expect(screen.getByLabelText('Your password')).toHaveAttribute('type', 'password');
  expect(screen.queryByLabelText('Type DELETE to confirm')).not.toBeInTheDocument();
});
