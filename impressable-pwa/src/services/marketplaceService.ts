/**
 * Marketplace Service
 * 
 * Provides functionality for:
 * - Listing draft generation from CollectionItem
 * - Publishing listings via Marketplace Providers
 */

import type { CollectionItem } from '../types/collection';
import type { ListingDraft, ListingResult, MarketplacePlatform, ListingFormat } from '../types/marketplace';
import { registry } from './marketplace/registry';

export interface ListingOptions {
    platform: MarketplacePlatform;
    format: ListingFormat;
    durationDays: number;
    priceOverride?: number;
}

/**
 * Builds a listing draft from a collection item
 */
export function buildListingDraftFromCollectionItem(
    item: CollectionItem,
    options: ListingOptions
): ListingDraft {
    const { platform, format, durationDays, priceOverride } = options;

    // Generate title: "Series #Issue - Grade {currentGrade} - Key Issue"
    const gradeText = item.currentGrade ? `Grade ${item.currentGrade}` : 'Ungraded';
    const title = `${item.issue} - ${gradeText}`;

    // Build description with defects, recommendation, and value
    const descriptionParts: string[] = [];

    // Basic info
    descriptionParts.push(`${item.issue}`);
    descriptionParts.push(`Current Grade: ${item.currentGrade}`);

    if (item.potentialGrade && item.potentialGrade !== item.currentGrade) {
        descriptionParts.push(`Potential Grade (after pressing): ${item.potentialGrade}`);
    }

    // Defects summary
    if (item.defects && item.defects.length > 0) {
        const defectSummary = item.defects
            .map(d => `${d.type} (${d.pressability} pressability)`)
            .join(', ');
        descriptionParts.push(`\nDefects: ${defectSummary}`);
    } else {
        descriptionParts.push('\nNo major defects detected');
    }

    // Recommendation
    if (item.recommendation) {
        const recText = item.recommendation.replace(/_/g, ' ').toUpperCase();
        descriptionParts.push(`Recommendation: ${recText}`);
    }

    // Value information
    if (item.roi.currentValue && item.roi.currentValue > 0) {
        descriptionParts.push(`\nEstimated Current Value: $${item.roi.currentValue.toFixed(2)}`);
    }
    if (item.roi.potentialValue && item.roi.potentialValue > item.roi.currentValue) {
        descriptionParts.push(`Estimated Value (after pressing): $${item.roi.potentialValue.toFixed(2)}`);
    }

    // User notes
    if (item.notes) {
        descriptionParts.push(`\nNotes: ${item.notes}`);
    }

    const description = descriptionParts.join('\n');

    // Determine price: override > potentialValue > currentValue > 0
    let price = priceOverride;
    if (price === undefined) {
        if (item.roi.potentialValue && item.roi.potentialValue > 0) {
            price = item.roi.potentialValue;
        } else if (item.roi.currentValue && item.roi.currentValue > 0) {
            price = item.roi.currentValue;
        } else {
            price = 0;
        }
    }

    const now = Date.now();

    return {
        id: crypto.randomUUID(),
        itemId: item.id,
        platform,
        title,
        description,
        images: item.images || [],
        price,
        currency: 'USD',
        format,
        durationDays,
        createdAt: now,
        lastUpdated: now,
        status: 'draft',
        rawMeta: {}
    };
}

/**
 * Publishes a listing draft to the configured marketplace provider
 */
export async function publishListing(draft: ListingDraft): Promise<ListingResult> {
    const provider = registry.get(draft.platform);

    if (!provider) {
        return {
            success: false,
            error: `Unsupported platform: ${draft.platform}`
        };
    }

    try {
        // Ensure connected (stubbed for now)
        const isConnected = await provider.isConnected();
        if (!isConnected) {
            const connected = await provider.connect();
            if (!connected) {
                return {
                    success: false,
                    error: `Failed to connect to ${draft.platform}`
                };
            }
        }

        return await provider.publish(draft);
    } catch (error) {
        return {
            success: false,
            error: error instanceof Error ? error.message : 'Unknown error during publishing'
        };
    }
}

// Deprecated: Alias for backward compatibility during refactor
export const simulateListDraft = publishListing;
