// The browser hand-off page for the phone apps (M5b, mobile/wire_contract_v1.md, "Routes the Android app calls"): Apple on Android,
// Google on iPhone. Provider scripts are mocked; the page's last step (leaving for the app) is mocked too.
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { ProviderHandoffPage, ProviderReturnPage } from './ProviderHandoffPage';
import { loadScript } from '../auth/providerScripts';
import { leaveFor } from '../auth/leavePage';

vi.mock('../auth/providerScripts', () => ({ loadScript: vi.fn() }));
vi.mock('../auth/leavePage', () => ({ leaveFor: vi.fn() }));

const CHALLENGE = 'E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM';   // base64url(sha256(verifier)), 43 characters
const enabled = {
  google: { enabled: true, client_id: 'google-client-from-status' },
  apple: { enabled: true, services_id: 'apple-services-from-status', redirect_uri: 'https://web.example/auth/provider-return' },
};
const handoffPosts: { url: string; body: Record<string, unknown> }[] = [];
function json(status: number, body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));
}
const fetchStub = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input);
  if (url.endsWith('/api/auth/status')) return json(200, { providers: enabled });
  if (/\/api\/auth\/provider\/(google|apple)\/handoff$/.test(url)) {
    handoffPosts.push({ url, body: JSON.parse(String(init?.body)) });
    return json(200, { code: 'one-time code' });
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
const AppleID = { auth: { init: vi.fn(), signIn: vi.fn(async () => ({ authorization: { id_token: 'apple-id-token', code: 'c' } })) } };

beforeEach(() => {
  handoffPosts.length = 0;
  googleConfig = undefined;
  vi.stubGlobal('fetch', fetchStub);
  vi.stubGlobal('google', google);
  vi.stubGlobal('AppleID', AppleID);
  vi.mocked(loadScript).mockResolvedValue(undefined);
});
afterEach(() => { vi.unstubAllGlobals(); });

const open = (search: string) => {
  render(<MemoryRouter initialEntries={[`/auth/provider-handoff${search}`]}><Routes>
    <Route path="/auth/provider-handoff" element={<ProviderHandoffPage />} />
  </Routes></MemoryRouter>);
  return userEvent.setup();
};

it.each([
  ['an unknown app', `?provider=google&challenge=${CHALLENGE}&app=windows`],
  ['no app', `?provider=google&challenge=${CHALLENGE}`],
  ['an unknown provider', `?provider=facebook&challenge=${CHALLENGE}&app=android`],
  ['no challenge', '?provider=apple&app=android'],
])('refuses %s with an error line and goes nowhere', async (_why, search) => {
  open(search);
  expect(await screen.findByRole('alert')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /Continue with/ })).toBeNull();
  expect(loadScript).not.toHaveBeenCalled();
  expect(leaveFor).not.toHaveBeenCalled();
  expect(handoffPosts).toHaveLength(0);
});

it.each([
  ['apple', 'android', 'Continue with Apple', 'com.comicgrader.app://signin?code=one-time%20code'],
  ['apple', 'android-beta', 'Continue with Apple', 'com.comicgrader.app.beta://signin?code=one-time%20code'],
  ['google', 'ios', 'Continue with Google', 'com.comicgrader.gradecast://signin?code=one-time%20code'],
])('signs in with %s for %s, posts the challenge, then returns to the app', async (provider, app, label, address) => {
  const user = open(`?provider=${provider}&challenge=${CHALLENGE}&app=${app}`);
  await user.click(await screen.findByRole('button', { name: label }));
  await waitFor(() => expect(leaveFor).toHaveBeenCalledWith(address));
  expect(handoffPosts).toHaveLength(1);
  expect(handoffPosts[0].url).toMatch(new RegExp(`/api/auth/provider/${provider}/handoff$`));
  const { nonce } = handoffPosts[0].body;
  expect(typeof nonce).toBe('string');
  expect((nonce as string).length).toBeGreaterThanOrEqual(32);
  expect(handoffPosts[0].body).toEqual({ id_token: `${provider}-id-token`, ...(provider === 'apple' ? { authorization_code: 'c' } : {}), nonce, challenge: CHALLENGE });
  if (provider === 'google') expect(googleConfig?.nonce).toBe(nonce);
});

it('shows the server\'s words when the hand-off is refused, and stays', async () => {
  fetchStub.mockImplementationOnce(() => json(200, { providers: enabled }))
    .mockImplementationOnce(() => json(401, { detail: 'That sign-in could not be checked. Try again.' }));
  const user = open(`?provider=apple&challenge=${CHALLENGE}&app=android`);
  await user.click(await screen.findByRole('button', { name: 'Continue with Apple' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('That sign-in could not be checked. Try again.');
  expect(leaveFor).not.toHaveBeenCalled();
});

it('says the provider is off when the server has it off', async () => {
  fetchStub.mockImplementationOnce(() => json(200, { providers: { google: { enabled: false }, apple: enabled.apple } }));
  open(`?provider=google&challenge=${CHALLENGE}&app=ios`);
  expect(await screen.findByRole('alert')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Continue with Google' })).toBeNull();
  expect(loadScript).not.toHaveBeenCalled();
});

it('the Apple return page just says the window can be closed', () => {
  render(<MemoryRouter><ProviderReturnPage /></MemoryRouter>);
  expect(screen.getByText('You can close this window.')).toBeInTheDocument();
});
