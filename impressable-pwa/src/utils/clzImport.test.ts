import { describe, it, expect } from 'vitest';
import { parseClzCsv, clzRowToCollectionItem, CLZ_COLUMNS } from './clzImport';

describe('clzImport', () => {
    describe('parseClzCsv', () => {
        it('should parse valid CLZ CSV with all rows successful', () => {
            const csv = `Series,Issue,Title,Grade,Value,Notes
Amazing Spider-Man,300,Amazing Spider-Man #300 (1st Venom),9.4,500,First appearance of Venom
X-Men,1,X-Men #1 (Origin),8.0,800,Key issue
Hulk,181,Incredible Hulk #181,7.5,1200,First Wolverine`;

            const parsed = parseClzCsv(csv);

            expect(parsed).toHaveLength(3);

            // All rows should be valid
            parsed.forEach(row => {
                expect(row.errors).toHaveLength(0);
                expect(row.item).toBeTruthy();
            });

            // Check first row details
            expect(parsed[0].item?.issue).toBe('Amazing Spider-Man #300');
            expect(parsed[0].item?.currentGrade).toBe('9.4');
            expect(parsed[0].item?.potentialGrade).toBe('9.4'); // Same as current
            expect(parsed[0].item?.roi?.currentValue).toBe(500);
            expect(parsed[0].item?.roi?.potentialValue).toBe(500);
            expect(parsed[0].item?.notes).toBe('First appearance of Venom');
        });

        it('should combine Series and Issue into issue field', () => {
            const csv = `Series,Issue,Grade
Amazing Spider-Man,300,9.4
X-Men,1,8.0`;

            const parsed = parseClzCsv(csv);

            expect(parsed[0].item?.issue).toBe('Amazing Spider-Man #300');
            expect(parsed[1].item?.issue).toBe('X-Men #1');
        });

        it('should handle case-insensitive column names', () => {
            const csv = `series,issue,grade,value,notes
Amazing Spider-Man,300,9.4,500,Test notes`;

            const parsed = parseClzCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].errors).toHaveLength(0);
            expect(parsed[0].item?.issue).toBe('Amazing Spider-Man #300');
            expect(parsed[0].item?.currentGrade).toBe('9.4');
            expect(parsed[0].item?.roi?.currentValue).toBe(500);
            expect(parsed[0].item?.notes).toBe('Test notes');
        });

        it('should report errors for missing Series', () => {
            const csv = `Series,Issue,Grade
,300,9.4`;

            const parsed = parseClzCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].errors).toContain('Missing required field: Series');
            expect(parsed[0].item).toBeNull();
        });

        it('should report errors for missing Issue', () => {
            const csv = `Series,Issue,Grade
Amazing Spider-Man,,9.4`;

            const parsed = parseClzCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].errors).toContain('Missing required field: Issue');
            expect(parsed[0].item).toBeNull();
        });

        it('should report errors for missing Grade', () => {
            const csv = `Series,Issue,Grade
Amazing Spider-Man,300,`;

            const parsed = parseClzCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].errors).toContain('Missing required field: Grade');
            expect(parsed[0].item).toBeNull();
        });

        it('should handle missing Value gracefully (default to 0)', () => {
            const csv = `Series,Issue,Grade,Value
Amazing Spider-Man,300,9.4,`;

            const parsed = parseClzCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].errors).toHaveLength(0);
            expect(parsed[0].item?.roi?.currentValue).toBe(0);
        });

        it('should handle invalid Value gracefully (default to 0)', () => {
            const csv = `Series,Issue,Grade,Value
Amazing Spider-Man,300,9.4,NotANumber`;

            const parsed = parseClzCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].errors).toHaveLength(0);
            expect(parsed[0].item?.roi?.currentValue).toBe(0);
        });

        it('should set recommendation to unknown', () => {
            const csv = `Series,Issue,Grade
Amazing Spider-Man,300,9.4`;

            const parsed = parseClzCsv(csv);

            expect(parsed[0].item?.recommendation).toBe('unknown');
            expect(parsed[0].item?.roi?.recommendation).toBe('unknown');
        });

        it('should set estimatedProfit to 0', () => {
            const csv = `Series,Issue,Grade,Value
Amazing Spider-Man,300,9.4,500`;

            const parsed = parseClzCsv(csv);

            expect(parsed[0].item?.estimatedProfit).toBe(0);
            expect(parsed[0].item?.roi?.estimatedProfit).toBe(0);
        });

        it('should set potentialGrade same as currentGrade', () => {
            const csv = `Series,Issue,Grade
Amazing Spider-Man,300,9.4`;

            const parsed = parseClzCsv(csv);

            expect(parsed[0].item?.currentGrade).toBe('9.4');
            expect(parsed[0].item?.potentialGrade).toBe('9.4');
        });

        it('should set potentialValue same as currentValue', () => {
            const csv = `Series,Issue,Grade,Value
Amazing Spider-Man,300,9.4,500`;

            const parsed = parseClzCsv(csv);

            expect(parsed[0].item?.roi?.currentValue).toBe(500);
            expect(parsed[0].item?.roi?.potentialValue).toBe(500);
        });

        it('should initialize empty defects array', () => {
            const csv = `Series,Issue,Grade
Amazing Spider-Man,300,9.4`;

            const parsed = parseClzCsv(csv);

            expect(parsed[0].item?.defects).toEqual([]);
        });

        it('should initialize empty images array', () => {
            const csv = `Series,Issue,Grade
Amazing Spider-Man,300,9.4`;

            const parsed = parseClzCsv(csv);

            expect(parsed[0].item?.images).toEqual([]);
        });

        it('should set priceSource based on value', () => {
            const csv = `Series,Issue,Grade,Value
Amazing Spider-Man,300,9.4,500
X-Men,1,8.0,0
Hulk,181,7.5,`;

            const parsed = parseClzCsv(csv);

            expect(parsed[0].item?.roi?.priceSource).toBe('static'); // Has value
            expect(parsed[1].item?.roi?.priceSource).toBe('none'); // Value is 0
            expect(parsed[2].item?.roi?.priceSource).toBe('none'); // No value
        });

        it('should handle empty CSV gracefully', () => {
            const csv = '';
            const parsed = parseClzCsv(csv);
            expect(parsed).toHaveLength(0);
        });

        it('should handle CSV with only headers', () => {
            const csv = `Series,Issue,Grade`;
            const parsed = parseClzCsv(csv);
            expect(parsed).toHaveLength(0);
        });

        it('should handle quoted fields with commas', () => {
            const csv = `Series,Issue,Grade,Notes
"Amazing Spider-Man, Volume 1",300,9.4,"First Venom, key issue"`;

            const parsed = parseClzCsv(csv);

            expect(parsed).toHaveLength(1);
            expect(parsed[0].item?.issue).toBe('Amazing Spider-Man, Volume 1 #300');
            expect(parsed[0].item?.notes).toBe('First Venom, key issue');
        });
    });

    describe('clzRowToCollectionItem', () => {
        it('should convert valid ClzParsedRow to CollectionItem', () => {
            const row = {
                rowNumber: 2,
                raw: {},
                item: {
                    issue: 'Amazing Spider-Man #300',
                    currentGrade: '9.4',
                    potentialGrade: '9.4',
                    roi: {
                        currentValue: 500,
                        potentialValue: 500,
                        estimatedProfit: 0,
                        priceSource: 'static' as const,
                        recommendation: 'unknown' as const,
                        isStale: false
                    },
                    recommendation: 'unknown' as const,
                    notes: 'Test'
                },
                errors: []
            };

            const item = clzRowToCollectionItem(row);

            expect(item).toBeTruthy();
            expect(item?.id).toBeTruthy();
            expect(item?.id).toMatch(/^[a-f0-9-]+$/); // UUID pattern
            expect(item?.issue).toBe('Amazing Spider-Man #300');
            expect(item?.currentGrade).toBe('9.4');
            expect(item?.notes).toBe('Test');
        });

        it('should assign unique UUID for id', () => {
            const row = {
                rowNumber: 2,
                raw: {},
                item: {
                    issue: 'Test #1',
                    currentGrade: '8.0',
                    potentialGrade: '8.0'
                },
                errors: []
            };

            const item1 = clzRowToCollectionItem(row);
            const item2 = clzRowToCollectionItem(row);

            expect(item1?.id).toBeTruthy();
            expect(item2?.id).toBeTruthy();
            expect(item1?.id).not.toBe(item2?.id); // Different UUIDs
        });

        it('should return null for rows with errors', () => {
            const row = {
                rowNumber: 2,
                raw: {},
                item: null,
                errors: ['Missing required field: Series']
            };

            const item = clzRowToCollectionItem(row);

            expect(item).toBeNull();
        });

        it('should fill all required CollectionItem fields', () => {
            const row = {
                rowNumber: 2,
                raw: {},
                item: {
                    issue: 'Test #1',
                    currentGrade: '8.0',
                    potentialGrade: '8.0',
                    defects: [],
                    pressabilityScore: 0,
                    roi: {
                        currentValue: 100,
                        potentialValue: 100,
                        estimatedProfit: 0,
                        priceSource: 'static' as const,
                        recommendation: 'unknown' as const,
                        isStale: false
                    },
                    currentPriceSource: null,
                    potentialPriceSource: null,
                    estimatedProfit: 0,
                    recommendation: 'unknown' as const,
                    dateAdded: Date.now(),
                    lastAnalyzed: Date.now(),
                    images: [],
                    notes: ''
                },
                errors: []
            };

            const item = clzRowToCollectionItem(row);

            expect(item).toBeTruthy();
            expect(item?.id).toBeTruthy();
            expect(item?.issue).toBeTruthy();
            expect(item?.currentGrade).toBeTruthy();
            expect(item?.potentialGrade).toBeTruthy();
            expect(item?.defects).toEqual([]);
            expect(item?.roi).toBeTruthy();
            expect(item?.images).toEqual([]);
        });
    });

    describe('CLZ_COLUMNS constants', () => {
        it('should have all expected column names', () => {
            expect(CLZ_COLUMNS.series).toBe('Series');
            expect(CLZ_COLUMNS.issue).toBe('Issue');
            expect(CLZ_COLUMNS.grade).toBe('Grade');
            expect(CLZ_COLUMNS.value).toBe('Value');
            expect(CLZ_COLUMNS.notes).toBe('Notes');
        });
    });
});
