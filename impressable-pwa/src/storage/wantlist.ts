// The wantlist (alpha plan M2.5, decision D10): comics an account wants, saved on the server.
//
// A wanted comic is a comic of the account's own collection in the state "wishlist". Nothing else
// stores it, so it is listed, edited, removed, exported and carried to the phone like any other comic.
// Until this, the web kept the wantlist in this browser's own database and it showed nowhere else;
// `moveBrowserWantlistToAccount` carries such a list over, once.
import { initDB } from '../db/db';
import { collectionApi, type WantedComic } from '../api/collectionApi';
import type { CollectionItem } from '../types/collection';
import { collectionItemVisibleTo, saveCollectionEdit, withPending, type SaveEditResult } from './collectionDB';
import { listWantlist, removeFromLocalWantlist } from './collectionWorkflowDB';
import { wantedFromCatalog } from '../utils/wantedComic';

function requireOwner(owner: string) {
    if (!owner.trim()) throw new Error('Sign in to use your wantlist');
}

const isWanted = (item: CollectionItem, owner: string) =>
    item.collectionState === 'wishlist' && !item.deletedAt && collectionItemVisibleTo(item, owner);

export interface WantedList {
    rows: CollectionItem[];
    /** False when the server did not answer and these are the rows this browser last saw. */
    fresh: boolean;
}

/**
 * The account's wanted comics, newest first. From the server when it answers; else the last copy this
 * browser saw, marked as not fresh. Fails only when there is neither.
 */
export async function listWanted(owner: string): Promise<WantedList> {
    requireOwner(owner);
    const db = await initDB();
    const newestFirst = (rows: CollectionItem[]) => [...rows].sort((a, b) => b.dateAdded - a.dateAdded);
    try {
        const fromServer = await collectionApi.listWanted();
        const cached = new Map((await db.getAll('collection')).map(item => [item.id, item]));
        // A change still waiting to be sent stays on top of its row, as in the collection list. "I have
        // it now" that did not reach the server therefore keeps the comic off this list.
        const rows = fromServer.map(item => withPending(item, cached.get(item.id)?.pendingEdit));
        for (const item of rows) await db.put('collection', item);
        return { rows: newestFirst(rows.filter(item => isWanted(item, owner))), fresh: true };
    } catch (error) {
        const kept = (await db.getAll('collection')).filter(item => isWanted(item, owner));
        if (!kept.length) throw error;
        return { rows: newestFirst(kept), fresh: false };
    }
}

/** Put a comic on the wantlist. The same issue already there is returned as it is, `created` false. */
export async function addWanted(owner: string, comic: WantedComic): Promise<{ item: CollectionItem; created: boolean }> {
    requireOwner(owner);
    const result = await collectionApi.addWanted(comic);
    await (await initDB()).put('collection', result.item);
    return result;
}

/** "I have it now": the comic moves from the wantlist into the collection, through the ordinary saved edit. */
export function gotWanted(id: string, owner: string): Promise<SaveEditResult> {
    requireOwner(owner);
    return saveCollectionEdit(id, { state: 'owned' }, owner);
}

/**
 * Carry a wantlist kept in this browser by the earlier version over to the account. Each entry is
 * taken out of the browser only once the server has it; the rest stay for the next try. Safe to run
 * on every visit: with nothing left it does nothing, and the server keeps one entry per issue.
 */
export async function moveBrowserWantlistToAccount(owner: string): Promise<{ moved: number; left: number }> {
    requireOwner(owner);
    let moved = 0;
    let left = 0;
    for (const entry of await listWantlist(owner)) {
        try {
            await addWanted(owner, wantedFromCatalog(entry.issue));
            await removeFromLocalWantlist(owner, entry.id);
            moved++;
        } catch {
            left++;
        }
    }
    return { moved, left };
}
