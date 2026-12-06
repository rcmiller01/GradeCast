// The browser hand-off for the phone apps (M5b, mobile/wire_contract_v1.md, "Routes the Android app calls"): Apple on Android and
// Google on iPhone. The app opens this page with provider, challenge and app; the page signs in with the provider's
// web script, trades the token for a one-time code, and sends the browser back to the app with it.
import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { authProviders, providerHandoff, type Provider, type Providers } from '../api/providerAuthApi';
import { providerNames, type ProviderCredential } from '../auth/providerSignIn';
import { leaveFor } from '../auth/leavePage';
import { ProviderButtons } from '../components/Auth/ProviderButtons';

/** The contract's return address for each app. Any other `app` value is refused. */
const returnAddresses: Record<string, string> = {
    android: 'com.comicgrader.app://signin',
    'android-beta': 'com.comicgrader.app.beta://signin',
    ios: 'com.comicgrader.gradecast://signin',
};
const isProvider = (value: string | null): value is Provider => value === 'google' || value === 'apple';
// base64url(sha256(verifier)) without padding is 43 characters; allow longer, nothing else.
const CHALLENGE = /^[A-Za-z0-9_-]{43,128}$/;

export function ProviderHandoffPage() {
    const [params] = useSearchParams();
    const provider = params.get('provider');
    const challenge = params.get('challenge') ?? '';
    const app = params.get('app') ?? '';
    const returnAddress = Object.prototype.hasOwnProperty.call(returnAddresses, app) ? returnAddresses[app] : null;
    const valid = isProvider(provider) && CHALLENGE.test(challenge) && returnAddress !== null;

    const [providers, setProviders] = useState<Providers>();
    const [error, setError] = useState('');
    const [done, setDone] = useState(false);

    useEffect(() => {
        if (!valid) return;
        let current = true;
        authProviders().then(found => { if (current) setProviders(found); });
        return () => { current = false; };
    }, [valid]);

    const handOff = async (chosen: Provider, credential: ProviderCredential) => {
        setError('');
        try {
            const code = await providerHandoff(chosen, { id_token: credential.idToken, authorization_code: credential.authorizationCode, nonce: credential.rawNonce, challenge });
            setDone(true);
            leaveFor(`${returnAddress}?code=${encodeURIComponent(code)}`);
        } catch (caught) {
            setError(caught instanceof Error ? caught.message : 'That sign-in could not be checked. Try again.');
        }
    };

    const heading = isProvider(provider) ? `Sign in with ${providerNames[provider]}` : 'Sign in';
    let body: React.ReactNode;
    if (!valid) {
        body = <p role="alert" className="cg-auth-error">This sign-in link is not valid. Go back to the GradeCast app and try again.</p>;
    } else if (!providers) {
        body = <p role="status" className="cg-auth-note">Loading…</p>;
    } else if (!providers[provider].enabled) {
        body = <p role="alert" className="cg-auth-error">Sign in with {providerNames[provider]} is not available right now.</p>;
    } else if (done) {
        body = <p role="status" className="cg-auth-note">Signed in. Returning to the GradeCast app…</p>;
    } else {
        body = <>
            <p className="cg-auth-note">Sign in, then you go back to the GradeCast app.</p>
            {error && <p role="alert" className="cg-auth-error">{error}</p>}
            <ProviderButtons providers={providers} only={provider} onCredential={handOff} onError={setError} />
        </>;
    }

    return (
        <div className="cg-routes-authpage-1">
            <h2 className="cg-routes-authpage-2">{heading}</h2>
            {body}
        </div>
    );
}

/** Apple's registered return address. With the popup it is not normally reached. */
export function ProviderReturnPage() {
    return (
        <div className="cg-routes-authpage-1">
            <p className="cg-auth-note">You can close this window.</p>
        </div>
    );
}
