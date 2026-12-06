// The account's history (alpha plan M2.6): every comic it uploaded, from the server, newest first.
//
// Until this, History listed completed audits only. A comic still being assessed, one that failed and
// one waiting for its audit were in no history. Each row says where the comic is, in words, names the
// grade once the audit is locked into one, and opens the comic's result page, which follows it from
// upload to grade.
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../contexts/AuthContext';
import { listCaptureQueue, mergeQueueItems, type CaptureQueueItem, type CaptureQueueListing } from '../services/captureQueueService';
import './AccountUploads.css';

/** Keyed by account: another person signing in on this browser starts from nothing, at once. */
export function AccountUploads() {
  const { user } = useAuth();
  return user ? <Uploads key={user.userId} /> : null;
}

function whereItIs(item: CaptureQueueItem): string {
  switch (item.state) {
    case 'locked_in': return item.grade ? `Locked in at ${item.grade}` : 'Locked in';
    case 'completed': return item.grade ? `Graded ${item.grade}` : 'Audit complete';
    case 'in_review': return 'Audit started';
    case 'ready': return 'Waiting for your audit';
    case 'processing': return 'Being assessed';
    case 'needs_attention': return 'Could not be assessed';
    default: return 'Not fully uploaded';
  }
}

const HAS_AUDIT = new Set<CaptureQueueItem['state']>(['ready', 'in_review', 'completed', 'locked_in']);
const AUDIT_LINK: Partial<Record<CaptureQueueItem['state'], string>> = {
  ready: 'Start the audit', in_review: 'Continue the audit', completed: 'See the audit', locked_in: 'See the audit',
};

const uploadedOn = (iso: string) => new Intl.DateTimeFormat('en-US', { year: 'numeric', month: 'short', day: 'numeric' }).format(new Date(iso));

function Uploads() {
  const [listing, setListing] = useState<CaptureQueueListing>({ items: [], counts: {}, next_cursor: null });
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const request = useRef(0);

  async function load(cursor?: string) {
    const sequence = ++request.current;
    setLoading(true); setFailed(false);
    try {
      const next = await listCaptureQueue('all', cursor, 'newest');
      if (sequence !== request.current) return;
      setListing(current => ({ ...next, items: cursor ? mergeQueueItems(current.items, next.items) : next.items }));
    } catch {
      if (sequence === request.current) setFailed(true);
    } finally {
      if (sequence === request.current) setLoading(false);
    }
  }

  useEffect(() => {
    void load();
    return () => { request.current += 1; };
  }, []);

  const total = Object.values(listing.counts).reduce((sum, count) => sum + (count ?? 0), 0);
  const known = !loading || listing.items.length > 0;
  return <section className="account-uploads" aria-label="Your uploads">
    <header><h2>Your uploads{known && !failed && total > 0 ? ` (${total})` : ''}</h2>
      <button type="button" disabled={loading} onClick={() => void load()}>Refresh</button></header>
    <p>Every comic you have uploaded with this account, newest first. Open one to see where it is or to see its grade.</p>
    {loading && !listing.items.length && <p role="status">Loading your history…</p>}
    {failed && <div role="alert"><p>Your history could not be loaded. Nothing is lost; check your connection.</p>
      <button type="button" onClick={() => void load()}>Try again</button></div>}
    {!loading && !failed && !listing.items.length && <p>No comics uploaded yet. <Link to="/scan">Upload a comic</Link></p>}
    {listing.items.length > 0 && <ul>{listing.items.map(item => {
      const name = item.title || 'Unidentified comic';
      return <li key={item.submission_id}>
        <Link to={`/results/${encodeURIComponent(item.submission_id)}`}>{name}</Link>
        <span className={`account-uploads__state account-uploads__state--${item.state}`}>{whereItIs(item)}</span>
        <span className="account-uploads__when">Uploaded {uploadedOn(item.created_at)}</span>
        {/* The audit itself, with its photos and the decisions made, wherever there is one to open. */}
        {HAS_AUDIT.has(item.state) && <Link className="account-uploads__audit" aria-label={`Audit of ${name}`}
          to={`/audit-queue/${encodeURIComponent(item.submission_id)}`}>{AUDIT_LINK[item.state]}</Link>}
      </li>;
    })}</ul>}
    {listing.next_cursor && <button type="button" disabled={loading} onClick={() => void load(listing.next_cursor ?? undefined)}>Show older uploads</button>}
  </section>;
}
