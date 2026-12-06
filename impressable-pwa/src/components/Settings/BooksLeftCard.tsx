// "Books left on our key" (alpha plan M2.9). An account's first books are graded on GradeCast's own
// model key; one is counted when its result is delivered. The server has said how many are left since
// M1.2 (GET /account-settings/entitlement). This is the first page that shows it.
//
// Since M2.10 the card also says what comes after: grading on the account's own model key, and what a
// comic is expected to cost there.
import { useEffect, useState } from 'react';
import { useAuth } from '../../contexts/AuthContext';
import { authFetchJson } from '../../api/apiClient';
import { estimateWords, type CostEstimate, type NextBook } from '../../services/modelCost';

interface Entitlement {
  operator: boolean; hosted_books: { granted: number; used: number; remaining: number } | null;
  own_key?: { state: string }; next_book?: NextBook; cost_estimate?: CostEstimate;
}

export function BooksLeftCard() {
  const userId = useAuth().user?.userId;
  const [loaded, setLoaded] = useState<{ owner: string | undefined; entitlement: Entitlement }>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let current = true;
    setLoaded(undefined); setFailed(false);
    void authFetchJson<Entitlement>('/account-settings/entitlement', { cache: 'no-store' })
      .then(entitlement => { if (current) setLoaded({ owner: userId, entitlement }); })
      .catch(() => { if (current) setFailed(true); });
    return () => { current = false; };
  }, [userId]);

  const entitlement = loaded?.owner === userId ? loaded?.entitlement : undefined;
  const books = entitlement?.hosted_books;
  const left = Math.max(0, books?.remaining ?? 0);          // a count that went below zero is shown as none
  const cost = entitlement?.cost_estimate ? estimateWords(entitlement.cost_estimate) : null;
  return <section className="settings-card" aria-label="Books on our key"><div className="settings-status">GRADING</div><h2>Books on our key</h2>
    {failed && <p role="alert">How many books you have left could not be loaded. Reload Settings to try again.</p>}
    {!failed && !entitlement && <p>Loading…</p>}
    {entitlement && !books && <p>This account is not limited: its books are graded on the node&rsquo;s own key.</p>}
    {books && left > 0 && <>
      <p><strong>{left} of {books.granted} books left</strong></p>
      <p>GradeCast grades your first {books.granted} comics on its own model key, at no cost to you. A book is counted when its result is delivered; a comic that could not be assessed is not counted.</p>
      <p>After those, a comic is graded on your own model key.{cost && ` It is expected to cost ${cost}, paid to OpenRouter.`} You are asked for a key only then.</p>
    </>}
    {books && left === 0 && <>
      <p><strong>No books left</strong></p>
      {entitlement?.next_book?.paid_by === 'you'
        ? <p>All {books.granted} have been used. Your next comic is graded on your own model key.{cost && ` It is expected to cost ${cost}, paid to OpenRouter.`}</p>
        : entitlement?.own_key && entitlement.own_key.state !== 'absent'
          ? <p>All {books.granted} have been used. The next comic needs your own model key, and the one stored for your account cannot be used right now. See the Model key card on this page.</p>
          : <p>All {books.granted} have been used. The next comic needs your own model key. Add one in the Model key card on this page.{cost && ` On your key a comic costs ${cost}, paid to OpenRouter.`}</p>}
    </>}
  </section>;
}
