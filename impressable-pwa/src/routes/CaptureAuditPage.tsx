import { structuralLabel } from '../utils/auditSeverity';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { CapturePhotoProvenance } from '../components/CapturePhotoProvenance';
import { ComicIdentityCard } from '../components/ComicIdentityCard';
import { useAuth } from '../contexts/AuthContext';
import { CaptureReviewWriter, listCaptureQueue, type ReviewDraft, type ReviewSaveStatus } from '../services/captureQueueService';
import type { ComicIdentity } from '../services/comicIdentityService';
import { refreshAuditCaseImageUrls } from '../services/coverImportAuditService';
import { AuditPage, type CaptureAuditAdapter } from './AuditPage';
import { GuidedAudit } from './GuidedAudit';
import type { AuditCase } from '../types/audit';
import { createActiveClock, type ActiveClock } from '../utils/activeTime';
import './CaptureQueuePage.css';

type Editor = 'guided' | 'full';
const EDITOR_KEY = 'capture-audit-editor';
/** The guided audit unless this browser was told otherwise. Storage can be blocked; the page works without it. */
function savedEditor(): Editor {
  try { return window.localStorage.getItem(EDITOR_KEY) === 'full' ? 'full' : 'guided'; } catch { return 'guided'; }
}

function downloadDraft(draft: ReviewDraft) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(draft, null, 2)], { type: 'application/json' }));
  const link = document.createElement('a'); link.href = url; link.download = 'comic-audit-review.json'; link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function CaptureAuditPage() {
  const { user } = useAuth(); const { submissionId } = useParams();
  if (!user) return <section className="capture-queue"><Link to="/auth">Sign in to resume your audit.</Link></section>;
  if (!submissionId) return <Link to="/audit-queue">Open Audit Queue</Link>;
  return <CaptureReviewEditor key={`${user.userId}:${submissionId}`} owner={user.userId} submissionId={submissionId} />;
}

function CaptureReviewEditor({ owner, submissionId }: { owner: string; submissionId: string }) {
  const navigate = useNavigate();
  const [writer, setWriter] = useState<CaptureReviewWriter>();
  const [initial, setInitial] = useState<ReviewDraft>();
  const [status, setStatus] = useState<ReviewSaveStatus>('saved');
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [completed, setCompleted] = useState(false);
  const [reload, setReload] = useState(0);
  const [editor, setEditor] = useState<Editor>(savedEditor);
  const [identity, setIdentity] = useState<ComicIdentity>();
  const timer = useRef<number>();
  const suppressChanges = useRef(false);
  const mounted = useRef(true);
  const clock = useRef<ActiveClock>(createActiveClock());
  // The one writer that may take edits. Switching editor or reloading retires it before the next opens: the
  // outgoing editor can still report its cases on the way out, and two writers on one browser draft would race
  // (the old one's late save moves the server version, so the new one's first save reads as another browser).
  const live = useRef<CaptureReviewWriter>();
  const closing = useRef<Promise<void>>(Promise.resolve());

  // The time at work: every press, key or scroll moves the clock on, in either editor.
  useEffect(() => {
    const touch = () => clock.current.touch();
    const events = ['pointerdown', 'keydown', 'wheel', 'touchmove'] as const;
    events.forEach(name => window.addEventListener(name, touch, { passive: true }));
    return () => events.forEach(name => window.removeEventListener(name, touch));
  }, []);

  useEffect(() => {
    let alive = true; let controller: CaptureReviewWriter | undefined; let urls: string[] = [];
    mounted.current = true; suppressChanges.current = false; setInitial(undefined); setWriter(undefined); setError(undefined);
    live.current = undefined; window.clearTimeout(timer.current);
    // Open on what the previous writer finally saved, never beside it.
    void closing.current.then(() => CaptureReviewWriter.open(owner, submissionId)).then(async next => {
      controller = next;
      if (!alive) return;
      const cases = await refreshAuditCaseImageUrls(next.draft.cases);
      urls = cases.map(c => c.imageUrl).filter(url => url.startsWith('blob:'));
      if (!alive) { urls.forEach(url => URL.revokeObjectURL(url)); return; }
      if (cases.some(c => !c.imageUrl.startsWith('blob:'))) throw new Error('Some capture photos could not be loaded. Retry before reviewing this comic.');
      next.subscribe((value, message) => { if (alive) { setStatus(value); setError(message); } });
      live.current = next;
      clock.current = createActiveClock(next.draft.active_seconds ?? 0);       // carry on from the time already spent
      setWriter(next); setInitial({ ...next.draft, cases }); setCompleted(next.completed); setIdentity(next.identity);
      if (next.hasConflict) setError('This comic was saved elsewhere since this browser’s draft. Keep your changes, or use the saved version.');
    }).catch(err => { if (alive) setError(err instanceof Error ? err.message : 'Review unavailable'); });
    return () => {
      alive = false; mounted.current = false; controller?.detach(); window.clearTimeout(timer.current);
      if (live.current === controller) live.current = undefined;
      // In-app navigation can happen before the debounce expires. Try to sync
      // the durable draft even after unmount; failures stay in its local outbox.
      if (controller?.hasPending && !controller.hasConflict) closing.current = controller.flush().catch(() => {});
      urls.forEach(url => URL.revokeObjectURL(url));
    };
  }, [owner, submissionId, reload]);

  const flush = useCallback(async () => {
    if (!writer || writer !== live.current) return;
    try { await writer.flush(); if (mounted.current) setCompleted(writer.completed); }
    catch (err) { if (mounted.current) setError(err instanceof Error ? err.message : 'Save failed'); }
  }, [writer]);

  useEffect(() => {
    const online = () => void flush();
    const beforeUnload = (event: BeforeUnloadEvent) => { if (writer?.hasPending) { event.preventDefault(); event.returnValue = ''; } };
    window.addEventListener('online', online); window.addEventListener('beforeunload', beforeUnload);
    return () => { window.removeEventListener('online', online); window.removeEventListener('beforeunload', beforeUnload); };
  }, [writer, flush]);

  const onChange = useCallback((cases: AuditCase[], selectedCaseId: string | null, reviewEverything: boolean) => {
    if (!writer || writer !== live.current || suppressChanges.current || writer.completed || writer.hasConflict
      || (writer.hasPending && writer.draft.state === 'completed')) return;
    // The stage operation updates memory immediately and serializes its IDB write.
    void writer.stage({ cases, selected_case_id: selectedCaseId, review_everything: reviewEverything, state: 'in_review',
      active_seconds: clock.current.seconds(), editor })
      .catch(err => setError(err instanceof Error ? err.message : 'Local save failed'));
    window.clearTimeout(timer.current); timer.current = window.setTimeout(() => void flush(), 750);
  }, [writer, flush, editor]);

  const onComplete = useCallback(async (cases: AuditCase[], reviewEverything: boolean, destination?: 'grade') => {
    if (!writer || writer !== live.current || suppressChanges.current || writer.completed) return;
    suppressChanges.current = true; setBusy(true); window.clearTimeout(timer.current);
    try {
      await writer.stage({ cases, selected_case_id: writer.draft.selected_case_id, review_everything: reviewEverything, state: 'completed',
        active_seconds: clock.current.seconds(), editor });
      await writer.flush();
      if (!writer.completed) throw new Error('Completion is still pending. Retry saving before moving on.');
      if (!mounted.current || writer !== live.current) return;
      setCompleted(true);
      if (destination === 'grade') {
        navigate(`/results/${submissionId}`);
        return;
      }
      // A failed queue lookup cannot undo the confirmed save.
      try {
        const listing = await listCaptureQueue('ready');
        const next = listing.items.find(book => book.submission_id !== submissionId);
        if (mounted.current && writer === live.current) navigate(next ? `/audit-queue/${next.submission_id}` : '/audit-queue');
      } catch {
        if (mounted.current && writer === live.current) setError('Review saved. The next comic could not be loaded. You can still see this grade.');
      }
    } catch (err) {
      if (mounted.current) setError(err instanceof Error ? err.message : 'Completion failed');
      throw err;
    } finally {
      if (mounted.current) { setBusy(false); suppressChanges.current = writer.hasPending && writer.draft.state === 'completed'; }
    }
  }, [writer, navigate, editor, submissionId]);

  const capture = useMemo<CaptureAuditAdapter | undefined>(() => initial ? {
    initialCases: initial.cases, selectedCaseId: initial.selected_case_id, reviewEverything: initial.review_everything,
    physicalComicId: submissionId, comicNamedAbove: Boolean(identity), offeredKinds: writer?.guide?.offered, guide: writer?.guide, coverOutlines: writer?.coverOutlines,
    onChange, onComplete, blocked: busy || status === 'conflict' || completed || Boolean(writer?.hasPending && writer.draft.state === 'completed'),
  } : undefined, [initial, onChange, onComplete, busy, status, completed, submissionId, writer, identity]);

  /** Each editor keeps its own working copy, so a switch saves the draft and opens the other one on what was saved. */
  async function switchEditor(next: Editor) {
    window.clearTimeout(timer.current);
    await flush();
    try { window.localStorage.setItem(EDITOR_KEY, next); } catch { /* the choice lasts for this visit only */ }
    setEditor(next); setReload(value => value + 1);
  }

  /** The owner said what comic this is. The full editor shows the name on every view, so it is opened again on
   *  what the server now has; the guided audit shows no name and carries on where it was. */
  async function renamed(next: ComicIdentity) {
    setIdentity(next);
    if (editor !== 'full' || completed || status === 'conflict') return;
    window.clearTimeout(timer.current);
    await flush();
    if (mounted.current) setReload(value => value + 1);
  }

  /** A conflict is resolved one of two ways: keep this browser's draft over the saved version, or take the saved one. */
  async function keepLocal() {
    if (!writer || !window.confirm('Save this browser’s draft over the version saved in your account? Changes saved from another device or tab are replaced.')) return;
    try { setError(undefined); await writer.keepLocalOverServer(); if (mounted.current) setCompleted(writer.completed); }
    catch (err) { if (mounted.current) setError(err instanceof Error ? err.message : 'Could not keep your changes'); }
  }

  async function reloadServer() {
    if (!writer || !window.confirm('Drop this browser’s unsaved changes and open the version saved in your account? Export your draft first if you want a copy.')) return;
    try { await writer.discardLocalAfterExport(); setReload(value => value + 1); }
    catch (err) { setError(err instanceof Error ? err.message : 'Reload failed'); }
  }

  const statusLabel = completed ? 'Review completed · saved to account' : status === 'saved' ? 'Saved to account'
    : status === 'saving' ? 'Saving to account…' : status === 'conflict' ? 'Conflicting changes — local draft retained' : 'Pending sync — keep this browser’s draft';
  return <div>
    <div className="capture-review-bar"><Link to="/audit-queue">Back to Audit Queue</Link>
      <span role="status">{writer ? statusLabel : 'Loading review…'}</span>
      {writer && !completed && status !== 'conflict' && <button className="audit-button" onClick={() => void switchEditor(editor === 'guided' ? 'full' : 'guided')}>
        {editor === 'guided' ? 'Open the full editor' : 'Use the guided audit'}</button>}
      {writer && <button className="audit-button" onClick={() => downloadDraft(writer.draft)}>Export draft</button>}
      {writer && status !== 'saved' && status !== 'saving' && status !== 'conflict' && <button className="audit-button" onClick={() => void flush()}>Retry save</button>}
      {status === 'conflict' && <button className="audit-button" onClick={() => void keepLocal()}>Keep my changes</button>}
      {status === 'conflict' && <button className="audit-button" onClick={() => void reloadServer()}>Use the saved version</button>}
    </div>
    <CapturePhotoProvenance submissionId={submissionId} />
    {identity && <ComicIdentityCard className="comic-identity--audit" submissionId={submissionId} identity={identity}
      onChange={next => void renamed(next)} openWhenUnread={false} />}
    {error && <div className="capture-queue-error capture-review-error" role="alert">{error}{!writer && <button onClick={() => setReload(value => value + 1)}>Retry loading</button>}</div>}
    {completed && writer ? <section className="capture-queue"><h1>Audit completed</h1><h2>{identity?.name ?? writer.draft.cases[0]?.title}</h2>
      <p>All required review checks passed. Your decisions are saved in your account and this comic is no longer waiting for audit.</p>
      {writer.draft.cases.map(c => <details key={c.id} className="capture-completed-view">
        <summary>{c.view.replace(/_/g, ' ')}: {c.proposals.filter(p => p.status === 'accepted').length} accepted findings</summary>
        <img src={initial?.cases.find(view => view.id === c.id)?.imageUrl} alt={`Reviewed ${c.view.replace(/_/g, ' ')}`} />
        {c.proposals.length ? <ul>{c.proposals.map(p => <li key={p.id}>
          {p.family.replace(/_/g, ' ')} · {p.status}{structuralLabel(p, writer.guide) ? ' · ' + structuralLabel(p, writer.guide) : p.severityBand ? ` · severity ${p.severityBand}` : ''}
          {p.status === 'rejected' && p.rejectionReason && <p>Rejection reason: {p.rejectionReason.replace(/_/g, ' ')}</p>}
          {(p.family === 'custom' || p.trainingExcluded) && <p>Custom feedback · excluded from training and automatic grading</p>}
          {p.reviewerNote && <p>{p.reviewerNote}</p>}
        </li>)}</ul> : <p>No proposed findings in this view.</p>}
      </details>)}
      <p className="capture-queue-shortcuts"><Link className="capture-queue-primary" to={`/results/${submissionId}`}>See your grade</Link>
        <Link to="/collection/list">View in your collection</Link></p>
      <p>This book was added to your account collection and inventory.</p>
    </section> : capture && <fieldset disabled={capture.blocked} className="capture-review-editor">
      {editor === 'guided' ? <GuidedAudit capture={capture} guide={writer?.guide} /> : <AuditPage capture={capture} />}</fieldset>}
  </div>;
}
