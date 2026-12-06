/**
 * Comic ID types shared between the API client, components, and IndexedDB layer.
 */

// ---------------------------------------------------------------------------
// Typeahead
// ---------------------------------------------------------------------------

export interface TypeaheadSuggestion {
    series_name: string;
    series_start_year: number | null;
    publisher: string;
    normalized: string;
}

// ---------------------------------------------------------------------------
// Resolve response
// ---------------------------------------------------------------------------

export type IssueFormat = 'regular' | 'annual' | 'facsimile' | 'reprint' | 'special';

export interface CandidateItem {
    comic_catalog_id: string;
    series_name: string;
    issue_number: string;
    publisher: string;
    series_start_year: number | null;
    volume: string | null;
    format: IssueFormat;
    variant: string | null;
    cover_date: string | null;
    confidence: number; // 0.0 – 1.0
    why: string[];       // rationale strings for tooltip
}

export interface CandidateGroup {
    group_key: string;
    series_start_year: number | null;
    volume: string | null;
    items: CandidateItem[];
}

export interface EscalationInfo {
    triggered: boolean;
    reason: string;
    providers_used: string[];
}

export interface ResolveResponse {
    query_norm: {
        title_norm: string;
        issue_number: string;
        issue_numeric: number | null;
        publisher: string | null;
    };
    candidate_count: number;
    groups: CandidateGroup[];
    escalation: EscalationInfo;
}

// ---------------------------------------------------------------------------
// IndexedDB recent-selections record
// ---------------------------------------------------------------------------

/**
 * Lightweight cache of the user's recent comic ID selections.
 * No images stored here — only metadata.
 * Backend is source of truth for permanent history.
 */
export interface RecentComicSelection {
    /** Browser-generated UUID */
    id: string;
    /** e.g. "gcd:12345" */
    comic_catalog_id: string;
    series_name: string;
    issue_number: string;
    publisher: string;
    series_start_year: number | null;
    format: IssueFormat;
    variant: string | null;
    cover_date: string | null;
    /** Unix epoch ms — used as index for sorting */
    selected_at: number;
}
