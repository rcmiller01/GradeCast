import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../contexts/AuthContext';
import { listCaptureQueue, mergeQueueItems, type CaptureQueueListing } from '../services/captureQueueService';
import './CompletedCaptureReviews.css';

/** A read-only account view; completion never fabricates a grade or a local copy. */
export function CompletedCaptureReviews() {
  const { user } = useAuth();
  return user ? <AccountReviews key={user.userId} /> : null;
}

function AccountReviews() {
  const [listing, setListing] = useState<CaptureQueueListing>({ items: [], counts: {}, next_cursor: null });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [query, setQuery] = useState('');
  const request = useRef(0);

  async function load(cursor?: string) {
    const sequence = ++request.current;
    setLoading(true); setError(false);
    try {
      const next = await listCaptureQueue('completed', cursor);
      if (sequence !== request.current) return;
      setListing(current => ({ ...next, items: cursor ? mergeQueueItems(current.items, next.items) : next.items }));
    } catch {
      if (sequence === request.current) setError(true);
    } finally {
      if (sequence === request.current) setLoading(false);
    }
  }

  useEffect(() => {
    void load();
    return () => { request.current += 1; };
  }, []);

  const search = query.trim().toLowerCase();
  const shown = listing.items.filter(item => `${item.title ?? ''} ${item.client_submission_id} ${item.submission_id}`.toLowerCase().includes(search));
  return <section className="completed-capture-reviews" aria-label="Completed account audits">
    <header><h2>Completed audits{listing.counts.completed !== undefined ? ` (${listing.counts.completed})` : ''}</h2>
      <button type="button" disabled={loading} onClick={() => void load()}>Refresh completed audits</button></header>
    <p>Your saved account reviews are available here across devices. Open a review to see its photos and decisions.</p>
    {loading && <p role="status">Loading completed audits…</p>}
    {error && <p role="alert">Completed audits could not be loaded. Your saved reviews are retained. Try Refresh completed audits.</p>}
    {listing.items.length > 0 && <label>Search loaded completed audits
      <input value={query} onChange={event => setQuery(event.target.value)} placeholder="Title or capture ID" /></label>}
    <ul>{shown.map(item => <li key={item.submission_id}>
      <Link to={`/audit-queue/${encodeURIComponent(item.submission_id)}`}>{item.title || 'Unidentified comic'}</Link>
      <span>Review completed · {item.slots.length} photos</span>
      <span>Captured {new Date(item.created_at).toLocaleString()} · Review updated {new Date(item.updated_at).toLocaleString()}</span>
      <small>{item.client_submission_id}</small>
    </li>)}</ul>
    {!loading && !error && !shown.length && <p>{search ? 'No matching loaded reviews.' : 'No completed account audits yet.'}</p>}
    {listing.next_cursor && <button type="button" disabled={loading} onClick={() => void load(listing.next_cursor ?? undefined)}>Load more completed audits</button>}
  </section>;
}
