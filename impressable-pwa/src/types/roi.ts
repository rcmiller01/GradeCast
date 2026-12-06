import { PriceData } from './pricing';

export interface RoiInput {
    issue: string;
    staticPrice?: number;
    livePrice?: PriceData | null;
    costs: {
        pressing: number;
        grading: number;
        shipping?: number;
        other?: number;
    };
    currentGrade: string;
    potentialGrade: string;
    potentialLivePrice?: PriceData | null;
}

export interface RoiResult {
    currentValue: number;
    potentialValue: number;
    estimatedProfit: number;
    priceSource: 'static' | 'live' | 'mixed' | 'none';
    recommendation: 'slab_candidate' | 'list_raw' | 'bulk_bin' | 'unknown';
    isStale: boolean;
    lastUpdated?: number;
    currentGrade: string;
    potentialGrade: string;
    reasoningTags: string[];
}
