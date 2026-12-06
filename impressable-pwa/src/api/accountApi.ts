// Sign-up, the two emailed links, signing out everywhere and deleting the account (alpha plan M1.5).
// These calls are made before or outside a signed-in page, so they do not go through authFetch.
import { AUTH_API_BASE_URL } from '../auth/session';

/** The server's own words for what went wrong, or `fallback` when it sent none worth showing. */
export function reasonFrom(payload: unknown, fallback: string): string {
    const detail = (payload as { detail?: unknown } | null)?.detail;
    if (typeof detail === 'string') return detail;
    if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
        const message = (detail as { message?: unknown }).message;
        if (typeof message === 'string') return message;
    }
    return fallback;
}

async function post<T>(path: string, body: unknown, fallback: string, accessToken?: string): Promise<T> {
    const response = await fetch(`${AUTH_API_BASE_URL}${path}`, {
        method: 'POST', credentials: 'include', cache: 'no-store',
        headers: { 'Content-Type': 'application/json', ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}) },
        body: JSON.stringify(body),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(reasonFrom(payload, fallback));
    return payload as T;
}

export interface SignUpAnswer { verification_required: boolean; message?: string | null }
export interface Message { message: string }

/** The Terms of Use and the Privacy Notice in force (alpha plan M1.6). */
export interface LegalDocument { name: 'terms' | 'privacy'; title: string; version: string; status: string; text?: string }
export interface LegalDocuments { ready: boolean; documents: LegalDocument[] }
async function get<T>(path: string, fallback: string): Promise<T> {
    const response = await fetch(`${AUTH_API_BASE_URL}${path}`, { cache: 'no-store' });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(reasonFrom(payload, fallback));
    return payload as T;
}
export const legalDocuments = () => get<LegalDocuments>('/api/auth/legal', 'The terms could not be loaded.');
/** Where to write when sign-in fails (Robert, 12 Nov, end of M2), read without signing in; null when none is set. */
export const supportAddress = async (): Promise<string | null> =>
    (await get<{ support_email?: string | null }>('/api/auth/status', 'The support address could not be loaded.')).support_email || null;
export const legalDocument = (name: string) =>
    get<LegalDocument>(`/api/auth/legal/${encodeURIComponent(name)}`, 'This document could not be loaded.');

/** What the person agreed to on the sign-up form: the versions they were shown, and the optional training choice. */
export interface SignUpConsent { termsVersion: string; privacyVersion: string; trainingOptIn: boolean }
export const registerAccount = (email: string, password: string, inviteCode: string, consent: SignUpConsent) =>
    post<SignUpAnswer>('/api/auth/register', {
        email, password, invite_code: inviteCode.trim(), accepted_terms_version: consent.termsVersion,
        accepted_privacy_version: consent.privacyVersion, training_opt_in: consent.trainingOptIn,
    }, 'The account was not created.');
export const verifyEmail = (token: string) =>
    post<Message>('/api/auth/verify-email', { token }, 'This link is not valid any more.');
export const resendVerification = (email: string) =>
    post<Message>('/api/auth/resend-verification', { email }, 'The link was not sent. Try again.');
export const requestPasswordReset = (email: string) =>
    post<Message>('/api/auth/password-reset/request', { email }, 'The link was not sent. Try again.');
export const confirmPasswordReset = (token: string, password: string) =>
    post<Message>('/api/auth/password-reset/confirm', { token, password }, 'The password was not changed.');
export const signOutEverywhere = (accessToken: string) =>
    post<Message>('/api/auth/logout-all', {}, 'Signing out everywhere failed.', accessToken);
export const deleteAccount = (password: string, accessToken: string) =>
    post<Message>('/api/auth/delete-account', { password }, 'The account was not deleted.', accessToken);
/** An account made with Google or Apple has no password (M5b): it confirms by typing DELETE. */
export const deleteAccountWithoutPassword = (accessToken: string) =>
    post<Message>('/api/auth/delete-account', { confirm: 'DELETE' }, 'The account was not deleted.', accessToken);
/** Whether the signed-in account has a password, from /api/auth/me; null when the server does not say or the read fails. */
export async function accountHasPassword(accessToken: string): Promise<boolean | null> {
    try {
        const response = await fetch(`${AUTH_API_BASE_URL}/api/auth/me`, {
            credentials: 'include', cache: 'no-store', headers: { Authorization: `Bearer ${accessToken}` },
        });
        if (!response.ok) return null;
        const profile = (await response.json().catch(() => ({}))) as { has_password?: unknown };
        return typeof profile.has_password === 'boolean' ? profile.has_password : null;
    } catch { return null; }
}
