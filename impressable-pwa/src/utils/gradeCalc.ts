import { Defect } from '../types/nodeTypes';

// Deduction weights
const SEVERITY_DEDUCTIONS: Record<string, number> = {
    'critical': 1.5,
    'major': 0.5,
    'moderate': 0.2,
    'minor': 0.1,
    'trivial': 0.05,
    'no_defect': 0.0
};

// Default deduction if severity is missing or unknown
const DEFAULT_DEDUCTION = 0.1;

// Maximum deduction cap per single defect type usage? 
// For now, we will just sum them up, but clamp the final grade.

/**
 * Calculates a dynamic grade based on the list of defects and their severities.
 * Starts at 10.0 and subtracts points.
 * 
 * @param defects List of defects on the comic
 * @returns Calculated grade as a string (e.g. "8.0")
 */
export function calculateDynamicGrade(defects: Defect[]): string {
    let currentGrade = 10.0;

    // Sort defects by severity intensity (optional, but good for debugging breakdown)

    for (const defect of defects) {
        // If it's a "no_defect" tag (sometimes used for clearing), skip
        if ((defect.severity as string) === 'no_defect') continue;

        let deduction = 0;

        if (defect.severity && SEVERITY_DEDUCTIONS[defect.severity] !== undefined) {
            deduction = SEVERITY_DEDUCTIONS[defect.severity];
        } else {
            // Fallback based on confidence or type? 
            // If manual annotation has no severity, assume moderate.
            deduction = DEFAULT_DEDUCTION;
        }

        // Special handling for specific types could go here
        // e.g. "Missing Page" -> Max grade 1.0 (Critical implies high deduction, but maybe cap?)
        if (defect.type.toLowerCase().includes('missing page')) {
            // Hard cap or massive deduction
            deduction = Math.max(deduction, 4.0);
        }

        currentGrade -= deduction;
    }

    // Floors
    // Ensure we don't go below 0.5 (lowest CGC grade usually)
    if (currentGrade < 0.5) currentGrade = 0.5;

    // Round to nearest 0.5? Or 0.1? 
    // CGC scale: 10.0, 9.9, 9.8, 9.6, 9.4, 9.2, 9.0, 8.5, 8.0, 7.5...
    // For simplicity, let's round to nearest 0.1 for now, or match standard scale.
    // Standard Scale: 0.5, 1.0, 1.5, 1.8, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5, 6.0, 6.5, 7.0, 7.5, 8.0, 8.5, 9.0, 9.2, 9.4, 9.6, 9.8, 9.9, 10.0

    return snapToStandardGrade(currentGrade);
}

const STANDARD_GRADES = [
    0.5, 1.0, 1.5, 1.8, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5,
    6.0, 6.5, 7.0, 7.5, 8.0, 8.5, 9.0, 9.2, 9.4, 9.6, 9.8, 9.9, 10.0
];

function snapToStandardGrade(raw: number): string {
    // "Price is Right" logic: Find highest grade <= raw
    let snapped = 0.5;
    for (const g of STANDARD_GRADES) {
        if (g <= raw + 0.05) { // Small epsilon for float errors
            snapped = g;
        } else {
            break;
        }
    }

    // Special formatting
    if (snapped === 10) return "10.0";
    if (snapped === 0.5) return "0.5";
    return snapped.toFixed(1);
}
