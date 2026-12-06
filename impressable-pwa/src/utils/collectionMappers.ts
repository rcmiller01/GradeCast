import type { AnalyzeResponse, FullGradingSession } from '../types/nodeTypes';
import type { RoiResult } from '../types/roi';
import type { CollectionItem } from '../types/collection';

/**
 * Optional identity override from user input + GCD/Metron/Marvel lookup.
 * When provided, structured fields are populated on the CollectionItem
 * and the display name uses `${title} #${issueNumber}` format.
 */
export interface IdentityOverride {
    title?: string;
    issueNumber?: string;
    publisher?: string;
    year?: number;
    variant?: string;
    gcdIssueId?: string;
    coverUrl?: string;
}

function buildDisplayName(identity?: IdentityOverride, fallback?: string): string {
    if (identity?.title && identity?.issueNumber) {
        return `${identity.title} #${identity.issueNumber}`;
    }
    if (identity?.title) {
        return identity.title;
    }
    return fallback || 'Unknown Issue';
}

function applyIdentity(item: CollectionItem, identity?: IdentityOverride): CollectionItem {
    if (!identity) return item;
    return {
        ...item,
        title: identity.title,
        issueNumber: identity.issueNumber,
        publisher: identity.publisher,
        year: identity.year,
        variant: identity.variant,
        gcdIssueId: identity.gcdIssueId,
        coverUrl: identity.coverUrl,
    };
}

export function createCollectionItemFromAnalysis(
    analysis: AnalyzeResponse,
    roi: RoiResult,
    images: string[],
    identity?: IdentityOverride
): CollectionItem {
    const id = crypto.randomUUID();

    // Derive pressability score from defects (simple stub: 100 - 10 per defect, min 0)
    const pressabilityScore = Math.max(0, 100 - (analysis.defects.length * 10));

    const item: CollectionItem = {
        id,
        issue: buildDisplayName(identity, analysis.comic_name || undefined),
        currentGrade: analysis.current_grade,
        potentialGrade: analysis.potential_grade,
        defects: analysis.defects,
        pressabilityScore,
        roi,
        currentPriceSource: null,
        potentialPriceSource: null,
        estimatedProfit: roi.estimatedProfit,
        recommendation: roi.recommendation,
        dateAdded: Date.now(),
        lastAnalyzed: Date.now(),
        images,
        notes: ''
    };

    return applyIdentity(item, identity);
}

export function createCollectionItemFromSession(
    session: FullGradingSession,
    images: string[],
    identity?: IdentityOverride
): CollectionItem {
    const id = crypto.randomUUID();

    // Aggregate defects from all parts
    const allDefects = [
        ...(session.front?.defects || []),
        ...(session.back?.defects || []),
        ...(session.interior?.defects || []),
        ...(session.staples?.defects || [])
    ];

    // Simple pressability stub
    const pressabilityScore = Math.max(0, 100 - (allDefects.length * 10));

    // Construct ROI from session data (using front cover ROI as base or default)
    const baseRoi = session.front?.roi || {
        current_value: 0,
        potential_value: 0,
        estimated_profit: 0,
        press_cost: 0,
        grading_fee: 0,
        recommendation: 'unknown' as const,
        priceSource: 'none' as const,
        isStale: false
    };

    const hasLiveRoi = (baseRoi as Record<string, unknown>).pricing_source === 'live'
        || (baseRoi as Record<string, unknown>).pricing_source === 'mixed';
    const roi: RoiResult = {
        currentValue: baseRoi.current_value || 0,
        potentialValue: baseRoi.potential_value || 0,
        estimatedProfit: baseRoi.estimated_profit || 0,
        priceSource: hasLiveRoi ? 'live' : 'none',
        recommendation: baseRoi.recommendation,
        isStale: false,
        currentGrade: session.final_grade,
        potentialGrade: session.final_potential_grade || session.final_grade,
        reasoningTags: []
    };

    const item: CollectionItem = {
        id,
        issue: buildDisplayName(identity),
        currentGrade: session.final_grade,
        potentialGrade: session.final_potential_grade || session.final_grade,
        defects: allDefects,
        pressabilityScore,
        roi,
        currentPriceSource: null,
        potentialPriceSource: null,
        estimatedProfit: roi.estimatedProfit,
        recommendation: roi.recommendation,
        dateAdded: Date.now(),
        lastAnalyzed: Date.now(),
        images,
        notes: session.notes.join('\n'),
        pageQuality: session.page_quality || undefined
    };

    return applyIdentity(item, identity);
}
