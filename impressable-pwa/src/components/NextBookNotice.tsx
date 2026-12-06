// Before a comic is submitted (alpha plan M2.10): whose model key it will be graded on and, when that
// is the account's own, what it is expected to cost. This is the one place an account is asked for a
// key, and only once its included comics are used.
//
// The server decides (GET /account-settings/entitlement, `next_book`); the same rule admits the comic
// when it is submitted. An operator, or an answer that could not be loaded, shows nothing: the submit
// itself says so if it is refused.
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../contexts/AuthContext';
import { authFetchJson } from '../api/apiClient';
import { estimateWords, type CostEstimate, type NextBook } from '../services/modelCost';

interface Entitlement {
  hosted_books: { granted: number; used: number; remaining: number } | null;
  own_key?: { state: string; message: string };
  next_book?: NextBook;
  cost_estimate?: CostEstimate;
}

export function NextBookNotice() {
  const userId = useAuth().user?.userId;
  const [loaded, setLoaded] = useState<{ owner: string | undefined; entitlement: Entitlement }>();
  useEffect(() => {
    let current = true;
    setLoaded(undefined);
    void authFetchJson<Entitlement>('/account-settings/entitlement', { cache: 'no-store' })
      .then(entitlement => { if (current) setLoaded({ owner: userId, entitlement }); })
      .catch(() => {});
    return () => { current = false; };
  }, [userId]);

  const entitlement = loaded?.owner === userId ? loaded?.entitlement : undefined;
  const books = entitlement?.hosted_books;
  const next = entitlement?.next_book;
  if (!books || !next) return null;
  const cost = entitlement.cost_estimate ? estimateWords(entitlement.cost_estimate) : null;

  if (next.paid_by === 'gradecast') return <aside className="collector-upload-notice" role="note" aria-label="How this comic is graded">
    <strong>Graded on GradeCast&rsquo;s key</strong>
    <p>This comic will be graded on GradeCast&rsquo;s key, at no cost to you. {Math.max(0, books.remaining)} of {books.granted} included comics left.</p>
  </aside>;

  if (next.paid_by === 'you') return <aside className="collector-upload-notice" role="note" aria-label="How this comic is graded">
    <strong>Graded on your own model key</strong>
    <p>This comic will be graded on your own model key.{cost && ` It is expected to cost ${cost}.`} That is what you pay OpenRouter, not GradeCast. The result shows what it actually cost.</p>
  </aside>;

  const missing = next.reason === 'own_key_absent' || !entitlement.own_key?.message;
  return <aside className="collector-upload-notice collector-upload-notice--stop" role="alert">
    <strong>{missing ? 'This comic needs your own model key' : 'Your model key cannot be used'}</strong>
    {missing
      ? <p>Your {books.granted} included comics are used. Add your own model key to grade this one.{cost && ` On your key a comic costs ${cost}, paid to OpenRouter.`}</p>
      : <p>Your {books.granted} included comics are used, and the model key stored for your account cannot be used: {entitlement.own_key?.message}</p>}
    <p><Link to="/settings">{missing ? 'Add a key in Settings' : 'Check the key in Settings'}</Link></p>
  </aside>;
}
