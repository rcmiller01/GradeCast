// A comic's own page (alpha plan M2.4, gap G13).
//
// What the comic is, its grade and where the grade came from, and the owner's own entries: what they
// paid, where they keep it and their notes. Those three are saved on the server; a change that does not
// get there is kept on this device and shown as not saved (G6). The grade is not typed here: it comes
// from an audit or a slab. No estimated value is shown: prices are off for the alpha, except PriceCharting's
// for the accounts the node lists (MarketValueCard).
import { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { toast } from 'sonner';
import { MarketValueCard } from '../components/MarketValueCard';
import { useAuth } from '../contexts/AuthContext';
import { useFrontCover } from '../hooks/useFrontCover';
import { announceRecentlyDeletedChange } from '../hooks/useRecentlyDeleted';
import {
    deleteCollectionItem, discardCollectionEdit, loadCollectionItem, restoreComics, retryCollectionEdit, saveCollectionEdit,
    type CollectionEdit,
} from '../storage/collectionDB';
import type { CollectionItem } from '../types/collection';
import './CollectionDetailPage.css';

type Loaded = { status: 'loading' } | { status: 'missing' } | { status: 'failed'; message: string } | { status: 'ready'; item: CollectionItem };

const GRADE_SOURCES: Record<string, string> = {
    ai_premium: 'From your audit',
    certified: 'From the slab label',
    manual: 'Entered by hand',
    ai_full: 'From a quick scan',
    ai_fuzzy: 'From a quick scan',
};
const priceText = (item: CollectionItem) => (item.purchasePrice === undefined ? '' : String(item.purchasePrice));
const addedOn = (ms: number) => new Intl.DateTimeFormat('en-US', { year: 'numeric', month: 'short', day: 'numeric' }).format(new Date(ms));

export function CollectionDetailPage() {
    const { id = '' } = useParams();
    const { user } = useAuth();
    const owner = user?.userId;
    const navigate = useNavigate();
    const [loaded, setLoaded] = useState<Loaded>({ status: 'loading' });
    const [paid, setPaid] = useState('');
    const [location, setLocation] = useState('');
    const [notes, setNotes] = useState('');
    const [busy, setBusy] = useState(false);
    const [problem, setProblem] = useState('');
    const [savedNote, setSavedNote] = useState(false);

    // What the boxes show always follows the comic as last loaded or saved.
    const show = useCallback((item: CollectionItem) => {
        setLoaded({ status: 'ready', item });
        setPaid(priceText(item));
        setLocation(item.location ?? '');
        setNotes(item.notes ?? '');
    }, []);

    const load = useCallback(async () => {
        setLoaded({ status: 'loading' });
        try {
            const item = await loadCollectionItem(id, owner);
            if (item) show(item); else setLoaded({ status: 'missing' });
        } catch (error) {
            setLoaded({ status: 'failed', message: error instanceof Error ? error.message : 'This comic could not be loaded.' });
        }
    }, [id, owner, show]);

    useEffect(() => { void load(); }, [load]);
    // After a PriceCharting pick names the comic from GCD: the new name, without the loading screen.
    const reloadName = useCallback(() => {
        void loadCollectionItem(id, owner).then(item => { if (item) show(item); }).catch(() => undefined);
    }, [id, owner, show]);
    const ready = loaded.status === 'ready' ? loaded.item : undefined;
    // The owner's own front photo when the comic came from a capture and has no other cover.
    const frontCover = useFrontCover(ready?.id, Boolean(ready?.captureSubmissionId) && !ready?.images[0] && !ready?.coverUrl);

    if (loaded.status === 'loading') return <section className="collection-detail"><p role="status">Loading this comic…</p></section>;
    if (loaded.status === 'failed') {
        return <section className="collection-detail">
            <p role="alert">{loaded.message}</p>
            <button type="button" className="collection-detail__button" onClick={() => void load()}>Try again</button>
        </section>;
    }
    if (loaded.status === 'missing') {
        return <section className="collection-detail">
            <h1>This comic is not in your collection</h1>
            <p>It may have been deleted. Deleted comics stay in Recently deleted for 30 days.</p>
            <p className="collection-detail__links">
                <Link to="/collection/list">Back to your collection</Link>
                <Link to="/collection/deleted">Look in Recently deleted</Link>
            </p>
        </section>;
    }

    const item = loaded.item;
    const waiting = item.pendingEdit;
    const changed: CollectionEdit = {};
    if (paid.trim() !== priceText(item)) changed.purchasePrice = paid.trim() === '' ? null : Number(paid.trim());
    if (location.trim() !== (item.location ?? '')) changed.location = location.trim() === '' ? null : location.trim();
    if (notes !== (item.notes ?? '')) changed.notes = notes;
    const dirty = Object.keys(changed).length > 0;
    const subline = [item.publisher, item.year, item.variant].filter(Boolean).join(' · ');
    const cover = item.images[0] ?? item.coverUrl ?? frontCover ?? undefined;

    const finish = (result: { saved: boolean; item: CollectionItem }) => {
        show(result.item);
        setSavedNote(result.saved);
    };
    const run = async (work: () => Promise<void>) => {
        setBusy(true); setProblem(''); setSavedNote(false);
        try { await work(); } catch (error) { setProblem(error instanceof Error ? error.message : 'Something went wrong.'); }
        finally { setBusy(false); }
    };

    const save = () => {
        if ('purchasePrice' in changed && changed.purchasePrice !== null
            && (!Number.isFinite(changed.purchasePrice) || (changed.purchasePrice as number) < 0)) {
            setSavedNote(false);
            setProblem('Enter the price as a number, for example 12.50.');
            return;
        }
        void run(async () => finish(await saveCollectionEdit(item.id, changed, owner)));
    };
    const retry = () => void run(async () => finish(await retryCollectionEdit(item.id, owner)));
    const discard = () => void run(async () => {
        const back = await discardCollectionEdit(item.id, owner);
        if (back) show(back);
    });

    // A delete is immediate and recoverable: 10 seconds to Undo, then 30 days in Recently deleted.
    const remove = () => void run(async () => {
        try {
            await deleteCollectionItem(item.id, owner);
        } catch (error) {
            toast.error(error instanceof Error ? error.message : `Couldn't delete ${item.issue}`);
            return;
        }
        announceRecentlyDeletedChange();
        toast(`${item.issue} deleted`, {
            duration: 10_000,
            action: {
                label: 'Undo',
                onClick: () => {
                    void restoreComics([item.id], owner)
                        .then(results => {
                            announceRecentlyDeletedChange();
                            toast.success(`Restored ${item.issue}${results[item.id]?.possibleDuplicate ? ' · possible duplicate' : ''}`);
                        })
                        .catch(() => toast.error(`Couldn't restore ${item.issue}. Find it in Recently deleted.`));
                },
            },
        });
        navigate('/collection/list');
    });

    return <section className="collection-detail">
        <p className="collection-detail__back"><Link to="/collection/list">← Your collection</Link></p>
        <header className="collection-detail__header">
            <h1>{item.issue}</h1>
            {subline && <p className="collection-detail__sub">{subline}</p>}
            {item.possibleDuplicate && <p className="collection-detail__tagline">
                <span className="collection-tag collection-tag--info">Possible duplicate</span>{' '}
                Another comic in your collection has the same certification number.
            </p>}
        </header>

        <div className="collection-detail__columns">
            <div className="collection-detail__cover">
                {cover ? <img src={cover} alt={`Cover of ${item.issue}`} /> : <div className="collection-detail__no-cover">No cover photo</div>}
            </div>

            <div className="collection-detail__facts">
                <div className="collection-detail__grade" aria-label="Grade">
                    {item.currentGrade
                        ? <><strong>{item.currentGrade}</strong><span>{GRADE_SOURCES[item.gradeSource ?? ''] ?? 'Grade'}</span></>
                        : item.previousGrade
                            ? <><strong>Review in progress</strong><span>Previous grade {item.previousGrade}</span></>
                            : <span>Not graded yet</span>}
                </div>
                {item.captureSubmissionId && item.previousGrade && (
                    <p><Link to={`/audit-queue/${encodeURIComponent(item.captureSubmissionId)}`}>View review</Link></p>
                )}
                {item.captureSubmissionId && item.currentGrade && (
                    <p><Link to={`/results/${encodeURIComponent(item.captureSubmissionId)}`}>See the grade and the damage list</Link></p>
                )}
                <dl>
                    <dt>Added</dt><dd>{addedOn(item.dateAdded)}</dd>
                    {item.certNumber && <><dt>Certification number</dt><dd className="collection-detail__mono">{item.certNumber}</dd></>}
                </dl>
                {!item.previousGrade && <MarketValueCard itemId={item.id} yourCover={cover} onRenamed={reloadName} />}
            </div>

            <form className="collection-detail__yours" onSubmit={event => { event.preventDefault(); save(); }}>
                <h2>Your notes on this comic</h2>
                <label htmlFor="collection-detail-paid">What you paid</label>
                <div className="collection-detail__money"><span aria-hidden="true">$</span>
                    <input id="collection-detail-paid" inputMode="decimal" placeholder="0.00" value={paid}
                        onChange={event => { setPaid(event.target.value); setSavedNote(false); }} /></div>
                <label htmlFor="collection-detail-location">Where you keep it</label>
                <input id="collection-detail-location" maxLength={200} placeholder="Box 2, shelf, binder…" value={location}
                    onChange={event => { setLocation(event.target.value); setSavedNote(false); }} />
                <label htmlFor="collection-detail-notes">Notes</label>
                <textarea id="collection-detail-notes" rows={5} maxLength={10000} value={notes}
                    onChange={event => { setNotes(event.target.value); setSavedNote(false); }} />

                {(waiting || problem) && <div className="collection-detail__unsaved" role="alert">
                    {waiting && <strong>Not saved</strong>}
                    <span>{problem || waiting?.error || 'This change has not reached the server yet.'}</span>
                    {waiting && !waiting.refused && <button type="button" className="collection-detail__button" disabled={busy} onClick={retry}>Retry</button>}
                    {waiting?.refused && <button type="button" className="collection-detail__button" disabled={busy} onClick={discard}>Discard my change</button>}
                </div>}
                {savedNote && !waiting && !problem && <p role="status" className="collection-detail__saved">Saved</p>}

                <div className="collection-detail__actions">
                    <button type="submit" className="collection-detail__button collection-detail__button--primary" disabled={!dirty || busy}>Save changes</button>
                    <button type="button" className="collection-detail__button collection-detail__button--danger" disabled={busy} onClick={remove}>Delete</button>
                </div>
                <p className="collection-detail__hint">Deleting moves this comic to Recently deleted, where it stays for 30 days.</p>
            </form>
        </div>
    </section>;
}

export default CollectionDetailPage;
