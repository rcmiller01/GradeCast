// The account's own model key (alpha plan M2.10). A pasted key is checked with the provider by the
// server, stored encrypted there, and never comes back: only its last four characters do. The words
// for each state of the key are the server's (app/services/own_key.py), so the card and the refusals
// say the same thing.
//
// The box is emptied the moment a key is sent, whatever the answer, so the key is never left in the page.
import { useEffect, useRef, useState } from 'react';
import { useAuth } from '../../contexts/AuthContext';
import { authFetchJson } from '../../api/apiClient';
import { usd } from '../../services/modelCost';

interface KeyStatus {
  storage_available: boolean; configured: boolean; suffix: string | null; state: string; message: string;
  checked_at: string | null; limit_remaining: number | null; never_paid: boolean; usable: boolean;
}
const PATH = '/account-settings/openrouter';
const KEY_SHAPE = /^sk-or-v1-[A-Za-z0-9_-]{16,256}$/;
const UNCONFIRMED = 'The change could not be confirmed. Reload Settings to see what is stored before trying again.';

export function OwnKeyCard() {
  const userId = useAuth().user?.userId;
  const [loaded, setLoaded] = useState<{ owner: string; status: KeyStatus }>();
  const [key, setKey] = useState('');
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const sequence = useRef(0);          // an answer for an earlier account, or an earlier ask, is dropped

  useEffect(() => {
    const turn = ++sequence.current;
    setKey(''); setLoaded(undefined); setError(''); setBusy('');
    if (userId) void authFetchJson<KeyStatus>(PATH, { cache: 'no-store' })
      .then(status => { if (turn === sequence.current) setLoaded({ owner: userId, status }); })
      .catch(() => { if (turn === sequence.current) setError('Your model key settings could not be loaded. Reload Settings to try again. No key has been sent.'); });
    return () => { sequence.current++; };
  }, [userId]);

  const status = loaded?.owner === userId ? loaded?.status : undefined;

  async function ask(doing: string, path: string, init: RequestInit) {
    if (!userId) return;
    const turn = ++sequence.current;
    setBusy(doing); setError('');
    try {
      const next = await authFetchJson<KeyStatus>(path, init);
      if (turn === sequence.current) setLoaded({ owner: userId, status: next });
    } catch (err) {
      // A refusal the server worded (a key the provider rejects, a key of the wrong shape) is shown as said.
      const refused = err instanceof Error && typeof (err as { status?: unknown }).status === 'number' && err.message;
      if (turn === sequence.current) setError(refused || UNCONFIRMED);
    } finally { if (turn === sequence.current) setBusy(''); }
  }
  function save() {
    const value = key.trim();
    setKey('');
    void ask('Checking the key with OpenRouter…', PATH, { method: 'PUT', cache: 'no-store',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key: value }) });
  }
  function remove() {
    if (window.confirm('Remove your stored model key? Comics already graded will not be changed. A comic waiting to be graded on this key will pause.'))
      void ask('Removing the key…', PATH, { method: 'DELETE', cache: 'no-store' });
  }

  const blocked = Boolean(busy) || !status?.storage_available;
  return <section className="settings-card" aria-label="Model key"><div className="settings-status">GRADING · YOUR KEY</div><h2>Model key</h2>
    <p>Your first books are graded on GradeCast&rsquo;s key. After those, a comic is graded on your own OpenRouter key, and you pay OpenRouter for the model calls it makes.</p>
    <p>GradeCast chooses the models, the same ones for every account. Each result lists the models and providers that ran and what they cost.</p>
    {error && <p role="alert">{error}</p>}
    {status && <>
      <p className={`own-key-state own-key-state--${status.usable ? 'usable' : status.configured ? 'problem' : 'absent'}`}><strong>{status.message}</strong></p>
      {status.configured && <p>Key ending {status.suffix}{status.checked_at && ` · Checked ${new Date(status.checked_at).toLocaleString()}`}</p>}
      {status.configured && status.limit_remaining != null && <p>{usd(status.limit_remaining)} left of the limit set on this key.</p>}
      {status.configured && status.never_paid && <p>OpenRouter says this account has never bought credit. Grading uses paid models, so a comic on this key will pause until the account has credit.</p>}
      {!status.storage_available && <p>This server cannot store keys yet: its key encryption is not set up. Nothing you type here is sent.</p>}
      <form onSubmit={event => { event.preventDefault(); if (!blocked && KEY_SHAPE.test(key.trim())) save(); }}>
        <label htmlFor="own-model-key">{status.configured ? 'Replace the key' : 'OpenRouter API key'}</label>
        <input id="own-model-key" type="password" autoComplete="off" spellCheck={false} value={key} maxLength={300}
          disabled={blocked} onChange={event => setKey(event.target.value)} placeholder="sk-or-v1-…" />
        <p className="workflow-note">The key is checked with OpenRouter when you save it, stored encrypted, and never shown again. You can set a spending limit on a key at OpenRouter; what is left of it shows here. <a href="https://openrouter.ai/keys" target="_blank" rel="noreferrer">Make a key at OpenRouter</a></p>
        <div className="settings-actions">
          <button type="submit" className="settings-button" disabled={blocked || !KEY_SHAPE.test(key.trim())}>Check and save key</button>
          {status.configured && <button type="button" className="settings-button" disabled={Boolean(busy)}
            onClick={() => void ask('Checking the key with OpenRouter…', `${PATH}/check`, { method: 'POST', cache: 'no-store' })}>Check the key again</button>}
          {status.configured && <button type="button" className="settings-button" disabled={Boolean(busy)} onClick={remove}>Remove key</button>}
        </div>
      </form>
      {busy && <p role="status">{busy}</p>}
    </>}
    {!status && !error && <p>Loading…</p>}
  </section>;
}
