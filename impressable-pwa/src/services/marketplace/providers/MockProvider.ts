import type { MarketplaceProvider } from '../types';
import type { ListingDraft, ListingResult } from '../../../types/marketplace';

/**
 * Mock implementation of MarketplaceProvider for testing and development
 */
export class MockProvider implements MarketplaceProvider {
    readonly name: string;
    private connected: boolean = false;

    constructor(name: string) {
        this.name = name;
    }

    async connect(): Promise<boolean> {
        // Simulate network delay
        await new Promise(resolve => setTimeout(resolve, 500));
        this.connected = true;
        return true;
    }

    async isConnected(): Promise<boolean> {
        return this.connected;
    }

    async publish(draft: ListingDraft): Promise<ListingResult> {
        // Simulate network delay
        await new Promise(resolve => setTimeout(resolve, 800));

        // Generate fake listing ID
        const listingId = `SIM-${draft.platform.toUpperCase()}-${draft.id.substring(0, 8)}`;

        return {
            success: true,
            listingId,
            url: this.getListingUrl(listingId)
        };
    }

    getListingUrl(listingId: string): string {
        // Extract ID part if it's our SIM format, otherwise use as is
        const idPart = listingId.startsWith('SIM-') ? listingId.split('-').pop() : listingId;

        switch (this.name) {
            case 'ebay':
                return `https://www.ebay.com/itm/${idPart}`;
            case 'comicconnect':
                return `https://www.comicconnect.com/listing/${idPart}`;
            case 'mycomicshop':
                return `https://www.mycomicshop.com/listing/${idPart}`;
            default:
                return `https://example.com/listing/${idPart}`;
        }
    }
}
