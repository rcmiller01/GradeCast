export type PriceSource = 'static' | 'live' | 'mixed';

export interface PriceData {
    issue: string;
    grade: string;
    currentPrice: number;
    source: PriceSource;
    lastUpdated: number;       // epoch ms
    stale: boolean;
    sources?: Record<string, number>;
}
