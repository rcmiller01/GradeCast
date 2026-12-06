// Market values from PriceCharting for comics in the collection (2026-11-14). See
// impressable-node/app/services/market_values.py. Only accounts the node lists may see them
// (PriceCharting's licence is internal use only); for every other account each call answers 404,
// which is read here as "not available" and nothing is shown.
import { authFetch, authFetchJson } from './apiClient';

export interface MarketCandidate {
    product_id: string;
    product_name: string;
    series: string;
    edition: string | null;
    issue: string | null;
    year: number | null;
    /** PriceCharting's cover (240 px), or null when it has none. */
    image: string | null;
    /** How alike the cover is to the owner's front photo (feature matches); null when not compared. */
    likeness: number | null;
    /** One of the covers closest to the owner's photo. Same-art editions are all close: the owner decides. */
    closest: boolean;
}

export interface MarketMatch {
    state: 'unmatched' | 'candidates' | 'matched' | 'no_match';
    query: string;
    candidates: MarketCandidate[];
    product_id: string | null;
    product_name: string | null;
    product_image: string | null;
    has_front_photo: boolean;
    matched_by: 'owner' | 'auto' | null;
    searched_at: string | null;
}

export interface MarketValue {
    source: 'pricecharting';
    product_id: string;
    grade: string;
    low_grade: string;
    low: number;
    high_grade: string;
    high: number;
    average: number;
    floored: boolean;
    exact: boolean;
    /** Only one side was within 1 point of the locked grade; its price alone is the value. */
    one_side: boolean;
    ungraded: number | null;
    published_grades: string[];
    fetched_at: string;
}

/** A matched comic with no price: no published grade within 1 point of its locked grade (Robert, 14 Nov). */
export interface NoPrice {
    grade: string;
    nearest_grade: string;
}

/** What a pick did to the comic's name: GCD's name as the owner's correction, or left alone (and why). */
export type Named =
    | { state: 'named'; gcd_issue_id: number; title: string; issue_number: string; publisher: string | null; year: number | null; edition: string | null }
    | { state: 'not_found' }
    | { state: 'unavailable' };

/** One day of the comic's value for the chart (15 Nov): the day's last reading, at the locked grade now. */
export interface MarketPoint {
    date: string;
    average: number;
}

export interface MarketValueAnswer {
    source: 'pricecharting';
    match: MarketMatch;
    value: MarketValue | null;
    no_price?: NoPrice | null;
    /** One point a day, oldest first; empty until the comic is matched. */
    history?: MarketPoint[];
    /** Only on a pick. */
    named?: Named | null;
}

export interface MarketValueList {
    values: Record<string, MarketValue>;
    noPrice: Record<string, NoPrice>;
}

const isMissing = (error: unknown) => (error as { status?: number })?.status === 404;
const path = (id: string) => `/api/collection/${encodeURIComponent(id)}/market-value`;
const json = (method: string, body: unknown) => ({ method, body: JSON.stringify(body), headers: { 'Content-Type': 'application/json' } });

export const marketValueApi = {
    /** The comic's match and value, or null when this account may not see PriceCharting values. */
    async get(id: string): Promise<MarketValueAnswer | null> {
        try {
            return await authFetchJson<MarketValueAnswer>(path(id));
        } catch (error) {
            if (isMissing(error)) return null;
            throw error;
        }
    },
    search: (id: string, query?: string) => authFetchJson<MarketValueAnswer>(`${path(id)}/search`, json('POST', { query: query || null })),
    choose: (id: string, productId: string | null) => authFetchJson<MarketValueAnswer>(`${path(id)}/match`, json('PUT', { product_id: productId })),
    refresh: (id: string) => authFetchJson<MarketValueAnswer>(`${path(id)}/refresh`, json('POST', {})),
    /** The owner's own front photo of a captured comic, as an object URL to revoke when done, or null.
     *  `thumb` is the list's 160 px copy, which the browser may keep for an hour. */
    async frontCover(id: string, size: 'full' | 'thumb' = 'full'): Promise<string | null> {
        try {
            const address = `/api/collection/${encodeURIComponent(id)}/front-cover${size === 'thumb' ? '?size=thumb' : ''}`;
            const response = await authFetch(address, { cache: size === 'thumb' ? 'default' : 'no-store' });
            if (!response.ok) return null;
            return URL.createObjectURL(await response.blob());
        } catch {
            return null;
        }
    },
    /** Every matched comic's value by comic id, or null when this account may not see them. */
    async list(): Promise<MarketValueList | null> {
        try {
            const answer = await authFetchJson<{ values: Record<string, MarketValue>; no_price?: Record<string, NoPrice> }>('/api/collection/market-values');
            return { values: answer.values, noPrice: answer.no_price ?? {} };
        } catch {
            return null;          // not listed, or the node is unreachable: the list simply has no value column
        }
    },
};
