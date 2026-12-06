/**
 * Comic Search Service
 * 
 * Provides unified search across GCD, Metron, and Marvel APIs
 * via backend proxy.
 */

export interface ComicSearchResult {
    // Basic identification
    series_name: string;
    issue_number: string;
    publisher: string;
    year?: number;
    variant?: string;
    
    // Source IDs
    metron_id?: string;
    gcd_issue_id?: string;
    marvel_id?: string;
    
    // Metadata
    cover_url?: string;
    price?: number;
    page_count?: number;
    description?: string;
    
    // Relevance
    confidence: number;
    source: string; // "metron", "gcd", "marvel", or "combined"
}

export interface ComicSearchResponse {
    results: ComicSearchResult[];
    count: number;
    sources: {
        gcd: boolean;
        metron: boolean;
        marvel: boolean;
    };
}

/**
 * Search for comics using unified backend search
 */
export async function searchComics(
    seriesName: string,
    options: {
        issueNumber?: string;
        publisher?: string;
        year?: number;
        limit?: number;
    } = {}
): Promise<ComicSearchResponse> {
    const { issueNumber, publisher, year, limit = 20 } = options;

    try {
        const params = new URLSearchParams({
            series_name: seriesName,
            limit: limit.toString(),
        });

        if (issueNumber) {
            params.append('issue_number', issueNumber);
        }
        if (publisher) {
            params.append('publisher', publisher);
        }
        if (year) {
            params.append('year', year.toString());
        }

        const response = await fetch(`/api/comic-identification/search?${params}`);

        if (!response.ok) {
            throw new Error(`Search failed: ${response.statusText}`);
        }

        return await response.json();
    } catch (error) {
        console.error('Comic search failed:', error);
        return {
            results: [],
            count: 0,
            sources: { gcd: false, metron: false, marvel: false },
        };
    }
}

/**
 * Get source badge color based on source name
 */
export function getSourceBadgeColor(source: string): string {
    switch (source.toLowerCase()) {
        case 'marvel':
            return '#ed1d24'; // Marvel red
        case 'metron':
            return '#3b82f6'; // Blue
        case 'gcd':
            return '#10b981'; // Green
        case 'combined':
            return '#8b5cf6'; // Purple
        default:
            return '#6b7280'; // Gray
    }
}

/**
 * Format source display name
 */
export function getSourceDisplayName(source: string): string {
    switch (source.toLowerCase()) {
        case 'marvel':
            return 'Marvel API';
        case 'metron':
            return 'Metron';
        case 'gcd':
            return 'Grand Comics Database';
        case 'combined':
            return 'Multiple Sources';
        default:
            return source;
    }
}
