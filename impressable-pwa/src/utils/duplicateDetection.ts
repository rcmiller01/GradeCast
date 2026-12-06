import type { CollectionItem } from '../types/collection';

/**
 * Duplicate Detection Strategies
 * 
 * Different import sources use different duplicate detection rules:
 * - Collection CSV: Match by ID (if present) or issue+grades
 * - CLZ Import: Match by issue+currentGrade+notes
 * - Direct save: Match by issue+currentGrade+potentialGrade
 */

export type DuplicateStrategy = 'collection' | 'clz' | 'direct';

/**
 * Check if an item is a duplicate based on the given strategy
 */
export function isDuplicate(
    item: CollectionItem,
    existingItems: CollectionItem[],
    strategy: DuplicateStrategy = 'direct'
): boolean {
    return existingItems.some(existing => {
        switch (strategy) {
            case 'collection':
                // Collection CSV: Check ID first, then fall back to issue+grades
                if (item.id && existing.id === item.id) {
                    return true;
                }
                return (
                    existing.issue === item.issue &&
                    existing.currentGrade === item.currentGrade &&
                    existing.potentialGrade === item.potentialGrade
                );

            case 'clz':
                // CLZ Import: Match by issue+currentGrade (no potentialGrade since CLZ doesn't have it)
                // Also consider notes to distinguish variants
                return (
                    existing.issue === item.issue &&
                    existing.currentGrade === item.currentGrade &&
                    existing.notes === item.notes
                );

            case 'direct':
            default:
                // Direct save from analysis: Match by issue+both grades
                return (
                    existing.issue === item.issue &&
                    existing.currentGrade === item.currentGrade &&
                    existing.potentialGrade === item.potentialGrade
                );
        }
    });
}

/**
 * Find duplicate items within a list (internal duplicates)
 * Returns indices of duplicate items
 */
export function findInternalDuplicates(
    items: CollectionItem[],
    strategy: DuplicateStrategy = 'direct'
): number[] {
    const duplicateIndices: number[] = [];
    const seen = new Set<string>();

    items.forEach((item, index) => {
        const key = getDuplicateKey(item, strategy);
        if (seen.has(key)) {
            duplicateIndices.push(index);
        } else {
            seen.add(key);
        }
    });

    return duplicateIndices;
}

/**
 * Generate a unique key for duplicate detection
 */
function getDuplicateKey(item: CollectionItem, strategy: DuplicateStrategy): string {
    switch (strategy) {
        case 'collection':
            return item.id || `${item.issue}|${item.currentGrade}|${item.potentialGrade}`;

        case 'clz':
            return `${item.issue}|${item.currentGrade}|${item.notes}`;

        case 'direct':
        default:
            return `${item.issue}|${item.currentGrade}|${item.potentialGrade}`;
    }
}

/**
 * Filter out duplicates from a list of items
 * Returns only unique items based on strategy
 */
export function deduplicateItems(
    items: CollectionItem[],
    strategy: DuplicateStrategy = 'direct'
): CollectionItem[] {
    const seen = new Set<string>();
    return items.filter(item => {
        const key = getDuplicateKey(item, strategy);
        if (seen.has(key)) {
            return false;
        }
        seen.add(key);
        return true;
    });
}
