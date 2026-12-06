import { useState } from 'react';
import { searchComics, type ComicSearchResult, getSourceBadgeColor, getSourceDisplayName } from '../../services/comicSearch';

interface ComicSearchProps {
    onSelect: (comic: ComicSearchResult) => void;
    onClose?: () => void;
}

export function ComicSearch({ onSelect, onClose }: ComicSearchProps) {
    const [seriesName, setSeriesName] = useState('');
    const [issueNumber, setIssueNumber] = useState('');
    const [publisher, setPublisher] = useState('');
    const [results, setResults] = useState<ComicSearchResult[]>([]);
    const [isSearching, setIsSearching] = useState(false);
    const [hasSearched, setHasSearched] = useState(false);

    const handleSearch = async (e?: React.FormEvent) => {
        e?.preventDefault();

        if (!seriesName.trim()) {
            return;
        }

        setIsSearching(true);
        setHasSearched(true);

        try {
            const response = await searchComics(seriesName, {
                issueNumber: issueNumber || undefined,
                publisher: publisher || undefined,
            });

            setResults(response.results);
        } catch (error) {
            console.error('Search failed:', error);
            setResults([]);
        } finally {
            setIsSearching(false);
        }
    };

    const handleSelectComic = (comic: ComicSearchResult) => {
        onSelect(comic);
    };

    const inputStyle: React.CSSProperties = {
        width: '100%',
        padding: '0.5rem',
        border: '1px solid var(--color-border-dark)',
        borderRadius: '0.375rem',
        fontSize: '1rem',
    };

    const buttonStyle: React.CSSProperties = {
        padding: '0.5rem 1rem',
        backgroundColor: 'var(--accent-teal)',
        color: 'var(--accent-teal-on)',
        border: 'none',
        borderRadius: '0.375rem',
        cursor: 'pointer',
        fontWeight: '500',
    };

    const resultCardStyle: React.CSSProperties = {
        padding: '1rem',
        backgroundColor: 'var(--color-surface)',
        border: '1px solid var(--color-surface-2)',
        borderRadius: '0.5rem',
        marginBottom: '0.75rem',
        cursor: 'pointer',
        transition: 'all 0.2s',
    };

    return (
        <div className="cg-components-collection-comicsearch-1" >
            <div className="cg-components-collection-comicsearch-2" >
                <h3 className="cg-components-collection-comicsearch-3" >
                    Search Comics Database
                </h3>
                {onClose && (
                    <button
                        onClick={onClose}
                        className="cg-components-collection-comicsearch-4"
                    >
                        ×
                    </button>
                )}
            </div>

            <form onSubmit={handleSearch}>
                <div className="cg-components-collection-comicsearch-5" >
                    <div>
                        <label className="cg-components-collection-comicsearch-6" >
                            Series Name *
                        </label>
                        <input
                            type="text"
                            value={seriesName}
                            onChange={(e) => setSeriesName(e.target.value)}
                            placeholder="e.g., Amazing Spider-Man"
                            style={inputStyle}
                            required
                        />
                    </div>

                    <div>
                        <label className="cg-components-collection-comicsearch-7" >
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

                    <div>
                        <label className="cg-components-collection-comicsearch-8" >
                            Publisher
                        </label>
                        <input
                            type="text"
                            value={publisher}
                            onChange={(e) => setPublisher(e.target.value)}
                            placeholder="e.g., Marvel"
                            style={inputStyle}
                        />
                    </div>
                </div>

                <div className="cg-components-collection-comicsearch-9" >
                    <button
                        type="submit"
                        disabled={isSearching || !seriesName.trim()}
                        style={{
                            ...buttonStyle,
                            backgroundColor: (!seriesName.trim() || isSearching) ? 'var(--color-border-dark)' : 'var(--accent-teal)',
                            cursor: (!seriesName.trim() || isSearching) ? 'not-allowed' : 'pointer',
                        }}
                    >
                        {isSearching ? 'Searching...' : 'Search'}
                    </button>
                </div>
            </form>

            {/* Results */}
            {hasSearched && (
                <div className="cg-components-collection-comicsearch-10" >
                    {results.length === 0 ? (
                        <div className="cg-components-collection-comicsearch-11" >
                            {isSearching ? 'Searching...' : 'No results found. Try different search terms.'}
                        </div>
                    ) : (
                        <>
                            <div className="cg-components-collection-comicsearch-12" >
                                Found {results.length} result{results.length !== 1 ? 's' : ''}
                            </div>
                            <div className="cg-components-collection-comicsearch-13" >
                                {results.map((comic, index) => (
                                    <div
                                        key={index}
                                        onClick={() => handleSelectComic(comic)}
                                        onMouseEnter={(e) => {
                                            e.currentTarget.style.backgroundColor = 'var(--color-surface-2)';
                                            e.currentTarget.style.borderColor = 'var(--accent-teal)';
                                        }}
                                        onMouseLeave={(e) => {
                                            e.currentTarget.style.backgroundColor = 'var(--color-surface)';
                                            e.currentTarget.style.borderColor = 'var(--color-surface-2)';
                                        }}
                                        style={resultCardStyle}
                                    >
                                        <div className="cg-components-collection-comicsearch-14" >
                                            {comic.cover_url && (
                                                <img
                                                    src={comic.cover_url}
                                                    alt={`${comic.series_name} #${comic.issue_number}`}
                                                    className="cg-components-collection-comicsearch-15"
                                                    onError={(e) => {
                                                        e.currentTarget.style.display = 'none';
                                                    }}
                                                />
                                            )}
                                            <div className="cg-components-collection-comicsearch-16" >
                                                <div className="cg-components-collection-comicsearch-17" >
                                                    {comic.series_name} #{comic.issue_number}
                                                    {comic.variant && (
                                                        <span className="cg-components-collection-comicsearch-18" >
                                                            ({comic.variant})
                                                        </span>
                                                    )}
                                                </div>
                                                <div className="cg-components-collection-comicsearch-19" >
                                                    {comic.publisher}
                                                    {comic.year && ` • ${comic.year}`}
                                                </div>
                                                {comic.description && (
                                                    <div className="cg-components-collection-comicsearch-20" >
                                                        {comic.description}
                                                    </div>
                                                )}
                                                <div className="cg-components-collection-comicsearch-21" >
                                                    <span
                                                        className="cg-components-collection-comicsearch-22" style={{ backgroundColor: getSourceBadgeColor(comic.source) }}
                                                    >
                                                        {getSourceDisplayName(comic.source)}
                                                    </span>
                                                    {comic.confidence && (
                                                        <span className="cg-components-collection-comicsearch-23" >
                                                            {Math.round(comic.confidence * 100)}% match
                                                        </span>
                                                    )}
                                                </div>
                                            </div>
                                        </div>
                                    </div>
                                ))}
                            </div>
                        </>
                    )}
                </div>
            )}
        </div>
    );
}
