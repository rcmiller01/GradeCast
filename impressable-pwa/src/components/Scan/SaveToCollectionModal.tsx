import { useState, useEffect, useCallback } from 'react';
import {
    searchComics,
    type ComicSearchResult,
    getSourceBadgeColor,
    getSourceDisplayName,
} from '../../services/comicSearch';
import type { IdentityOverride } from '../../utils/collectionMappers';

interface SaveToCollectionModalProps {
    /** Pre-filled title from ComicIdentityInput */
    initialTitle: string;
    /** Pre-filled issue number from ComicIdentityInput */
    initialIssueNumber: string;
    /** Pre-enriched identity from typeahead catalog selection (used as fallback) */
    enrichedIdentity?: Partial<IdentityOverride>;
    /** Called with the chosen identity when user clicks Save */
    onSave: (identity: IdentityOverride) => void;
    /** Close the modal without saving */
    onClose: () => void;
}

export function SaveToCollectionModal({
    initialTitle,
    initialIssueNumber,
    enrichedIdentity,
    onSave,
    onClose,
}: SaveToCollectionModalProps) {
    const [title, setTitle] = useState(initialTitle);
    const [issueNumber, setIssueNumber] = useState(initialIssueNumber);

    const [results, setResults] = useState<ComicSearchResult[]>([]);
    const [isSearching, setIsSearching] = useState(false);
    const [searchError, setSearchError] = useState<string | null>(null);
    const [hasSearched, setHasSearched] = useState(false);

    const [selectedResult, setSelectedResult] = useState<ComicSearchResult | null>(null);

    // ------- search -------
    const runSearch = useCallback(async (seriesName: string, issue?: string) => {
        if (!seriesName.trim()) return;

        setIsSearching(true);
        setSearchError(null);
        setHasSearched(true);

        try {
            const response = await searchComics(seriesName, {
                issueNumber: issue || undefined,
            });
            setResults(response.results);
        } catch {
            setSearchError('Search unavailable — you can still save with manual info.');
            setResults([]);
        } finally {
            setIsSearching(false);
        }
    }, []);

    // Auto-search on first render when we have a title
    useEffect(() => {
        if (initialTitle.trim()) {
            runSearch(initialTitle, initialIssueNumber);
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps -- search once, on open, with the title the modal opened with
    }, []);

    const handleManualSearch = (e?: React.FormEvent) => {
        e?.preventDefault();
        setSelectedResult(null);
        runSearch(title, issueNumber);
    };

    // ------- build identity on save -------
    const handleSave = () => {
        const identity: IdentityOverride = {
            title: selectedResult?.series_name || title || undefined,
            issueNumber: selectedResult?.issue_number || issueNumber || undefined,
            publisher: selectedResult?.publisher || enrichedIdentity?.publisher || undefined,
            year: selectedResult?.year || enrichedIdentity?.year || undefined,
            variant: selectedResult?.variant || enrichedIdentity?.variant || undefined,
            gcdIssueId: selectedResult?.gcd_issue_id || enrichedIdentity?.gcdIssueId || undefined,
            coverUrl: selectedResult?.cover_url || enrichedIdentity?.coverUrl || undefined,
        };
        onSave(identity);
    };

    // ------- naming preview -------
    const previewTitle = selectedResult?.series_name || title;
    const previewIssue = selectedResult?.issue_number || issueNumber;
    const previewName =
        previewTitle && previewIssue
            ? `${previewTitle} #${previewIssue}`
            : previewTitle || 'Unknown Issue';

    // ------- styles -------
    const inputStyle: React.CSSProperties = {
        width: '100%',
        padding: '0.5rem',
        border: '1px solid var(--color-border-dark)',
        borderRadius: '0.375rem',
        fontSize: '0.95rem',
        boxSizing: 'border-box',
        backgroundColor: 'var(--color-bg)',
        color: 'var(--color-text)',
    };

    return (
        <div
            className="cg-components-scan-savetocollectionmodal-1"
            onClick={onClose}
        >
            <div
                className="cg-components-scan-savetocollectionmodal-2"
                onClick={(e) => e.stopPropagation()}
            >
                {/* ---- Header ---- */}
                <div className="cg-components-scan-savetocollectionmodal-3" >
                    <h3 className="cg-components-scan-savetocollectionmodal-4" >
                        Save to Collection
                    </h3>
                    <button
                        onClick={onClose}
                        className="cg-components-scan-savetocollectionmodal-5"
                    >
                        ×
                    </button>
                </div>

                {/* ---- Editable fields + search button ---- */}
                <form onSubmit={handleManualSearch} className="cg-components-scan-savetocollectionmodal-6" >
                    <div className="cg-components-scan-savetocollectionmodal-7" >
                        <label className="cg-components-scan-savetocollectionmodal-8" >
                            Title
                        </label>
                        <input
                            type="text"
                            value={title}
                            onChange={(e) => setTitle(e.target.value)}
                            placeholder="e.g., Amazing Spider-Man"
                            style={inputStyle}
                        />
                    </div>
                    <div className="cg-components-scan-savetocollectionmodal-9" >
                        <label className="cg-components-scan-savetocollectionmodal-10" >
                            Issue #
                        </label>
                        <input
                            type="text"
                            value={issueNumber}
                            onChange={(e) => setIssueNumber(e.target.value)}
                            placeholder="e.g., 300"
                            style={inputStyle}
                        />
                    </div>
                    <button
                        type="submit"
                        disabled={isSearching || !title.trim()}
                        className="cg-components-scan-savetocollectionmodal-11" style={{ backgroundColor: !title.trim() || isSearching ? 'var(--color-border-dark)' : 'var(--accent-teal)', cursor: !title.trim() || isSearching ? 'not-allowed' : 'pointer' }}
                    >
                        {isSearching ? 'Searching...' : 'Search'}
                    </button>
                </form>

                {/* ---- Search results ---- */}
                {hasSearched && (
                    <div>
                        {searchError && (
                            <div className="cg-components-scan-savetocollectionmodal-12" >
                                {searchError}
                            </div>
                        )}

                        {isSearching ? (
                            <div className="cg-components-scan-savetocollectionmodal-13" >
                                Searching databases...
                            </div>
                        ) : results.length === 0 && !searchError ? (
                            <div className="cg-components-scan-savetocollectionmodal-14" >
                                No matches found — you can save with the info you provided.
                            </div>
                        ) : results.length > 0 && (
                            <>
                                <div className="cg-components-scan-savetocollectionmodal-15" >
                                    {results.length} result{results.length !== 1 ? 's' : ''} — select one to auto-fill metadata
                                </div>
                                <div className="cg-components-scan-savetocollectionmodal-16" >
                                    {results.map((comic, idx) => {
                                        const isSelected = selectedResult === comic;
                                        return (
                                            <div
                                                key={`${comic.source}-${comic.gcd_issue_id || comic.metron_id || comic.marvel_id || idx}`}
                                                onClick={() => setSelectedResult(isSelected ? null : comic)}
                                                className="cg-components-scan-savetocollectionmodal-17" style={{ borderBottom: idx < results.length - 1 ? '1px solid var(--color-surface-2)' : 'none', backgroundColor: isSelected ? 'color-mix(in srgb, var(--accent-teal) 12%, transparent)' : 'var(--color-surface)', borderLeft: isSelected ? '3px solid var(--accent-teal)' : '3px solid transparent' }}
                                                onMouseEnter={(e) => {
                                                    if (!isSelected) e.currentTarget.style.backgroundColor = 'var(--color-surface-2)';
                                                }}
                                                onMouseLeave={(e) => {
                                                    if (!isSelected) e.currentTarget.style.backgroundColor = 'var(--color-surface)';
                                                }}
                                            >
                                                {/* Cover thumbnail */}
                                                <div className="cg-components-scan-savetocollectionmodal-18" >
                                                    {comic.cover_url ? (
                                                        <img
                                                            src={comic.cover_url}
                                                            alt={`${comic.series_name} #${comic.issue_number}`}
                                                            className="cg-components-scan-savetocollectionmodal-19"
                                                            onError={(e) => {
                                                                e.currentTarget.style.display = 'none';
                                                            }}
                                                            loading="lazy"
                                                        />
                                                    ) : (
                                                        <span className="cg-components-scan-savetocollectionmodal-20" >?</span>
                                                    )}
                                                </div>

                                                {/* Info */}
                                                <div className="cg-components-scan-savetocollectionmodal-21" >
                                                    <div className="cg-components-scan-savetocollectionmodal-22" >
                                                        {comic.series_name} #{comic.issue_number}
                                                        {comic.variant && (
                                                            <span className="cg-components-scan-savetocollectionmodal-23" >
                                                                ({comic.variant})
                                                            </span>
                                                        )}
                                                    </div>
                                                    <div className="cg-components-scan-savetocollectionmodal-24" >
                                                        {comic.publisher}
                                                        {comic.year && ` \u2022 ${comic.year}`}
                                                    </div>
                                                    <div className="cg-components-scan-savetocollectionmodal-25" >
                                                        <span className="cg-components-scan-savetocollectionmodal-26" style={{ backgroundColor: getSourceBadgeColor(comic.source) }}>
                                                            {getSourceDisplayName(comic.source)}
                                                        </span>
                                                        {comic.confidence > 0 && (
                                                            <span className="cg-components-scan-savetocollectionmodal-27" >
                                                                {Math.round(comic.confidence * 100)}%
                                                            </span>
                                                        )}
                                                    </div>
                                                </div>
                                            </div>
                                        );
                                    })}
                                </div>
                            </>
                        )}
                    </div>
                )}

                {/* ---- Naming preview ---- */}
                <div className="cg-components-scan-savetocollectionmodal-28" >
                    <div className="cg-components-scan-savetocollectionmodal-29" >
                        Collection Name
                    </div>
                    <div className="cg-components-scan-savetocollectionmodal-30" >
                        {previewName}
                    </div>
                    {selectedResult && (
                        <div className="cg-components-scan-savetocollectionmodal-31" >
                            {selectedResult.publisher}
                            {selectedResult.year && ` \u2022 ${selectedResult.year}`}
                            {selectedResult.variant && ` \u2022 ${selectedResult.variant}`}
                        </div>
                    )}
                </div>

                {/* ---- Actions ---- */}
                <div className="cg-components-scan-savetocollectionmodal-32" >
                    <button
                        onClick={onClose}
                        className="cg-components-scan-savetocollectionmodal-33"
                    >
                        Cancel
                    </button>
                    <button
                        onClick={handleSave}
                        className="cg-components-scan-savetocollectionmodal-34"
                    >
                        Save to Collection
                    </button>
                </div>
            </div>
        </div>
    );
}
