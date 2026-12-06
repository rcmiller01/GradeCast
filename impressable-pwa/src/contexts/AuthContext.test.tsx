import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

beforeEach(() => vi.resetModules());
afterEach(() => vi.unstubAllGlobals());

it('does not restore an old profile over a new login', async () => {
  let release!: (response: Response) => void;
  const fetcher = vi.fn()
    .mockResolvedValueOnce(new Response('{"access_token":"alice-token"}'))
    .mockImplementationOnce(() => new Promise<Response>(r => { release = r; }))
    .mockResolvedValueOnce(new Response('{"access_token":"bob-token","user":{"sub":"bob","email":"bob@example.test"}}'));
  vi.stubGlobal('fetch', fetcher);
  const { AuthProvider, useAuth } = await import('./AuthContext');
  let auth!: ReturnType<typeof useAuth>;
  function Probe() { auth = useAuth(); return <span>{auth.user?.userId ?? 'signed-out'}</span>; }
  render(<AuthProvider><Probe /></AuthProvider>);
  await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  await act(() => auth.signIn('bob@example.test', 'synthetic'));
  expect(screen.getByText('bob')).toBeInTheDocument();
  await act(async () => { release(new Response('{"sub":"alice","email":"alice@example.test"}')); });
  expect(screen.getByText('bob')).toBeInTheDocument();
});

it('clears the visible account immediately even if logout transport fails', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 401 })));
  const { AuthProvider, useAuth } = await import('./AuthContext');
  let auth!: ReturnType<typeof useAuth>;
  function Probe() { auth = useAuth(); return <span>{auth.user?.userId ?? 'signed-out'}</span>; }
  render(<AuthProvider><Probe /></AuthProvider>);
  await vi.waitFor(() => expect(auth.loading).toBe(false));
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{"access_token":"alice-token","user":{"sub":"alice","email":"alice@example.test"}}')));
  await act(() => auth.signIn('alice@example.test', 'synthetic'));
  vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Offline'); }));
  await act(async () => { await expect(auth.signOut()).rejects.toThrow('Offline'); });
  expect(screen.getByText('signed-out')).toBeInTheDocument();
});

it('re-checks the session when another tab signs in instead of staying signed out', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 401 })));
  const { AuthProvider } = await import('./AuthContext');
  const { useAuth } = await import('./AuthContext');
  function Probe() { const auth = useAuth(); return <span>{auth.user?.userId ?? 'signed-out'}</span>; }
  render(<AuthProvider><Probe /></AuthProvider>);
  await vi.waitFor(() => expect(screen.getByText('signed-out')).toBeInTheDocument());
  const token = `header.${btoa(JSON.stringify({ sub: 'alice' }))}.synthetic-signature`;
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url.endsWith('/api/auth/refresh')
    ? new Response(JSON.stringify({ access_token: token }))
    : new Response('{"sub":"alice","email":"alice@example.test"}')));
  await act(async () => {
    window.dispatchEvent(new StorageEvent('storage', { key: 'impressable.auth-transition.v1', newValue: 'login:1:x' }));
  });
  await vi.waitFor(() => expect(screen.getByText('alice')).toBeInTheDocument());
});
