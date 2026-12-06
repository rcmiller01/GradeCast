/**
 * Comic ID API client.
 *
 * Calls:
 *   GET  /comics/typeahead?q=<string>   → series-level suggestions
 *   POST /comics/resolve                → ranked disambiguation candidates grouped by year
 */

import { API_BASE_URL } from './apiClient';
import type { TypeaheadSuggestion, ResolveResponse } from '../types/comicId';

// ---------------------------------------------------------------------------
// Request shape for /comics/resolve
// ---------------------------------------------------------------------------

export interface ResolveRequest {
    title: string;
    issue_number: string;
    publisher?: string;
    /** Pre-uploaded front cover S3 key — enables Gemini/WebDetection enrichment */
    image_s3_key?: string;
    /** SHA-256 of front cover bytes (cache key component) */
    image_sha256?: string;
    /** Force WebDetection escalation even when candidate count is low */
    use_image_match?: boolean;
}

// ---------------------------------------------------------------------------
// Typeahead
// ---------------------------------------------------------------------------

/** Debounce handle so callers can cancel inflight fetches. */
let _typeaheadTimer: ReturnType<typeof setTimeout> | null = null;

/**
 * Fetch series-level autocomplete suggestions.
 * Returns [] on network error or when query is < 2 chars.
 */
export async function fetchTypeaheadSuggestions(
    q: string,
    limit = 8,
): Promise<TypeaheadSuggestion[]> {
    if (!q || q.trim().length < 2) return [];
    try {
        const url = `${API_BASE_URL}/comics/typeahead?q=${encodeURIComponent(q.trim())}&limit=${limit}`;
        const resp = await fetch(url, { signal: AbortSignal.timeout(4000) });
        if (!resp.ok) return [];
        const data = await resp.json();
        return (data.suggestions ?? []) as TypeaheadSuggestion[];
    } catch {
        return [];
    }
}

/**
 * Debounced wrapper around fetchTypeaheadSuggestions.
 * Calls `callback` after the user stops typing for `delay` ms.
 * Returns a cancel function.
 */
export function fetchTypeaheadDebounced(
    q: string,
    callback: (suggestions: TypeaheadSuggestion[]) => void,
    delay = 250,
): () => void {
    if (_typeaheadTimer !== null) clearTimeout(_typeaheadTimer);
    _typeaheadTimer = setTimeout(async () => {
        const results = await fetchTypeaheadSuggestions(q);
        callback(results);
    }, delay);
    return () => {
        if (_typeaheadTimer !== null) clearTimeout(_typeaheadTimer);
    };
}

// ---------------------------------------------------------------------------
// Resolve
// ---------------------------------------------------------------------------

/**
 * Full disambiguation — POST /comics/resolve.
 * Returns null on network error so callers can handle gracefully.
 */
export async function resolveComic(
    params: ResolveRequest,
): Promise<ResolveResponse | null> {
    try {
        const resp = await fetch(`${API_BASE_URL}/comics/resolve`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(params),
            signal: AbortSignal.timeout(10000),
        });
        if (!resp.ok) return null;
        return (await resp.json()) as ResolveResponse;
    } catch {
        return null;
    }
}
