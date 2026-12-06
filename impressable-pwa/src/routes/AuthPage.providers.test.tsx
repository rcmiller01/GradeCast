// Sign in with Google and Apple on the sign-in and sign-up forms (M5b, mobile/wire_contract_v1.md, "Routes the Android app calls").
// The provider scripts are never loaded here: loadScript is mocked and window.google / window.AppleID are fakes.
import { createHash } from 'node:crypto';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { AuthPage } from './AuthPage';
import { loadScript } from '../auth/providerScripts';
import { loginWithProvider } from '../auth/session';

const GOOGLE_SCRIPT = 'https://accounts.google.com/gsi/client';
const APPLE_SCRIPT = 'https://appleid.cdn-apple.com/appleauth/static/jsapi/appleid/1/en_US/appleid.auth.js';

vi.mock('../auth/providerScripts', () => ({ loadScript: vi.fn() }));
vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => ({ signIn: vi.fn(), signInWithProvider: (provider: 'google' | 'apple', body: Record<string, unknown>) => loginWithProvider(provider, body) }),
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const enabled = {
  google: { enabled: true, client_id: 'google-client-from-status' },
  apple: { enabled: true, services_id: 'apple-services-from-status', redirect_uri: 'https://web.example/auth/provider-return' },
};
const disabled = { google: { enabled: false }, apple: { enabled: false } };
const legal = { ready: true, documents: [
  { name: 'terms', title: 'Terms of Use', version: 't-1', status: 'final' },
  { name: 'privacy', title: 'Privacy Notice', version: 'p-1', status: 'final' }] };
const signedIn = { access_token: 'header.eyJzdWIiOiJ1LTEifQ.sig', token_type: 'bearer', user: { sub: 'u-1', email: 'sam@example.test' } };

type Answer = { status: number; body: unknown };
let providers: unknown;
let providerAnswers: Answer[];
const providerPosts: { url: string; body: Record<string, unknown> }[] = [];

function json(status: number, body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));
}
const fetchStub = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  if (url.endsWith('/api/auth/status')) return json(200, { support_email: null, providers });
  if (url.endsWith('/api/auth/legal')) return json(200, legal);
  if (/\/api\/auth\/provider\/(google|apple)$/.test(url)) {
    providerPosts.push({ url, body: JSON.parse(String(init?.body)) });
    const answer = providerAnswers.shift() ?? { status: 200, body: signedIn };
    return json(answer.status, answer.body);
  }
  return json(404, { detail: 'Not Found' });
});

let googleConfig: { client_id: string; callback: (answer: { credential: string }) => void; nonce: string } | undefined;
const google = { accounts: { id: {
  initialize: vi.fn((config: typeof googleConfig) => { googleConfig = config; }),
  prompt: vi.fn(() => { googleConfig?.callback({ credential: 'google-id-token' }); }),
  renderButton: vi.fn(),
  cancel: vi.fn(),
} } };
const AppleID = { auth: {
  init: vi.fn(),
  signIn: vi.fn(async () => ({ authorization: { id_token: 'apple-id-token', code: 'c' }, user: { name: { firstName: 'Sam', lastName: 'Lee' }, email: 'sam@example.test' } })),
} };

beforeEach(() => {
  providers = enabled;
  providerAnswers = [];
  providerPosts.length = 0;
  googleConfig = undefined;
  vi.stubGlobal('fetch', fetchStub);
  vi.stubGlobal('google', google);
  vi.stubGlobal('AppleID', AppleID);
  vi.mocked(loadScript).mockResolvedValue(undefined);
});
afterEach(() => { vi.unstubAllGlobals(); });

function Where() { const { pathname } = useLocation(); return <p data-testid="where">{pathname}</p>; }
function open(entry = '/auth') {
  render(<MemoryRouter initialEntries={[entry]}><Routes>
    <Route path="/auth" element={<AuthPage />} /><Route path="*" element={<Where />} />
  </Routes></MemoryRouter>);
  return userEvent.setup();
}
const blank = { invite_code: null, accepted_terms_version: null, accepted_privacy_version: null, training_opt_in: null };

it('shows no provider buttons, and loads no provider script, when the server has them off', async () => {
  providers = disabled;
  open();
  await waitFor(() => expect(fetchStub).toHaveBeenCalledWith(expect.stringMatching(/\/api\/auth\/status$/), expect.anything()));
  await screen.findByRole('button', { name: 'Sign In' });
  expect(screen.queryByRole('button', { name: 'Continue with Google' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Continue with Apple' })).toBeNull();
  await userEvent.setup().click(screen.getByRole('button', { name: 'Create an account' }));
  expect(screen.queryByRole('button', { name: 'Continue with Google' })).toBeNull();
  expect(loadScript).not.toHaveBeenCalled();
});

it('shows only the provider the server has on', async () => {
  providers = { google: { enabled: false }, apple: enabled.apple };
  open();
  expect(await screen.findByRole('button', { name: 'Continue with Apple' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Continue with Google' })).toBeNull();
});

it.each(['/auth', '/auth?mode=signup'])('shows both buttons on %s when the server has them on', async (entry) => {
  open(entry);
  expect(await screen.findByRole('button', { name: 'Continue with Google' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Continue with Apple' })).toBeInTheDocument();
});

it('signs in with Google: client id from the server, a random nonce, and the raw nonce sent as client_type web', async () => {
  const user = open();
  await user.click(await screen.findByRole('button', { name: 'Continue with Google' }));
  expect(await screen.findByTestId('where')).toHaveTextContent('/collection/list');
  expect(loadScript).toHaveBeenCalledWith(GOOGLE_SCRIPT);
  expect(loadScript).not.toHaveBeenCalledWith(APPLE_SCRIPT);
  expect(googleConfig?.client_id).toBe('google-client-from-status');
  expect(googleConfig?.nonce.length).toBeGreaterThanOrEqual(32);
  expect(providerPosts).toHaveLength(1);
  expect(providerPosts[0].url).toMatch(/\/api\/auth\/provider\/google$/);
  expect(providerPosts[0].body).toEqual({ id_token: 'google-id-token', nonce: googleConfig?.nonce, device_id: null, client_type: 'web',
    ...blank, given_name: null, family_name: null });
});

it('signs in with Apple: services id and return address from the server, sha256 nonce to Apple, raw nonce to the server', async () => {
  const user = open();
  await user.click(await screen.findByRole('button', { name: 'Continue with Apple' }));
  expect(await screen.findByTestId('where')).toHaveTextContent('/collection/list');
  expect(loadScript).toHaveBeenCalledWith(APPLE_SCRIPT);
  const config = AppleID.auth.init.mock.calls[0][0] as unknown as Record<string, unknown>;
  expect(config).toMatchObject({ clientId: 'apple-services-from-status', redirectURI: 'https://web.example/auth/provider-return',
    scope: 'name email', usePopup: true });
  const raw = providerPosts[0].body.nonce as string;
  expect(raw.length).toBeGreaterThanOrEqual(32);
  expect(config.nonce).toBe(createHash('sha256').update(raw).digest('hex'));
  expect(providerPosts[0].url).toMatch(/\/api\/auth\/provider\/apple$/);
  expect(providerPosts[0].body).toEqual({ id_token: 'apple-id-token', authorization_code: 'c', nonce: raw, device_id: null, client_type: 'web',
    ...blank, given_name: 'Sam', family_name: 'Lee' });
});

it('asks for the invite code and the terms when the account is new, then sends the same request with them', async () => {
  providerAnswers = [{ status: 409, body: { detail: { code: 'signup_required', message: 'Create an account first.', email: 'sam@example.test' } } }];
  const user = open();
  await user.click(await screen.findByRole('button', { name: 'Continue with Google' }));
  await user.type(await screen.findByLabelText('Invite code'), 'GC-ABCD-EFGH-JKLM');
  expect(screen.getByText(/sam@example\.test/)).toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'Terms of Use' })).toHaveAttribute('href', '/legal/terms');
  expect(screen.getByRole('button', { name: 'Create account' })).toBeDisabled();
  await user.click(screen.getByRole('checkbox', { name: /I agree to the/ }));
  await user.click(screen.getByRole('checkbox', { name: /Optional: let GradeCast use/ }));
  await user.click(screen.getByRole('button', { name: 'Create account' }));
  expect(await screen.findByTestId('where')).toHaveTextContent('/collection/list');
  expect(google.accounts.id.initialize).toHaveBeenCalledTimes(1);          // the same token, not a second sign-in
  expect(providerPosts).toHaveLength(2);
  expect(providerPosts[1].body).toEqual({ ...providerPosts[0].body, invite_code: 'GC-ABCD-EFGH-JKLM',
    accepted_terms_version: 't-1', accepted_privacy_version: 'p-1', training_opt_in: true });
});

it.each([
  [403, 'New accounts are not open yet.'],
  [401, 'That sign-in could not be checked. Try again.'],
])('shows the server\'s words for a %s', async (status, detail) => {
  providerAnswers = [{ status, body: { detail } }];
  const user = open();
  await user.click(await screen.findByRole('button', { name: 'Continue with Apple' }));
  expect(await screen.findByRole('alert')).toHaveTextContent(detail);
  expect(screen.queryByTestId('where')).toBeNull();
});
