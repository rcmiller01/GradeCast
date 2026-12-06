import { useCallback, useEffect, useRef, useState } from 'react';
import {
    emptyRecentlyDeleted, listRecentlyDeleted, purgeComics, recentlyDeletedCount, restoreComics, type DeletedQuery,
} from '../storage/collectionDB';
import type { RestoreResult } from '../api/collectionApi';
import type { DeletedComic } from '../utils/recentlyDeleted';

/** Fired after any delete/restore/purge so the sidebar count and open lists refresh. */
export const RECENTLY_DELETED_CHANGED = 'cg:recently-deleted-changed';

export function announceRecentlyDeletedChange(): void {
    window.dispatchEvent(new Event(RECENTLY_DELETED_CHANGED));
}

export interface RecentlyDeletedState {
    /** The rows of the page asked for. */
    rows: DeletedComic[];
    /** Every deleted comic the search matches, on all pages, and their value. */
    total: number;
    fmvTotal: number;
    loading: boolean;
    /** The grading node did not answer: server comics are listed from nothing, browser copies still show. */
    offline: boolean;
    error: string | null;
    refresh: () => Promise<void>;
    restore: (ids: string[]) => Promise<Record<string, RestoreResult>>;
    purge: (ids: string[]) => Promise<number>;
    empty: () => Promise<number>;
}

export function useRecentlyDeleted(owner?: string, query: DeletedQuery = {}): RecentlyDeletedState {
    const { q, sort, dir, page, size } = query;
    const [rows, setRows] = useState<DeletedComic[]>([]);
    const [totals, setTotals] = useState({ total: 0, fmvTotal: 0 });
    const [loading, setLoading] = useState(true);
    const [offline, setOffline] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const version = useRef(0);

    const refresh = useCallback(async () => {
        const mine = ++version.current;
        setLoading(true);
        try {
            const snapshot = await listRecentlyDeleted(owner, { q, sort, dir, page, size });
            if (mine !== version.current) return;
            setRows(snapshot.rows);
            setTotals({ total: snapshot.total, fmvTotal: snapshot.fmvTotal });
            setOffline(!snapshot.serverReachable);
            setError(snapshot.serverReachable ? null : (snapshot.serverError ?? null));
        } catch (err) {
            if (mine !== version.current) return;
            setError(err instanceof Error ? err.message : 'Unknown error');
        } finally {
            if (mine === version.current) setLoading(false);
        }
    }, [owner, q, sort, dir, page, size]);

    useEffect(() => {
        void refresh();
        const onChange = () => { void refresh(); };
        window.addEventListener(RECENTLY_DELETED_CHANGED, onChange);
        return () => { version.current++; window.removeEventListener(RECENTLY_DELETED_CHANGED, onChange); };
    }, [refresh]);

    const after = async <T,>(work: Promise<T>): Promise<T> => {
        try { return await work; } finally { announceRecentlyDeletedChange(); }
    };

    return {
        rows, total: totals.total, fmvTotal: totals.fmvTotal, loading, offline, error, refresh,
        restore: ids => after(restoreComics(ids, owner)),
        purge: ids => after(purgeComics(ids, owner)),
        empty: () => after(emptyRecentlyDeleted(owner)),
    };
}

/** Count for the sidebar; refreshes on changes and when the tab regains focus. */
export function useRecentlyDeletedCount(owner?: string): number {
    const [count, setCount] = useState(0);
    useEffect(() => {
        let active = true;
        const update = () => {
            // The count is a convenience: whatever goes wrong reading it, the page it sits on still works.
            try { void recentlyDeletedCount(owner).then(n => { if (active) setCount(n); }).catch(() => undefined); } catch { /* no count */ }
        };
        update();
        window.addEventListener(RECENTLY_DELETED_CHANGED, update);
        window.addEventListener('focus', update);
        return () => {
            active = false;
            window.removeEventListener(RECENTLY_DELETED_CHANGED, update);
            window.removeEventListener('focus', update);
        };
    }, [owner]);
    return count;
}
