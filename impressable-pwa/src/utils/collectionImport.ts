import type { CollectionItem } from '../types/collection';
import type { Defect } from '../types/nodeTypes';

/**
 * Represents a parsed CSV row with validation results
 */
export interface ParsedImportRow {
    rowNumber: number;
    raw: Record<string, string>;
    item: CollectionItem | null;
    errors: string[];
}

/**
 * Parses a defects string back into a Defect array
 * Format: "type:pressability;type:pressability"
 */
function parseDefectsString(defectsStr: string): Defect[] {
    if (!defectsStr || defectsStr.trim() === '') {
        return [];
    }

    const defects: Defect[] = [];
    const pairs = defectsStr.split(';');

    for (let i = 0; i < pairs.length; i++) {
        const pair = pairs[i].trim();
        if (!pair) continue;

        const [type, pressability] = pair.split(':');
        if (!type) continue;

        // Create a minimal Defect object
        // We don't have full defect data from CSV, so use defaults
        defects.push({
            id: `imported-${i}`,
            type: type.trim(),
            color_break: false,
            pressability: (pressability?.trim() as Defect['pressability']) || 'unknown',
            fix_method_category: 'pressing',
            safety_level: 'low',
            expected_grade_delta_min: 0,
            expected_grade_delta_max: 0.5,
            bbox: [0, 0, 0, 0],
            confidence: 0.5
        });
    }

    return defects;
}

/**
 * Parses a CSV string into rows with validation
 */
/**
 * Parses a CSV string into rows with validation
 * Handles quoted fields with newlines correctly
 */
export function parseCollectionCsv(csv: string): ParsedImportRow[] {
    const results: ParsedImportRow[] = [];
    const rows: string[][] = [];

    let currentRow: string[] = [];
    let currentField = '';
    let inQuotes = false;

    // Normalize line endings to \n for simpler parsing if needed, but character-by-character is better

    for (let i = 0; i < csv.length; i++) {
        const char = csv[i];
        const nextChar = csv[i + 1];

        if (char === '"') {
            if (inQuotes && nextChar === '"') {
                // Escaped quote
                currentField += '"';
                i++; // Skip next quote
            } else {
                // Toggle quote mode
                inQuotes = !inQuotes;
            }
        } else if (char === ',' && !inQuotes) {
            // End of field
            currentRow.push(currentField);
            currentField = '';
        } else if ((char === '\n' || char === '\r') && !inQuotes) {
            // End of row
            if (char === '\r' && nextChar === '\n') i++; // Handle CRLF

            currentRow.push(currentField);

            // Only add non-empty rows
            if (currentRow.some(field => field.trim() !== '')) {
                rows.push(currentRow);
            }

            currentRow = [];
            currentField = '';
        } else {
            currentField += char;
        }
    }

    // Handle last row if no newline at end
    if (currentRow.length > 0 || currentField !== '') {
        currentRow.push(currentField);
        if (currentRow.some(field => field.trim() !== '')) {
            rows.push(currentRow);
        }
    }

    if (rows.length === 0) {
        return results;
    }

    // Header row
    const headers = rows[0];

    // Data rows
    for (let i = 1; i < rows.length; i++) {
        const rowNumber = i + 1; // 1-indexed for user display
        const values = rows[i];

        // Create raw row data
        const raw: Record<string, string> = {};
        headers.forEach((header, index) => {
            raw[header] = values[index] || '';
        });

        // Validate and construct CollectionItem
        const errors: string[] = [];
        let item: CollectionItem | null = null;

        try {
            // Required fields validation
            const issue = raw.issue?.trim();
            const currentGrade = raw.currentGrade?.trim();
            const potentialGrade = raw.potentialGrade?.trim();
            const recommendation = raw.recommendation?.trim();

            if (!issue) {
                errors.push('Missing required field: issue');
            }
            if (!currentGrade) {
                errors.push('Missing required field: currentGrade');
            }
            if (!potentialGrade) {
                errors.push('Missing required field: potentialGrade');
            }
            if (!recommendation) {
                errors.push('Missing required field: recommendation');
            }

            // If missing required fields, skip this row
            if (errors.length > 0) {
                results.push({ rowNumber, raw, item: null, errors });
                continue;
            }

            // Parse numeric fields with defaults
            const estimatedProfit = parseFloat(raw.estimatedProfit) || 0;
            const currentValue = parseFloat(raw.currentValue) || 0;
            const potentialValue = parseFloat(raw.potentialValue) || 0;
            const dateAdded = parseInt(raw.dateAdded) || Date.now();
            const lastAnalyzed = parseInt(raw.lastAnalyzed) || Date.now();
            const pressabilityScore = parseFloat(raw.pressabilityScore) || 0;

            // Parse defects
            const defects = parseDefectsString(raw.defects || '');

            // Generate ID if missing (safe fallback)
            const id = raw.id?.trim() || (typeof crypto !== 'undefined' && crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2));

            // Validate recommendation enum
            const validRecommendations = ['press', 'sell_raw', 'list_raw', 'bulk_bin', 'hold', 'slab_candidate', 'unknown'];
            if (!validRecommendations.includes(recommendation)) {
                errors.push(`Invalid recommendation: ${recommendation}. Must be one of: ${validRecommendations.join(', ')}`);
            }

            // Map CollectionItem recommendation to RoiResult recommendation
            let roiRecommendation: 'slab_candidate' | 'list_raw' | 'bulk_bin' | 'unknown';
            if (recommendation === 'slab_candidate') {
                roiRecommendation = 'slab_candidate';
            } else if (recommendation === 'list_raw' || recommendation === 'sell_raw') {
                roiRecommendation = 'list_raw';
            } else if (recommendation === 'bulk_bin') {
                roiRecommendation = 'bulk_bin';
            } else {
                roiRecommendation = 'unknown';
            }

            // Construct CollectionItem
            item = {
                id,
                issue,
                filename: raw.filename?.trim() || undefined,
                currentGrade,
                potentialGrade,
                defects,
                pressabilityScore,
                roi: {
                    currentValue,
                    potentialValue,
                    estimatedProfit,
                    priceSource: 'static',
                    recommendation: roiRecommendation,
                    isStale: false,
                    currentGrade,
                    potentialGrade,
                    reasoningTags: []
                },
                currentPriceSource: null,
                potentialPriceSource: null,
                estimatedProfit,
                recommendation: recommendation as CollectionItem['recommendation'],
                dateAdded,
                lastAnalyzed,
                images: [],
                notes: raw.notes || ''
            };
        } catch (error) {
            errors.push(`Parse error: ${error instanceof Error ? error.message : String(error)}`);
        }

        results.push({ rowNumber, raw, item, errors });
    }

    return results;
}
