import { pageColorFromQuality, pageColorLabels } from '../utils/pageColor';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { ComicIdentityCard } from '../components/ComicIdentityCard';
import { ProblemReport } from '../components/ProblemReport';
import { useAuth } from '../contexts/AuthContext';
import { lockIn, lockResult, readResult, reopenAudit, type CaptureResult, type ResultCounts, type ResultDefect } from '../services/captureResultService';
import type { ComicIdentity } from '../services/comicIdentityService';
import { usd, type ModelCost } from '../services/modelCost';
import './CaptureQueuePage.css';
import './ResultPage.css';

const POLL_MS = 10_000;
const VIEWS: [string, string][] = [
  ['front_flat', 'Front cover'], ['back_flat', 'Back cover'], ['front_angled', 'Front cover, angled'],
  ['back_angled', 'Back cover, angled'], ['centerfold', 'Centerfold'],
];
const REASONS: Record<string, string> = {
  nothing_there: 'nothing there', artwork: 'artwork', wrong_type: 'wrong type', wrong_extent: 'wrong place or size',
  photo_artifact: 'glare or photo artifact', rejected_duplicate: 'duplicate', other: 'other',
};
const said = (err: unknown, fallback: string) => err instanceof Error && err.message ? err.message : fallback;
const plural = (count: number, one: string) => `${count} ${one}`;

function changes(counts: ResultCounts): string {
  const parts = [
    counts.rejected && plural(counts.rejected, 'rejected'), counts.added && plural(counts.added, 'added'),
    counts.severity_changed && plural(counts.severity_changed, 'severity changed'),
    counts.type_changed && plural(counts.type_changed, 'type changed'), counts.noted && plural(counts.noted, 'noted'),
  ].filter(Boolean);
  return parts.join(' · ');
}

function detail(row: ResultDefect): string {
  if (row.status === 'rejected') return `Rejected: ${REASONS[row.rejected_because ?? ''] ?? 'no reason recorded'}`;
  if (row.status === 'noted') return `Your note, not graded${row.note ? `: ${row.note}` : ''}`;
  const many = row.count && row.count > 1 ? ` · ${row.count} in this box` : '';
  if (row.status === 'added') return `Added by you · ${row.state ?? row.severity ?? 'no severity'}${many}`;
  const was = [row.ai_severity, row.ai_type].filter(Boolean).join(', ');
  return `${row.state ?? row.severity ?? 'No severity'}${many}${was ? ` (AI: ${was})` : ''}`;
}

/**
 * What the comic's model calls cost (alpha plan M2.10). A figure is shown only for a comic graded on
 * its owner's own key, and it is the provider's own report of the calls. The models are GradeCast's
 * choice; the ones that ran are named with the provider that served them.
 */
function Cost({ cost }: { cost: ModelCost }) {
  const own = cost.paid_by === 'you';
  const calls = `${cost.calls} model ${cost.calls === 1 ? 'call' : 'calls'}`;
  const figure = own && cost.cost_usd != null && cost.cost_usd > 0;
  return <section aria-label="What this comic cost" className="result-cost"><h2>What this comic cost</h2>
    {!own && <p>This comic was graded on GradeCast&rsquo;s key, at no cost to you, across {calls}.</p>}
    {figure && <p>This comic cost <strong>{cost.cost_complete === false ? 'at least ' : ''}{usd(cost.cost_usd ?? 0)} on your own model key</strong>, paid to OpenRouter, across {calls}.</p>}
    {figure && cost.cost_complete === false && <p>OpenRouter did not report the cost of every call, so the true figure may be higher. Your OpenRouter activity page has the full amount.</p>}
    {own && !figure && <p>This comic was graded on your own model key, across {calls}. OpenRouter did not report what they cost; your OpenRouter activity page has the amount.</p>}
    {cost.models.length > 0 && <>
      <p>GradeCast chooses the models. These ran for this comic:</p>
      <ul>{cost.models.map(row => <li key={row.model}>{row.model}{row.providers.length > 0 && ` (${row.providers.join(', ')})`}
        {` · ${row.calls} ${row.calls === 1 ? 'call' : 'calls'}`}{own && row.cost_usd != null && row.cost_usd > 0 && ` · ${usd(row.cost_usd)}`}</li>)}</ul>
    </>}
  </section>;
}

function Ready({ result, comic, cost, actions }: { result: CaptureResult; comic: ReactNode; cost: ReactNode; actions: ReactNode }) {
  const rows = result.defects ?? [];
  const summary = result.review_summary;
  const status = result.counts && changes(result.counts);
  const reference = summary?.compared_to === 'prior_review' ? 'the previous review' : 'the initial findings';
  return <>
    <header><p className="capture-queue-eyebrow">YOUR RESULT</p><h1>{result.title || 'Your comic'}</h1></header>
    {comic}
    <div className="result-grade">
      <p className="result-grade-number" aria-label="Your grade">{result.grade}</p>
      <div><p className="result-grade-caption">{result.locked_in ? 'Your grade, locked in' : 'Your grade, locked after your audit'}</p>
        {status && <p>{status}</p>}
        {summary && <>
          <p>{summary.observed_boxes} observation{summary.observed_boxes === 1 ? '' : 's'} · {summary.linked_pairs} pair{summary.linked_pairs === 1 ? '' : 's'} · {summary.counted_boxes} counted box{summary.counted_boxes === 1 ? '' : 'es'}</p>
          <p>Page condition · {pageColorLabels[pageColorFromQuality(summary.page)]}</p>
        </>}
      </div>
    </div>
    {summary && summary.changes.length > 0 && <details className="result-edits" open={summary.changes.length <= 4}>
      <summary>Changes from {reference} ({summary.changes.length})</summary>
      <ul>{summary.changes.map((line, index) => <li key={index}>{line}</li>)}</ul>
    </details>}
    <h2>What your audit found</h2>
    {rows.length === 0 && <p>Your audit kept no findings and rejected none.</p>}
    {VIEWS.filter(([view]) => rows.some(row => row.view === view)).map(([view, name]) =>
      <section key={view} aria-label={name} className="result-view"><h3>{name}</h3>
        <ul>{rows.filter(row => row.view === view).map(row =>
          <li key={row.id} className={`result-row result-row--${row.status}`}><strong>{row.label}</strong><span>{detail(row)}</span>
            {row.grade_note && <span className="result-pair">{row.grade_note}</span>}
          </li>)}</ul>
      </section>)}
    <section aria-label="Check by eye" className="result-eye"><h2>Check by eye</h2>
      <p>These can be easy to miss, even when the app suggests some.</p>
      <ul>{(result.check_by_eye ?? []).map(item => <li key={item}>{item}</li>)}</ul></section>
    <aside role="note" aria-label="Not checked" className="result-notice">
      <p>Not checked: {(result.not_checked ?? []).join(', ')}.</p><p>{result.disclaimer}</p></aside>
    {cost}
    {actions}
  </>;
}

export function ResultPage() {
  const { submissionId = '' } = useParams();
  const signedIn = Boolean(useAuth().user);   // a boolean, so a new user object on every render does not restart the load
  const [result, setResult] = useState<CaptureResult | null>(null);
  const [error, setError] = useState('');
  const [lockError, setLockError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const locking = useRef(false);
  const navigate = useNavigate();
  const [reopening, setReopening] = useState(false);
  const [lockingIn, setLockingIn] = useState(false);
  const [lockInError, setLockInError] = useState('');

  useEffect(() => {
    if (!signedIn || !submissionId) return;
    let stopped = false; let timer: number | undefined;
    const controller = new AbortController();
    locking.current = false;
    async function load() {
      try {
        let next = await readResult(submissionId, controller.signal);
        if (stopped) return;
        if (next.state === 'needs_lock' && !locking.current) {
          locking.current = true;      // a completed audit is locked once; the server makes a second ask harmless
          try { next = await lockResult(submissionId); }
          catch (err) { if (!stopped) { setResult(next); setLockError(said(err, 'Your grade could not be worked out.')); } return; }
          if (stopped) return;
        }
        setError(''); setLockError(''); setResult(next);
        if (next.state === 'processing') timer = window.setTimeout(() => void load(), POLL_MS);
      } catch (err) {
        if (!stopped) setError(said(err, 'The result could not be loaded.'));
      }
    }
    void load();
    return () => { stopped = true; controller.abort(); window.clearTimeout(timer); };
  }, [signedIn, submissionId, attempt]);

  async function reopen() {
    if (!window.confirm('Reopen this audit? Your answers stay for you to change, and locking it again replaces this grade.')) return;
    setReopening(true);
    try { await reopenAudit(submissionId); navigate(`/audit-queue/${submissionId}`); }
    catch (err) { setError(said(err, 'The audit could not be reopened.')); setReopening(false); }
  }

  // Robert, 14 Nov: the owner is done with the book. It leaves the queue's Completed list for History, keeps its
  // place in the collection, and reopening the audit brings it back.
  async function lockItIn() {
    setLockingIn(true); setLockInError('');
    try { await lockIn(submissionId); setResult(current => current && { ...current, locked_in: true }); }
    catch (err) { setLockInError(said(err, 'This comic could not be locked in.')); }
    finally { setLockingIn(false); }
  }

  if (!signedIn) return <section className="capture-queue"><h1>Your result</h1><p><Link to="/auth">Sign in</Link> to see this comic.</p></section>;
  const audit = `/audit-queue/${submissionId}`;
  // The owner's name for the comic is shown at once; the server already uses it everywhere else.
  const renamed = (identity: ComicIdentity) => setResult(current => current && { ...current, identity, title: identity.name });
  const comic = result?.identity && <ComicIdentityCard submissionId={submissionId} identity={result.identity} onChange={renamed} />;
  const cost = result?.cost && <Cost cost={result.cost} />;
  // A comic whose own-key grading stopped is paused, not failed: its owner fixes the key and resumes it.
  const paused = Boolean(result?.failure?.code?.startsWith('own_key_'));
  return <section className="capture-queue result-page">
    {error && <div className="capture-queue-error" role="alert">{error} <button onClick={() => { setError(''); setAttempt(value => value + 1); }}>Try again</button></div>}
    {!result && !error && <p role="status">Loading your result…</p>}
    {result?.state === 'ready' && <>
      <Ready result={result} comic={comic} cost={cost} actions={<>
        {result.locked_in
          ? <p className="result-locked-in" role="status">Locked in. It is off your audit queue and kept
            in <Link to="/history">History</Link>. <Link to="/collection/list">View in your collection</Link></p>
          : <p className="result-locked-in">Your grade is saved. Removing this comic from Completed keeps it in your
            collection and History.</p>}
        {lockInError && <div className="capture-queue-error" role="alert">{lockInError}</div>}
        <p className="capture-queue-shortcuts">
          {!result.locked_in && <button type="button" className="capture-queue-primary" disabled={lockingIn} onClick={() => void lockItIn()}>Lock it in and remove from queue</button>}
          <Link to={`/audit-queue/${result.submission_id}`}>See your audit</Link></p>
      </>} />
      <p className="result-reopen"><button type="button" className="audit-button" disabled={reopening} onClick={() => void reopen()}>Reopen the audit</button>
        {' '}Change your answers, for example with edge wear or counted spine ticks. Locking again replaces this grade.</p>
    </>}
    {result?.state === 'needs_lock' && <>
      <h1>Working out your grade</h1>
      {comic}
      {lockError ? <><div className="capture-queue-error" role="alert">{lockError}</div><p><Link to={audit}>Open the audit</Link></p></>
        : <p role="status">Your audit is complete. Your grade is being worked out from what you kept and added.</p>}
      {cost}
    </>}
    {result?.state === 'needs_audit' && <>
      <h1>Your audit comes first</h1>
      <p>The app has finished looking at your photos. Your grade comes from your own audit of what it found, so there is no grade to show yet.</p>
      {result.reviewed != null && result.total != null && <p>{result.reviewed} of {result.total} findings checked so far.</p>}
      <p><Link className="capture-queue-primary" to={audit}>Continue your audit</Link></p>
      {comic}
      {cost}
    </>}
    {result?.state === 'processing' && <>
      <h1>Your comic is being assessed</h1>
      <p role="status">{result.email_when_ready
        ? 'This page checks again by itself. You can also close it: we will email you when your comic is ready to check, and your audit will be waiting in your queue.'
        : 'This page checks again by itself. You can leave it and come back; your audit will be waiting in your queue.'}</p>
      <p><Link to="/audit-queue">Open your audit queue</Link></p>
    </>}
    {result?.state === 'failed' && paused && <>
      <h1>This comic is paused</h1>
      <p>{result.failure?.message}</p>
      <p>Resuming grades the comic again from the start, so model calls already made for it are paid for again.</p>
      <p className="capture-queue-shortcuts"><Link className="capture-queue-primary" to="/settings">Open Settings</Link>
        <Link to="/audit-queue">Resume it from your audit queue</Link></p>
    </>}
    {result?.state === 'failed' && !paused && <>
      <h1>This comic could not be assessed</h1>
      <p>{result.failure?.message || 'Something went wrong while your photos were being assessed. Your originals are saved.'}</p>
      <p><Link className="capture-queue-primary" to="/audit-queue">See what to do in your audit queue</Link></p>
    </>}
    {result?.state === 'uploading' && <>
      <h1>This comic is not fully uploaded</h1>
      <p>Some photos are still missing, so nothing has been assessed yet.</p>
      <p><Link className="capture-queue-primary" to="/scan">Finish uploading this comic</Link></p>
    </>}
    {/* On every result, wherever the comic is: a stuck or failed comic is the likeliest to report (M2.11). */}
    {result && <ProblemReport key={submissionId} submissionId={submissionId} state={result.state} />}
  </section>;
}
