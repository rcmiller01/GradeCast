import { useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { toast } from 'sonner';
import { useAuth } from '../contexts/AuthContext';
import { pageAskedFor } from '../auth/nextPage';
import { legalDocuments, registerAccount, requestPasswordReset, resendVerification, supportAddress, type LegalDocuments } from '../api/accountApi';
import { authProviders, type Provider, type Providers } from '../api/providerAuthApi';
import { SignInRefusedError } from '../auth/session';
import { providerNames, type ProviderCredential } from '../auth/providerSignIn';
import { ProviderButtons } from '../components/Auth/ProviderButtons';

type Mode = 'signin' | 'signup' | 'forgot';
const headings: Record<Mode, string> = { signin: 'Sign In', signup: 'Create account', forgot: 'Reset password' };
const providersOff: Providers = { google: { enabled: false }, apple: { enabled: false } };   // until the server says otherwise

/** A Google or Apple sign-in the server could not finish without an invite code and the terms (409 signup_required, M5b). */
interface PendingSignUp { provider: Provider; credential: ProviderCredential; email: string | null }
interface ProviderSignUp { inviteCode: string; termsVersion: string; privacyVersion: string; trainingOptIn: boolean }

/** The contract's body for POST /api/auth/provider/{provider}; the sign-up fields stay null until the server asks for them. */
function providerBody(credential: ProviderCredential, signUp?: ProviderSignUp): Record<string, unknown> {
    return {
        id_token: credential.idToken, authorization_code: credential.authorizationCode, nonce: credential.rawNonce, device_id: null, client_type: 'web',
        invite_code: signUp ? signUp.inviteCode.trim() : null,
        accepted_terms_version: signUp ? signUp.termsVersion : null,
        accepted_privacy_version: signUp ? signUp.privacyVersion : null,
        training_opt_in: signUp ? signUp.trainingOptIn : null,
        given_name: credential.givenName, family_name: credential.familyName,
    };
}

export function AuthPage() {
    const [params] = useSearchParams();
    // The landing page's "I have an invite code" asks for the sign-up form (?mode=signup). Anything else is sign-in.
    const [mode, setMode] = useState<Mode>(() => (params.get('mode') === 'signup' ? 'signup' : 'signin'));
    const [loading, setLoading] = useState(false);
    const [email, setEmail] = useState('');
    const [password, setPassword] = useState('');
    const [inviteCode, setInviteCode] = useState('');
    const [notice, setNotice] = useState('');      // what to do next, once a link has been emailed
    const [error, setError] = useState('');
    const [awaitingConfirm, setAwaitingConfirm] = useState(false);
    const [legal, setLegal] = useState<LegalDocuments | 'unavailable'>();   // the terms and privacy notice in force
    const [agreed, setAgreed] = useState(false);
    const [trainingOptIn, setTrainingOptIn] = useState(false);
    const [support, setSupport] = useState<string | null>(null);     // where to write when sign-in fails
    const [providers, setProviders] = useState<Providers>(providersOff);   // Google and Apple, when the server has them on
    const [pending, setPending] = useState<PendingSignUp | null>(null);
    const navigate = useNavigate();
    const { signIn, signInWithProvider } = useAuth();

    useEffect(() => {
        let current = true;
        supportAddress().then(found => { if (current) setSupport(found); }).catch(() => {});
        authProviders().then(found => { if (current) setProviders(found); }).catch(() => {});
        return () => { current = false; };
    }, []);

    const show = (next: Mode) => {
        setMode(next); setError(''); setNotice(''); setAwaitingConfirm(false); setPassword(''); setAgreed(false); setPending(null);
    };
    // The sign-up form shows the documents in force, so what is accepted is what was on screen.
    const needsLegal = mode === 'signup' || pending !== null;
    useEffect(() => {
        if (!needsLegal) return;
        let current = true;
        setLegal(undefined);
        legalDocuments().then(found => { if (current) setLegal(found); }).catch(() => { if (current) setLegal('unavailable'); });
        return () => { current = false; };
    }, [needsLegal]);
    const version = (name: 'terms' | 'privacy') =>
        (legal && legal !== 'unavailable' ? legal.documents.find(item => item.name === name)?.version : undefined) ?? '';
    const signUpOpen = legal !== undefined && legal !== 'unavailable' && legal.ready;
    const failed = (caught: unknown, fallback: string) => setError(caught instanceof Error ? caught.message : fallback);
    const signedIn = () => {
        toast.success('Signed in successfully');
        navigate(pageAskedFor(params.get('next')) ?? '/collection/list');   // back to the page a link asked for
    };

    // Google or Apple answered: sign in, or ask for the invite code and the terms when the account is new.
    const continueWith = async (provider: Provider, credential: ProviderCredential) => {
        setLoading(true); setError('');
        try {
            await signInWithProvider(provider, providerBody(credential));
            signedIn();
        } catch (caught) {
            if (caught instanceof SignInRefusedError && caught.status === 409 && caught.code === 'signup_required') {
                setAgreed(false); setTrainingOptIn(false);
                setPending({ provider, credential, email: caught.email });
            } else {
                failed(caught, 'That sign-in could not be checked. Try again.');
            }
        } finally {
            setLoading(false);
        }
    };
    // The same request again, now with the invite code and the documents agreed to (the token is still valid for minutes).
    const finishSignUp = async (e: React.FormEvent) => {
        e.preventDefault();
        if (!pending) return;
        setLoading(true); setError('');
        try {
            await signInWithProvider(pending.provider, providerBody(pending.credential,
                { inviteCode, termsVersion: version('terms'), privacyVersion: version('privacy'), trainingOptIn }));
            setInviteCode('');
            signedIn();
        } catch (caught) {
            failed(caught, 'The account was not created.');
        } finally {
            setLoading(false);
        }
    };

    const submit = async (e: React.FormEvent) => {
        e.preventDefault();
        setLoading(true); setError('');
        try {
            if (mode === 'signin') {
                await signIn(email, password);
                signedIn();
            } else if (mode === 'signup') {
                const answer = await registerAccount(email, password, inviteCode,
                    { termsVersion: version('terms'), privacyVersion: version('privacy'), trainingOptIn });
                setPassword(''); setInviteCode('');
                setAwaitingConfirm(answer.verification_required);
                setNotice(answer.verification_required
                    ? `We emailed a link to ${email}. Follow it to confirm your address, then sign in.`
                    : 'Account created. You can sign in now.');
            } else {
                await requestPasswordReset(email);
                setNotice('If that address has an account, a reset link is on its way. It works once, for an hour.');
            }
        } catch (caught) {
            failed(caught, mode === 'signin' ? 'Sign in failed' : 'Something went wrong. Try again.');
        } finally {
            setLoading(false);
        }
    };

    const sendAgain = async () => {
        setLoading(true); setError('');
        try { await resendVerification(email); setNotice(`We sent the link to ${email} again.`); }
        catch (caught) { failed(caught, 'The link was not sent. Try again.'); }
        finally { setLoading(false); }
    };

    const working = { signin: 'Signing in...', signup: 'Creating account...', forgot: 'Sending...' }[mode];
    const action = { signin: 'Sign In', signup: 'Create account', forgot: 'Email me a reset link' }[mode];

    const inviteField = <div className="cg-routes-authpage-8">
        <label className="cg-routes-authpage-9" htmlFor="auth-invite">Invite code</label>
        <input id="auth-invite" type="text" value={inviteCode} onChange={(e) => setInviteCode(e.target.value)}
            required autoComplete="off" autoCapitalize="characters" placeholder="GC-XXXX-XXXX-XXXX" className="cg-routes-authpage-10" />
    </div>;
    const consent = signUpOpen ? <div className="cg-routes-authpage-11 cg-auth-consent">
        <label><input type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} required />{' '}
            I agree to the <a href="/legal/terms" target="_blank" rel="noreferrer">Terms of Use</a> and have read
            the <a href="/legal/privacy" target="_blank" rel="noreferrer">Privacy Notice</a>.</label>
        <label><input type="checkbox" checked={trainingOptIn} onChange={(e) => setTrainingOptIn(e.target.checked)} />{' '}
            Optional: let GradeCast use my photos and corrections to improve its detectors. You can change this in Settings at any time.</label>
    </div> : <p role="status" className="cg-auth-note">
        {legal === undefined ? 'Loading the terms…' : 'Sign-up is not open yet.'}</p>;

    if (pending) {
        const name = providerNames[pending.provider];
        return (
            <div className="cg-routes-authpage-1">
                <h2 className="cg-routes-authpage-2">Create account</h2>
                <p className="cg-auth-note">{pending.email
                    ? `There is no GradeCast account for ${pending.email} yet. To create one with ${name}, enter your invite code.`
                    : `There is no GradeCast account for this ${name} sign-in yet. To create one, enter your invite code.`}</p>
                <form onSubmit={finishSignUp}>
                    {inviteField}
                    {consent}
                    {error && <p role="alert" className="cg-auth-error">{error}</p>}
                    <button type="submit" disabled={loading || !signUpOpen || !agreed} className="cg-routes-authpage-14"
                        style={{ cursor: loading ? 'not-allowed' : 'pointer', opacity: loading ? 0.7 : 1 }}>
                        {loading ? 'Creating account...' : 'Create account'}
                    </button>
                </form>
                <div className="cg-routes-authpage-15 cg-auth-links">
                    <button type="button" className="cg-routes-authpage-16" onClick={() => show('signin')}>Back to sign in</button>
                </div>
            </div>
        );
    }

    return (
        <div className="cg-routes-authpage-1">
            <h2 className="cg-routes-authpage-2">{headings[mode]}</h2>

            {notice ? <>
                <p role="status" className="cg-auth-note">{notice}</p>
                {awaitingConfirm && <button type="button" className="cg-routes-authpage-16" disabled={loading} onClick={() => void sendAgain()}>Send the link again</button>}
                {error && <p role="alert" className="cg-auth-error">{error}</p>}
            </> : <form onSubmit={submit}>
                {mode === 'signup' && inviteField}
                <div className="cg-routes-authpage-8">
                    <label className="cg-routes-authpage-9" htmlFor="auth-email">Email</label>
                    <input id="auth-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)}
                        required autoComplete="email" className="cg-routes-authpage-10" />
                </div>
                {mode !== 'forgot' && <div className="cg-routes-authpage-11">
                    <label className="cg-routes-authpage-12" htmlFor="auth-password">Password</label>
                    <input id="auth-password" type="password" value={password} onChange={(e) => setPassword(e.target.value)}
                        required minLength={8} autoComplete={mode === 'signup' ? 'new-password' : 'current-password'} className="cg-routes-authpage-13" />
                    {mode === 'signup' && <div className="cg-routes-authpage-6">At least 8 characters.</div>}
                </div>}
                {mode === 'signup' && consent}
                {error && <p role="alert" className="cg-auth-error">{error}</p>}
                <button type="submit" disabled={loading || (mode === 'signup' && (!signUpOpen || !agreed))} className="cg-routes-authpage-14"
                    style={{ cursor: loading ? 'not-allowed' : 'pointer', opacity: loading ? 0.7 : 1 }}>
                    {loading ? working : action}
                </button>
            </form>}

            {!notice && mode !== 'forgot' && (providers.google.enabled || providers.apple.enabled) && <>
                <p className="cg-auth-or">or</p>
                <ProviderButtons providers={providers} disabled={loading} onCredential={continueWith} onError={setError} />
            </>}

            <div className="cg-routes-authpage-15 cg-auth-links">
                {mode !== 'signin' && <button type="button" className="cg-routes-authpage-16" onClick={() => show('signin')}>Back to sign in</button>}
                {mode === 'signin' && <>
                    <button type="button" className="cg-routes-authpage-16" onClick={() => show('signup')}>Create an account</button>
                    <button type="button" className="cg-routes-authpage-16" onClick={() => show('forgot')}>Forgot your password?</button>
                    <p className="cg-routes-authpage-6">You need an invite code to create an account.</p>
                </>}
                {support && mode !== 'signup' && <p className="cg-routes-authpage-6">Cannot sign in? Write to{' '}
                    <a href={`mailto:${support}?subject=${encodeURIComponent('GradeCast: I cannot sign in')}`}>{support}</a>.</p>}
            </div>
        </div>
    );
}
