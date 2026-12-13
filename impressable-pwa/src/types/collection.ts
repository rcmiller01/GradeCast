import type { Defect } from './nodeTypes';
import type { RoiResult } from './roi';
import type { PriceData } from './pricing';

export type AcquisitionSource =
    | 'purchase_lcs'       // Local comic shop
    | 'purchase_online'    // eBay, online retailers
    | 'purchase_convention'
    | 'trade'
    | 'gift'
    | 'inheritance'
    | 'found'
    | 'other';

/** The owner's own fields as the server names them (PATCH /api/collection/{id}). */
export interface CollectionEditFields {
    purchase_price?: number | null;
    notes?: string | null;
    location?: string | null;
    /** Owned, wanted or gone. "I have it now" on the wantlist is a change of state to owned. */
    state?: 'owned' | 'wishlist' | 'disposed';
}

/** An edit that has not reached the server. It stays on the cached row until it is saved or dropped. */
export interface PendingCollectionEdit {
    opId: string;                 // sent again unchanged on a retry, so the server applies the edit once
    editedAt: number;             // epoch ms: when the person made it
    fields: CollectionEditFields;
    before: CollectionEditFields; // what those fields held before, so the edit can be dropped offline
    error: string;                // why the last try did not save; empty while the first try is running
    refused?: boolean;            // the server answered and said no: sending it again will not help
}

export interface CollectionItem {
    id: string;                  // uuid
    issue: string;               // e.g. "Amazing Spider-Man #300"
    filename?: string;
    currentGrade: string;
    potentialGrade: string;
    defects: Defect[];
    pressabilityScore: number;   // 0-100
    roi: RoiResult;
    currentPriceSource?: PriceData | null;
    potentialPriceSource?: PriceData | null;
    estimatedProfit: number;     // usually roi.estimatedProfit (denormalized for convenience)
    recommendation: 'press' | 'sell_raw' | 'list_raw' | 'bulk_bin' | 'hold' | 'slab_candidate' | 'unknown';
    dateAdded: number;           // epoch ms
    lastAnalyzed: number;        // epoch ms
    images: string[];            // compressed thumbnail data URLs or blob refs
    notes: string;
    tags?: string[];
    // Account-scoped browser copy, never sent through legacy collection sync.
    premiumJob?: { owner: string; jobId: string };
    captureSubmissionId?: string;
    previousGrade?: string; // A prior lock while its audit is open. Never used for prices.
    collectionState?: 'owned' | 'wishlist' | 'disposed';
    localCapture?: { owner: string; submissionId: string };
    pageQuality?: string;
    // Set by the node when another live comic has the same slab cert number (shown as a tag).
    possibleDuplicate?: boolean;
    // Set by the node when the Grand Comics Database's records show the comic to be a key (M2.13).
    keys?: KeyIssue[];
    // Browser-only copies (capture:/premium:) are soft-deleted here for 30 days; epoch ms.
    deletedAt?: number;

    // Structured identity metadata (from GCD/Metron/Marvel lookup)
    title?: string;                   // Series name, e.g., "Amazing Spider-Man"
    issueNumber?: string;             // e.g., "300"
    publisher?: string;               // e.g., "Marvel Comics"
    year?: number;                    // Publication year
    variant?: string;                 // Variant description, e.g., "Newsstand Edition"
    gcdIssueId?: string;              // Grand Comics Database cross-reference ID
    coverUrl?: string;                // Reference cover image URL from database

    // Purchase/acquisition tracking (GoCollect-style)
    purchasePrice?: number;           // What user paid for the comic
    purchaseDate?: number;            // epoch ms when acquired
    acquisitionSource?: AcquisitionSource;

    // From the server row (alpha M2.4)
    location?: string;                // where the owner keeps it, in their words
    certNumber?: string;              // a slab's certification number
    gradeSource?: string;             // ai_premium, manual, certified, ...
    pendingEdit?: PendingCollectionEdit;
}

/**
 * Why a comic is a key, from the Grand Comics Database (alpha plan M2.13). At most three names, then a count.
 * The tier comes from the most-seen character (Robert, 12 Nov): major 50+ issues, key 25+, minor 10+.
 */
export interface KeyIssue {
    kind: 'first_appearance' | 'origin' | 'death';
    names: string[];
    more: number;
    tier?: 'major' | 'key' | 'minor';
}
