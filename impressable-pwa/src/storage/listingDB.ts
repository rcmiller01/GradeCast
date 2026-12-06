import { initDB } from '../db/db';
import type { ListingDraft } from '../types/marketplace';

/**
 * Add a new listing draft to storage
 */
export async function addListingDraft(draft: ListingDraft): Promise<void> {
    const db = await initDB();
    await db.put('listingDrafts', draft);
}

/**
 * Update an existing listing draft
 */
export async function updateListingDraft(draft: ListingDraft): Promise<void> {
    const db = await initDB();
    await db.put('listingDrafts', draft);
}

/**
 * Delete a listing draft by ID
 */
export async function deleteListingDraft(id: string): Promise<void> {
    const db = await initDB();
    await db.delete('listingDrafts', id);
}

/**
 * Get a single listing draft by ID
 */
export async function getListingDraft(id: string): Promise<ListingDraft | undefined> {
    const db = await initDB();
    return db.get('listingDrafts', id);
}

/**
 * Get all listing drafts
 */
export async function getAllListingDrafts(): Promise<ListingDraft[]> {
    const db = await initDB();
    return db.getAllFromIndex('listingDrafts', 'by-createdAt');
}

/**
 * Clear all listing drafts
 */
export async function clearListingDrafts(): Promise<void> {
    const db = await initDB();
    await db.clear('listingDrafts');
}
