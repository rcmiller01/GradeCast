import { afterEach, expect, it, vi } from 'vitest';
import { accountHasPassword, confirmPasswordReset, deleteAccount, deleteAccountWithoutPassword, legalDocuments, reasonFrom, registerAccount, supportAddress, verifyEmail } from './accountApi';

const consent = { termsVersion: 't-1', privacyVersion: 'p-1', trainingOptIn: false };

afterEach(() => vi.unstubAllGlobals());
const answer = (body: unknown, status = 200) => vi.fn(async () => new Response(JSON.stringify(body), { status }));

it('sends the invite code with the sign-up and reports that the email link comes first', async () => {
  const fetcher = answer({ verification_required: true }, 201);
  vi.stubGlobal('fetch', fetcher);
  expect((await registerAccount('sam@example.test', 'long-enough-1', '  gc-abcd-efgh-jklm ', consent)).verification_required).toBe(true);
  const [url, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit];
  expect(url).toMatch(/\/api\/auth\/register$/);
  expect(JSON.parse(String(init.body))).toEqual({ email: 'sam@example.test', password: 'long-enough-1', invite_code: 'gc-abcd-efgh-jklm',
    accepted_terms_version: 't-1', accepted_privacy_version: 'p-1', training_opt_in: false });
  expect(init.headers).not.toHaveProperty('Authorization');
});

it('shows the server\'s own reason when it gives one, and a plain fallback when it does not', async () => {
  vi.stubGlobal('fetch', answer({ detail: { code: 'invite_invalid', message: 'This invite code is not valid. Ask for a new one.' } }, 400));
  await expect(registerAccount('sam@example.test', 'long-enough-1', 'GC-AAAA-AAAA-AAAA', consent)).rejects.toThrow('This invite code is not valid. Ask for a new one.');
  vi.stubGlobal('fetch', answer({ detail: 'Token already used' }, 400));
  await expect(verifyEmail('t')).rejects.toThrow('Token already used');
  vi.stubGlobal('fetch', answer({ detail: [{ loc: ['body', 'password'], msg: 'too short' }] }, 422));
  await expect(confirmPasswordReset('t', 'short')).rejects.toThrow('The password was not changed.');
  expect(reasonFrom(null, 'fallback')).toBe('fallback');
});

it('deletes the account with the password and the caller\'s own token', async () => {
  const fetcher = answer({ message: 'deleted' });
  vi.stubGlobal('fetch', fetcher);
  await deleteAccount('my-password', 'access-token');
  const [url, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit];
  expect(url).toMatch(/\/api\/auth\/delete-account$/);
  expect(init.headers).toMatchObject({ Authorization: 'Bearer access-token' });
  expect(JSON.parse(String(init.body))).toEqual({ password: 'my-password' });
});

// M5b: an account made with Google or Apple deletes itself with confirm DELETE instead of a password.
it('deletes an account without a password with confirm DELETE, and shows the server\'s 400 reason', async () => {
  const fetcher = answer({ message: 'deleted' });
  vi.stubGlobal('fetch', fetcher);
  await deleteAccountWithoutPassword('access-token');
  const [url, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit];
  expect(url).toMatch(/\/api\/auth\/delete-account$/);
  expect(init.headers).toMatchObject({ Authorization: 'Bearer access-token' });
  expect(JSON.parse(String(init.body))).toEqual({ confirm: 'DELETE' });
  vi.stubGlobal('fetch', answer({ detail: 'Type DELETE to confirm.' }, 400));
  await expect(deleteAccountWithoutPassword('access-token')).rejects.toThrow('Type DELETE to confirm.');
});

it('reads whether the account has a password from /me, and unknown when it does not say', async () => {
  const fetcher = answer({ sub: 's', email: 'sam@example.test', has_password: false });
  vi.stubGlobal('fetch', fetcher);
  expect(await accountHasPassword('access-token')).toBe(false);
  const [url, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit];
  expect(url).toMatch(/\/api\/auth\/me$/);
  expect(init.headers).toMatchObject({ Authorization: 'Bearer access-token' });
  vi.stubGlobal('fetch', answer({ sub: 's', email: 'sam@example.test', has_password: true }));
  expect(await accountHasPassword('access-token')).toBe(true);
  vi.stubGlobal('fetch', answer({ sub: 's', email: 'sam@example.test' }));
  expect(await accountHasPassword('access-token')).toBeNull();
  vi.stubGlobal('fetch', answer({ detail: 'nope' }, 500));
  expect(await accountHasPassword('access-token')).toBeNull();
});

// Robert, 12 Nov (end of M2): the support address on the sign-in page, for someone who cannot sign in.
it('reads the support address without a token, and none when the server has none', async () => {
  const fetcher = answer({ auth_provider: 'local', support_email: 'help@gradecast.example' });
  vi.stubGlobal('fetch', fetcher);
  expect(await supportAddress()).toBe('help@gradecast.example');
  const [url, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit | undefined];
  expect(url).toMatch(/\/api\/auth\/status$/);
  expect(JSON.stringify(init ?? {})).not.toMatch(/Authorization/);
  vi.stubGlobal('fetch', answer({ auth_provider: 'local', support_email: null }));
  expect(await supportAddress()).toBeNull();
});

it('reads the documents in force without a token', async () => {
  const fetcher = answer({ ready: true, documents: [{ name: 'terms', title: 'Terms of Use', version: 't-1', status: 'final' }] });
  vi.stubGlobal('fetch', fetcher);
  expect((await legalDocuments()).documents[0].version).toBe('t-1');
  const [url, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit];
  expect(url).toMatch(/\/api\/auth\/legal$/);
  expect(init.headers).toBeUndefined();
});
