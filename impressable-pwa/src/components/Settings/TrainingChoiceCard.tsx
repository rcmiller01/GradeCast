// The optional training choice (alpha plan M1.6): off unless the person turns it on, and theirs to change.
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../../contexts/AuthContext';
import { authFetchJson } from '../../api/apiClient';

interface Choice { opted_in: boolean; recorded_at: string | null; operator: boolean }
export function TrainingChoiceCard() {
  const { user } = useAuth();
  const userId = user?.userId;
  const [loaded, setLoaded] = useState<{ owner: string; choice: Choice }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    let current = true;
    setLoaded(undefined); setError(''); setBusy(false);
    if (userId) void authFetchJson<Choice>('/account-settings/training-choice', { cache: 'no-store' })
      .then(choice => { if (current) setLoaded({ owner: userId, choice }); })
      .catch(() => { if (current) setError('Your training choice could not be loaded.'); });
    return () => { current = false; };
  }, [userId]);
  const choice = loaded?.owner === userId ? loaded?.choice : undefined;
  async function change(optedIn: boolean) {
    if (!userId) return;
    setBusy(true); setError('');
    try {
      const next = await authFetchJson<Choice>('/account-settings/training-choice', { method: 'PUT', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ opted_in: optedIn }) });
      setLoaded(previous => previous?.owner === userId ? { owner: userId, choice: next } : previous);   // not if the account changed meanwhile
    } catch { setError('The change was not saved. Reload Settings to see your current choice.'); }
    finally { setBusy(false); }
  }
  return <section className="settings-card"><div className="settings-status">YOUR DATA · YOUR CHOICE</div><h2>Help improve the detectors</h2>
    <p>If you turn this on, GradeCast may use your photos and your corrections to improve its defect detectors. It is off unless you choose it, and the app works the same either way.</p>
    {!user ? <Link to="/auth">Sign in to see your choice</Link> : <>
      {error && <p role="alert">{error}</p>}
      {choice && <label><input type="checkbox" checked={choice.opted_in} disabled={busy} onChange={(e) => void change(e.target.checked)} />{' '}
        Use my photos and corrections for training</label>}
      {choice && <p role="status">{choice.opted_in ? 'On. Turning it off stops any further use from that moment.' : 'Off. Nothing of yours is used for training.'}</p>}
      <p className="workflow-note">What was already exported for training while this was on is not recalled. Details are in the <Link to="/legal/privacy">Privacy Notice</Link>.</p>
    </>}
  </section>;
}
