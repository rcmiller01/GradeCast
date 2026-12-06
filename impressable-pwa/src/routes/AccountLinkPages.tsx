// The two pages an emailed link opens (alpha plan M1.5): confirm an address, and choose a new password.
// Each acts only when its button is pressed, so a mail scanner that opens the link spends nothing.
import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { confirmPasswordReset, verifyEmail } from '../api/accountApi';

function useLinkToken() {
    const [params] = useSearchParams();
    return params.get('token') ?? '';
}

function BrokenLink() {
    return <p role="alert" className="cg-auth-error">This link is incomplete. Open the link from the email again, or ask for a new one from the sign-in page.</p>;
}

export function VerifyEmailPage() {
    const token = useLinkToken();
    const [state, setState] = useState<'ready' | 'working' | 'done'>('ready');
    const [error, setError] = useState('');
    const confirm = async () => {
        setState('working'); setError('');
        try { await verifyEmail(token); setState('done'); }
        catch (caught) { setError(caught instanceof Error ? caught.message : 'This link is not valid any more.'); setState('ready'); }
    };
    return <div className="cg-routes-authpage-1">
        <h2 className="cg-routes-authpage-2">Confirm your email</h2>
        {!token ? <BrokenLink /> : state === 'done'
            ? <p role="status" className="cg-auth-note">Your email is confirmed. You can sign in now.</p>
            : <>
                <p className="cg-auth-note">Press the button to finish creating your account.</p>
                {error && <p role="alert" className="cg-auth-error">{error} You can ask for a new link from the sign-in page.</p>}
                <button type="button" className="cg-routes-authpage-14" disabled={state === 'working'} onClick={() => void confirm()}>
                    {state === 'working' ? 'Confirming...' : 'Confirm my email'}
                </button>
            </>}
        <div className="cg-routes-authpage-15"><Link to="/auth" className="cg-routes-authpage-16">Go to sign in</Link></div>
    </div>;
}

export function ResetPasswordPage() {
    const token = useLinkToken();
    const [password, setPassword] = useState('');
    const [again, setAgain] = useState('');
    const [state, setState] = useState<'ready' | 'working' | 'done'>('ready');
    const [error, setError] = useState('');
    const submit = async (e: React.FormEvent) => {
        e.preventDefault();
        if (password !== again) { setError('The two passwords are not the same.'); return; }
        setState('working'); setError('');
        try { await confirmPasswordReset(token, password); setPassword(''); setAgain(''); setState('done'); }
        catch (caught) { setError(caught instanceof Error ? caught.message : 'The password was not changed.'); setState('ready'); }
    };
    return <div className="cg-routes-authpage-1">
        <h2 className="cg-routes-authpage-2">Choose a new password</h2>
        {!token ? <BrokenLink /> : state === 'done'
            ? <p role="status" className="cg-auth-note">Your password is changed and you have been signed out everywhere. Sign in with the new one.</p>
            : <form onSubmit={submit}>
                <div className="cg-routes-authpage-8">
                    <label className="cg-routes-authpage-9" htmlFor="reset-password">New password</label>
                    <input id="reset-password" type="password" value={password} onChange={(e) => setPassword(e.target.value)}
                        required minLength={8} autoComplete="new-password" className="cg-routes-authpage-10" />
                    <div className="cg-routes-authpage-6">At least 8 characters.</div>
                </div>
                <div className="cg-routes-authpage-11">
                    <label className="cg-routes-authpage-12" htmlFor="reset-password-again">New password again</label>
                    <input id="reset-password-again" type="password" value={again} onChange={(e) => setAgain(e.target.value)}
                        required minLength={8} autoComplete="new-password" className="cg-routes-authpage-13" />
                </div>
                {error && <p role="alert" className="cg-auth-error">{error}</p>}
                <button type="submit" className="cg-routes-authpage-14" disabled={state === 'working'}>
                    {state === 'working' ? 'Changing...' : 'Change password'}
                </button>
            </form>}
        <div className="cg-routes-authpage-15"><Link to="/auth" className="cg-routes-authpage-16">Go to sign in</Link></div>
    </div>;
}
