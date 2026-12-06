import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const response = (token: string, owner = 'alice') => new Response(JSON.stringify({
  access_token: token, user: { sub: owner, email: `${owner}@example.test` },
}), { status: 200 });
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(r => { resolve = r; }); return { promise, resolve }; }

describe('account lifecycle transport', () => {
  beforeEach(() => { vi.resetModules(); vi.stubEnv('VITE_BETA_AUTH_STRICT', 'true'); });
  afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs(); });

  it('orders cookie writes and discards refresh from before login intent', async () => {
    const first = deferred<Response>();
    const fetcher = vi.fn().mockReturnValueOnce(first.promise).mockResolvedValueOnce(response('bob-token', 'bob'));
    vi.stubGlobal('fetch', fetcher);
    const session = await import('./session');
    const refreshing = session.refreshAccessToken();
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
    const login = session.loginWithPassword('bob@example.test', 'synthetic');
    expect(fetcher).toHaveBeenCalledTimes(1); // The older Set-Cookie response must finish first.
    first.resolve(response('alice-late'));
    expect(await refreshing).toBeNull();
    await login;
    expect(session.peekAccessToken()).toBe('bob-token');
  });

  it('invalidates immediately at logout and never resurrects a late refresh', async () => {
    const first = deferred<Response>();
    const fetcher = vi.fn().mockReturnValueOnce(first.promise).mockResolvedValueOnce(new Response('{}'));
    vi.stubGlobal('fetch', fetcher);
    const session = await import('./session');
    session.setAccessToken('alice-token');
    const refreshing = session.refreshAccessToken();
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
    const logout = session.logoutSession();
    expect(session.peekAccessToken()).toBeNull();
    first.resolve(response('alice-late'));
    expect(await refreshing).toBeNull();
    await logout;
    expect(session.peekAccessToken()).toBeNull();
    expect(await session.getOrRefreshAccessToken()).toBeNull();
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('does not let an old refresh failure erase a newer token', async () => {
    const first = deferred<Response>(); vi.stubGlobal('fetch', vi.fn(() => first.promise));
    const session = await import('./session');
    const refreshing = session.refreshAccessToken();
    await Promise.resolve();
    session.setAccessToken('new-token');
    first.resolve(new Response('{}', { status: 401 }));
    expect(await refreshing).toBeNull();
    expect(session.peekAccessToken()).toBe('new-token');
  });

  it('coalesces concurrent refresh in the same account generation', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => response('refreshed')));
    const session = await import('./session');
    expect(await Promise.all([session.refreshAccessToken(), session.refreshAccessToken()])).toEqual(['refreshed', 'refreshed']);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it('never retries an old mutation with the new account token', async () => {
    const first = deferred<Response>(); const fetcher = vi.fn(() => first.promise);
    vi.stubGlobal('fetch', fetcher);
    const session = await import('./session'); session.setAccessToken('alice-token');
    const { authFetch } = await import('../api/apiClient');
    const request = authFetch('/capture-submissions', { method: 'POST' });
    const rejected = expect(request).rejects.toThrow('Account changed');
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
    session.setAccessToken('bob-token'); first.resolve(new Response('{}', { status: 401 }));
    await rejected;
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it('discards a successful old-account response after a switch', async () => {
    const first = deferred<Response>(); vi.stubGlobal('fetch', vi.fn(() => first.promise));
    const session = await import('./session'); session.setAccessToken('alice-token');
    const { authFetchJson } = await import('../api/apiClient');
    const request = authFetchJson('/capture-submissions/a');
    const rejected = expect(request).rejects.toThrow('Account changed');
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    session.setAccessToken('bob-token'); first.resolve(new Response('{"private":"alice"}'));
    await rejected;
  });

  it('rejects refresh when the shared cookie now belongs to a different account', async () => {
    const session = await import('./session');
    vi.stubGlobal('fetch', vi.fn(async () => response('alice-token', 'alice')));
    await session.loginWithPassword('alice@example.test', 'synthetic');
    const token = `header.${btoa(JSON.stringify({ sub: 'bob' }))}.synthetic-signature`;
    vi.stubGlobal('fetch', vi.fn(async () => response(token, 'bob')));
    expect(await session.refreshAccessToken()).toBeNull();
    expect(session.peekAccessToken()).toBeNull();
  });

  it('invalidates a visible session when another tab changes account', async () => {
    const session = await import('./session');
    const listener = vi.fn();
    // New public observer also owns the browser storage-event listener.
    const observe = (session as typeof session & { subscribeSessionChanges: (fn: () => void) => () => void }).subscribeSessionChanges;
    const unsubscribe = observe(listener);
    session.setAccessToken('alice-token');
    const before = session.sessionGeneration();
    window.dispatchEvent(new StorageEvent('storage', { key: 'impressable.auth-transition.v1', newValue: 'other-tab' }));
    expect(session.peekAccessToken()).toBeNull();
    expect(session.sessionGeneration()).toBeGreaterThan(before);
    expect(listener).toHaveBeenCalledTimes(2);
    unsubscribe();
  });

  it('does not sign out other tabs when a login attempt fails', async () => {
    localStorage.clear();
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{"detail":"Invalid credentials"}', { status: 401 })));
    const session = await import('./session');
    await expect(session.loginWithPassword('alice@example.test', 'wrong')).rejects.toThrow('Invalid credentials');
    expect(localStorage.getItem('impressable.auth-transition.v1')).toBeNull();
  });

  it('tells other tabs to re-check after a successful login, not to sign out', async () => {
    localStorage.clear();
    vi.stubGlobal('fetch', vi.fn(async () => response('alice-token', 'alice')));
    const session = await import('./session');
    await session.loginWithPassword('alice@example.test', 'synthetic');
    expect(localStorage.getItem('impressable.auth-transition.v1')).toMatch(/^login:/);
  });

  it('keeps refresh available after another tab signs in, so this tab can re-check', async () => {
    const session = await import('./session');
    const listener = vi.fn();
    const unsubscribe = session.subscribeSessionChanges(listener);
    session.setAccessToken('alice-token');
    window.dispatchEvent(new StorageEvent('storage', { key: 'impressable.auth-transition.v1', newValue: 'login:1:x' }));
    expect(session.peekAccessToken()).toBeNull();
    expect(listener).toHaveBeenLastCalledWith({ external: true, refreshAllowed: true });
    vi.stubGlobal('fetch', vi.fn(async () => response('bob-token', 'bob')));
    expect(await session.refreshAccessToken()).toBe('bob-token');
    unsubscribe();
  });

  it('clears only this tab when its refresh returns a different account', async () => {
    const session = await import('./session');
    vi.stubGlobal('fetch', vi.fn(async () => response('alice-token', 'alice')));
    await session.loginWithPassword('alice@example.test', 'synthetic');
    localStorage.clear();
    const token = `header.${btoa(JSON.stringify({ sub: 'bob' }))}.synthetic-signature`;
    vi.stubGlobal('fetch', vi.fn(async () => response(token, 'bob')));
    expect(await session.refreshAccessToken()).toBeNull();
    expect(localStorage.getItem('impressable.auth-transition.v1')).toBeNull();
  });

  it('holds cookie transport behind a same-origin browser lock', async () => {
    const external = deferred<void>();
    const lock = vi.fn(async (_name: string, action: () => Promise<unknown>) => { await external.promise; return action(); });
    vi.stubGlobal('navigator', { locks: { request: lock }, onLine: true });
    const fetcher = vi.fn(async () => response('alice-token', 'alice'));
    vi.stubGlobal('fetch', fetcher);
    const session = await import('./session');
    const login = session.loginWithPassword('alice@example.test', 'synthetic');
    await vi.waitFor(() => expect(lock).toHaveBeenCalledTimes(1));
    expect(fetcher).not.toHaveBeenCalled();
    external.resolve(); await login;
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it.each(['json', 'blob'] as const)('rejects a late raw-response %s body after account switch', async method => {
    const session = await import('./session'); session.setAccessToken('alice-token');
    const body = deferred<unknown>();
    const response = new Response('{}');
    vi.spyOn(response, method).mockImplementation(() => body.promise as never);
    vi.stubGlobal('fetch', vi.fn(async () => response));
    const { authFetch } = await import('../api/apiClient');
    const received = await authFetch('/capture-submissions/late-body');
    const reading = received[method]();
    const rejected = expect(reading).rejects.toThrow('Account changed');
    session.setAccessToken('bob-token'); body.resolve(method === 'json' ? { private: 'alice' } : new Blob(['alice']));
    await rejected;
  });
});
