// "Report a problem" on a comic's result (alpha plan M2.11). The tester says what kind of problem it
// is and what happened. The page sends that with the comic; the server adds the comic's grading job
// and what had become of it, so the report carries enough to find the job and the tester copies
// nothing. The answer is a reference to quote and, when the server has one, the support address.
//
// Each report has its own id, made when the form opens. A send that is tried again after a refusal or
// a lost answer carries the same id, so the server keeps one report, not two.
import { useRef, useState } from 'react';
import { authFetchJson } from '../api/apiClient';
import { useAccountCapabilities } from '../hooks/useAccountCapabilities';
import type { ResultState } from '../services/captureResultService';
import './ProblemReport.css';

// The server has the same six kinds (app/services/problem_reports.py).
const KINDS: [string, string][] = [
  ['grade', 'The grade looks wrong'],
  ['defects', 'A defect was missed, or one was found that is not there'],
  ['comic', 'It is the wrong comic, or the name is wrong'],
  ['stuck', 'It is stuck, or it did not finish'],
  ['cost', 'The cost on my own model key'],
  ['other', 'Something else'],
];
const NOT_FINISHED: ResultState[] = ['failed', 'processing', 'uploading'];
const MAX_WORDS = 2000;
const newId = () => globalThis.crypto?.randomUUID?.() ?? `r${Date.now().toString(36)}${Math.random().toString(36).slice(2, 12)}`;
const mailto = (address: string, subject: string) => `mailto:${address}?subject=${encodeURIComponent(subject)}`;

interface Receipt { reference: string; received_at: string; support_email: string | null }

export function ProblemReport({ submissionId, state }: { submissionId: string; state: ResultState }) {
  const { supportEmail } = useAccountCapabilities();
  const [open, setOpen] = useState(false);
  const [kind, setKind] = useState('other');
  const [words, setWords] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [receipt, setReceipt] = useState<Receipt>();
  const reportId = useRef('');

  function start() {
    reportId.current = newId();
    setKind(NOT_FINISHED.includes(state) ? 'stuck' : 'other');
    setWords(''); setError(''); setReceipt(undefined); setOpen(true);
  }
  async function send() {
    const message = words.trim();
    if (!message || busy) return;
    setBusy(true); setError('');
    try {
      const answer = await authFetchJson<Receipt>(`/capture-submissions/${encodeURIComponent(submissionId)}/problem-report`, {
        method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ category: kind, message, client_report_id: reportId.current, page_state: state }),
      });
      setReceipt(answer); setOpen(false);
    } catch (err) {
      // A refusal the server worded (too long, too many today) is shown as said.
      const refused = err instanceof Error && typeof (err as { status?: unknown }).status === 'number' && err.message;
      setError(refused || 'Your report could not be sent. Check your connection and try again. What you wrote is still here.');
    } finally { setBusy(false); }
  }

  if (receipt) return <div className="problem-report"><div className="problem-report-sent" role="status">
    <p><strong>Your report was sent.</strong> Reference {receipt.reference}.</p>
    {receipt.support_email && <p>To add anything, write to <a href={mailto(receipt.support_email, `GradeCast problem report ${receipt.reference}`)}>{receipt.support_email}</a> and quote {receipt.reference}.</p>}
    <div className="problem-report-actions"><button type="button" onClick={start}>Report another problem</button></div>
  </div></div>;

  if (!open) return <div className="problem-report"><button type="button" className="problem-report-open" onClick={start}>Report a problem</button></div>;

  return <div className="problem-report"><section className="problem-report-form" aria-label="Report a problem">
    <h2>Report a problem</h2>
    <p className="problem-report-note">Your report is sent with this comic and its grading job, so the person who runs GradeCast can find it. You do not need to say which comic it is.</p>
    <label>What kind of problem?
      <select value={kind} disabled={busy} onChange={event => setKind(event.target.value)}>
        {KINDS.map(([value, name]) => <option key={value} value={value}>{name}</option>)}
      </select></label>
    <label>What happened?
      <textarea value={words} maxLength={MAX_WORDS} disabled={busy} onChange={event => setWords(event.target.value)}
        placeholder="What you expected, and what you saw instead." /></label>
    {error && <p role="alert">{error}</p>}
    <div className="problem-report-actions">
      <button type="button" disabled={busy || !words.trim()} onClick={() => void send()}>Send report</button>
      <button type="button" disabled={busy} onClick={() => setOpen(false)}>Cancel</button>
    </div>
    {supportEmail && <p className="problem-report-note">Or write to <a href={mailto(supportEmail, `GradeCast problem with comic ${submissionId}`)}>{supportEmail}</a>.</p>}
  </section></div>;
}
