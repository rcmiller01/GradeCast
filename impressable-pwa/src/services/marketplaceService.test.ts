import { describe, it, expect } from 'vitest';
import { buildListingDraftFromCollectionItem, publishListing } from './marketplaceService';
import type { CollectionItem } from '../types/collection';
import type { ListingDraft } from '../types/marketplace';
import { registry } from './marketplace/registry';
import { MockProvider } from './marketplace/providers/MockProvider';



describe('marketplaceService', () => {
    const createTestItem = (overrides?: Partial<CollectionItem>): CollectionItem => ({
        id: 'test-item-123',
        issue: 'Amazing Spider-Man #300',
        filename: 'asm300.jpg',
        currentGrade: '9.0',
        potentialGrade: '9.4',
        defects: [
            {
                id: 'defect-1',
                type: 'spine_tick',
                color_break: false,
                pressability: 'high',
                fix_method_category: 'pressing',
                safety_level: 'low',
                expected_grade_delta_min: 0, expected_grade_delta_max: 0.5,
                bbox: [0, 0, 0, 0],
                confidence: 0.9
            }
        ],
        pressabilityScore: 85,
        roi: {
            currentValue: 500,
            potentialValue: 800,
            estimatedProfit: 200,
            priceSource: 'static',
            recommendation: 'slab_candidate',
            isStale: false,
            currentGrade: '9.0',
            potentialGrade: '9.4',
            reasoningTags: []
        },
        currentPriceSource: null,
        potentialPriceSource: null,
        estimatedProfit: 200,
        recommendation: 'slab_candidate',
        dateAdded: Date.now(),
        lastAnalyzed: Date.now(),
        images: ['image1.jpg', 'image2.jpg'],
        notes: 'First appearance of Venom',
        ...overrides
    });

    describe('buildListingDraftFromCollectionItem', () => {
        it('should build a draft with correct basic info', () => {
            const item = createTestItem();
            const draft = buildListingDraftFromCollectionItem(item, {
                platform: 'ebay',
                format: 'auction',
                durationDays: 7
            });

            expect(draft.itemId).toBe(item.id);
            expect(draft.platform).toBe('ebay');
            expect(draft.format).toBe('auction');
            expect(draft.durationDays).toBe(7);
            expect(draft.status).toBe('draft');
            expect(draft.images).toEqual(item.images);
        });

        it('should generate correct title', () => {
            const item = createTestItem();
            const draft = buildListingDraftFromCollectionItem(item, {
                platform: 'ebay',
                format: 'auction',
                durationDays: 7
            });

            expect(draft.title).toBe('Amazing Spider-Man #300 - Grade 9.0');
        });

        it('should include defects in description', () => {
            const item = createTestItem();
            const draft = buildListingDraftFromCollectionItem(item, {
                platform: 'ebay',
                format: 'auction',
                durationDays: 7
            });

            expect(draft.description).toContain('Defects: spine_tick (high pressability)');
        });

        it('should include recommendation in description', () => {
            const item = createTestItem();
            const draft = buildListingDraftFromCollectionItem(item, {
                platform: 'ebay',
                format: 'auction',
                durationDays: 7
            });

            expect(draft.description).toContain('Recommendation: SLAB CANDIDATE');
        });

        it('should include value info in description', () => {
            const item = createTestItem();
            const draft = buildListingDraftFromCollectionItem(item, {
                platform: 'ebay',
                format: 'auction',
                durationDays: 7
            });

            expect(draft.description).toContain('Estimated Current Value: $500.00');
            expect(draft.description).toContain('Estimated Value (after pressing): $800.00');
        });

        it('should include user notes in description', () => {
            const item = createTestItem();
            const draft = buildListingDraftFromCollectionItem(item, {
                platform: 'ebay',
                format: 'auction',
                durationDays: 7
            });

            expect(draft.description).toContain('Notes: First appearance of Venom');
        });

        it('should prioritize price override', () => {
            const item = createTestItem();
            const draft = buildListingDraftFromCollectionItem(item, {
                platform: 'ebay',
                format: 'auction',
                durationDays: 7,
                priceOverride: 600
            });

            expect(draft.price).toBe(600);
        });

        it('should fallback to potential value if no override', () => {
            const item = createTestItem();
            const draft = buildListingDraftFromCollectionItem(item, {
                platform: 'ebay',
                format: 'auction',
                durationDays: 7
            });

            expect(draft.price).toBe(800);
        });

        it('should fallback to current value if no potential value', () => {
            const item = createTestItem({ roi: { ...createTestItem().roi, potentialValue: 0 } });
            const draft = buildListingDraftFromCollectionItem(item, {
                platform: 'ebay',
                format: 'auction',
                durationDays: 7
            });

            expect(draft.price).toBe(500);
        });

        it('should default price to 0 if no values', () => {
            const item = createTestItem({ roi: { ...createTestItem().roi, currentValue: 0, potentialValue: 0 } });
            const draft = buildListingDraftFromCollectionItem(item, {
                platform: 'ebay',
                format: 'auction',
                durationDays: 7
            });

            expect(draft.price).toBe(0);
        });
    });

    describe('publishListing', () => {
        it('should publish using the correct provider', async () => {
            const mockProvider = new MockProvider('test-platform');
            registry.register('test-platform', mockProvider);

            const draft: ListingDraft = {
                id: 'draft-1',
                itemId: 'item-1',
                platform: 'test-platform' as unknown as ListingDraft['platform'],
                title: 'Test Item',
                description: 'Desc',
                images: [],
                price: 100,
                currency: 'USD',
                format: 'auction',
                durationDays: 7,
                createdAt: Date.now(),
                lastUpdated: Date.now(),
                status: 'draft',
                rawMeta: {}
            };

            const result = await publishListing(draft);

            expect(result.success).toBe(true);
            expect(result.listingId).toContain('SIM-TEST-PLATFORM');
            expect(result.url).toContain('example.com/listing');
        });

        it('should return error for unsupported platform', async () => {
            const draft: ListingDraft = {
                id: 'draft-1',
                itemId: 'item-1',
                platform: 'unknown-platform' as unknown as ListingDraft['platform'],
                title: 'Test Item',
                description: 'Desc',
                images: [],
                price: 100,
                currency: 'USD',
                format: 'auction',
                durationDays: 7,
                createdAt: Date.now(),
                lastUpdated: Date.now(),
                status: 'draft',
                rawMeta: {}
            };

            const result = await publishListing(draft);

            expect(result.success).toBe(false);
            expect(result.error).toContain('Unsupported platform');
        });

        it('should handle provider connection failure', async () => {
            const mockProvider = new MockProvider('fail-connect');
            // Mock connect to fail
            mockProvider.connect = async () => false;
            registry.register('fail-connect', mockProvider);

            const draft: ListingDraft = {
                id: 'draft-1',
                itemId: 'item-1',
                platform: 'fail-connect' as unknown as ListingDraft['platform'],
                title: 'Test Item',
                description: 'Desc',
                images: [],
                price: 100,
                currency: 'USD',
                format: 'auction',
                durationDays: 7,
                createdAt: Date.now(),
                lastUpdated: Date.now(),
                status: 'draft',
                rawMeta: {}
            };

            const result = await publishListing(draft);

            expect(result.success).toBe(false);
            expect(result.error).toContain('Failed to connect');
        });
    });
});
