import type { CollectionItem } from '../types/collection';

/**
 * CSV Export Schema Documentation
 * ================================
 * This schema is STABLE and will be used for future import functionality.
 * 
 * Required columns (in order):
 * 1. id - UUID
 * 2. issue - Comic issue identifier (e.g., "Amazing Spider-Man #300")
 * 3. currentGrade - Current grade (e.g., "4.0")
 * 4. potentialGrade - Potential grade after pressing (e.g., "6.0")
 * 5. estimatedProfit - Estimated profit in dollars
 * 6. recommendation - Recommendation (press, sell_raw, list_raw, bulk_bin, hold, slab_candidate, unknown)
 * 7. currentValue - Current estimated value (from roi.currentValue)
 * 8. potentialValue - Potential estimated value (from roi.potentialValue)
 * 9. dateAdded - Epoch milliseconds
 * 10. lastAnalyzed - Epoch milliseconds
 * 11. filename - Optional original filename
 * 
 * Optional columns:
 * 12. defects - Stringified defect summary (e.g., "spine_ticks:2;corner_dings:1")
 * 13. pressabilityScore - Numeric score 0-100
 * 14. notes - User notes
 */

export interface CollectionCsvRow {
    id: string;
    issue: string;
    currentGrade: string;
    potentialGrade: string;
    estimatedProfit: number;
    recommendation: string;
    currentValue: number;
    potentialValue: number;
    dateAdded: number;
    lastAnalyzed: number;
    filename: string;
    defects: string;
    pressabilityScore: number;
    notes: string;
}

/**
 * Flattens a CollectionItem into a CSV row structure
 */
export function mapCollectionItemToCsvRow(item: CollectionItem): CollectionCsvRow {
    // Flatten defects array into a stringified summary
    // Format: "defect_type:pressability;defect_type:pressability"
    const defectSummary = item.defects
        .map(d => `${d.type}:${d.pressability}`)
        .join(';');

    return {
        id: item.id,
        issue: item.issue,
        currentGrade: item.currentGrade,
        potentialGrade: item.potentialGrade,
        estimatedProfit: item.estimatedProfit,
        recommendation: item.recommendation,
        currentValue: item.roi.currentValue,
        potentialValue: item.roi.potentialValue,
        dateAdded: item.dateAdded,
        lastAnalyzed: item.lastAnalyzed,
        filename: item.filename || '',
        defects: defectSummary,
        pressabilityScore: item.pressabilityScore,
        notes: item.notes
    };
}

/**
 * Escapes a field value for CSV according to RFC 4180
 * - If value contains comma, quote, or newline, wrap in quotes
 * - Escape internal quotes by doubling them
 */
function escapeCsvField(value: string | number): string {
    const strValue = String(value);

    // Check if field needs escaping
    if (strValue.includes(',') || strValue.includes('"') || strValue.includes('\n') || strValue.includes('\r')) {
        // Escape quotes by doubling them
        const escaped = strValue.replace(/"/g, '""');
        return `"${escaped}"`;
    }

    return strValue;
}

/**
 * Converts an array of CSV rows to a CSV string with proper escaping
 */
export function toCsv(rows: CollectionCsvRow[]): string {
    // Define column headers in order
    const headers: (keyof CollectionCsvRow)[] = [
        'id',
        'issue',
        'currentGrade',
        'potentialGrade',
        'estimatedProfit',
        'recommendation',
        'currentValue',
        'potentialValue',
        'dateAdded',
        'lastAnalyzed',
        'filename',
        'defects',
        'pressabilityScore',
        'notes'
    ];

    // Create header row
    const headerRow = headers.join(',');

    // Create data rows
    const dataRows = rows.map(row => {
        return headers
            .map(header => escapeCsvField(row[header]))
            .join(',');
    });

    return [headerRow, ...dataRows].join('\n');
}

/**
 * Converts CollectionItems to pretty-printed JSON
 */
export function toJson(items: CollectionItem[]): string {
    return JSON.stringify(items, null, 2);
}
