// What comic it is, and fixing it in one step (alpha plan M2.7).
//
// The worker reads the title and issue from the cover. This card says what it read, or that it could
// not, or that the owner has set it. "Fix it" looks the read name up in the catalogue, and picking a
// match saves it in one press; a name can also be typed. The server keeps the correction beside the
// reading and uses it everywhere the comic is named, the collection entry included.
import { useRef, useState } from 'react';
import { correctIdentity, searchCatalogue, type ComicIdentity, type IdentityCorrection } from '../services/comicIdentityService';
import type { CatalogIssue } from '../storage/collectionWorkflowDB';
import { wantedFromCatalog } from '../utils/wantedComic';
import './ComicIdentityCard.css';

interface Props {
  submissionId: string;
  identity: ComicIdentity;
  /** Called with what the server saved, so the page can show the new name at once. */
  onChange: (identity: ComicIdentity) => void;
  /** Open the way to name a comic the cover could not be read from, without being asked. On by default. */
  openWhenUnread?: boolean;
  /** An extra class for where the card sits. */
  className?: string;
}

const details = (identity: ComicIdentity) => [identity.publisher, identity.year].filter(Boolean).join(' · ');
const said = (read: NonNullable<ComicIdentity['read']>) => [read.title, read.issue_number ? `#${read.issue_number}` : ''].filter(Boolean).join(' ');

export function ComicIdentityCard({ submissionId, identity, onChange, openWhenUnread = true, className }: Props) {
  const unread = identity.source === 'none';
  const [fixing, setFixing] = useState(unread && openWhenUnread);   // a comic with no name asks for one at once
  const [query, setQuery] = useState(unread ? '' : identity.name);
  const [results, setResults] = useState<CatalogIssue[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState('');
  const [saved, setSaved] = useState(false);
  const [title, setTitle] = useState(identity.title ?? '');
  const [issue, setIssue] = useState(identity.issue_number ?? '');
  const turn = useRef(0);

  async function search(text: string) {
    if (text.trim().length < 2) return;
    const mine = ++turn.current;
    setSearching(true); setProblem(''); setResults(null);
    try {
      const found = await searchCatalogue(text);
      if (mine === turn.current) setResults(found);
    } catch {
      if (mine === turn.current) setProblem('The catalogue could not be searched just now. You can still type the title and issue below.');
    } finally {
      if (mine === turn.current) setSearching(false);
    }
  }

  function startFixing() {
    setFixing(true); setSaved(false); setProblem('');
    setQuery(identity.name); setTitle(identity.title ?? ''); setIssue(identity.issue_number ?? '');
    void search(identity.name);                           // the read name, looked up, so the right one is one press away
  }

  async function save(correction: IdentityCorrection) {
    setSaving(true); setProblem('');
    try {
      const next = await correctIdentity(submissionId, correction);
      turn.current++;
      setFixing(false); setResults(null); setSaved(true);
      onChange(next);
    } catch {
      setProblem('The name could not be saved. Check your connection and try again.');
    } finally {
      setSaving(false);
    }
  }

  const pick = (found: CatalogIssue) => {
    const comic = wantedFromCatalog(found);               // the year the issue came out, not the series' first year
    const correction: IdentityCorrection = { title: comic.title };
    if (comic.issueNumber) correction.issue_number = comic.issueNumber;
    if (comic.publisher) correction.publisher = comic.publisher;
    if (comic.year !== undefined) correction.year = comic.year;
    if (comic.gcdIssueId !== undefined) correction.gcd_issue_id = comic.gcdIssueId;
    void save(correction);
  };

  const saveTyped = () => {
    const correction: IdentityCorrection = { title: title.trim() };
    if (issue.trim()) correction.issue_number = issue.trim();
    void save(correction);
  };

  return <section className={className ? `comic-identity ${className}` : 'comic-identity'} aria-label="This comic">
    <div className="comic-identity__now">
      {unread ? <p>The title could not be read from the cover. Say what comic this is, so it is named correctly in your collection.</p> : <>
        <p className="comic-identity__name"><strong>{identity.name}</strong>{details(identity) && <span> · {details(identity)}</span>}</p>
        <p className="comic-identity__source">{identity.source === 'you'
          ? <>You set this.{identity.read && said(identity.read) ? ` The cover was read as ${said(identity.read)}.` : ''}</>
          : 'Read from the cover.'}</p>
      </>}
      {!fixing && !unread && <button type="button" className="comic-identity__link" onClick={startFixing}>
        {identity.source === 'you' ? 'Change it' : 'Not the right comic? Fix it'}</button>}
      {!fixing && unread && <button type="button" className="comic-identity__link" onClick={() => setFixing(true)}>Say what comic this is</button>}
      {saved && !fixing && <p role="status" className="comic-identity__saved">Saved. This name is used in your audit, your result and your collection.</p>}
    </div>

    {fixing && <div className="comic-identity__fix" role="group" aria-label="What comic is this?">
      <form className="comic-identity__row" onSubmit={event => { event.preventDefault(); void search(query); }}>
        <label htmlFor="comic-identity-search">Search the catalogue</label>
        <input id="comic-identity-search" value={query} maxLength={200} placeholder="Title #issue"
          onChange={event => setQuery(event.target.value)} />
        <button type="submit" disabled={searching || query.trim().length < 2}>{searching ? 'Searching…' : 'Search'}</button>
      </form>
      {problem && <p role="alert">{problem}</p>}
      {results && results.length === 0 && <p>No matches in the catalogue. Try the series title, with #issue after it, or type it below.</p>}
      {results && results.length > 0 && <ul className="comic-identity__matches">{results.map(found => <li key={found.gcd_id}>
        <div><strong>{found.title} #{found.issue_number}</strong>
          <span>{[found.publisher, found.publication_date, found.variant].filter(Boolean).join(' · ')}</span></div>
        <button type="button" disabled={saving} onClick={() => pick(found)}>This is it</button>
      </li>)}</ul>}

      <form className="comic-identity__row" onSubmit={event => { event.preventDefault(); if (title.trim()) saveTyped(); }}>
        <p className="comic-identity__or">Or type it:</p>
        <label htmlFor="comic-identity-title">Title</label>
        <input id="comic-identity-title" value={title} maxLength={300} onChange={event => setTitle(event.target.value)} />
        <label htmlFor="comic-identity-issue">Issue</label>
        <input id="comic-identity-issue" className="comic-identity__issue" value={issue} maxLength={30} onChange={event => setIssue(event.target.value)} />
        <button type="submit" disabled={saving || !title.trim()}>Save this name</button>
        <button type="button" className="comic-identity__link" disabled={saving} onClick={() => { turn.current++; setFixing(false); setProblem(''); }}>Cancel</button>
      </form>
    </div>}
  </section>;
}
