import { describe, it, expect, beforeEach } from 'vitest';
import { parseCollectionCsv } from './collectionImport';
import { toCsv, mapCollectionItemToCsvRow } from './collectionExport';
import type { CollectionItem } from '../types/collection';

describe('collectionImport', () => {
    beforeEach(() => {
        Object.defineProperty(globalThis, 'crypto', {
            value: {
                randomUUID: () => '12345678-1234-1234-1234-1234567890ab'
            },
            writable: true
        });
    });

    // Helper to create a test CollectionItem
    const createTestItem = (overrides?: Partial<CollectionItem>): CollectionItem => {
        return {
            id: 'test-id-123',
            issue: 'Amazing Spider-Man #300',
            filename: 'asm_300.jpg',
            currentGrade: '8.0',
            potentialGrade: '9.0',
            defects: [],
            pressabilityScore: 85,
            roi: {
                currentValue: 500,
                potentialValue: 800,
                estimatedProfit: 200,
                priceSource: 'static',
                recommendation: 'slab_candidate',
                isStale: false
            },
            currentPriceSource: null,
            potentialPriceSource: null,
            estimatedProfit: 200,
            recommendation: 'slab_candidate',
            dateAdded: 1638316800000,
            lastAnalyzed: 1638403200000,
            images: [],
            notes: 'First appearance of Venom',
            ...overrides
        };
    };

    describe('parseCollectionCsv', () => {
        it('should parse valid CSV with all rows successful', () => {
            const item1 = createTestItem({ id: 'item-1', issue: 'X-Men #1' });
            const item2 = createTestItem({ id: 'item-2', issue: 'Hulk #181' });

            const csvRows = [item1, item2].map(mapCollectionItemToCsvRow);
            const csv = toCsv(csvRows);

            const parsed = parseCollectionCsv(csv);

            expect(parsed).toHaveLength(2);
            expect(parsed[0].errors).toHaveLength(0);
            expect(parsed[0].item).toBeTruthy();
            expect(parsed[0].item?.issue).toBe('X-Men #1');
            expect(parsed[1].errors).toHaveLength(0);
            expect(parsed[1].item).toBeTruthy();
            expect(parsed[1].item?.issue).toBe('Hulk #181');
        });

        it('should handle mixed valid/invalid rows', () => {
            const csv = `id,issue,currentGrade,potentialGrade,estimatedProfit,recommendation,currentValue,potentialValue,dateAdded,lastAnalyzed,filename,defects,pressabilityScore,notes
valid-1,X-Men #1,8.0,9.0,200,slab_candidate,500,800,1638316800000,1638403200000,xmen.jpg,,85,Good copy
invalid-1,,,,,,,,,,,,,Missing fields
valid-2,Hulk #181,7.0,8.5,300,list_raw,300,600,1638316800000,1638403200000,hulk.jpg,,75,First Wolverine`;

            const parsed = parseCollectionCsv(csv);

            expect(parsed).toHaveLength(3);

            // First row is valid
            expect(parsed[0].errors).toHaveLength(0);
            expect(parsed[0].item).toBeTruthy();
            expect(parsed[0].item?.issue).toBe('X-Men #1');

            // Second row is invalid (missing required fields)
            expect(parsed[1].errors.length).toBeGreaterThan(0);
            expect(parsed[1].item).toBeNull();

            // Third row is valid
            expect(parsed[2].errors).toHaveLength(0);
            expect(parsed[2].item).toBeTruthy();
            expect(parsed[2].item?.issue).toBe('Hulk #181');
        });

        it('should report errors for missing required fields', () => {
            const csv = `id,issue,currentGrade,potentialGrade,estimatedProfit,recommendation,currentValue,potentialValue,dateAdded,lastAnalyzed,filename,defects,pressabilityScore,notes
test-1,,8.0,9.0,200,slab_candidate,500,800,1638316800000,1638403200000,,,85,`;

            const parsed = parseCollectionCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].errors).toContain('Missing required field: issue');
            expect(parsed[0].item).toBeNull();
        });

        it('should handle invalid numeric fields gracefully', () => {
            const csv = `id,issue,currentGrade,potentialGrade,estimatedProfit,recommendation,currentValue,potentialValue,dateAdded,lastAnalyzed,filename,defects,pressabilityScore,notes
test-1,X-Men #1,8.0,9.0,NotANumber,slab_candidate,NotANumber,NotANumber,NotANumber,NotANumber,xmen.jpg,,NotANumber,Test`;

            const parsed = parseCollectionCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].errors).toHaveLength(0); // Numeric parsing doesn't fail, defaults to 0
            expect(parsed[0].item).toBeTruthy();
            expect(parsed[0].item?.estimatedProfit).toBe(0);
            expect(parsed[0].item?.roi.currentValue).toBe(0);
        });

        it('should ignore unknown columns', () => {
            const csv = `id,issue,currentGrade,potentialGrade,estimatedProfit,recommendation,currentValue,potentialValue,dateAdded,lastAnalyzed,filename,defects,pressabilityScore,notes,unknownColumn1,unknownColumn2
test-1,X-Men #1,8.0,9.0,200,slab_candidate,500,800,1638316800000,1638403200000,xmen.jpg,,85,Test,unknown1,unknown2`;

            const parsed = parseCollectionCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].errors).toHaveLength(0);
            expect(parsed[0].item).toBeTruthy();
        });

        it('should handle empty CSV gracefully', () => {
            const csv = '';
            const parsed = parseCollectionCsv(csv);
            expect(parsed).toHaveLength(0);
        });

        it('should handle CSV with only headers gracefully', () => {
            const csv = `id,issue,currentGrade,potentialGrade,estimatedProfit,recommendation,currentValue,potentialValue,dateAdded,lastAnalyzed,filename,defects,pressabilityScore,notes`;
            const parsed = parseCollectionCsv(csv);
            expect(parsed).toHaveLength(0);
        });

        it('should handle quoted fields with commas and newlines', () => {
            const csv = `id,issue,currentGrade,potentialGrade,estimatedProfit,recommendation,currentValue,potentialValue,dateAdded,lastAnalyzed,filename,defects,pressabilityScore,notes
test-1,"X-Men #1, First Class",8.0,9.0,200,slab_candidate,500,800,1638316800000,1638403200000,xmen.jpg,,85,"Note with
newline"`;

            const parsed = parseCollectionCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].item?.issue).toBe('X-Men #1, First Class');
            expect(parsed[0].item?.notes).toContain('Note with');
            expect(parsed[0].item?.notes).toContain('newline');
        });

        it('should parse defects string correctly', () => {
            const csv = `id,issue,currentGrade,potentialGrade,estimatedProfit,recommendation,currentValue,potentialValue,dateAdded,lastAnalyzed,filename,defects,pressabilityScore,notes
test-1,X-Men #1,8.0,9.0,200,slab_candidate,500,800,1638316800000,1638403200000,xmen.jpg,"corner_crease:high;spine_tick:medium",85,Test`;

            const parsed = parseCollectionCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].item?.defects).toHaveLength(2);
            expect(parsed[0].item?.defects[0].type).toBe('corner_crease');
            expect(parsed[0].item?.defects[0].pressability).toBe('high');
            expect(parsed[0].item?.defects[1].type).toBe('spine_tick');
            expect(parsed[0].item?.defects[1].pressability).toBe('medium');
        });

        it('should handle empty defects gracefully', () => {
            const csv = `id,issue,currentGrade,potentialGrade,estimatedProfit,recommendation,currentValue,potentialValue,dateAdded,lastAnalyzed,filename,defects,pressabilityScore,notes
test-1,X-Men #1,8.0,9.0,200,slab_candidate,500,800,1638316800000,1638403200000,xmen.jpg,,85,Test`;

            const parsed = parseCollectionCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].item?.defects).toHaveLength(0);
        });

        it('should generate UUID for items with missing ID', () => {
            const csv = `id,issue,currentGrade,potentialGrade,estimatedProfit,recommendation,currentValue,potentialValue,dateAdded,lastAnalyzed,filename,defects,pressabilityScore,notes
,X-Men #1,8.0,9.0,200,slab_candidate,500,800,1638316800000,1638403200000,xmen.jpg,,85,Test`;

            const parsed = parseCollectionCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].item?.id).toBeTruthy();
            expect(parsed[0].item?.id).toMatch(/^[a-f0-9-]+$/); // UUID pattern
        });

        it('should validate recommendation enum values', () => {
            const csv = `id,issue,currentGrade,potentialGrade,estimatedProfit,recommendation,currentValue,potentialValue,dateAdded,lastAnalyzed,filename,defects,pressabilityScore,notes
test-1,X-Men #1,8.0,9.0,200,invalid_recommendation,500,800,1638316800000,1638403200000,xmen.jpg,,85,Test`;

            const parsed = parseCollectionCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].errors.length).toBeGreaterThan(0);
            expect(parsed[0].errors.some(e => e.includes('Invalid recommendation'))).toBe(true);
        });

        it('should map all recommendation types to valid RoiResult recommendations', () => {
            const validRecommendations = ['press', 'sell_raw', 'list_raw', 'bulk_bin', 'hold', 'slab_candidate', 'unknown'];

            for (const rec of validRecommendations) {
                const csv = `id,issue,currentGrade,potentialGrade,estimatedProfit,recommendation,currentValue,potentialValue,dateAdded,lastAnalyzed,filename,defects,pressabilityScore,notes
test-1,X-Men #1,8.0,9.0,200,${rec},500,800,1638316800000,1638403200000,xmen.jpg,,85,Test`;

                const parsed = parseCollectionCsv(csv);

                expect(parsed).toHaveLength(1);
                expect(parsed[0].errors).toHaveLength(0);
                expect(parsed[0].item).toBeTruthy();
                expect(parsed[0].item?.recommendation).toBe(rec);
                // RoiResult.recommendation should be mapped to valid subset
                expect(['slab_candidate', 'list_raw', 'bulk_bin', 'unknown']).toContain(parsed[0].item?.roi.recommendation);
            }
        });
    });

    describe('Round-trip export/import', () => {
        it('should preserve data through export and import cycle', () => {
            const originalItems = [
                createTestItem({ id: 'item-1', issue: 'X-Men #1', recommendation: 'slab_candidate' }),
                createTestItem({ id: 'item-2', issue: 'Hulk #181', recommendation: 'list_raw' }),
                createTestItem({ id: 'item-3', issue: 'FF #1', recommendation: 'bulk_bin' })
            ];

            // Export to CSV
            const csvRows = originalItems.map(mapCollectionItemToCsvRow);
            const csv = toCsv(csvRows);

            // Import from CSV
            const parsed = parseCollectionCsv(csv);

            expect(parsed).toHaveLength(3);

            // Verify all items parsed successfully
            parsed.forEach(row => {
                expect(row.errors).toHaveLength(0);
                expect(row.item).toBeTruthy();
            });

            // Verify key fields preserved
            const importedItems = parsed.map(r => r.item!);
            expect(importedItems[0].issue).toBe('X-Men #1');
            expect(importedItems[1].issue).toBe('Hulk #181');
            expect(importedItems[2].issue).toBe('FF #1');

            // Verify recommendation preserved
            expect(importedItems[0].recommendation).toBe('slab_candidate');
            expect(importedItems[1].recommendation).toBe('list_raw');
            expect(importedItems[2].recommendation).toBe('bulk_bin');
        });
    });
});
