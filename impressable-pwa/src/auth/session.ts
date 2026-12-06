export const AUTH_API_BASE_URL =
    import.meta.env.VITE_API_BASE_URL || import.meta.env.VITE_API_URL || 'http://127.0.0.1:5031';

let accessToken: string | null = null;
let owner: string | null = null;
let generation = 0;
let refreshAllowed = true; // Startup may restore a cookie; explicit logout may not.
let refreshInFlight: { generation: number; promise: Promise<string | null> } | null = null;
let cookieWrites: Promise<unknown> = Promise.resolve();
const transitionKey = 'impressable.auth-transition.v1';
export interface SessionChange { external: boolean; refreshAllowed: boolean }
const listeners = new Set<(change: SessionChange) => void>();

// Another tab signed in ("login:...") or out (anything else). After a sign-in the shared cookie
// belongs to whoever signed in, so this tab drops its token and may refresh to re-check identity
// (owner is cleared, so the refreshed account is adopted under a new generation). A sign-out, or
// an unrecognised value, leaves this tab signed out.
function otherTabTransition(event: StorageEvent): void {
    if (event.key !== transitionKey || !event.newValue) return;
    beginTransition(event.newValue.startsWith('login:'), false, true);
}
export function subscribeSessionChanges(listener: (change: SessionChange) => void): () => void {
    if (!listeners.size) window.addEventListener('storage', otherTabTransition);
    listeners.add(listener);
    return () => {
        listeners.delete(listener);
        if (!listeners.size) window.removeEventListener('storage', otherTabTransition);
    };
}

export class SessionChangedError extends Error {
    constructor() { super('Account changed. Reopen this page under the intended account.'); this.name = 'SessionChangedError'; }
}
export const sessionGeneration = () => generation;
export const sessionOwner = () => owner;
export function assertSession(expected: number, expectedOwner?: string): void {
    if (expected !== generation || (expectedOwner !== undefined && expectedOwner !== owner)) throw new SessionChangedError();
}
export function bindSessionOwner(expected: number, account: string): void {
    assertSession(expected);
    owner = account;
}
function broadcastTransition(kind: 'login' | 'logout'): void {
    try { globalThis.localStorage?.setItem(transitionKey, `${kind}:${Date.now()}:${Math.random()}`); }
    catch { /* Storage-disabled clients still reject a foreign refresh subject below. */ }
}
function beginTransition(allowRefresh: boolean, broadcast = true, external = false): number {
    generation += 1;
    accessToken = null;
    owner = null;
    refreshAllowed = allowRefresh;
    listeners.forEach(listener => listener({ external, refreshAllowed: allowRefresh }));
    if (broadcast) broadcastTransition('logout');
    return generation;
}
// All three auth operations mutate the same HttpOnly cookie. Serialize their
// network operations as well as rejecting stale JavaScript responses.
function serializeCookieWrite<T>(action: () => Promise<T>): Promise<T> {
    const locked = () => typeof navigator !== 'undefined' && navigator.locks
        ? navigator.locks.request('impressable.auth-cookie', action)
        : action();
    const next = cookieWrites.then(locked, locked);
    cookieWrites = next.catch(() => undefined);
    return next;
}
export function setAccessToken(token: string | null): void {
    beginTransition(token !== null);
    accessToken = token;
}
export const peekAccessToken = () => accessToken;

export async function refreshAccessToken(): Promise<string | null> {
    if (!refreshAllowed) return null;
    const expected = generation;
    if (refreshInFlight?.generation === expected) return refreshInFlight.promise;
    const promise = serializeCookieWrite(async () => {
        if (expected !== generation || !refreshAllowed) return null;
        const response = await fetch(`${AUTH_API_BASE_URL}/api/auth/refresh`, {
            method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ client_type: 'web' }),
        });
        if (expected !== generation) return null;
        if (!response.ok) { accessToken = null; return null; }
        const payload = (await response.json()) as { access_token: string };
        if (expected !== generation) return null;
        if (owner) {
            // This decodes identity only; the server remains the JWT authority.
            // A cookie changed by another origin/device must never change this
            // context's bearer identity while its UI still belongs to the old owner.
            let subject: unknown;
            try {
                const encoded = payload.access_token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
                subject = JSON.parse(atob(encoded)).sub;
            } catch { subject = null; }
            // Local only: the cookie's new owner may be signed in correctly in another tab.
            if (subject !== owner) { beginTransition(false, false); return null; }
        }
        accessToken = payload.access_token;
        return accessToken;
    }).finally(() => {
        if (refreshInFlight?.promise === promise) refreshInFlight = null;
    });
    refreshInFlight = { generation: expected, promise };
    return promise;
}
export async function getOrRefreshAccessToken(): Promise<string | null> {
    return accessToken ?? refreshAccessToken();
}
export interface SignedInProfile { sub: string; email: string; username?: string | null }

/** A refused sign-in: the HTTP status, the server's words, and for 409 signup_required its code and the token's email. */
export class SignInRefusedError extends Error {
    constructor(message: string, readonly status: number, readonly code: string | null = null, readonly email: string | null = null) {
        super(message);
        this.name = 'SignInRefusedError';
    }
}
function refusal(status: number, payload: unknown, fallback: string): SignInRefusedError {
    const detail = (payload as { detail?: unknown } | null)?.detail;
    if (typeof detail === 'string') return new SignInRefusedError(detail, status);
    if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
        const { message, code, email } = detail as { message?: unknown; code?: unknown; email?: unknown };
        return new SignInRefusedError(typeof message === 'string' ? message : fallback, status,
            typeof code === 'string' ? code : null, typeof email === 'string' ? email : null);
    }
    return new SignInRefusedError(fallback, status);
}

// Password and provider sign-in answer the same way (client_type web: the refresh token comes as a cookie).
function establishSession(path: string, body: unknown, fallback: string): Promise<SignedInProfile> {
    // Invalidate this tab's work now, but tell other tabs only once the login succeeds: a failed
    // attempt leaves the shared cookie, and so the other tabs' session, unchanged.
    const expected = beginTransition(false, false);
    return serializeCookieWrite(async () => {
        assertSession(expected);
        const response = await fetch(`${AUTH_API_BASE_URL}${path}`, {
            method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        const payload = await response.json().catch(() => ({}));
        assertSession(expected);
        if (!response.ok) throw refusal(response.status, payload, fallback);
        accessToken = payload.access_token;
        owner = payload.user.sub;
        refreshAllowed = true;
        broadcastTransition('login');
        return payload.user;
    });
}
export function loginWithPassword(email: string, password: string): Promise<SignedInProfile> {
    return establishSession('/api/auth/login', { email, password, client_type: 'web' }, 'Sign in failed');
}
/** Sign in with a Google or Apple identity token (M5b). `body` is the contract's request; client_type is always web here. */
export function loginWithProvider(provider: 'google' | 'apple', body: Record<string, unknown>): Promise<SignedInProfile> {
    return establishSession(`/api/auth/provider/${provider}`, { ...body, client_type: 'web' },
        'That sign-in could not be checked. Try again.');
}
export async function logoutSession(): Promise<void> {
    beginTransition(false);
    await serializeCookieWrite(async () => {
        await fetch(`${AUTH_API_BASE_URL}/api/auth/logout`, {
            method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({}),
        });
    });
}
