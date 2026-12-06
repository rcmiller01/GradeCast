import { describe, it, expect } from 'vitest';
import { mapCollectionItemToCsvRow, toCsv, toJson } from './collectionExport';
import type { CollectionItem } from '../types/collection';
import type { Defect } from '../types/nodeTypes';

describe('collectionExport', () => {
    // Helper to create a test CollectionItem
    const createTestItem = (overrides?: Partial<CollectionItem>): CollectionItem => {
        const defect: Defect = {
            id: '1',
            type: 'corner_crease',
            color_break: false,
            pressability: 'high',
            fix_method_category: 'pressing',
            safety_level: 'low',
            expected_grade_delta_min: 0.5, expected_grade_delta_max: 1.0,
            bbox: [0, 0, 100, 100],
            confidence: 0.95
        };

        return {
            id: 'test-id-123',
            issue: 'Amazing Spider-Man #300',
            filename: 'asm_300.jpg',
            currentGrade: '8.0',
            potentialGrade: '9.0',
            defects: [defect],
            pressabilityScore: 85,
            roi: {
                currentValue: 500,
                potentialValue: 800,
                estimatedProfit: 200,
                priceSource: 'static',
                recommendation: 'slab_candidate',
                isStale: false,
                currentGrade: '8.0',
                potentialGrade: '9.0',
                reasoningTags: []
            },
            currentPriceSource: null,
            potentialPriceSource: null,
            estimatedProfit: 200,
            recommendation: 'slab_candidate',
            dateAdded: 1638316800000, // 2021-12-01 00:00:00 UTC
            lastAnalyzed: 1638403200000, // 2021-12-02 00:00:00 UTC
            images: ['data:image/png;base64,abc123'],
            notes: 'First appearance of Venom',
            ...overrides
        };
    };

    describe('mapCollectionItemToCsvRow', () => {
        it('should correctly flatten CollectionItem to CSV row', () => {
            const item = createTestItem();
            const row = mapCollectionItemToCsvRow(item);

            expect(row.id).toBe('test-id-123');
            expect(row.issue).toBe('Amazing Spider-Man #300');
            expect(row.currentGrade).toBe('8.0');
            expect(row.potentialGrade).toBe('9.0');
            expect(row.estimatedProfit).toBe(200);
            expect(row.recommendation).toBe('slab_candidate');
            expect(row.currentValue).toBe(500);
            expect(row.potentialValue).toBe(800);
            expect(row.dateAdded).toBe(1638316800000);
            expect(row.lastAnalyzed).toBe(1638403200000);
            expect(row.filename).toBe('asm_300.jpg');
            expect(row.pressabilityScore).toBe(85);
            expect(row.notes).toBe('First appearance of Venom');
        });

        it('should correctly format defects array as stringified summary', () => {
            const defect1: Defect = {
                id: '1',
                type: 'spine_tick',
                color_break: false,
                pressability: 'medium',
                fix_method_category: 'pressing',
                safety_level: 'low',
                expected_grade_delta_min: 0.5, expected_grade_delta_max: 1.0,
                bbox: [0, 0, 50, 50],
                confidence: 0.9
            };

            const defect2: Defect = {
                id: '2',
                type: 'corner_ding',
                color_break: true,
                pressability: 'low',
                fix_method_category: 'professional',
                safety_level: 'high',
                expected_grade_delta_min: 0.2, expected_grade_delta_max: 0.5,
                bbox: [50, 50, 100, 100],
                confidence: 0.85
            };

            const item = createTestItem({ defects: [defect1, defect2] });
            const row = mapCollectionItemToCsvRow(item);

            expect(row.defects).toBe('spine_tick:medium;corner_ding:low');
        });

        it('should handle missing filename and notes', () => {
            const item = createTestItem({ filename: undefined, notes: '' });
            const row = mapCollectionItemToCsvRow(item);

            expect(row.filename).toBe('');
            expect(row.notes).toBe('');
        });

        it('should handle empty defects array', () => {
            const item = createTestItem({ defects: [] });
            const row = mapCollectionItemToCsvRow(item);

            expect(row.defects).toBe('');
        });
    });

    describe('toCsv', () => {
        it('should include header row with all column names', () => {
            const rows = [mapCollectionItemToCsvRow(createTestItem())];
            const csv = toCsv(rows);

            const lines = csv.split('\n');
            expect(lines[0]).toBe(
                'id,issue,currentGrade,potentialGrade,estimatedProfit,recommendation,currentValue,potentialValue,dateAdded,lastAnalyzed,filename,defects,pressabilityScore,notes'
            );
        });

        it('should properly escape fields containing commas', () => {
            const item = createTestItem({
                issue: 'Amazing Spider-Man #300, First Venom'
            });
            const rows = [mapCollectionItemToCsvRow(item)];
            const csv = toCsv(rows);

            expect(csv).toContain('"Amazing Spider-Man #300, First Venom"');
        });

        it('should properly escape fields containing quotes', () => {
            const item = createTestItem({
                notes: 'Owner said "Mint condition"'
            });
            const rows = [mapCollectionItemToCsvRow(item)];
            const csv = toCsv(rows);

            // Quotes should be doubled and field wrapped in quotes
            expect(csv).toContain('"Owner said ""Mint condition"""');
        });

        it('should properly escape fields containing newlines', () => {
            const item = createTestItem({
                notes: 'Line 1\nLine 2'
            });
            const rows = [mapCollectionItemToCsvRow(item)];
            const csv = toCsv(rows);

            expect(csv).toContain('"Line 1\nLine 2"');
        });

        it('should handle empty array (header row only)', () => {
            const csv = toCsv([]);
            expect(csv).toBe(
                'id,issue,currentGrade,potentialGrade,estimatedProfit,recommendation,currentValue,potentialValue,dateAdded,lastAnalyzed,filename,defects,pressabilityScore,notes'
            );
        });

        it('should handle multiple rows', () => {
            const item1 = createTestItem({
                id: 'item-1',
                issue: 'Amazing Spider-Man #1'
            });
            const item2 = createTestItem({
                id: 'item-2',
                issue: 'X-Men #1'
            });
            const rows = [
                mapCollectionItemToCsvRow(item1),
                mapCollectionItemToCsvRow(item2)
            ];
            const csv = toCsv(rows);

            const lines = csv.split('\n');
            expect(lines.length).toBe(3); // 1 header + 2 data rows
            expect(lines[1]).toContain('item-1');
            expect(lines[1]).toContain('Amazing Spider-Man #1');
            expect(lines[2]).toContain('item-2');
            expect(lines[2]).toContain('X-Men #1');
        });
    });

    describe('toJson', () => {
        it('should produce valid JSON', () => {
            const items = [createTestItem()];
            const json = toJson(items);

            expect(() => JSON.parse(json)).not.toThrow();
        });

        it('should pretty-print with 2-space indentation', () => {
            const items = [createTestItem()];
            const json = toJson(items);

            // Check for indentation
            expect(json).toContain('  "id"');
            expect(json).toContain('  "issue"');
        });

        it('should preserve all fields from CollectionItem', () => {
            const item = createTestItem();
            const items = [item];
            const json = toJson(items);
            const parsed = JSON.parse(json);

            expect(parsed[0].id).toBe(item.id);
            expect(parsed[0].issue).toBe(item.issue);
            expect(parsed[0].currentGrade).toBe(item.currentGrade);
            expect(parsed[0].potentialGrade).toBe(item.potentialGrade);
            expect(parsed[0].defects).toEqual(item.defects);
            expect(parsed[0].roi).toEqual(item.roi);
        });

        it('should handle empty array', () => {
            const json = toJson([]);
            expect(json).toBe('[]');
        });

        it('should handle multiple items', () => {
            const item1 = createTestItem({ id: 'item-1' });
            const item2 = createTestItem({ id: 'item-2' });
            const json = toJson([item1, item2]);
            const parsed = JSON.parse(json);

            expect(parsed.length).toBe(2);
            expect(parsed[0].id).toBe('item-1');
            expect(parsed[1].id).toBe('item-2');
        });
    });
});
