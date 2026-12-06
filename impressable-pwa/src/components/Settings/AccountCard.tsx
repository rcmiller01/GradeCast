// Your account: who is signed in, signing out, and deleting the account (alpha plan M1.5).
import { toast } from 'sonner';
import { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useAuth } from '../../contexts/AuthContext';
import { accountHasPassword, deleteAccount, deleteAccountWithoutPassword, signOutEverywhere } from '../../api/accountApi';

export function AccountCard() {
  const { user, email, signOut, getAccessToken } = useAuth();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [deleting, setDeleting] = useState(false);
  const [password, setPassword] = useState('');
  // M5b: false for an account made with Google or Apple, which confirms by typing DELETE; null (unknown) keeps the password step.
  const [hasPassword, setHasPassword] = useState<boolean | null>(null);
  const userId = user?.userId;
  useEffect(() => {
    setHasPassword(null);
    if (!userId) return;
    let current = true;
    void (async () => {
      try {
        const token = await getAccessToken();
        const answer = token ? await accountHasPassword(token) : null;
        if (current) setHasPassword(answer);
      } catch { /* unknown: keep the password step */ }
    })();
    return () => { current = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- ask once per account; getAccessToken is a new function on every render
  }, [userId]);
  const typeDelete = hasPassword === false;

  const leave = async () => { try { await signOut(); } catch { /* the page is already signed out */ } navigate('/'); };
  const withToken = async (action: (token: string) => Promise<unknown>, fallback: string) => {
    setBusy(true); setError('');
    try {
      const token = await getAccessToken();
      if (!token) throw new Error('Your session has ended. Sign in again.');
      await action(token);
      await leave();
    } catch (caught) { setError(caught instanceof Error ? caught.message : fallback); setBusy(false); }
  };

  if (!user) return <section className="settings-card"><div className="settings-status">ACCOUNT</div><h2>Your account</h2><Link to="/auth">Sign in</Link></section>;
  return <section className="settings-card"><div className="settings-status">ACCOUNT</div><h2>Your account</h2>
    <p>Signed in as <strong>{email ?? user.username}</strong>.</p>
    {error && <p role="alert">{error}</p>}
    <p>
      <button type="button" className="settings-button" disabled={busy} onClick={() => void leave()}>Sign out</button>{' '}
      <button type="button" className="settings-button" disabled={busy} onClick={() => void withToken(signOutEverywhere, 'Signing out everywhere failed.')}>Sign out everywhere</button>
    </p>
    <p className="workflow-note">Signing out everywhere ends your session on every phone and browser at once.</p>
    <h3>Delete account</h3>
    {!deleting ? <>
      <p>Deleting your account removes your photos, your graded books, your collection and your sign-in. It cannot be undone.</p>
      <button type="button" className="settings-button settings-button--danger" disabled={busy} onClick={() => { setDeleting(true); setError(''); }}>Delete my account…</button>
    </> : <form onSubmit={(e) => { e.preventDefault(); const value = password; setPassword('');
      void withToken(async token => {
        const { message } = await (typeDelete ? deleteAccountWithoutPassword(token) : deleteAccount(value, token));
        toast.success(message, { duration: 12000 });
      }, 'The account was not deleted.'); }}>
      <p role="alert">This deletes everything in your account now. It cannot be undone. A book that is still being graded has to finish first.</p>
      {typeDelete ? <>
        <label htmlFor="delete-account-confirm">Type DELETE to confirm</label>{' '}
        <input id="delete-account-confirm" type="text" value={password} onChange={(e) => setPassword(e.target.value)} required autoComplete="off" autoCapitalize="characters" spellCheck={false} />
      </> : <>
        <label htmlFor="delete-account-password">Your password</label>{' '}
        <input id="delete-account-password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} required autoComplete="current-password" />
      </>}
      <p>
        <button type="submit" className="settings-button settings-button--danger" disabled={busy || (typeDelete ? password !== 'DELETE' : !password)}>{busy ? 'Deleting…' : 'Delete everything'}</button>{' '}
        <button type="button" className="settings-button" disabled={busy} onClick={() => { setDeleting(false); setPassword(''); setError(''); }}>Keep my account</button>
      </p>
    </form>}
  </section>;
}
