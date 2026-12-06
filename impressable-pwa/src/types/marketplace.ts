/**
 * Marketplace platforms supported by the application
 */
export type MarketplacePlatform = 'ebay' | 'comicconnect' | 'mycomicshop';

/**
 * Listing format types
 */
export type ListingFormat = 'auction' | 'fixed_price';

/**
 * Listing status lifecycle
 */
export type ListingStatus = 'draft' | 'ready' | 'listed' | 'error';

/**
 * Represents a marketplace listing draft
 * Can be created from a CollectionItem and later published to a marketplace
 */
export interface ListingDraft {
    id: string;                  // UUID
    itemId: string;              // CollectionItem.id
    platform: MarketplacePlatform;
    title: string;
    description: string;
    images: string[];            // From CollectionItem.images
    price: number;
    currency: string;            // 'USD' for now
    format: ListingFormat;
    durationDays: number;        // e.g. 7 days
    createdAt: number;           // Epoch ms
    lastUpdated: number;         // Epoch ms
    status: ListingStatus;
    rawMeta?: Record<string, unknown>; // Platform-specific fields
}

/**
 * Result of attempting to list an item on a marketplace
 */
export interface ListingResult {
    success: boolean;
    listingId?: string;
    url?: string;
    error?: string;
}
