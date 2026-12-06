import type { CollectionItem } from '../types/collection';

/**
 * CLZ Column Name Constants
 * Update these if CLZ export format changes
 */
export const CLZ_COLUMNS = {
    series: 'Series',
    issue: 'Issue',
    title: 'Title',
    grade: 'Grade',
    value: 'Value',
    purchasePrice: 'Purchase Price',
    notes: 'Notes',
    key: 'Key',
    coverDate: 'Cover Date',
    publicationYear: 'Publication Year'
} as const;

/**
 * Represents a parsed CLZ CSV row with validation results
 */
export interface ClzParsedRow {
    rowNumber: number;
    raw: Record<string, string>;
    item: Partial<CollectionItem> | null;
    errors: string[];
}

/**
 * Normalizes a header name for comparison (trim, lowercase)
 */
function normalizeHeader(header: string): string {
    return header.trim().toLowerCase();
}

/**
 * Finds a CLZ column value by trying multiple possible column names
 */
function findColumnValue(raw: Record<string, string>, ...possibleNames: string[]): string | undefined {
    for (const name of possibleNames) {
        const normalized = normalizeHeader(name);
        for (const [key, value] of Object.entries(raw)) {
            if (normalizeHeader(key) === normalized) {
                return value;
            }
        }
    }
    return undefined;
}

/**
 * Parses a CLZ CSV export into rows with validation
 */
export function parseClzCsv(csv: string): ClzParsedRow[] {
    const results: ClzParsedRow[] = [];

    // Split into lines
    const lines = csv.split(/\r?\n/).filter(line => line.trim());

    if (lines.length === 0) {
        return results;
    }

    // Parse header row
    const headerLine = lines[0];
    const headers = parseCSVLine(headerLine);

    // Parse data rows
    for (let i = 1; i < lines.length; i++) {
        const rowNumber = i + 1; // 1-indexed for user display
        const line = lines[i];
        const values = parseCSVLine(line);

        // Create raw row data
        const raw: Record<string, string> = {};
        headers.forEach((header, index) => {
            raw[header] = values[index] || '';
        });

        // Validate and construct Partial<CollectionItem>
        const errors: string[] = [];
        let item: Partial<CollectionItem> | null = null;

        try {
            // Extract CLZ fields (case-insensitive search)
            const series = findColumnValue(raw, CLZ_COLUMNS.series)?.trim();
            const issueNum = findColumnValue(raw, CLZ_COLUMNS.issue)?.trim();
            // const title = findColumnValue(raw, CLZ_COLUMNS.title)?.trim(); // Reserved for future use
            const grade = findColumnValue(raw, CLZ_COLUMNS.grade)?.trim();
            const value = findColumnValue(raw, CLZ_COLUMNS.value)?.trim();
            const notes = findColumnValue(raw, CLZ_COLUMNS.notes, CLZ_COLUMNS.key)?.trim() || '';

            // Validate required fields
            if (!series) {
                errors.push('Missing required field: Series');
            }
            if (!issueNum) {
                errors.push('Missing required field: Issue');
            }
            if (!grade) {
                errors.push('Missing required field: Grade');
            }

            // If missing required fields, skip this row
            if (errors.length > 0) {
                results.push({ rowNumber, raw, item: null, errors });
                continue;
            }

            // Build issue string: "Series #Issue"
            const issue = `${series} #${issueNum}`;

            // Parse value (default to 0)
            const currentValue = parseFloat(value || '0') || 0;

            // Create partial CollectionItem (will be completed by clzRowToCollectionItem)
            item = {
                issue,
                filename: undefined,
                currentGrade: grade,
                potentialGrade: grade, // Same as current (no pressing analysis)
                defects: [], // No defect data from CLZ
                pressabilityScore: 0, // No pressability analysis
                roi: {
                    currentValue,
                    potentialValue: currentValue, // Same as current
                    estimatedProfit: 0, // No ROI computation
                    priceSource: currentValue > 0 ? 'static' : 'none',
                    recommendation: 'unknown', // No analysis
                    isStale: false,
                    currentGrade: grade || 'Unknown',
                    potentialGrade: grade || 'Unknown',
                    reasoningTags: []
                },
                currentPriceSource: null,
                potentialPriceSource: null,
                estimatedProfit: 0,
                recommendation: 'unknown',
                dateAdded: Date.now(),
                lastAnalyzed: Date.now(),
                images: [], // No images from CLZ
                notes
            };
        } catch (error) {
            errors.push(`Parse error: ${error instanceof Error ? error.message : String(error)}`);
        }

        results.push({ rowNumber, raw, item, errors });
    }

    return results;
}

/**
 * Converts a validated ClzParsedRow to a complete CollectionItem
 */
export function clzRowToCollectionItem(row: ClzParsedRow): CollectionItem | null {
    if (!row.item || row.errors.length > 0) {
        return null;
    }

    // Assign UUID and ensure all required fields are present
    const item: CollectionItem = {
        id: crypto.randomUUID(),
        issue: row.item.issue || 'Unknown Issue',
        filename: row.item.filename,
        currentGrade: row.item.currentGrade || 'Unknown',
        potentialGrade: row.item.potentialGrade || row.item.currentGrade || 'Unknown',
        defects: row.item.defects || [],
        pressabilityScore: row.item.pressabilityScore || 0,
        roi: row.item.roi || {
            currentValue: 0,
            potentialValue: 0,
            estimatedProfit: 0,
            priceSource: 'none',
            recommendation: 'unknown',
            isStale: false,
            currentGrade: row.item.currentGrade || 'Unknown',
            potentialGrade: row.item.potentialGrade || row.item.currentGrade || 'Unknown',
            reasoningTags: []
        },
        currentPriceSource: row.item.currentPriceSource || null,
        potentialPriceSource: row.item.potentialPriceSource || null,
        estimatedProfit: row.item.estimatedProfit || 0,
        recommendation: row.item.recommendation || 'unknown',
        dateAdded: row.item.dateAdded || Date.now(),
        lastAnalyzed: row.item.lastAnalyzed || Date.now(),
        images: row.item.images || [],
        notes: row.item.notes || ''
    };

    return item;
}

/**
 * Parses a single CSV line handling quoted fields
 * RFC 4180 compliant (reused from collectionImport)
 */
function parseCSVLine(line: string): string[] {
    const result: string[] = [];
    let current = '';
    let inQuotes = false;

    for (let i = 0; i < line.length; i++) {
        const char = line[i];
        const nextChar = line[i + 1];

        if (char === '"') {
            if (inQuotes && nextChar === '"') {
                // Escaped quote
                current += '"';
                i++; // Skip next quote
            } else {
                // Toggle quote mode
                inQuotes = !inQuotes;
            }
        } else if (char === ',' && !inQuotes) {
            // End of field
            result.push(current);
            current = '';
        } else {
            current += char;
        }
    }

    // Push final field
    result.push(current);

    return result;
}
