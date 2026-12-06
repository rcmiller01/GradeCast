/**
 * ComicSearchTypeahead
 *
 * Replaces the plain title + issue inputs with:
 *   1. Debounced typeahead on the title field (series suggestions from GCD)
 *   2. "Identify Comic" button that POSTs to /comics/resolve
 *   3. DisambiguationPanel that shows grouped candidates
 *   4. Fires onComicSelected(catalogId, item) when the user picks a match
 *
 * Falls back gracefully when GCD is unavailable (suggestions = [], panel = no results).
 * The caller still gets title/issueNumber via the existing onChange props.
 */

import React, { useEffect, useRef, useState, useCallback } from 'react';
import type { CandidateItem, TypeaheadSuggestion } from '../../types/comicId';
import { fetchTypeaheadDebounced, resolveComic } from '../../api/comicIdApi';
import { saveRecentSelection } from '../../db/comicSelectionDB';
import { DisambiguationPanel } from './DisambiguationPanel';

// ---------------------------------------------------------------------------
// Props
// ---------------------------------------------------------------------------

export interface ComicSearchTypeaheadProps {
    title: string;
    issueNumber: string;
    onTitleChange: (title: string) => void;
    onIssueNumberChange: (issueNumber: string) => void;
    /** Called after the user confirms a catalog selection */
    onComicSelected?: (catalogId: string, item: CandidateItem) => void;
    /** SHA-256 of a pre-captured front cover (enables server enrichment) */
    imageSha256?: string;
    /** S3 key of a pre-uploaded front cover */
    imageS3Key?: string;
    disabled?: boolean;
}

// ---------------------------------------------------------------------------
// Styles
// ---------------------------------------------------------------------------

const inputStyle: React.CSSProperties = {
    padding: '0.5rem',
    border: '1px solid var(--color-border-dark)',
    borderRadius: '0.375rem',
    fontSize: '1rem',
    width: '100%',
    boxSizing: 'border-box',
};

const dropdownItemStyle = (hovered: boolean): React.CSSProperties => ({
    padding: '0.45rem 0.75rem',
    cursor: 'pointer',
    backgroundColor: hovered ? 'var(--color-surface-2)' : 'var(--color-surface)',
    fontSize: '0.875rem',
    transition: 'background-color 0.1s',
});

// ---------------------------------------------------------------------------
// Sub-component: suggestion dropdown
// ---------------------------------------------------------------------------

function SuggestionDropdown({
    suggestions,
    onSelect,
}: {
    suggestions: TypeaheadSuggestion[];
    onSelect: (s: TypeaheadSuggestion) => void;
}) {
    const [hovered, setHovered] = useState<number | null>(null);
    if (!suggestions.length) return null;

    return (
        <div className="cg-components-comicid-comicsearchtypeahead-1" >
            {suggestions.map((s, idx) => (
                <div
                    key={`${s.normalized}_${s.series_start_year}`}
                    style={dropdownItemStyle(hovered === idx)}
                    onMouseEnter={() => setHovered(idx)}
                    onMouseLeave={() => setHovered(null)}
                    onMouseDown={(e) => {
                        e.preventDefault(); // don't blur the input
                        onSelect(s);
                    }}
                >
                    <span className="cg-components-comicid-comicsearchtypeahead-2" >{s.series_name}</span>
                    {s.series_start_year && (
                        <span className="cg-components-comicid-comicsearchtypeahead-3" >
                            ({s.series_start_year})
                        </span>
                    )}
                    <span className="cg-components-comicid-comicsearchtypeahead-4" >
                        {s.publisher}
                    </span>
                </div>
            ))}
        </div>
    );
}

// ---------------------------------------------------------------------------
// Main component
// ---------------------------------------------------------------------------

export function ComicSearchTypeahead({
    title,
    issueNumber,
    onTitleChange,
    onIssueNumberChange,
    onComicSelected,
    imageSha256,
    imageS3Key,
    disabled = false,
}: ComicSearchTypeaheadProps) {
    // ── Typeahead state ─────────────────────────────────────────────────────
    const [suggestions, setSuggestions] = useState<TypeaheadSuggestion[]>([]);
    const [showSuggestions, setShowSuggestions] = useState(false);
    const cancelTypeaheadRef = useRef<(() => void) | null>(null);

    // ── Resolve state ───────────────────────────────────────────────────────
    const [resolveStatus, setResolveStatus] = useState<'idle' | 'loading' | 'done' | 'error'>('idle');
    const [resolveResponse, setResolveResponse] = useState<import('../../types/comicId').ResolveResponse | null>(null);

    // ── Selected catalog ID (shown as confirmation badge) ───────────────────
    const [selectedCatalogId, setSelectedCatalogId] = useState<string | null>(null);
    const [selectedLabel, setSelectedLabel] = useState<string>('');

    // ── Typeahead: fire on title changes ────────────────────────────────────
    useEffect(() => {
        if (disabled) return;
        if (cancelTypeaheadRef.current) cancelTypeaheadRef.current();

        if (!title || title.trim().length < 2) {
            setSuggestions([]);
            return;
        }

        const cancel = fetchTypeaheadDebounced(title, (results) => {
            setSuggestions(results);
            setShowSuggestions(results.length > 0);
        }, 250);
        cancelTypeaheadRef.current = cancel;
    }, [title, disabled]);

    // ── Handle suggestion select ─────────────────────────────────────────────
    const handleSuggestionSelect = useCallback(
        (s: TypeaheadSuggestion) => {
            onTitleChange(s.series_name);
            setSuggestions([]);
            setShowSuggestions(false);
            // Reset resolve when title changes
            setResolveResponse(null);
            setSelectedCatalogId(null);
            setResolveStatus('idle');
        },
        [onTitleChange],
    );

    // ── Resolve ──────────────────────────────────────────────────────────────
    const canResolve = title.trim().length >= 2 && issueNumber.trim().length >= 1;

    const handleResolve = useCallback(async () => {
        if (!canResolve || disabled) return;
        setResolveStatus('loading');
        setResolveResponse(null);
        setShowSuggestions(false);

        const resp = await resolveComic({
            title: title.trim(),
            issue_number: issueNumber.trim(),
            image_sha256: imageSha256,
            image_s3_key: imageS3Key,
        });

        if (!resp) {
            setResolveStatus('error');
            return;
        }
        setResolveResponse(resp);
        setResolveStatus('done');
    }, [canResolve, disabled, title, issueNumber, imageSha256, imageS3Key]);

    // ── Handle catalog selection ─────────────────────────────────────────────
    const handleCatalogSelect = useCallback(
        async (catalogId: string, item: CandidateItem) => {
            setSelectedCatalogId(catalogId);
            const yearPart = item.series_start_year ? ` (${item.series_start_year})` : '';
            setSelectedLabel(`${item.series_name}${yearPart} #${item.issue_number}`);
            setResolveResponse(null);
            setResolveStatus('idle');

            // Persist to IndexedDB (best-effort)
            try {
                await saveRecentSelection({
                    id: crypto.randomUUID(),
                    comic_catalog_id: catalogId,
                    series_name: item.series_name,
                    issue_number: item.issue_number,
                    publisher: item.publisher,
                    series_start_year: item.series_start_year,
                    format: item.format,
                    variant: item.variant,
                    cover_date: item.cover_date,
                    selected_at: Date.now(),
                });
            } catch { /* non-fatal */ }

            onComicSelected?.(catalogId, item);
        },
        [onComicSelected],
    );

    // ── Handle title input changes ───────────────────────────────────────────
    const handleTitleChange = (v: string) => {
        onTitleChange(v);
        setSelectedCatalogId(null);
        setResolveResponse(null);
        setResolveStatus('idle');
    };

    const handleIssueChange = (v: string) => {
        onIssueNumberChange(v);
        setSelectedCatalogId(null);
        setResolveResponse(null);
        setResolveStatus('idle');
    };

    // ── Keyboard navigation on dropdown ──────────────────────────────────────
    const handleTitleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
        if (e.key === 'Escape') {
            setShowSuggestions(false);
        }
        if (e.key === 'Enter') {
            setShowSuggestions(false);
            if (canResolve) handleResolve();
        }
    };

    // ---------------------------------------------------------------------------
    // Render
    // ---------------------------------------------------------------------------

    return (
        <div>
            {/* Confirmed catalog ID badge */}
            {selectedCatalogId && (
                <div className="cg-components-comicid-comicsearchtypeahead-5" >
                    <span className="cg-components-comicid-comicsearchtypeahead-6" >✓ Catalog ID confirmed:</span>
                    <span className="cg-components-comicid-comicsearchtypeahead-7" >{selectedLabel}</span>
                    <span className="cg-components-comicid-comicsearchtypeahead-8" >({selectedCatalogId})</span>
                    <button
                        onClick={() => {
                            setSelectedCatalogId(null);
                            setSelectedLabel('');
                        }}
                        className="cg-components-comicid-comicsearchtypeahead-9"
                        title="Clear selection"
                    >
                        ✕
                    </button>
                </div>
            )}

            {/* Input row */}
            <div className="cg-components-comicid-comicsearchtypeahead-10" >
                {/* Title + typeahead */}
                <div className="cg-components-comicid-comicsearchtypeahead-11" >
                    <label className="cg-components-comicid-comicsearchtypeahead-12" >
                        Comic Title
                    </label>
                    <input
                        type="text"
                        value={title}
                        onChange={(e) => handleTitleChange(e.target.value)}
                        onFocus={() => suggestions.length > 0 && setShowSuggestions(true)}
                        onBlur={() => setTimeout(() => setShowSuggestions(false), 150)}
                        onKeyDown={handleTitleKeyDown}
                        placeholder="e.g., Amazing Spider-Man"
                        disabled={disabled}
                        style={inputStyle}
                        autoComplete="off"
                    />
                    {showSuggestions && (
                        <SuggestionDropdown
                            suggestions={suggestions}
                            onSelect={handleSuggestionSelect}
                        />
                    )}
                </div>

                {/* Issue number */}
                <div>
                    <label className="cg-components-comicid-comicsearchtypeahead-13" >
                        Issue #
                    </label>
                    <input
                        type="text"
                        value={issueNumber}
                        onChange={(e) => handleIssueChange(e.target.value)}
                        onKeyDown={(e) => e.key === 'Enter' && canResolve && handleResolve()}
                        placeholder="e.g., 300"
                        disabled={disabled}
                        style={inputStyle}
                        autoComplete="off"
                    />
                </div>
            </div>

            {/* Identify button */}
            {canResolve && !selectedCatalogId && (
                <div className="cg-components-comicid-comicsearchtypeahead-14" >
                    <button
                        onClick={handleResolve}
                        disabled={disabled || resolveStatus === 'loading'}
                        className="cg-components-comicid-comicsearchtypeahead-15" style={{ backgroundColor: resolveStatus === 'loading' ? 'var(--accent-blue)' : 'var(--accent-blue)', cursor: disabled || resolveStatus === 'loading' ? 'not-allowed' : 'pointer', opacity: disabled ? 0.6 : 1 }}
                    >
                        {resolveStatus === 'loading' ? 'Searching…' : '🔍 Identify Comic'}
                    </button>
                    {resolveStatus === 'error' && (
                        <span className="cg-components-comicid-comicsearchtypeahead-16" >
                            Search unavailable — continue without catalog ID
                        </span>
                    )}
                </div>
            )}

            {/* Disambiguation panel */}
            {resolveStatus === 'done' && resolveResponse && (
                <DisambiguationPanel
                    response={resolveResponse}
                    onSelect={handleCatalogSelect}
                    onClose={() => {
                        setResolveResponse(null);
                        setResolveStatus('idle');
                    }}
                    isRefining={false}
                />
            )}
        </div>
    );
}
