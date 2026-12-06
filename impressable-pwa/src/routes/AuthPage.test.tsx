import { beforeEach, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { AuthPage } from './AuthPage';
import { legalDocuments, registerAccount, requestPasswordReset, resendVerification, supportAddress } from '../api/accountApi';

const signIn = vi.fn();
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ signIn }) }));
vi.mock('../api/accountApi', () => ({ legalDocuments: vi.fn(), registerAccount: vi.fn(), requestPasswordReset: vi.fn(), resendVerification: vi.fn(), supportAddress: vi.fn() }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
// Google and Apple sign-in are off here; AuthPage.providers.test.tsx covers them.
vi.mock('../api/providerAuthApi', () => ({ authProviders: async () => ({ google: { enabled: false }, apple: { enabled: false } }) }));

const inForce = { ready: true, documents: [
  { name: 'terms' as const, title: 'Terms of Use', version: 't-1', status: 'final' },
  { name: 'privacy' as const, title: 'Privacy Notice', version: 'p-1', status: 'final' }] };
beforeEach(() => { vi.clearAllMocks(); vi.mocked(legalDocuments).mockResolvedValue(inForce); vi.mocked(supportAddress).mockResolvedValue(null); });
const open = () => { render(<MemoryRouter><AuthPage /></MemoryRouter>); return userEvent.setup(); };

// An emailed link to a page that needs sign-in arrives here with the page in ?next= (alpha plan M2.3).
function Where() { const { pathname, search } = useLocation(); return <p data-testid="where">{pathname}{search}</p>; }
async function signInFrom(entry: string) {
  signIn.mockResolvedValue(undefined);
  render(<MemoryRouter initialEntries={[entry]}><Routes>
    <Route path="/auth" element={<AuthPage />} /><Route path="*" element={<Where />} />
  </Routes></MemoryRouter>);
  const user = userEvent.setup();
  await user.type(screen.getByLabelText('Email'), 'sam@example.test');
  await user.type(screen.getByLabelText('Password'), 'long-enough-1');
  await user.click(screen.getByRole('button', { name: 'Sign In' }));
  return (await screen.findByTestId('where')).textContent;
}

it('goes to the page the person asked for after signing in', async () => {
  expect(await signInFrom('/auth?next=%2Fresults%2Fabc-123%3Ffrom%3Demail')).toBe('/results/abc-123?from=email');
});

// The landing page used to be a portfolio of estimated values. Prices are off for the alpha (M2.8).
it('goes to the collection when no page was asked for', async () => {
  expect(await signInFrom('/auth')).toBe('/collection/list');
});

it.each(['https://evil.example/x', '//evil.example/x', '/\\evil.example', '/\t/evil.example', 'results/abc', '/auth?next=/auth'])(
  'does not follow %s: only a page of this app', async (next) => {
    expect(await signInFrom(`/auth?next=${encodeURIComponent(next)}`)).toBe('/collection/list');
  });

// The landing page's "I have an invite code" opens the sign-up form at once (alpha plan M2.9).
it('opens on the sign-up form when the address asks for it', () => {
  render(<MemoryRouter initialEntries={['/auth?mode=signup']}><AuthPage /></MemoryRouter>);
  expect(screen.getByLabelText('Invite code')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Create account' })).toBeInTheDocument();
});

it('opens on sign-in for any other mode in the address', () => {
  render(<MemoryRouter initialEntries={['/auth?mode=anything']}><AuthPage /></MemoryRouter>);
  expect(screen.queryByLabelText('Invite code')).toBeNull();
  expect(screen.getByRole('button', { name: 'Sign In' })).toBeInTheDocument();
});

it('creates an account with an invite code and then waits for the emailed link', async () => {
  vi.mocked(registerAccount).mockResolvedValue({ verification_required: true });
  vi.mocked(resendVerification).mockResolvedValue({ message: 'sent' });
  const user = open();
  await user.click(screen.getByRole('button', { name: 'Create an account' }));
  await user.type(screen.getByLabelText('Invite code'), 'GC-ABCD-EFGH-JKLM');
  await user.type(screen.getByLabelText('Email'), 'sam@example.test');
  await user.type(screen.getByLabelText('Password'), 'long-enough-1');
  expect(screen.getByRole('button', { name: 'Create account' })).toBeDisabled();      // not until the terms are accepted
  expect(screen.getByRole('link', { name: 'Terms of Use' })).toHaveAttribute('href', '/legal/terms');
  expect(screen.getByRole('link', { name: 'Privacy Notice' })).toHaveAttribute('href', '/legal/privacy');
  expect(screen.getByRole('checkbox', { name: /Optional: let GradeCast use/ })).not.toBeChecked();   // off unless chosen
  await user.click(screen.getByRole('checkbox', { name: /I agree to the/ }));
  await user.click(screen.getByRole('button', { name: 'Create account' }));
  expect(await screen.findByRole('status')).toHaveTextContent('We emailed a link to sam@example.test');
  expect(registerAccount).toHaveBeenCalledWith('sam@example.test', 'long-enough-1', 'GC-ABCD-EFGH-JKLM',
    { termsVersion: 't-1', privacyVersion: 'p-1', trainingOptIn: false });
  expect(signIn).not.toHaveBeenCalled();                       // no session until the address is confirmed
  await user.click(screen.getByRole('button', { name: 'Send the link again' }));
  await waitFor(() => expect(resendVerification).toHaveBeenCalledWith('sam@example.test'));
});

it('shows why a sign-up was refused and keeps the form', async () => {
  vi.mocked(registerAccount).mockRejectedValue(new Error('This invite code is not valid. Ask for a new one.'));
  const user = open();
  await user.click(screen.getByRole('button', { name: 'Create an account' }));
  await user.type(screen.getByLabelText('Invite code'), 'GC-AAAA-AAAA-AAAA');
  await user.type(screen.getByLabelText('Email'), 'sam@example.test');
  await user.type(screen.getByLabelText('Password'), 'long-enough-1');
  await user.click(await screen.findByRole('checkbox', { name: /I agree to the/ }));
  await user.click(screen.getByRole('checkbox', { name: /Optional: let GradeCast use/ }));
  await user.click(screen.getByRole('button', { name: 'Create account' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('This invite code is not valid');
  expect(vi.mocked(registerAccount).mock.calls[0][3]).toMatchObject({ trainingOptIn: true });
  expect(screen.getByLabelText('Invite code')).toBeInTheDocument();
});

it('asks for a reset link without saying whether the address has an account', async () => {
  vi.mocked(requestPasswordReset).mockResolvedValue({ message: 'ok' });
  const user = open();
  await user.click(screen.getByRole('button', { name: 'Forgot your password?' }));
  expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();
  await user.type(screen.getByLabelText('Email'), 'sam@example.test');
  await user.click(screen.getByRole('button', { name: 'Email me a reset link' }));
  expect(await screen.findByRole('status')).toHaveTextContent('If that address has an account');
  expect(requestPasswordReset).toHaveBeenCalledWith('sam@example.test');
});

it('still signs in, and shows a failed sign-in on the page', async () => {
  signIn.mockRejectedValueOnce(new Error('Invalid email or password'));
  const user = open();
  await user.type(screen.getByLabelText('Email'), 'sam@example.test');
  await user.type(screen.getByLabelText('Password'), 'long-enough-1');
  await user.click(screen.getByRole('button', { name: 'Sign In' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Invalid email or password');
  signIn.mockResolvedValueOnce(undefined);
  await user.click(screen.getByRole('button', { name: 'Sign In' }));
  await waitFor(() => expect(signIn).toHaveBeenCalledTimes(2));
});

it('does not offer sign-up while the terms are unfinished or cannot be loaded', async () => {
  vi.mocked(legalDocuments).mockResolvedValueOnce({ ...inForce, ready: false });
  const user = open();
  await user.click(screen.getByRole('button', { name: 'Create an account' }));
  expect(await screen.findByText('Sign-up is not open yet.')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Create account' })).toBeDisabled();
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Back to sign in' }));
  vi.mocked(legalDocuments).mockRejectedValueOnce(new Error('offline'));
  await user.click(screen.getByRole('button', { name: 'Create an account' }));
  expect(await screen.findByText('Sign-up is not open yet.')).toBeInTheDocument();
});

// Robert, 12 Nov (end of M2): someone who cannot sign in can still find where to write.
it('says where to write when sign-in fails, once the server has a support address', async () => {
  vi.mocked(supportAddress).mockResolvedValue('help@gradecast.example');
  open();
  const link = await screen.findByRole('link', { name: 'help@gradecast.example' });
  expect(link).toHaveAttribute('href', 'mailto:help@gradecast.example?subject=' + encodeURIComponent('GradeCast: I cannot sign in'));
  expect(link.closest('p')).toHaveTextContent('Cannot sign in?');
});

it('names no address when the server has none, or cannot be reached', async () => {
  open();
  await waitFor(() => expect(supportAddress).toHaveBeenCalled());
  expect(screen.queryByText(/Cannot sign in\?/)).toBeNull();
  vi.mocked(supportAddress).mockRejectedValue(new Error('Failed to fetch'));
  open();
  await waitFor(() => expect(supportAddress).toHaveBeenCalledTimes(2));
  expect(screen.queryByText(/Cannot sign in\?/)).toBeNull();
});
