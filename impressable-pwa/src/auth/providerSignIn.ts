// Getting an identity token from Google or Apple in the browser (M5b, mobile/wire_contract_v1.md, "Routes the Android app calls").
// Google: Google Identity Services, ID-token flow, the raw nonce goes to Google and to the server.
// Apple: Sign in with Apple JS in a popup, sha256(raw nonce) in hex goes to Apple, the raw nonce to the server.
import { loadScript } from './providerScripts';
import type { Provider, Providers } from '../api/providerAuthApi';

export const GOOGLE_SCRIPT = 'https://accounts.google.com/gsi/client';
export const APPLE_SCRIPT = 'https://appleid.cdn-apple.com/appleauth/static/jsapi/appleid/1/en_US/appleid.auth.js';
export const providerNames: Record<Provider, string> = { google: 'Google', apple: 'Apple' };

interface GooglePromptMoment { isNotDisplayed?: () => boolean; isSkippedMoment?: () => boolean }
interface GoogleId {
    initialize: (config: Record<string, unknown>) => void;
    prompt: (listener?: (moment: GooglePromptMoment) => void) => void;
    renderButton: (parent: HTMLElement, options: Record<string, unknown>) => void;
}
interface AppleAnswer {
    authorization?: { id_token?: string; code?: string };
    user?: { name?: { firstName?: string; lastName?: string } };
}
interface AppleAuth { init: (config: Record<string, unknown>) => void; signIn: () => Promise<AppleAnswer> }
declare global {
    interface Window {
        google?: { accounts?: { id?: GoogleId } };
        AppleID?: { auth?: AppleAuth };
    }
}

/** What the server is sent after the provider has signed the person in. */
export interface ProviderCredential { idToken: string; authorizationCode?: string; rawNonce: string; givenName: string | null; familyName: string | null }

const hex = (bytes: Uint8Array) => Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
export function randomNonce(): string {
    const bytes = new Uint8Array(32);
    crypto.getRandomValues(bytes);
    return hex(bytes);
}
export async function sha256Hex(text: string): Promise<string> {
    const encoded = Uint8Array.from(text, character => character.charCodeAt(0));   // the nonce is plain ASCII hex
    return hex(new Uint8Array(await crypto.subtle.digest('SHA-256', encoded)));
}

export interface ProviderOptions {
    /** Where Google's own button goes when its prompt does not open (dismissed before, or blocked by the browser). */
    googleSlot?: HTMLElement | null;
    /** Called when the person has to press Google's own button to carry on. */
    onGoogleButtonShown?: () => void;
}

const failed = (provider: Provider) => new Error(`${providerNames[provider]} sign-in did not finish. Try again.`);

async function googleCredential(clientId: string, options: ProviderOptions): Promise<ProviderCredential> {
    await loadScript(GOOGLE_SCRIPT);
    const id = window.google?.accounts?.id;
    if (!id) throw failed('google');
    const rawNonce = randomNonce();
    return new Promise<ProviderCredential>((resolve, reject) => {
        id.initialize({
            client_id: clientId,
            nonce: rawNonce,
            callback: (answer: { credential?: string }) => {
                if (answer?.credential) resolve({ idToken: answer.credential, rawNonce, givenName: null, familyName: null });
                else reject(failed('google'));
            },
            auto_select: false,
            cancel_on_tap_outside: true,
            context: 'signin',
            ux_mode: 'popup',
            use_fedcm_for_prompt: true,
        });
        id.prompt(moment => {
            let closed = false;
            try { closed = Boolean(moment?.isNotDisplayed?.() || moment?.isSkippedMoment?.()); } catch { closed = false; }
            if (!closed) return;
            const slot = options.googleSlot;
            if (!slot) { reject(failed('google')); return; }
            slot.replaceChildren();
            id.renderButton(slot, { type: 'standard', theme: 'outline', size: 'large', text: 'continue_with', shape: 'rectangular' });
            options.onGoogleButtonShown?.();
        });
    });
}

async function appleCredential(servicesId: string, redirectUri: string): Promise<ProviderCredential> {
    await loadScript(APPLE_SCRIPT);
    const auth = window.AppleID?.auth;
    if (!auth) throw failed('apple');
    const rawNonce = randomNonce();
    auth.init({ clientId: servicesId, scope: 'name email', redirectURI: redirectUri, usePopup: true, nonce: await sha256Hex(rawNonce) });
    let answer: AppleAnswer;
    try { answer = await auth.signIn(); } catch { throw failed('apple'); }
    const idToken = answer?.authorization?.id_token;
    const authorizationCode = answer?.authorization?.code;
    if (!idToken || !authorizationCode) throw failed('apple');
    // Apple sends the name only the first time someone signs in to this app.
    return { idToken, authorizationCode, rawNonce, givenName: answer.user?.name?.firstName || null, familyName: answer.user?.name?.lastName || null };
}

/** Runs the provider's own sign-in and returns its identity token and the raw nonce it was asked for. */
export async function providerCredential(provider: Provider, providers: Providers, options: ProviderOptions = {}): Promise<ProviderCredential> {
    if (provider === 'google') {
        const { enabled, client_id } = providers.google;
        if (!enabled || !client_id) throw failed('google');
        return googleCredential(client_id, options);
    }
    const { enabled, services_id, redirect_uri } = providers.apple;
    if (!enabled || !services_id || !redirect_uri) throw failed('apple');
    return appleCredential(services_id, redirect_uri);
}
