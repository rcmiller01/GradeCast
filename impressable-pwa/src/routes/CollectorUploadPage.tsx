import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../contexts/AuthContext';
import { checkUploadPhoto, loadUploadDraft, newUploadDraft, readUploadPlan, requiredUploadSlots, saveUploadDraft, selectUploadPhoto, submitUploadDraft, switchUploadDraft, type UploadDraft, type UploadPhoto, type UploadPlan } from '../services/captureUploadService';
import { NextBookNotice } from '../components/NextBookNotice';
import './CollectorUploadPage.css';

const spineGuides: Record<string, string> = {
  front_flat: 'Upright portrait. SPINE on the left.', front_angled: 'Sideways landscape, tilted about 30°. SPINE along the long bottom edge nearest you.',
  back_flat: 'Upright portrait. SPINE on the right.', back_angled: 'Sideways landscape, tilted about 30°. SPINE along the long bottom edge nearest you.',
  centerfold: 'Show the center fold and staples. Open gently without forcing the comic flat.',
};
const label = (slot: string) => slot.replace(/_/g, ' ');
function Preview({ photo }: { photo: UploadPhoto }) {
  const [url, setUrl] = useState('');
  useEffect(() => { const value = URL.createObjectURL(photo.blob); setUrl(value); return () => URL.revokeObjectURL(value); }, [photo.blob]);
  return <a href={url} target="_blank" rel="noreferrer" aria-label={`Inspect original ${photo.name}`}><img src={url} alt={`Selected original ${photo.name}`} />Inspect full-size original</a>;
}
export function CollectorUploadPage() {
  const { user } = useAuth();
  return user ? <CollectorUploadEditor key={user.userId} owner={user.userId} /> : <section className="collector-upload"><h1>Upload a comic</h1><Link to="/auth">Sign in to submit photos to your account</Link></section>;
}
function CollectorUploadEditor({ owner }: { owner: string }) {
  const [draft, setDraft] = useState<UploadDraft>(); const [plan, setPlan] = useState<UploadPlan>();
  const [busy, setBusy] = useState(false); const [error, setError] = useState(''); const [status, setStatus] = useState(''); const [reload, setReload] = useState(0);
  const operation = useRef<AbortController>(); const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    void (async () => {
      const saved = await loadUploadDraft(owner) ?? newUploadDraft(owner);
      const served = await readUploadPlan(saved.planName);
      if (!served.capture_api_enabled || !served.slots.length) throw new Error('This upload plan is unavailable. Try loading it again.');
      if (mounted.current) { setDraft(saved); setPlan(served); setError(''); }
    })().catch(e => { if (mounted.current) setError(e instanceof Error ? e.message : 'Could not load upload settings.'); });
    return () => { mounted.current = false; operation.current?.abort(); };
  }, [owner, reload]);
  async function save(next: UploadDraft) { await saveUploadDraft(next); if (mounted.current) setDraft(next); }
  async function update(next: UploadDraft) {
    setBusy(true); setError(''); setStatus('');
    try { await save(next); } catch { setError('Could not save this selection on this browser. Free local storage and try again.'); }
    finally { if (mounted.current) setBusy(false); }
  }
  async function switchSelection() {
    if (!draft || busy) return;
    setBusy(true); setError(''); setStatus('');
    try {
      const next = await switchUploadDraft(draft);
      if (mounted.current) setDraft(next);
    } catch (e) {
      if (mounted.current) setError(e instanceof Error ? e.message : 'Could not switch drafts.');
    } finally { if (mounted.current) setBusy(false); }
  }
  async function select(files: File[]) {
    if (!draft || !plan || !files.length) return;
    setBusy(true); setError('');
    try {
      if (files.length + draft.photos.length > plan.slots.length) throw new Error(`Choose up to ${plan.slots.length} photos for one comic. Remove an existing photo before replacing it.`);
      const photos: UploadPhoto[] = [];
      for (const file of files) photos.push(await selectUploadPhoto(file));
      const all = [...draft.photos, ...photos];
      if (new Set(all.map(photo => photo.sha256)).size !== all.length) throw new Error('The same photo was selected twice. Choose a different photo for each view.');
      await save({ ...draft, sameComic: false, photos: all }); setStatus('Photos saved on this browser. Assign each view and check the previews.');
    } catch (e) { setError(e instanceof Error ? e.message : 'Photo selection failed.'); }
    finally { if (mounted.current) setBusy(false); }
  }
  async function run(submit: boolean) {
    if (!draft || !plan || busy) return;
    const controller = new AbortController(); operation.current = controller; setBusy(true); setError('');
    try {
      if (submit) {
        await submitUploadDraft(draft, controller.signal, (next, message) => { if (mounted.current) { setDraft(next); setStatus(message); } }, plan);
      } else {
        let next = draft;
        for (const photo of draft.photos) {
          if (controller.signal.aborted) throw new DOMException('Paused', 'AbortError');
          if (mounted.current) setStatus(`Checking ${photo.name}…`);
          const quality = await checkUploadPhoto(photo, controller.signal);
          next = { ...next, photos: next.photos.map(p => p.id === photo.id ? { ...p, quality } : p) }; await save(next);
        }
        if (mounted.current) setStatus('Quality checks complete. Review the results before submitting.');
      }
    } catch (e) { if (mounted.current) setError(controller.signal.aborted ? 'Paused. Your photos and verified uploads are retained; resume when ready.' : e instanceof Error ? e.message : 'Upload failed. Your draft is retained.'); }
    finally { if (mounted.current) setBusy(false); }
  }
  if (!draft || !plan) return <section className="collector-upload"><h1>Upload a comic</h1>{error ? <><p role="alert">{error}</p><button onClick={() => setReload(n => n + 1)}>Load settings again</button></> : <p>Loading your saved selection and view instructions…</p>}</section>;
  const required = requiredUploadSlots(plan);
  const assigned = draft.photos.map(photo => photo.slot);
  const ready = draft.photos.length > 0 && assigned.every(slot => plan.slots.some(s => s.id === slot)) && new Set(assigned).size === assigned.length && required.every(slot => assigned.includes(slot));
  const checked = draft.photos.every(p => p.quality);
  const blocked = draft.photos.some(p => p.quality?.verdict === 'block' && p.quality.enforcement_mode === 'enforced');
  return <section className="collector-upload">
    <header><h1>Upload a comic</h1><p>We provide an estimated grade and defect assessment based on the visible evidence in the photos you supply.</p>
      <aside className="collector-upload-notice" role="note" aria-label="Supported formats"><strong>Standard comics only</strong><p>This version grades single-issue comics. Omnibuses, hardcovers, trade paperbacks and magazines aren't supported yet and may get an unreliable grade.</p></aside>
      <p>Select JPEG originals from your phone, tablet or computer. Existing photos and photos without capture dates are welcome. Older photos describe the condition shown then.</p></header>
    <p><Link to="/audit-queue">Open your account audit queue</Link></p>
    {(draft.parkedId && (!draft.locked || draft.jobId)) || (draft.refused && !draft.locked)
      ? <aside className="collector-upload-notice">
          <p>{draft.parkedId ? 'A second selection is saved on this browser.' : 'No submission was created. Edit these photos or save them for later.'}</p>
          <button disabled={busy} onClick={() => void switchSelection()}>{draft.parkedId ? 'Return to saved draft' : 'Start another draft'}</button>
        </aside> : null}
    {draft.jobId ? <div role="status"><h2>Submitted for assessment</h2><p>Your original photos were verified and your assessment is queued. Grading and your saved human review are separate steps.</p>{draft.submissionId && <p><Link to={`/results/${draft.submissionId}`}>Follow this comic to its result</Link></p>}<p><Link to="/audit-queue">Follow progress in your audit queue</Link></p><button disabled={busy} onClick={() => void update({ ...newUploadDraft(owner), parkedId: draft.parkedId })}>Upload another comic</button></div> : <>
      <section aria-label="View instructions"><h2>Views for this comic</h2><ol>{[...plan.slots].sort((a, b) => a.order - b.order).map(slot => <li key={slot.id}><strong>{slot.guide?.title || label(slot.id)}</strong> · {required.includes(slot.id) ? 'Required' : 'Optional'}<p>{slot.guide?.body} {spineGuides[slot.id]}</p></li>)}</ol></section>
      <p>Keep every edge visible, avoid glare and inspect fine detail at full size. Preview orientation does not change the original file. Capture time is unknown unless available from source evidence; selection and upload times are recorded separately.</p>
      <label className="collector-upload-picker">Choose photos<input type="file" accept="image/jpeg,.jpg,.jpeg" multiple disabled={busy || draft.locked} onChange={event => { const files = Array.from(event.target.files ?? []); event.target.value = ''; void select(files); }} /></label>
      <div className="collector-upload-photos">{draft.photos.map(photo => <article key={photo.id}>
        <Preview photo={photo} /><strong>{photo.name}</strong><span>{(photo.blob.size / 1024 / 1024).toFixed(1)} MB · original retained</span>
        <label>Assign view for {photo.name}<select value={photo.slot} disabled={busy || draft.locked} onChange={event => void update({ ...draft, sameComic: false, photos: draft.photos.map(p => p.id === photo.id ? { ...p, slot: event.target.value, quality: undefined } : p) })}><option value="">Choose a view</option>{plan.slots.map(slot => <option key={slot.id} value={slot.id} disabled={draft.photos.some(p => p.id !== photo.id && p.slot === slot.id)}>{slot.guide?.title || label(slot.id)}</option>)}</select></label>
        {photo.quality && <div><strong>Quality: {photo.quality.verdict}</strong>{photo.quality.issues.filter(i => i.message).map((i, n) => <p key={n}>{i.message}</p>)}{photo.quality.recommendations.map((r, n) => <p key={n}>{r}</p>)}{photo.quality.verdict === 'warn' && <p>Further quality review or acknowledgment may be required in your queue before assessment.</p>}</div>}
        {photo.receipt && <p>Uploaded original verified</p>}
        {!draft.locked && <button disabled={busy} onClick={() => void update({ ...draft, sameComic: false, photos: draft.photos.filter(p => p.id !== photo.id) })}>Remove {photo.name}</button>}
      </article>)}</div>
      <label><input type="checkbox" checked={draft.sameComic} disabled={busy || draft.locked} onChange={event => void update({ ...draft, sameComic: event.target.checked })} /> These photos show the same physical comic. I reviewed their detail and view assignments.</label>
      {!ready && <p>Assign a different photo to every required view before checking quality.</p>}
      {blocked && <p role="alert">Replace the photos with blocking quality problems and check again.</p>}
      <NextBookNotice />
      <div className="collector-upload-actions">{!draft.locked && <button disabled={busy || !ready} onClick={() => void run(false)}>Check photo quality</button>}
        <button disabled={busy || !ready || !draft.sameComic || !checked || blocked} onClick={() => void run(true)}>{draft.locked ? 'Resume submission' : 'Submit for assessment'}</button>
        {busy && operation.current && <button onClick={() => operation.current?.abort()}>Pause</button>}</div>
      {draft.locked && <p>{draft.submissionId ? 'Resume to finish uploading these originals to the existing submission.' : 'Submission status is unconfirmed. Resume to check the saved ID before sending anything else.'}</p>}
      <p>Your unfinished selection is saved on this browser for reopening and retry. Keep your own originals; clearing browser storage removes the local draft. Uploading does not grant training consent or add an inventory copy.</p>
    </>}
    {status && <p role="status">{status}</p>}{error && <p role="alert">{error}</p>}
  </section>;
}
