import { PriceData } from '../types/pricing';

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:5031';

export async function fetchPrice(issue: string, grade: string): Promise<PriceData | null> {
    const url = `${API_BASE_URL}/pricing?issue=${encodeURIComponent(issue)}&grade=${encodeURIComponent(grade)}`;

    try {
        const response = await fetch(url);

        if (response.status === 502) {
            const errorData = await response.json().catch(() => ({}));
            if (errorData.error === 'NO_LIVE_PRICE') {
                return null;
            }
        }

        if (!response.ok) {
            // Log minimally for other errors, but don't crash
            console.warn(`Pricing API error: ${response.status} ${response.statusText}`);
            return null;
        }

        const data = await response.json();

        if (data.enabled === false) {
            return null;
        }

        // Map backend response to PriceData
        // Backend sends last_updated (snake_case), frontend uses lastUpdated (camelCase)
        return {
            issue: data.issue,
            grade: data.grade,
            currentPrice: data.currentPrice,
            source: data.source,
            lastUpdated: data.last_updated,
            stale: data.stale,
            sources: data.sources
        };

    } catch (error) {
        console.warn('Pricing API network error:', error);
        return null;
    }
}
