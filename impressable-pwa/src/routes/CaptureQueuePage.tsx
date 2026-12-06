import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { BookOpen, ClipboardCheck, RefreshCw } from 'lucide-react';
import { useAuth } from '../contexts/AuthContext';
import { authFetch, authFetchJson } from '../api/apiClient';
import { listCaptureQueue, mergeQueueItems, queueLabels, type CaptureQueueItem, type CaptureQueueListing } from '../services/captureQueueService';
import './CaptureQueuePage.css';
import { CaptureRetakePanel } from '../components/CaptureRetakePanel';

function QueueThumbnail({ item }: { item: CaptureQueueItem }) {
  const [url, setUrl] = useState<string>();
  useEffect(() => {
    let active = true; let objectUrl: string | undefined;
    setUrl(undefined);
    const match = item.thumbnail_uri?.match(/^capture_asset:([^:]+):([^:]+)$/);
    if (match) void authFetch(`/capture-submissions/${encodeURIComponent(match[1])}/assets/${encodeURIComponent(match[2])}/thumbnail`, { cache: 'no-store' })
      .then(async response => {
        if (!response.ok || !active) return;
        const blob = await response.blob();
        if (!active) return;
        objectUrl = URL.createObjectURL(blob); setUrl(objectUrl);
      }).catch(() => {});
    return () => { active = false; if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [item.thumbnail_uri]);
  return url ? <img className="capture-queue-thumbnail" src={url} alt={`Cover of ${item.title}`} />
    : <div className="capture-queue-thumbnail capture-queue-thumbnail--empty" aria-label="Cover preview unavailable"><BookOpen aria-hidden="true" /></div>;
}

/** Stopped on its owner's model key (alpha plan M2.10): the owner fixes the key, then resumes it. */
const paused = (item: CaptureQueueItem) => Boolean(item.failure?.code?.startsWith('own_key_'));

const filters = [['waiting', 'Waiting'], ['ready', 'Ready'], ['in_review', 'In review'], ['processing', 'Processing'],
  ['uploading', 'Upload incomplete'], ['needs_attention', 'Needs attention'], ['completed', 'Completed'], ['retired', 'Removed']] as const;

/** A comic its owner has not audited can leave the queue (Robert, 14 Nov 2026: test duplicates). */
const removable = (item: CaptureQueueItem) => ['ready', 'in_review', 'needs_attention'].includes(item.state);
/** A finished comic with no audit answers can be graded again from its kept photos (Robert, 14 Nov 2026). */
// A finished audit with no grade yet may be graded again too, its answers set aside (Robert, 14 Nov 2026).
const replacesAudit = (item: CaptureQueueItem) => item.state === 'completed' && !item.grade;
const regradable = (item: CaptureQueueItem) => item.state === 'ready' || (item.state === 'in_review' && item.reviewed === 0) || replacesAudit(item);

export function CaptureQueuePage() {
  const { user } = useAuth();
  const [filter, setFilter] = useState('waiting');
  const [query, setQuery] = useState('');
  const [listing, setListing] = useState<CaptureQueueListing>({ items: [], counts: {}, next_cursor: null });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyJob, setBusyJob] = useState<string | null>(null);
  const [attention, setAttention] = useState<CaptureQueueItem | null>(null);
  const [retaking, setRetaking] = useState(false);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [regrading, setRegrading] = useState<string | null>(null);
  const pages = useRef(1);
  const generation = useRef(0);
  const request = useRef(0);
  const load = useCallback(async (more = false) => {
    const gen = generation.current; const sequence = ++request.current;
    if (!user) { setLoading(false); return; }
    setLoading(true);
    try {
      let cursor: string | undefined; let result: CaptureQueueListing = { items: [], counts: {}, next_cursor: null };
      const wanted = pages.current + (more ? 1 : 0);
      for (let page = 0; page < wanted; page += 1) {
        const next = await listCaptureQueue(filter, cursor);
        result = { ...next, items: mergeQueueItems(result.items, next.items) };
        if (!next.next_cursor) break;
        cursor = next.next_cursor;
      }
      if (gen !== generation.current || sequence !== request.current) return;
      pages.current = wanted; setListing(result); setError(null);
    } catch (err) {
      if (gen === generation.current && sequence === request.current) setError(err instanceof Error ? err.message : 'Queue unavailable');
    } finally { if (gen === generation.current && sequence === request.current) setLoading(false); }
  }, [filter, user]);

  useEffect(() => {
    generation.current += 1; pages.current = 1;
    setListing({ items: [], counts: {}, next_cursor: null }); setAttention(null); setRetaking(false);
    void load();
    const refresh = () => { if (document.visibilityState === 'visible') void load(); };
    const timer = window.setInterval(refresh, 15000);
    window.addEventListener('online', refresh);
    return () => { generation.current += 1; window.clearInterval(timer); window.removeEventListener('online', refresh); };
  }, [load]);

  if (!user) return <section className="capture-queue"><h1>Audit Queue</h1><p><Link to="/auth">Sign in</Link> to see the comics waiting in your account.</p></section>;
  const shown = listing.items.filter(item => `${item.title} ${item.client_submission_id} ${item.submission_id}`.toLowerCase().includes(query.toLowerCase()));
  const resume = [...listing.items].filter(item => item.state === 'in_review').sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0];
  const next = listing.items.find(item => item.state === 'ready');

  async function gradeAgain(item: CaptureQueueItem) {
    setBusyJob(item.submission_id);
    try {
      await authFetchJson(`/capture-submissions/${encodeURIComponent(item.submission_id)}/grade-again${replacesAudit(item) ? '?replace_audit=true' : ''}`, { method: 'POST' });
      setRegrading(null); await load();
    } catch (err) { setError(err instanceof Error ? err.message : 'That did not work'); }
    finally { setBusyJob(null); }
  }

  async function moveInQueue(item: CaptureQueueItem, action: 'remove' | 'put-back') {
    setBusyJob(item.submission_id);
    try {
      await authFetchJson(`/capture-submissions/${encodeURIComponent(item.submission_id)}/queue/${action}`, { method: 'POST' });
      setConfirming(null); await load();
    } catch (err) { setError(err instanceof Error ? err.message : 'That did not work'); }
    finally { setBusyJob(null); }
  }

  async function retry(item: CaptureQueueItem) {
    if (!item.job_id || !item.failure?.retryable || item.failure.can_acknowledge) return;
    setBusyJob(item.job_id);
    try {
      await authFetchJson(`/capture-submissions/jobs/${encodeURIComponent(item.job_id)}/retry`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({}),
      });
      setAttention(null); await load();
    } catch (err) { setError(err instanceof Error ? err.message : 'Retry failed'); }
    finally { setBusyJob(null); }
  }

  return <section className="capture-queue">
    <header className="capture-queue-header"><div><p className="capture-queue-eyebrow">SCAN NOW. REVIEW LATER.</p><h1>Audit Queue</h1>
      <p>Your supplied photos, ready when you are. One comic at a time; progress stays with your account.</p></div>
      <button type="button" onClick={() => void load()} disabled={loading}><RefreshCw size={18} aria-hidden="true" />{loading ? 'Refreshing…' : 'Refresh'}</button></header>
    <div className="capture-queue-shortcuts">
      {resume && <Link className="capture-queue-primary" to={`/audit-queue/${resume.submission_id}`}>Resume last review</Link>}
      {next && <Link to={`/audit-queue/${next.submission_id}`}>Start next ready comic</Link>}
      <Link to="/scan">Upload a comic</Link>
      <Link to="/collection">View collection</Link>
    </div>
    <div className="capture-queue-filters" role="group" aria-label="Queue status">
      {filters.map(([value, label]) => <button key={value} type="button" aria-pressed={filter === value} onClick={() => setFilter(value)}>
        {label} {value !== 'retired' && <span>{value === 'waiting' ? Object.entries(listing.counts).reduce((sum, [state, count]) => sum + (state === 'completed' || state === 'locked_in' ? 0 : count), 0) : listing.counts[value as keyof typeof listing.counts] ?? 0}</span>}
      </button>)}
    </div>
    <label className="capture-queue-search">Search loaded comics<input value={query} onChange={event => setQuery(event.target.value)} placeholder="Title or capture ID" /></label>
    {error && <p className="capture-queue-error" role="alert">{error} Your existing work is retained. Use Refresh to retry.</p>}
    {attention && <section className="capture-queue-attention" aria-label="Capture recovery">
      <h2>{paused(attention) ? 'Paused' : 'Needs attention'} · {attention.client_submission_id}</h2><p>{attention.failure?.message ?? 'This job needs recovery on the capture phone. Your originals are retained.'}</p>
      {paused(attention)
        ? <p>Resuming grades the comic again from the start, so model calls already made for it are paid for again. Other comics can still be reviewed. <Link to="/settings">Open Settings</Link></p>
        : <p>Open this comic on your capture phone to retake the affected views or explicitly acknowledge a permitted warning. Other comics can still be reviewed.</p>}
      {retaking && attention.job_id && attention.failure?.issues.length ? <CaptureRetakePanel key={attention.job_id}
        submissionId={attention.submission_id} jobId={attention.job_id}
        onRelaunched={() => { setAttention(current => current?.job_id === attention.job_id ? null : current); void load(); }} />
        : null}
      {attention.failure?.retryable && !attention.failure.can_acknowledge && <button disabled={Boolean(busyJob)} onClick={() => void retry(attention)}>{paused(attention) ? 'Resume grading' : 'Retry processing'}</button>}
      {!retaking && attention.job_id && Boolean(attention.failure?.issues.length) && <button onClick={() => setRetaking(true)}>Retake</button>}
      <button onClick={() => setAttention(null)}>Close details</button>
    </section>}
    <ul className="capture-queue-list" aria-label="Comics in queue" aria-busy={loading}>
      {shown.map(item => <li key={item.submission_id} className="capture-queue-row">
        <QueueThumbnail item={item} /><div className="capture-queue-identity"><h2>{item.title}</h2><p>{new Date(item.created_at).toLocaleString()}</p>
          <span className="capture-queue-id">{item.client_submission_id}</span><p>{item.slots.length} photos · {item.required_slots.filter(slot => item.slots.includes(slot)).length}/{item.required_slots.length} required</p></div>
        <div className="capture-queue-progress"><span className={`capture-queue-status capture-queue-status--${item.state}`}>{paused(item) ? 'Paused' : queueLabels[item.state]}</span>
          {item.state === 'in_review' && <p>{item.reviewed}/{item.total} required findings resolved</p>}
          {item.state === 'processing' && <p>You can review another comic.</p>}</div>
        {filter === 'retired' ? <div className="capture-queue-action">{item.can_put_back
          ? <button type="button" aria-label={`Put back ${item.title}`} disabled={Boolean(busyJob)} onClick={() => void moveInQueue(item, 'put-back')}>Put back</button>
          : <span>Retired</span>}</div>
        : <div className="capture-queue-action">{['ready', 'in_review', 'completed'].includes(item.state)
          ? <Link className="capture-queue-primary" to={`/audit-queue/${item.submission_id}`}>{item.state === 'completed' ? 'View review' : item.state === 'in_review' ? 'Resume' : 'Start review'}</Link>
          : item.state === 'needs_attention' ? <button onClick={() => { setRetaking(false); setAttention(item); }}>View issue</button>
          : <span>{item.state === 'uploading' ? 'Check or resume on the device used to upload' : 'Waiting for grading'}</span>}
          {regradable(item) && regrading !== item.submission_id && <button type="button" className="capture-queue-remove"
            aria-label={`Grade ${item.title} again`} onClick={() => { setConfirming(null); setRegrading(item.submission_id); }}>Grade again</button>}
          {removable(item) && confirming !== item.submission_id && <button type="button" className="capture-queue-remove"
            aria-label={`Remove ${item.title} from the queue`} onClick={() => { setRegrading(null); setConfirming(item.submission_id); }}>Remove from queue</button>}</div>}
        {regrading === item.submission_id && <div className="capture-queue-confirm" role="group" aria-label={`Grade ${item.title} again?`}>
          <p>Grade {item.title} again? This runs its photos through grading again, a new paid run, and replaces its current result.
            {replacesAudit(item) && ` Your ${item.reviewed} ${item.reviewed === 1 ? 'answer is' : 'answers are'} set aside: kept on record, no longer used, and you audit the new findings from the start.`}</p>
          <button type="button" disabled={Boolean(busyJob)} onClick={() => void gradeAgain(item)}>Yes, grade it again</button>
          <button type="button" onClick={() => setRegrading(null)}>Cancel</button></div>}
        {confirming === item.submission_id && <div className="capture-queue-confirm" role="group" aria-label={`Remove ${item.title}?`}>
          <p>Remove {item.title} from the queue? Its photos are kept, and you can put it back from Removed.</p>
          <button type="button" disabled={Boolean(busyJob)} onClick={() => void moveInQueue(item, 'remove')}>Yes, remove it</button>
          <button type="button" onClick={() => setConfirming(null)}>Cancel</button></div>}
      </li>)}
    </ul>
    {!loading && !shown.length && <div className="capture-queue-empty"><ClipboardCheck aria-hidden="true" /><h2>{query ? 'No matching comics' : 'Nothing here yet'}</h2>
      <p>{query ? 'Try another title or load more comics.' : 'Upload a comic from your phone, tablet or computer. Photos appear here after upload; processing and human review are tracked separately.'}</p></div>}
    {listing.next_cursor && <button type="button" disabled={loading} onClick={() => void load(true)}>Load more comics</button>}
    <p className="capture-queue-footnote">Updates every 15 seconds while this page is visible. Phone-only offline captures appear after upload. Completed means your review was saved—not just that grading finished.</p>
  </section>;
}
