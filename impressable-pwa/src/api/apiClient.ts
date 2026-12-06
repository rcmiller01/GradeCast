/**
 * Authenticated API client.
 *
 * Wraps fetch() to automatically attach the self-hosted access token
 * as a Bearer token on every request.
 */

import { devUserHeaderAllowed, strictAuthEnabled } from '../auth/authMode';
import {
    assertSession,
    sessionGeneration,
    getOrRefreshAccessToken,
    peekAccessToken,
    refreshAccessToken,
} from '../auth/session';

export const API_BASE_URL =
    import.meta.env.VITE_API_BASE_URL ||
    import.meta.env.VITE_API_URL ||
    'http://127.0.0.1:5031';

function getDevUserId(): string {
    const key = 'dev_user_id';
    const envUserId = import.meta.env.VITE_DEV_USER_ID;
    if (envUserId) {
        globalThis.localStorage?.setItem(key, envUserId);
        return envUserId;
    }

    let id = globalThis.localStorage?.getItem(key);
    if (!id) {
        id = crypto.randomUUID();
        globalThis.localStorage?.setItem(key, id);
    }
    return id;
}

export async function getAuthHeaders(): Promise<Record<string, string>> {
    const token = strictAuthEnabled()
        ? await getOrRefreshAccessToken().catch(() => null)
        : peekAccessToken();
    if (token) {
        return { Authorization: `Bearer ${token}` };
    }
    return {};
}

/**
 * Fetch with automatic auth headers.
 * Use for requests where you manage the response yourself (e.g. FormData uploads).
 */
export interface AuthRequestInit extends RequestInit {
    expectedSession?: number;
    expectedOwner?: string;
}

const bodyMethods = new Set(['json', 'blob', 'arrayBuffer', 'text', 'formData']);
function guardResponse(response: Response, expected: number, owner?: string): Response {
    return new Proxy(response, {
        get(target, key) {
            const value = Reflect.get(target, key, target);
            if (key === 'clone') return () => {
                assertSession(expected, owner);
                return guardResponse(target.clone(), expected, owner);
            };
            if (typeof key === 'string' && bodyMethods.has(key) && typeof value === 'function') {
                return async (...args: unknown[]) => {
                    assertSession(expected, owner);
                    const payload = await Reflect.apply(value, target, args);
                    assertSession(expected, owner);
                    return payload;
                };
            }
            return typeof value === 'function' ? value.bind(target) : value;
        },
    });
}

export async function authFetch(
    endpoint: string,
    options: AuthRequestInit = {},
): Promise<Response> {
    const { expectedSession = sessionGeneration(), expectedOwner, ...requestOptions } = options;
    assertSession(expectedSession, expectedOwner);
    const authHeaders = await getAuthHeaders();
    assertSession(expectedSession, expectedOwner);
    if (strictAuthEnabled() && !authHeaders.Authorization) {
        throw new Error('Sign in required before syncing app data.');
    }

    const existingHeaders =
        options.headers instanceof Headers
            ? Object.fromEntries(options.headers.entries())
            : (options.headers as Record<string, string>) ?? {};

    const request = (headers: Record<string, string>) => fetch(`${API_BASE_URL}${endpoint}`, {
        ...requestOptions,
        credentials: 'include',
        headers: {
            ...(devUserHeaderAllowed() && !authHeaders.Authorization
                ? { 'X-User-Id': getDevUserId() }
                : {}),
            ...existingHeaders,
            ...headers,
        },
    });
    const response = await request(authHeaders);
    assertSession(expectedSession, expectedOwner);
    if (response.status !== 401 || !authHeaders.Authorization) return guardResponse(response, expectedSession, expectedOwner);

    const refreshed = await refreshAccessToken().catch(() => null);
    assertSession(expectedSession, expectedOwner);
    if (!refreshed) return guardResponse(response, expectedSession, expectedOwner);
    const retry = await request({ Authorization: `Bearer ${refreshed}` });
    assertSession(expectedSession, expectedOwner);
    return guardResponse(retry, expectedSession, expectedOwner);
}

/**
 * Fetch JSON with automatic auth headers.
 * Throws on non-2xx responses with the server's error detail.
 */
/**
 * A refusal from the server as an Error a page can show.
 *
 * The server refuses in two shapes: a sentence, or an object with a ``code`` and a ``message`` (the
 * hosted-book limits, the model-key checks). The object used to be shown to the person as raw JSON. Its
 * message is the Error's message; the code, the status and the whole detail ride along for code that
 * needs to tell refusals apart.
 */
export function refusalError(status: number, detail: unknown): Error & { status: number; code?: string; detail?: unknown } {
    const worded = detail !== null && typeof detail === 'object' && typeof (detail as { message?: unknown }).message === 'string';
    const message = typeof detail === 'string' ? detail : worded ? (detail as { message: string }).message : JSON.stringify(detail);
    const code = worded && typeof (detail as { code?: unknown }).code === 'string' ? (detail as { code: string }).code : undefined;
    return Object.assign(new Error(message), { status, code, detail });
}

export async function authFetchJson<T>(
    endpoint: string,
    options: AuthRequestInit = {},
): Promise<T> {
    const expectedSession = options.expectedSession ?? sessionGeneration();
    const response = await authFetch(endpoint, { ...options, expectedSession });
    if (!response.ok) {
        const err = await response
            .json()
            .catch(() => ({ detail: response.statusText }));
        throw refusalError(response.status, err.detail);
    }
    const payload = await response.json();
    assertSession(expectedSession, options.expectedOwner);
    return payload;
}
