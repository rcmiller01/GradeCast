import type { ListingDraft, ListingResult } from '../../types/marketplace';

/**
 * Interface for Marketplace Providers
 * 
 * Defines the contract that all marketplace integrations must implement.
 */
export interface MarketplaceProvider {
    /**
     * Unique identifier for the provider (e.g., 'ebay', 'comicconnect')
     */
    readonly name: string;

    /**
     * Authenticate with the marketplace
     * Returns true if connection successful
     */
    connect(): Promise<boolean>;

    /**
     * Check if currently connected/authenticated
     */
    isConnected(): Promise<boolean>;

    /**
     * Publish a draft to the marketplace
     */
    publish(draft: ListingDraft): Promise<ListingResult>;

    /**
     * Get a direct link to a listing
     */
    getListingUrl(listingId: string): string;
}
