import { describe, it, expect } from 'vitest';
import { isDuplicate, findInternalDuplicates, deduplicateItems } from './duplicateDetection';
import type { CollectionItem } from '../types/collection';

describe('duplicateDetection', () => {
    const createTestItem = (overrides?: Partial<CollectionItem>): CollectionItem => ({
        id: 'test-id',
        issue: 'Amazing Spider-Man #300',
        filename: 'asm300.jpg',
        currentGrade: '9.0',
        potentialGrade: '9.4',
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
        dateAdded: Date.now(),
        lastAnalyzed: Date.now(),
        images: [],
        notes: 'Test notes',
        ...overrides
    });

    describe('isDuplicate', () => {
        it('should detect duplicate by ID in collection strategy', () => {
            const existing = [createTestItem({ id: 'duplicate-id' })];
            const newItem = createTestItem({ id: 'duplicate-id' });

            expect(isDuplicate(newItem, existing, 'collection')).toBe(true);
        });

        it('should detect duplicate by issue+grades in collection strategy when ID does not match', () => {
            const existing = [createTestItem({ id: 'different-id' })];
            const newItem = createTestItem({ id: 'another-id' });

            expect(isDuplicate(newItem, existing, 'collection')).toBe(true);
        });

        it('should detect duplicate by issue+grades in direct strategy', () => {
            const existing = [createTestItem()];
            const newItem = createTestItem({ id: 'different-id' });

            expect(isDuplicate(newItem, existing, 'direct')).toBe(true);
        });

        it('should detect duplicate by issue+currentGrade+notes in CLZ strategy', () => {
            const existing = [createTestItem({ notes: 'First Venom' })];
            const newItem = createTestItem({ notes: 'First Venom', potentialGrade: '8.0' }); // Different potential grade

            expect(isDuplicate(newItem, existing, 'clz')).toBe(true);
        });

        it('should not detect duplicate when notes differ in CLZ strategy', () => {
            const existing = [createTestItem({ notes: 'First Venom' })];
            const newItem = createTestItem({ notes: 'Different variant' });

            expect(isDuplicate(newItem, existing, 'clz')).toBe(false);
        });

        it('should not detect duplicate when issue differs', () => {
            const existing = [createTestItem({ issue: 'X-Men #1' })];
            const newItem = createTestItem({ issue: 'X-Men #2' });

            expect(isDuplicate(newItem, existing, 'direct')).toBe(false);
        });

        it('should not detect duplicate when grades differ', () => {
            const existing = [createTestItem({ currentGrade: '8.0' })];
            const newItem = createTestItem({ currentGrade: '9.0' });

            expect(isDuplicate(newItem, existing, 'direct')).toBe(false);
        });

        it('should handle empty existing items array', () => {
            const newItem = createTestItem();

            expect(isDuplicate(newItem, [], 'direct')).toBe(false);
        });
    });

    describe('findInternalDuplicates', () => {
        it('should find internal duplicates in items list', () => {
            const items = [
                createTestItem({ id: '1' }),
                createTestItem({ id: '2' }), // Duplicate of first
                createTestItem({ id: '3', issue: 'X-Men #1' }), // Not duplicate
                createTestItem({ id: '4' }) // Duplicate of first
            ];

            const duplicateIndices = findInternalDuplicates(items, 'direct');

            expect(duplicateIndices).toEqual([1, 3]);
        });

        it('should return empty array when no duplicates exist', () => {
            const items = [
                createTestItem({ issue: 'ASM #300' }),
                createTestItem({ issue: 'ASM #301' }),
                createTestItem({ issue: 'ASM #302' })
            ];

            const duplicateIndices = findInternalDuplicates(items, 'direct');

            expect(duplicateIndices).toEqual([]);
        });

        it('should handle empty items array', () => {
            const duplicateIndices = findInternalDuplicates([], 'direct');

            expect(duplicateIndices).toEqual([]);
        });

        it('should use CLZ strategy for duplicate detection', () => {
            const items = [
                createTestItem({ notes: 'Variant A', potentialGrade: '9.0' }),
                createTestItem({ notes: 'Variant A', potentialGrade: '9.4' }), // Same notes, different potential - CLZ considers duplicate
                createTestItem({ notes: 'Variant B', potentialGrade: '9.4' }) // Different notes - not duplicate
            ];

            const duplicateIndices = findInternalDuplicates(items, 'clz');

            expect(duplicateIndices).toEqual([1]);
        });
    });

    describe('deduplicateItems', () => {
        it('should remove duplicate items', () => {
            const items = [
                createTestItem({ id: '1' }),
                createTestItem({ id: '2' }), // Duplicate
                createTestItem({ id: '3', issue: 'X-Men #1' }), // Not duplicate
                createTestItem({ id: '4' }) // Duplicate
            ];

            const unique = deduplicateItems(items, 'direct');

            expect(unique).toHaveLength(2);
            expect(unique[0].id).toBe('1');
            expect(unique[1].id).toBe('3');
        });

        it('should preserve order of first occurrence', () => {
            const items = [
                createTestItem({ id: '1', issue: 'ASM #300' }),
                createTestItem({ id: '2', issue: 'X-Men #1' }),
                createTestItem({ id: '3', issue: 'ASM #300' }), // Duplicate of first
                createTestItem({ id: '4', issue: 'Hulk #181' })
            ];

            const unique = deduplicateItems(items, 'direct');

            expect(unique).toHaveLength(3);
            expect(unique[0].issue).toBe('ASM #300');
            expect(unique[1].issue).toBe('X-Men #1');
            expect(unique[2].issue).toBe('Hulk #181');
        });

        it('should handle empty array', () => {
            const unique = deduplicateItems([], 'direct');

            expect(unique).toEqual([]);
        });

        it('should handle all unique items', () => {
            const items = [
                createTestItem({ issue: 'ASM #300' }),
                createTestItem({ issue: 'ASM #301' }),
                createTestItem({ issue: 'ASM #302' })
            ];

            const unique = deduplicateItems(items, 'direct');

            expect(unique).toHaveLength(3);
        });

        it('should use collection strategy for ID-based deduplication', () => {
            const items = [
                createTestItem({ id: 'same-id', issue: 'ASM #300' }),
                createTestItem({ id: 'same-id', issue: 'X-Men #1' }), // Same ID, different issue
                createTestItem({ id: 'different-id', issue: 'Hulk #181' })
            ];

            const unique = deduplicateItems(items, 'collection');

            expect(unique).toHaveLength(2);
            expect(unique[0].id).toBe('same-id');
            expect(unique[1].id).toBe('different-id');
        });
    });
});
