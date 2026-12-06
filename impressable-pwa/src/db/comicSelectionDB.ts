/**
 * IndexedDB CRUD for recent comic ID selections (recentComicSelections store).
 *
 * Stores lightweight metadata — no images, no inference results.
 * Trims to MAX_SELECTIONS newest entries on each write.
 */

import { initDB } from './db';
import type { RecentComicSelection } from '../types/comicId';

const MAX_SELECTIONS = 50;

// ---------------------------------------------------------------------------
// Write
// ---------------------------------------------------------------------------

/**
 * Save a new selection. Automatically trims oldest entries beyond MAX_SELECTIONS.
 */
export async function saveRecentSelection(item: RecentComicSelection): Promise<void> {
    const db = await initDB();
    await db.put('recentComicSelections', item);
    await _trim(db);
}

// ---------------------------------------------------------------------------
// Read
// ---------------------------------------------------------------------------

/**
 * Get the N most recent selections, newest first.
 */
export async function getRecentSelections(limit = 10): Promise<RecentComicSelection[]> {
    const db = await initDB();
    const all = await db.getAllFromIndex('recentComicSelections', 'by-selectedAt');
    // getAllFromIndex returns oldest-first; reverse + slice
    return all.reverse().slice(0, limit);
}

/**
 * Find a recent selection that matches series_name + issue_number.
 * Used to pre-fill on repeat visits.
 */
export async function findRecentSelection(
    seriesName: string,
    issueNumber: string,
): Promise<RecentComicSelection | undefined> {
    const recents = await getRecentSelections(MAX_SELECTIONS);
    const normName = seriesName.toLowerCase().trim();
    const normIssue = issueNumber.trim();
    return recents.find(
        (r) =>
            r.series_name.toLowerCase().trim() === normName &&
            r.issue_number.trim() === normIssue,
    );
}

// ---------------------------------------------------------------------------
// Delete
// ---------------------------------------------------------------------------

export async function deleteRecentSelection(id: string): Promise<void> {
    const db = await initDB();
    await db.delete('recentComicSelections', id);
}

export async function clearRecentSelections(): Promise<void> {
    const db = await initDB();
    await db.clear('recentComicSelections');
}

// ---------------------------------------------------------------------------
// Internal helpers
// ---------------------------------------------------------------------------

async function _trim(db: Awaited<ReturnType<typeof initDB>>) {
    const all = await db.getAllFromIndex('recentComicSelections', 'by-selectedAt');
    if (all.length > MAX_SELECTIONS) {
        // 'by-selectedAt' returns oldest first; delete the excess from the front
        const toDelete = all.slice(0, all.length - MAX_SELECTIONS);
        for (const rec of toDelete) {
            await db.delete('recentComicSelections', rec.id);
        }
    }
}
