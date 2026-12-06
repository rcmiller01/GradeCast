import { useEffect, useState } from 'react';
import { beginRetakePlan, captureSlotLabel, readRetakePlan, relaunchCurrentPhotos, type RetakePlan } from '../services/captureRetakeService';

export function CaptureRetakePanel({ submissionId, jobId, onRelaunched }: {
  submissionId: string; jobId: string; onRelaunched: () => void;
}) {
  const [plan, setPlan] = useState<RetakePlan | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [warningSlots, setWarningSlots] = useState<string[]>([]);
  const [acceptedWarnings, setAcceptedWarnings] = useState(false);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let active = true;
    setPlan(null); setError(null); setWarningSlots([]); setAcceptedWarnings(false);
    void readRetakePlan(submissionId, jobId).then(value => { if (active) setPlan(value); })
      .catch(cause => { if (active) setError(cause instanceof Error ? cause.message : 'Could not check this set.'); });
    return () => { active = false; };
  }, [submissionId, jobId, refresh]);

  async function startRetakes() {
    if (!plan || busy) return;
    setBusy(true); setError(null);
    try { setPlan(await beginRetakePlan(plan, warningSlots)); }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Retake request was not confirmed. Check this set again before continuing.'); }
    finally { setBusy(false); }
  }

  async function relaunch() {
    if (!plan || busy) return;
    setBusy(true); setError(null);
    try { await relaunchCurrentPhotos(plan, acceptedWarnings); onRelaunched(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Relaunch was not confirmed. Refresh to check the saved job.'); }
    finally { setBusy(false); }
  }

  if (!plan) return <div aria-live="polite">{error ? <><p role="alert">{error}</p><button onClick={() => setRefresh(value => value + 1)}>Check again</button></> : <p>Checking the saved photos against the current quality rules…</p>}</div>;

  const selected = [...plan.required_block_slots, ...warningSlots];
  const kept = plan.slot_plan.slots.map(slot => slot.id).filter(slot => !selected.includes(slot));
  const active = plan.status === 'started';
  return <div aria-label="Targeted photo recovery">
    {error && <p role="alert">{error}</p>}
    {active ? <>
      <h3>Ready to retake on your phone</h3>
      <p>Open Scan, then Requested retakes in the Android app. Choose this set to resume with its framing guides.</p>
      <a href={`comicgrader://retake?submission_id=${encodeURIComponent(plan.submission_id)}&job_id=${encodeURIComponent(plan.source_job_id)}&plan_id=${encodeURIComponent(plan.plan_id)}`}>Open this set in the Android app</a>
      <p><strong>Retake:</strong> {plan.selected_slots.map(captureSlotLabel).join(', ')}</p>
      <p><strong>Keep:</strong> {plan.kept_slots.map(captureSlotLabel).join(', ') || 'No other views'}</p>
      <p>Your earlier photos remain saved. Processing starts after you finish and submit the replacements.</p>
    </> : plan.status === 'completed' ? <p>This recovery has already been submitted. Refresh the queue to see its progress.</p> : <>
      <h3>{plan.issues.length ? 'Views to review' : 'These photos now pass the quality checks'}</h3>
      <ul>{plan.issues.map(issue => <li key={issue.slot}>
        <strong>{captureSlotLabel(issue.slot)}</strong> — {issue.reasons.join(', ')}.
        {issue.verdict === 'block' ? ' Retake required.' : <label> <input type="checkbox" disabled={busy}
          checked={warningSlots.includes(issue.slot)} onChange={event => setWarningSlots(slots => event.target.checked ? [...slots, issue.slot] : slots.filter(slot => slot !== issue.slot))} /> Retake this view instead of keeping it</label>}
      </li>)}</ul>
      {selected.length > 0 && <>
        <p><strong>Retake:</strong> {selected.map(captureSlotLabel).join(', ')}</p>
        <p><strong>Keep:</strong> {kept.map(captureSlotLabel).join(', ') || 'No other views'}</p>
        <button disabled={busy} onClick={() => void startRetakes()}>{busy ? 'Saving request…' : 'Retake these views on phone'}</button>
      </>}
      {!plan.required_block_slots.length && !warningSlots.length && <>
        {plan.warning_slots.length > 0 && <label><input type="checkbox" disabled={busy} checked={acceptedWarnings}
          onChange={event => setAcceptedWarnings(event.target.checked)} /> I reviewed these warnings and want to use the saved photos.</label>}
        <button disabled={busy || (plan.warning_slots.length > 0 && !acceptedWarnings)} onClick={() => void relaunch()}>
          {busy ? 'Submitting…' : 'Relaunch set with saved photos'}
        </button>
      </>}
    </>}
  </div>;
}
