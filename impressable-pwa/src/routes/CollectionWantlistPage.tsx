// The wantlist (alpha plan M2.5, decision D10): comics an account is looking for, saved on the server.
//
// A comic is added from a search of the Grand Comics Database or typed by hand, moved into the
// collection with "I have it now", and removed like any comic (ten seconds to undo, then 30 days in
// Recently deleted). No price and no target price: prices are off for the alpha.
import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { toast } from 'sonner';
import { useAuth } from '../contexts/AuthContext';
import type { WantedComic } from '../api/collectionApi';
import { CollectionNav } from '../components/CollectionNav';
import { SlabCard, EmptyState } from '../components/UI';
import { announceRecentlyDeletedChange } from '../hooks/useRecentlyDeleted';
import { searchCatalogue } from '../services/comicIdentityService';
import { deleteCollectionItem, restoreComics } from '../storage/collectionDB';
import type { CatalogIssue } from '../storage/collectionWorkflowDB';
import { addWanted, gotWanted, listWanted, moveBrowserWantlistToAccount } from '../storage/wantlist';
import { wantedFromCatalog } from '../utils/wantedComic';
import type { CollectionItem } from '../types/collection';
import '../styles/screen-restyle.css';

type Loaded = { status: 'loading' } | { status: 'failed' } | { status: 'ready'; rows: CollectionItem[]; fresh: boolean };

const plural = (count: number) => `${count} ${count === 1 ? 'comic' : 'comics'}`;
const addedOn = (ms: number) => new Intl.DateTimeFormat('en-US', { year: 'numeric', month: 'short', day: 'numeric' }).format(new Date(ms));

export function CollectionWantlistPage() {
  const { user } = useAuth();
  const owner = user?.userId;
  const navigate = useNavigate();
  const [loaded, setLoaded] = useState<Loaded>({ status: 'loading' });
  const [moved, setMoved] = useState<{ moved: number; left: number }>({ moved: 0, left: 0 });
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<CatalogIssue[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState('');
  const [note, setNote] = useState('');
  const [byHand, setByHand] = useState(false);
  const [handTitle, setHandTitle] = useState('');
  const [handIssue, setHandIssue] = useState('');
  const generation = useRef(0);
  const visit = useRef(0);

  const load = useCallback(async (account: string, carryOver: boolean) => {
    const mine = ++visit.current;
    setLoaded(previous => (previous.status === 'ready' ? previous : { status: 'loading' }));
    if (carryOver) {
      // A wantlist kept in this browser by the earlier version goes to the account first, so the list
      // read next already holds it. A failure here only means it is tried again on the next visit.
      const outcome = await moveBrowserWantlistToAccount(account).catch(() => ({ moved: 0, left: 0 }));
      if (mine !== visit.current) return;
      setMoved(outcome);
    }
    try {
      const list = await listWanted(account);
      if (mine === visit.current) setLoaded({ status: 'ready', rows: list.rows, fresh: list.fresh });
    } catch {
      if (mine === visit.current) setLoaded({ status: 'failed' });
    }
  }, []);

  useEffect(() => {
    generation.current++;
    setLoaded({ status: 'loading' }); setMoved({ moved: 0, left: 0 });
    setResults(null); setQuery(''); setError(''); setNote(''); setBusy(false); setByHand(false);
    if (owner) void load(owner, true);
    return () => { visit.current++; generation.current++; };
  }, [owner, load]);

  const rows = loaded.status === 'ready' ? loaded.rows : [];
  const setRows = (change: (rows: CollectionItem[]) => CollectionItem[]) =>
    setLoaded(previous => (previous.status === 'ready' ? { ...previous, rows: change(previous.rows) } : previous));

  async function search() {
    if (!owner || query.trim().length < 2) return;
    const turn = ++generation.current; setBusy(true); setError(''); setNote(''); setResults(null);
    try {
      const found = await searchCatalogue(query);
      if (turn === generation.current) setResults(found);
    } catch (err) {
      if (turn === generation.current) {
        setError(`${err instanceof Error ? err.message : 'The catalogue search is unavailable.'} You can still add a comic by hand.`);
      }
    } finally { if (turn === generation.current) setBusy(false); }
  }

  async function add(comic: WantedComic): Promise<boolean> {
    if (!owner) return false;
    setWorking(true); setError(''); setNote('');
    try {
      const result = await addWanted(owner, comic);
      setRows(current => (current.some(row => row.id === result.item.id) ? current : [result.item, ...current]));
      if (!result.created) setNote(`${result.item.issue} is already on your wantlist.`);
      return true;
    } catch {
      setError('This comic could not be added to your wantlist. Check your connection and try again.');
      return false;
    } finally { setWorking(false); }
  }

  const addFound = (issue: CatalogIssue) => void add(wantedFromCatalog(issue));

  const addTyped = async () => {
    const title = handTitle.trim();
    if (!title) return;
    const comic: WantedComic = { title };
    if (handIssue.trim()) comic.issueNumber = handIssue.trim();
    if (await add(comic)) { setHandTitle(''); setHandIssue(''); }
  };

  const have = async (item: CollectionItem) => {
    if (!owner) return;
    setWorking(true);
    try {
      const result = await gotWanted(item.id, owner);
      setRows(current => current.filter(row => row.id !== item.id));
      if (result.saved) {
        toast.success(`${item.issue} is in your collection now`, {
          action: { label: 'Open it', onClick: () => navigate(`/collection/${encodeURIComponent(item.id)}`) },
        });
      } else {
        toast.error(`Not saved. ${result.error ?? ''} ${item.issue} is in your collection, marked as not saved; retry it there.`.replace(/\s+/g, ' '));
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : `${item.issue} could not be moved.`);
    } finally { setWorking(false); }
  };

  // Removing is immediate and recoverable: ten seconds to Undo here, then 30 days in Recently deleted.
  const remove = async (item: CollectionItem) => {
    if (!owner) return;
    setWorking(true);
    try {
      await deleteCollectionItem(item.id, owner);
      setRows(current => current.filter(row => row.id !== item.id));
      announceRecentlyDeletedChange();
      toast(`${item.issue} removed from your wantlist`, {
        duration: 10_000,
        action: {
          label: 'Undo',
          onClick: () => {
            void restoreComics([item.id], owner)
              .then(() => { announceRecentlyDeletedChange(); return load(owner, false); })
              .catch(() => toast.error(`Couldn't put ${item.issue} back. Find it in Recently deleted.`));
          },
        },
      });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : `${item.issue} could not be removed.`);
    } finally { setWorking(false); }
  };

  return <section className="workflow-page"><CollectionNav /><h1>Wantlist</h1>
    <p>Comics you are looking for. They are saved to your account, not to this browser.</p>
    {!user ? <Link to="/auth">Sign in to use your wantlist</Link> : <>
      {moved.moved > 0 && <p className="workflow-note">{plural(moved.moved)} from this browser&apos;s wantlist {moved.moved === 1 ? 'was' : 'were'} moved to your account.</p>}
      {moved.left > 0 && <p className="workflow-note">{moved.left} {moved.left === 1 ? 'is' : 'are'} still only in this browser. They will be moved the next time this page opens with the server reachable.</p>}

      <form className="workflow-search" onSubmit={e => { e.preventDefault(); void search(); }}><label>Search GCD
        <input value={query} maxLength={200} onChange={e => { generation.current++; setBusy(false); setResults(null); setQuery(e.target.value); }} placeholder="Amazing Spider-Man #300" /></label>
        <button disabled={busy || query.trim().length < 2} type="submit">{busy ? 'Searching GCD…' : 'Search GCD'}</button></form>
      <p className="workflow-note">Search the Grand Comics Database by text, then choose the exact issue and edition.{' '}
        {!byHand && <button type="button" className="wantlist-link" onClick={() => { setByHand(true); setResults(null); }}>Add one by hand</button>}</p>
      {byHand && <form className="workflow-search" onSubmit={e => { e.preventDefault(); void addTyped(); }}>
        <label>Title<input value={handTitle} maxLength={300} onChange={e => setHandTitle(e.target.value)} placeholder="Detective Comics" /></label>
        <label>Issue<input value={handIssue} maxLength={30} onChange={e => setHandIssue(e.target.value)} placeholder="27" /></label>
        <button type="submit" disabled={working || !handTitle.trim()}>Add to wantlist</button>
      </form>}
      {error && <p role="alert">{error}</p>}
      {note && <p role="status">{note}</p>}

      {results && <section><h2>GCD results</h2>{results.length === 0 && <p>No issues found. Try a series title, optionally followed by #issue.</p>}
        <ul className="workflow-list">{results.map(issue => {
          const on = rows.some(row => row.gcdIssueId === issue.gcd_id);
          return <li key={issue.gcd_id}><div><strong>{issue.title} #{issue.issue_number}</strong>
            <p>{issue.publisher} · {issue.publication_date || (issue.year ? `Series began ${issue.year}` : 'Date unknown')} {issue.variant && `· ${issue.variant}`}</p><small>GCD #{issue.gcd_id}</small></div>
            <button disabled={on || working} onClick={() => addFound(issue)}>{on ? 'On wantlist' : 'Add to wantlist'}</button></li>;
        })}</ul></section>}

      {loaded.status === 'loading' && <p role="status">Loading your wantlist…</p>}
      {loaded.status === 'failed' && <div role="alert"><p>Your wantlist could not be loaded. Check your connection.</p>
        <button type="button" onClick={() => void load(user.userId, false)}>Try again</button></div>}
      {loaded.status === 'ready' && <>
        <h2>Wanted comics · {rows.length}</h2>
        {!loaded.fresh && <p role="status" className="workflow-note">The server could not be reached. This is the last copy this browser saw; it may be out of date.</p>}
        {rows.length === 0 && <EmptyState variant="wantlist" title="No wanted comics yet. Search above, or add one by hand, to start your list." />}
        {rows.length > 0 && <ul className="wantlist-grid" aria-label="Wanted comics">
          {rows.map(row => <li className="wantlist-item" key={row.id} aria-label={row.issue}>
            <SlabCard
              title={row.title || row.issue}
              issue={row.issueNumber ? `#${row.issueNumber}` : undefined}
              state="raw"
              notes={[row.publisher, row.year, row.variant].filter(Boolean).join(' · ')}
              date={`Added ${addedOn(row.dateAdded)}`}
            />
            {row.notes && <p className="wantlist-item__note">{row.notes}</p>}
            <div className="wantlist-item__actions">
              <button type="button" disabled={working} onClick={() => void have(row)}>I have it now</button>
              <button type="button" className="wantlist-item__remove" disabled={working} onClick={() => void remove(row)}>Remove</button>
            </div>
          </li>)}
        </ul>}
      </>}
    </>}
  </section>;
}
