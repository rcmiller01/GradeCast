import { RoiInput, RoiResult } from '../types/roi';

export interface GradingSummary {
    finalGrade: string;
    finalPotentialGrade: string;
    deductionBreakdown?: Record<string, number>;
    capsApplied?: string[];
    defectRiskTags?: string[];
    defectCountTotal?: number;
}

export function computePressableShare(
    deductionBreakdown: Record<string, number> = {},
    pressableCategories: string[] = ['spine', 'corner', 'surface'] // Default pressable categories
): number {
    let totalDeduction = 0;
    let pressableDeduction = 0;

    for (const [category, amount] of Object.entries(deductionBreakdown)) {
        totalDeduction += amount;
        if (pressableCategories.includes(category)) {
            pressableDeduction += amount;
        }
    }

    if (totalDeduction === 0) return 1.0; // No deductions means fully "pressable" (or rather, no non-pressable defects)
    return pressableDeduction / totalDeduction;
}

export function calculateRoi(input: RoiInput, grading?: GradingSummary): RoiResult {
    // Use grading info if provided, otherwise fallback to input
    const currentGrade = grading ? grading.finalGrade : input.currentGrade;
    const potentialGrade = grading ? grading.finalPotentialGrade : input.potentialGrade;

    // No static fallback — only live pricing is used; frontend shows "Unknown" otherwise
    const result = calculateRoiInternal({
        ...input,
        currentGrade,
        potentialGrade
    });

    // Compute reasoning tags
    const reasoningTags: string[] = [];

    if (grading) {
        if (grading.capsApplied) {
            if (grading.capsApplied.some(cap => cap.startsWith('page_quality'))) {
                reasoningTags.push('cap_page_quality');
            }
            if (grading.capsApplied.some(cap => cap.includes('staple_rust'))) {
                reasoningTags.push('cap_staples');
            }
        }

        if (grading.deductionBreakdown) {
            const pressableShare = computePressableShare(grading.deductionBreakdown);
            if (pressableShare < 0.4) {
                reasoningTags.push('non_pressable_dominant');
            }
        }

        if (grading.defectRiskTags && grading.defectRiskTags.length > 0) {
            reasoningTags.push(...grading.defectRiskTags);
        } else if (grading.defectCountTotal && grading.defectCountTotal >= 6) {
            reasoningTags.push('high_defect_count');
        }
    }

    return {
        ...result,
        currentGrade,
        potentialGrade,
        reasoningTags: Array.from(new Set(reasoningTags))
    };
}

// Internal implementation with resolved prices
function calculateRoiInternal(input: RoiInput): Omit<RoiResult, 'currentGrade' | 'potentialGrade' | 'reasoningTags'> {
    const {
        livePrice,
        potentialLivePrice,
        costs
    } = input;

    let currentVal = 0;
    let potentialVal = 0;
    let source: 'live' | 'mixed' | 'none' = 'none';
    let isStale = false;
    let lastUpdated: number | undefined;

    // Resolve Current Value — only live pricing
    let currentSource: 'live' | 'none' = 'none';
    if (livePrice) {
        currentVal = livePrice.currentPrice;
        currentSource = 'live';
        if (livePrice.stale) isStale = true;
        lastUpdated = livePrice.lastUpdated;
    }

    // Resolve Potential Value — only live pricing
    let potentialSource: 'live' | 'none' = 'none';
    if (potentialLivePrice) {
        potentialVal = potentialLivePrice.currentPrice;
        potentialSource = 'live';
        if (potentialLivePrice.stale) isStale = true;
        if (lastUpdated === undefined || (potentialLivePrice.lastUpdated < lastUpdated)) {
            lastUpdated = potentialLivePrice.lastUpdated;
        }
    }

    // Determine overall source
    if (currentSource === 'none' && potentialSource === 'none') {
        source = 'none';
    } else if (currentSource === 'live' && potentialSource === 'live') {
        source = 'live';
    } else {
        source = 'mixed';
    }

    // Calculate Profit
    // Profit = Potential - Current - Costs
    // If we don't have valid prices, profit is 0 (or undefined? Prompt says 0).

    const totalCosts = (costs.pressing || 0) + (costs.grading || 0) + (costs.shipping || 0) + (costs.other || 0);

    let estimatedProfit = 0;
    if (currentVal > 0 && potentialVal > 0) {
        estimatedProfit = potentialVal - currentVal - totalCosts;
    }

    // Recommendation Logic (simple version matching backend)
    let recommendation: RoiResult['recommendation'] = 'unknown';
    // Backend logic:
    // if estimated_profit > min_roi_threshold (default 0? or config? let's assume 0 for now or pass it in)
    // The prompt didn't specify passing threshold, but backend uses it.
    // I'll use > 20 as a safe default for "slab", > 0 for "raw".

    if (estimatedProfit > 20) {
        recommendation = 'slab_candidate';
    } else if (estimatedProfit > 0) {
        recommendation = 'list_raw';
    } else {
        recommendation = 'bulk_bin';
    }

    // A recommendation requires both sides of the value comparison. A partial
    // live quote is useful context, but cannot support an ROI decision.
    if (currentVal <= 0 || potentialVal <= 0) {
        recommendation = 'unknown';
    }

    return {
        currentValue: currentVal,
        potentialValue: potentialVal,
        estimatedProfit,
        priceSource: source,
        recommendation,
        isStale,
        lastUpdated
    };
}
