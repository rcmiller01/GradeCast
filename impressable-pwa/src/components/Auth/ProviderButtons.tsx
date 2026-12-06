// "Continue with Google" / "Continue with Apple" (M5b). Shown only for providers the server has on; each press
// runs the provider's own sign-in and hands the identity token and raw nonce to `onCredential`.
import { useRef, useState } from 'react';
import type { Provider, Providers } from '../../api/providerAuthApi';
import { providerCredential, providerNames, type ProviderCredential } from '../../auth/providerSignIn';

interface ProviderButtonsProps {
    providers: Providers;
    /** Only these providers (the hand-off page shows one). Default: every provider that is on. */
    only?: Provider;
    disabled?: boolean;
    onCredential: (provider: Provider, credential: ProviderCredential) => Promise<void>;
    onError: (message: string) => void;
}

export function ProviderButtons({ providers, only, disabled = false, onCredential, onError }: ProviderButtonsProps) {
    const [busy, setBusy] = useState<Provider | null>(null);
    const googleSlot = useRef<HTMLDivElement>(null);
    const shown = (['google', 'apple'] as const).filter(provider => providers[provider].enabled && (!only || only === provider));
    if (!shown.length) return null;

    const start = async (provider: Provider) => {
        setBusy(provider);
        onError('');
        try {
            const credential = await providerCredential(provider, providers, {
                googleSlot: googleSlot.current,
                onGoogleButtonShown: () => setBusy(null),
            });
            setBusy(provider);
            await onCredential(provider, credential);
        } catch (caught) {
            onError(caught instanceof Error ? caught.message : `${providerNames[provider]} sign-in did not finish. Try again.`);
        } finally {
            setBusy(null);
        }
    };

    return (
        <div className="cg-auth-providers">
            {shown.map(provider => (
                <button key={provider} type="button" className={`cg-auth-provider cg-auth-provider-${provider}`}
                    disabled={disabled || busy !== null} onClick={() => void start(provider)}>
                    {busy === provider ? 'Signing in...' : `Continue with ${providerNames[provider]}`}
                </button>
            ))}
            {shown.includes('google') && <div ref={googleSlot} className="cg-auth-google-slot" />}
        </div>
    );
}
