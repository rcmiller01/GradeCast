import { beforeEach, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { ResetPasswordPage, VerifyEmailPage } from './AccountLinkPages';
import { confirmPasswordReset, verifyEmail } from '../api/accountApi';

vi.mock('../api/accountApi', () => ({ confirmPasswordReset: vi.fn(), verifyEmail: vi.fn() }));
beforeEach(() => vi.clearAllMocks());
const at = (path: string, page: JSX.Element) => { render(<MemoryRouter initialEntries={[path]}>{page}</MemoryRouter>); return userEvent.setup(); };

it('confirms an address only when the button is pressed', async () => {
  vi.mocked(verifyEmail).mockResolvedValue({ message: 'ok' });
  const user = at('/auth/verify-email?token=the-token', <VerifyEmailPage />);
  expect(verifyEmail).not.toHaveBeenCalled();                  // opening the page spends nothing
  await user.click(screen.getByRole('button', { name: 'Confirm my email' }));
  expect(await screen.findByRole('status')).toHaveTextContent('Your email is confirmed');
  expect(verifyEmail).toHaveBeenCalledWith('the-token');
});

it('says so when a confirm link is used up or incomplete', async () => {
  vi.mocked(verifyEmail).mockRejectedValue(new Error('Token already used'));
  const user = at('/auth/verify-email?token=old', <VerifyEmailPage />);
  await user.click(screen.getByRole('button', { name: 'Confirm my email' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Token already used');
});

it('refuses a link with no token without calling the server', () => {
  at('/auth/reset-password', <ResetPasswordPage />);
  expect(screen.getByRole('alert')).toHaveTextContent('This link is incomplete');
  expect(screen.queryByLabelText('New password')).not.toBeInTheDocument();
});

it('changes the password when both entries match', async () => {
  vi.mocked(confirmPasswordReset).mockResolvedValue({ message: 'ok' });
  const user = at('/auth/reset-password?token=reset-token', <ResetPasswordPage />);
  await user.type(screen.getByLabelText('New password'), 'new-password-1');
  await user.type(screen.getByLabelText('New password again'), 'new-password-2');
  await user.click(screen.getByRole('button', { name: 'Change password' }));
  expect(screen.getByRole('alert')).toHaveTextContent('not the same');
  expect(confirmPasswordReset).not.toHaveBeenCalled();
  await user.clear(screen.getByLabelText('New password again'));
  await user.type(screen.getByLabelText('New password again'), 'new-password-1');
  await user.click(screen.getByRole('button', { name: 'Change password' }));
  expect(await screen.findByRole('status')).toHaveTextContent('signed out everywhere');
  expect(confirmPasswordReset).toHaveBeenCalledWith('reset-token', 'new-password-1');
});
