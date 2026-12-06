// Google and Apple sign-in settings and the phone hand-off (M5b, mobile/wire_contract_v1.md, "Routes the Android app calls").
import { AUTH_API_BASE_URL } from '../auth/session';
import { reasonFrom } from './accountApi';

export type Provider = 'google' | 'apple';
export interface Providers {
    google: { enabled: boolean; client_id?: string | null };
    apple: { enabled: boolean; services_id?: string | null; redirect_uri?: string | null };
}
export const providersOff: Providers = { google: { enabled: false }, apple: { enabled: false } };

/** Which providers the server has on, with their client ids. Off when the answer is missing or cannot be read. */
export async function authProviders(): Promise<Providers> {
    try {
        const response = await fetch(`${AUTH_API_BASE_URL}/api/auth/status`, { cache: 'no-store' });
        if (!response.ok) return providersOff;
        const found = ((await response.json()) as { providers?: Partial<Providers> } | null)?.providers;
        const google = found?.google;
        const apple = found?.apple;
        return {
            google: google?.enabled && google.client_id ? { enabled: true, client_id: google.client_id } : { enabled: false },
            apple: apple?.enabled && apple.services_id && apple.redirect_uri
                ? { enabled: true, services_id: apple.services_id, redirect_uri: apple.redirect_uri } : { enabled: false },
        };
    } catch {
        return providersOff;
    }
}

/** Trades a provider token for a one-time code that the phone app redeems with its verifier. */
export async function providerHandoff(provider: Provider, body: { id_token: string; authorization_code?: string; nonce: string; challenge: string }): Promise<string> {
    const response = await fetch(`${AUTH_API_BASE_URL}/api/auth/provider/${provider}/handoff`, {
        method: 'POST', credentials: 'include', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(reasonFrom(payload, 'That sign-in could not be checked. Try again.'));
    const code = (payload as { code?: unknown }).code;
    if (typeof code !== 'string' || !code) throw new Error('That sign-in could not be checked. Try again.');
    return code;
}
