// The owner's list of what testers reported (alpha plan M2.11). Each report comes with the comic, its
// grading job and the account, which is what is needed to find the job. "Mark read" takes a report off
// this list and out of the watch's count; it is not deleted.
//
// The routes are operator-only (GET /admin/problem-reports), so this is drawn only with the dealer
// switch on. A tester's words are shown as text.
import { useEffect, useState } from 'react';
import { authFetchJson } from '../../api/apiClient';

interface Report {
  id: string; reference: string; created_at: string; emailed: boolean;
  category_label: string; message: string;
  account_email: string | null; user_id: string;
  submission_id: string; job_id: string | null; job_state: string | null; failure_code: string | null;
  page_state: string | null; comic: string | null;
}
interface Listing { unread: number; reports: Report[] }

export function ProblemReportsPanel() {
  const [listing, setListing] = useState<Listing>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  useEffect(() => {
    let current = true;
    void authFetchJson<Listing>('/admin/problem-reports', { cache: 'no-store' })
      .then(answer => { if (current) setListing(answer); })
      .catch(() => { if (current) setError('The reports could not be loaded. Reload Settings to try again.'); });
    return () => { current = false; };
  }, []);

  async function markRead(report: Report) {
    setBusy(report.id); setError('');
    try {
      await authFetchJson(`/admin/problem-reports/${encodeURIComponent(report.id)}/read`, { method: 'POST', cache: 'no-store' });
      setListing(now => now && { unread: Math.max(0, now.unread - 1), reports: now.reports.filter(item => item.id !== report.id) });
    } catch {
      setError(`${report.reference} could not be marked read. Try again.`);
    } finally { setBusy(''); }
  }

  return <>
    <p>What testers sent with &ldquo;Report a problem&rdquo;, newest first.</p>
    {error && <p role="alert">{error}</p>}
    {!listing && !error && <p>Loading…</p>}
    {listing && <p><strong>{listing.unread} unread</strong></p>}
    {listing && listing.reports.length === 0 && <p>No unread reports.</p>}
    {listing?.reports.map(report => <article key={report.id} className="problem-report-row" aria-label={report.reference}>
      <h3>{report.reference} · {report.category_label}</h3>
      <p>{new Date(report.created_at).toLocaleString()} · {report.account_email ?? 'address not found'}{report.emailed && ' · emailed to the support address'}</p>
      <p className="problem-report-words">{report.message}</p>
      <dl>
        <dt>Comic</dt><dd>{report.comic ?? 'not named'}</dd>
        <dt>Job</dt><dd>{report.job_id ? <code>{report.job_id}</code> : 'no job yet'}{report.job_state && ` · ${report.job_state}`}{report.failure_code && ` (${report.failure_code})`}</dd>
        <dt>Submission</dt><dd><code>{report.submission_id}</code></dd>
        <dt>Account</dt><dd><code>{report.user_id}</code></dd>
        {report.page_state && <><dt>Their page showed</dt><dd>{report.page_state}</dd></>}
      </dl>
      <button type="button" className="settings-button" disabled={busy === report.id} onClick={() => void markRead(report)}>Mark read</button>
    </article>)}
  </>;
}
