import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { Clock3, Trash2, WifiOff } from 'lucide-react';
import { toast } from 'sonner';
import { useAuth } from '../contexts/AuthContext';
import { useRecentlyDeleted } from '../hooks/useRecentlyDeleted';
import { CollectionNav } from '../components/CollectionNav';
import { Button, DesignGradeBadge, Modal } from '../components/UI';
import { DELETED_PAGE_SIZE, DELETED_PAGE_SIZE_MAX } from '../storage/collectionDB';
import {
    daysLeft, expiresAt, expiryLabel, formatDeletedDate, isExpiringSoon, RETENTION_DAYS, type DeletedComic,
} from '../utils/recentlyDeleted';
import './RecentlyDeletedPage.css';

type SortKey = 'expires' | 'deleted' | 'title';     // no sort by value: prices are off for the alpha (M2.8)
const SORTS: ReadonlyArray<{ key: SortKey; label: string }> = [
    { key: 'expires', label: 'Expires soonest' },
    { key: 'deleted', label: 'Recently deleted' },
    { key: 'title', label: 'Title' },
];
const DEFAULT_DIR: Record<SortKey, 'asc' | 'desc'> = { expires: 'asc', deleted: 'desc', title: 'asc' };

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function comicName(row: DeletedComic): string {
    return row.issueNumber && !row.title.includes(`#${row.issueNumber}`) ? `${row.title} #${row.issueNumber}` : row.title;
}

function sortRows(rows: DeletedComic[], key: SortKey, dir: 'asc' | 'desc'): DeletedComic[] {
    const sign = dir === 'asc' ? 1 : -1;
    const value = (row: DeletedComic): number | string =>
        key === 'title' ? row.title.toLowerCase() : row.deletedAt;
    return [...rows].sort((a, b) => {
        const x = value(a), y = value(b);
        return (x < y ? -1 : x > y ? 1 : a.id.localeCompare(b.id)) * sign;
    });
}

type Confirm = { kind: 'forever'; ids: string[] } | { kind: 'empty' } | null;

/** A whole number from the address, or null for anything else ("abc", "2.5", "-5"). */
const wholeNumber = (value: string | null): number | null => (value !== null && /^\d+$/.test(value) ? Number(value) : null);

export function RecentlyDeletedPage() {
    const { user } = useAuth();
    const [params, setParams] = useSearchParams();
    const [selected, setSelected] = useState<Set<string>>(new Set());
    const [confirm, setConfirm] = useState<Confirm>(null);
    const [busy, setBusy] = useState(false);
    const cancelRef = useRef<HTMLButtonElement>(null);

    const q = params.get('q') ?? '';
    const sort = (SORTS.some(s => s.key === params.get('sort')) ? params.get('sort') : 'expires') as SortKey;
    const dir = (params.get('dir') === 'asc' || params.get('dir') === 'desc' ? params.get('dir') : DEFAULT_DIR[sort]) as 'asc' | 'desc';
    // The server reads one page at a time (G11): page and size are in the address, as the design says.
    const page = Math.max(1, wholeNumber(params.get('page')) ?? 1);
    const askedSize = wholeNumber(params.get('size'));
    const size = askedSize && askedSize >= 1 ? Math.min(askedSize, DELETED_PAGE_SIZE_MAX) : DELETED_PAGE_SIZE;
    const { rows, total, loading, offline, error, refresh, restore, purge, empty } =
        useRecentlyDeleted(user?.userId, { q, sort, dir, page, size });
    const pages = Math.max(1, Math.ceil(total / size));

    // Defaults stay out of the URL. Typing replaces history; a sort change or a page move pushes it.
    // Anything but a page move goes back to the first page.
    const setQuery = (next: { q?: string; sort?: SortKey; dir?: 'asc' | 'desc'; page?: number }, replace: boolean) => {
        const merged = { q, sort, dir, page: 1, ...next };
        const out = new URLSearchParams();
        if (merged.q) out.set('q', merged.q);
        if (merged.sort !== 'expires') out.set('sort', merged.sort);
        if (merged.dir !== DEFAULT_DIR[merged.sort]) out.set('dir', merged.dir);
        if (merged.page > 1) out.set('page', String(merged.page));
        if (size !== DELETED_PAGE_SIZE) out.set('size', String(size));
        setParams(out, { replace });
        setSelected(new Set());
    };

    // An address that names a page past the end (a bookmark, or the last page just emptied) shows the last page.
    const pastTheEnd = !loading && !offline && rows.length === 0 && total > 0 && page > pages;
    useEffect(() => {
        if (pastTheEnd) setQuery({ page: pages }, true);
        // eslint-disable-next-line react-hooks/exhaustive-deps -- only when the page falls off the end
    }, [pastTheEnd, pages]);

    const visible = useMemo(() => {
        const needle = q.trim().toLowerCase();
        const filtered = needle ? rows.filter(r => comicName(r).toLowerCase().includes(needle)) : rows;
        return sortRows(filtered, sort, dir);
    }, [rows, q, sort, dir]);

    const now = Date.now();
    const nothing = total === 0 && rows.length === 0;
    const picked = visible.filter(r => selected.has(r.id));
    // Server comics need the grading node; browser copies never do.
    const actionable = (row: DeletedComic) => !offline || row.source === 'local';

    useEffect(() => {
        if (confirm) {
            const timer = window.setTimeout(() => cancelRef.current?.focus(), 0);
            return () => window.clearTimeout(timer);
        }
    }, [confirm]);

    const run = async (work: () => Promise<void>) => {
        setBusy(true);
        try { await work(); } catch (err) {
            toast.error(err instanceof Error ? err.message : 'Something went wrong');
        } finally { setBusy(false); setSelected(new Set()); }
    };

    const doRestore = (ids: string[]) => run(async () => {
        const results = await restore(ids);
        const done = ids.filter(id => results[id]?.restored);
        const dupes = done.filter(id => results[id]?.possibleDuplicate).length;
        if (!done.length) throw new Error(`Couldn't restore ${plural(ids.length, 'comic')}`);
        const name = done.length === 1 ? comicName(rows.find(r => r.id === done[0])!) : plural(done.length, 'comic');
        toast.success(`Restored ${name}${dupes ? ` · ${plural(dupes, 'possible duplicate')}` : ''}`);
        if (done.length < ids.length) toast.error(`${plural(ids.length - done.length, 'comic')} could not be restored`);
    });

    const doConfirm = () => {
        const action = confirm;
        setConfirm(null);
        if (!action) return;
        void run(async () => {
            if (action.kind === 'forever') {
                const n = await purge(action.ids);
                toast(n === 1 ? 'Deleted forever' : `${plural(n, 'comic')} deleted forever`);
            } else {
                await empty();
                toast('Recently deleted emptied');
            }
            await refresh();
        });
    };

    const confirmRows = confirm?.kind === 'forever' ? rows.filter(r => confirm.ids.includes(r.id)) : rows;
    // Emptying takes every page; this page's rows are only the first names shown.
    const confirmCount = confirm?.kind === 'empty' ? total : confirmRows.length;
    const confirmTitle = !confirm ? '' : confirm.kind === 'empty' ? 'Empty Recently deleted?'
        : confirmRows.length === 1 ? `Delete ${comicName(confirmRows[0])} forever?` : `Delete ${confirm.ids.length} comics forever?`;
    const confirmLabel = !confirm ? '' : confirm.kind === 'empty' ? 'Empty Recently deleted'
        : confirm.ids.length === 1 ? 'Delete forever' : `Delete ${confirm.ids.length} forever`;

    const allVisibleSelected = visible.length > 0 && visible.every(r => selected.has(r.id));
    const toggleAll = () => setSelected(allVisibleSelected ? new Set() : new Set(visible.filter(actionable).map(r => r.id)));
    const toggle = (id: string) => setSelected(prev => { const n = new Set(prev); if (n.has(id)) n.delete(id); else n.add(id); return n; });

    return (
        <section className="recently-deleted">
            <CollectionNav />
            <header className="recently-deleted__header">
                <div>
                    <h1>Recently deleted</h1>
                    {!(loading && !rows.length) && !(offline && !rows.length) && (
                        <p className="recently-deleted__meta">{plural(total, 'comic')}</p>
                    )}
                </div>
                <Button variant="outline" size="sm" className="recently-deleted__empty-btn"
                    disabled={nothing || busy || offline} onClick={() => setConfirm({ kind: 'empty' })}>
                    Empty Recently deleted…
                </Button>
            </header>

            {offline && (
                <div className="recently-deleted__banner recently-deleted__banner--offline" role="status">
                    <WifiOff aria-hidden="true" />
                    <span>Offline · Restore and Delete forever need the grading node for comics saved there. Reconnect to make changes.</span>
                    <button type="button" onClick={() => void refresh()}>Retry</button>
                </div>
            )}
            {error && !offline && (
                <div className="recently-deleted__banner recently-deleted__banner--error" role="alert">
                    <strong>Couldn&rsquo;t load Recently deleted</strong>
                    <span>{error}</span>
                    <button type="button" onClick={() => void refresh()}>Retry</button>
                </div>
            )}
            {rows.length > 0 && (
                <div className="recently-deleted__banner recently-deleted__banner--info">
                    <Clock3 aria-hidden="true" />
                    <span>Comics you delete stay here for {RETENTION_DAYS} days. After that they&rsquo;re deleted forever, along with their grades and defect photos.</span>
                </div>
            )}

            {rows.length > 0 && (
                <div className="recently-deleted__tools">
                    <input type="search" aria-label="Search deleted comics" placeholder="Search deleted comics" value={q}
                        onChange={e => setQuery({ q: e.target.value }, true)} />
                    <select aria-label="Sort" value={sort}
                        onChange={e => { const key = e.target.value as SortKey; setQuery({ sort: key, dir: DEFAULT_DIR[key] }, false); }}>
                        {SORTS.map(s => <option key={s.key} value={s.key}>{s.label}</option>)}
                    </select>
                </div>
            )}

            {picked.length > 0 && (
                <div className="recently-deleted__batch" role="region" aria-label="Selected comics">
                    <span>{picked.length} selected</span>
                    <Button size="sm" variant="secondary" disabled={busy} onClick={() => void doRestore(picked.map(r => r.id))}>Restore</Button>
                    <Button size="sm" variant="outline" className="recently-deleted__danger" disabled={busy}
                        onClick={() => setConfirm({ kind: 'forever', ids: picked.map(r => r.id) })}>Delete forever…</Button>
                </div>
            )}

            {loading && !rows.length ? (
                <div className="recently-deleted__skeleton" aria-busy="true" aria-label="Loading Recently deleted">
                    {[0, 1, 2, 3, 4].map(i => <div key={i} className="recently-deleted__skeleton-row" />)}
                </div>
            ) : !rows.length && offline ? (
                <div className="recently-deleted__empty">
                    <WifiOff aria-hidden="true" />
                    <h2>Can&rsquo;t reach the grading node</h2>
                    <p>Comics you deleted there will show here once you reconnect. Nothing has been lost.</p>
                </div>
            ) : nothing ? (
                <div className="recently-deleted__empty">
                    <Trash2 aria-hidden="true" />
                    <h2>Nothing in Recently deleted</h2>
                    <p>Comics you delete stay here for {RETENTION_DAYS} days, then they&rsquo;re removed for good.</p>
                    <Link to="/collection/list" className="recently-deleted__back">Back to collection</Link>
                </div>
            ) : !visible.length && pastTheEnd ? (
                <div className="recently-deleted__skeleton" aria-busy="true" aria-label="Loading Recently deleted" />
            ) : !visible.length ? (
                <div className="recently-deleted__empty">
                    <h2>No deleted comics match &ldquo;{q}&rdquo;</h2>
                    <button type="button" className="recently-deleted__back" onClick={() => setQuery({ q: '' }, true)}>Clear search</button>
                </div>
            ) : (
                <div className="recently-deleted__table-wrap">
                    <table className="recently-deleted__table">
                        <thead>
                            <tr>
                                <th className="recently-deleted__check"><input type="checkbox" aria-label="Select all" checked={allVisibleSelected} onChange={toggleAll} /></th>
                                <th>Comic</th><th>Grade</th><th>Deleted</th><th aria-sort={sort === 'expires' ? (dir === 'asc' ? 'ascending' : 'descending') : 'none'}>Expires</th><th><span className="sr-only">Actions</span></th>
                            </tr>
                        </thead>
                        <tbody>
                            {visible.map(row => {
                                const left = daysLeft(row.deletedAt, now);
                                const ok = actionable(row);
                                return (
                                    <tr key={row.id} className={selected.has(row.id) ? 'is-selected' : undefined}>
                                        <td className="recently-deleted__check">
                                            <input type="checkbox" aria-label={`Select ${comicName(row)}`} disabled={!ok}
                                                checked={selected.has(row.id)} onChange={() => toggle(row.id)} />
                                        </td>
                                        <td>
                                            <div className="recently-deleted__title">{comicName(row)}</div>
                                            <div className="recently-deleted__sub">{[row.publisher, row.year].filter(Boolean).join(' · ') || '—'}</div>
                                        </td>
                                        <td><DesignGradeBadge grade={row.grade} source="human" size="small" /></td>
                                        <td className="muted">{formatDeletedDate(row.deletedAt)}</td>
                                        <td className={isExpiringSoon(left) ? 'soon' : 'muted'}
                                            title={`Removed for good after ${new Date(expiresAt(row.deletedAt)).toLocaleDateString()}`}>
                                            {isExpiringSoon(left) && <Clock3 aria-hidden="true" />}{expiryLabel(left)}
                                        </td>
                                        <td className="recently-deleted__actions">
                                            <Button size="sm" variant="secondary" disabled={!ok || busy} onClick={() => void doRestore([row.id])}>Restore</Button>
                                            <button type="button" className="recently-deleted__forever" disabled={!ok || busy}
                                                onClick={() => setConfirm({ kind: 'forever', ids: [row.id] })}>Delete forever</button>
                                        </td>
                                    </tr>
                                );
                            })}
                        </tbody>
                    </table>
                    {pages > 1 && (
                        <nav className="recently-deleted__pages" aria-label="Pages">
                            <button type="button" aria-label="Previous page" disabled={page <= 1 || busy} onClick={() => setQuery({ page: page - 1 }, false)}>Previous</button>
                            <span>Page {Math.min(page, pages)} of {pages}</span>
                            <button type="button" aria-label="Next page" disabled={page >= pages || busy} onClick={() => setQuery({ page: page + 1 }, false)}>Next</button>
                        </nav>
                    )}
                </div>
            )}

            <Modal isOpen={confirm !== null} onClose={() => setConfirm(null)} title={confirmTitle} size="sm"
                footer={<>
                    <button ref={cancelRef} type="button" className="recently-deleted__cancel" onClick={() => setConfirm(null)}>Cancel</button>
                    <Button variant="danger" onClick={doConfirm}>{confirmLabel}</Button>
                </>}>
                {confirm?.kind === 'empty' ? (
                    <p>{total === 1 ? 'The comic' : `All ${total} comics`} will be deleted forever. This can&rsquo;t be undone.</p>
                ) : (
                    <p>This can&rsquo;t be undone. Their grades and defect photos will be erased.</p>
                )}
                <ul className="recently-deleted__confirm-list">
                    {confirmRows.slice(0, 5).map(r => <li key={r.id}>{comicName(r)}</li>)}
                    {confirmCount > Math.min(confirmRows.length, 5) && <li>+ {confirmCount - Math.min(confirmRows.length, 5)} more</li>}
                </ul>
            </Modal>
        </section>
    );
}

export default RecentlyDeletedPage;
