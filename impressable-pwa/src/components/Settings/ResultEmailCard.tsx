// "Your comic is ready" emails (alpha plan M2.3): on unless the person turns them off.
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../../contexts/AuthContext';
import { authFetchJson } from '../../api/apiClient';

interface Choice { enabled: boolean; available: boolean }
const PATH = '/account-settings/result-email';
export function ResultEmailCard() {
  const { user } = useAuth();
  const userId = user?.userId;
  const [loaded, setLoaded] = useState<{ owner: string; choice: Choice }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    let current = true;
    setLoaded(undefined); setError(''); setBusy(false);
    if (userId) void authFetchJson<Choice>(PATH, { cache: 'no-store' })
      .then(choice => { if (current) setLoaded({ owner: userId, choice }); })
      .catch(() => { if (current) setError('Your email choice could not be loaded.'); });
    return () => { current = false; };
  }, [userId]);
  const choice = loaded?.owner === userId ? loaded?.choice : undefined;
  async function change(enabled: boolean) {
    if (!userId) return;
    setBusy(true); setError('');
    try {
      const next = await authFetchJson<Choice>(PATH, { method: 'PUT', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled }) });
      setLoaded(previous => previous?.owner === userId ? { owner: userId, choice: next } : previous);   // not if the account changed meanwhile
    } catch { setError('The change was not saved. Reload Settings to see your current choice.'); }
    finally { setBusy(false); }
  }
  return <section className="settings-card"><div className="settings-status">EMAIL</div><h2>Email when a comic is ready</h2>
    <p>After you upload a comic, GradeCast can email you when it is ready for you to check, or if it could not be graded. The email carries a link to the comic and never a grade.</p>
    {!user ? <Link to="/auth">Sign in to see your choice</Link> : <>
      {error && <p role="alert">{error}</p>}
      {choice && !choice.available && <p role="status">This server does not send these emails at the moment. Your comics appear in your audit queue when they are ready.</p>}
      {choice?.available && <label><input type="checkbox" checked={choice.enabled} disabled={busy} onChange={(e) => void change(e.target.checked)} />{' '}
        Email me when a comic is ready</label>}
      {choice?.available && <p role="status">{choice.enabled
        ? 'On. The email goes to the address on your account.'
        : 'Off. You are not emailed; your comics still appear in your audit queue.'}</p>}
    </>}
  </section>;
}
