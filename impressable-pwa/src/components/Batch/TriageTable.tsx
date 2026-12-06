import { useState, useMemo } from 'react';
import { BatchResult } from '../../types/batch';
import { useCollection } from '../../hooks/useCollection';
import { toast } from 'sonner';
import { RoiResult } from '../../types/roi';

interface TriageTableProps {
    results: BatchResult[];
}

type SortField = 'roi' | 'current_grade' | 'potential_grade';
type SortDirection = 'asc' | 'desc';
type FilterType = 'all' | 'slab_candidate' | 'list_raw' | 'bulk_bin';

export function TriageTable({ results }: TriageTableProps) {
    const [sortField, setSortField] = useState<SortField>('roi');
    const [sortDirection, setSortDirection] = useState<SortDirection>('desc');
    const [filter, setFilter] = useState<FilterType>('all');
    const { addToCollection, isAdding } = useCollection();

    const [savedIds, setSavedIds] = useState<Set<string>>(new Set());

    const handleSort = (field: SortField) => {
        if (sortField === field) {
            setSortDirection(prev => prev === 'asc' ? 'desc' : 'asc');
        } else {
            setSortField(field);
            setSortDirection('desc');
        }
    };

    const handleSave = async (item: BatchResult) => {
        if (!item.result || !item.thumbnailUrl) return;

        // Use the ROI from the item if available (frontend calculated), otherwise fallback to backend
        const backendSource = item.result.roi?.pricing_source;
        const hasLive = backendSource === 'live' || backendSource === 'mixed';
        const roi: RoiResult = item.roi || {
            currentValue: item.result.roi.current_value || 0,
            potentialValue: item.result.roi.potential_value || 0,
            estimatedProfit: item.result.roi.estimated_profit || 0,
            priceSource: hasLive ? (backendSource as 'live' | 'mixed') : 'none',
            recommendation: item.result.roi.recommendation,
            isStale: false,
            currentGrade: item.result.current_grade,
            potentialGrade: item.result.potential_grade,
            reasoningTags: []
        };

        const resultObj = await addToCollection(item.result, roi, item.thumbnailUrl);
        if (resultObj.success) {
            setSavedIds(prev => new Set(prev).add(item.id));
            toast.success('Added to collection');
        } else if (resultObj.message === 'Item already in collection') {
            setSavedIds(prev => new Set(prev).add(item.id));
            toast.info('Item already in collection');
        } else {
            toast.error(resultObj.message || 'Failed to save');
        }
    };

    const filteredAndSortedResults = useMemo(() => {
        let processed = [...results];

        // Filter
        if (filter !== 'all') {
            processed = processed.filter(r => {
                const rec = r.roi?.recommendation || r.result?.roi.recommendation;
                return rec === filter;
            });
        }

        // Sort
        processed.sort((a, b) => {
            if (!a.result || !b.result) return 0;

            let valA: number | string = 0;
            let valB: number | string = 0;

            if (sortField === 'roi') {
                valA = a.roi?.estimatedProfit ?? a.result?.roi.estimated_profit ?? -Infinity;
                valB = b.roi?.estimatedProfit ?? b.result?.roi.estimated_profit ?? -Infinity;
            } else if (sortField === 'current_grade') {
                // Simple string comparison for now, ideally map to numeric values
                valA = a.result.current_grade;
                valB = b.result.current_grade;
            } else if (sortField === 'potential_grade') {
                valA = a.result.potential_grade;
                valB = b.result.potential_grade;
            }

            if (valA < valB) return sortDirection === 'asc' ? -1 : 1;
            if (valA > valB) return sortDirection === 'asc' ? 1 : -1;
            return 0;
        });

        return processed;
    }, [results, sortField, sortDirection, filter]);

    if (results.length === 0) return null;

    return (
        <div>
            <div className="cg-components-batch-triagetable-1" >
                <button onClick={() => setFilter('all')} style={getButtonStyle(filter === 'all')}>All</button>
                <button onClick={() => setFilter('slab_candidate')} style={getButtonStyle(filter === 'slab_candidate')}>Slab Candidate</button>
                <button onClick={() => setFilter('list_raw')} style={getButtonStyle(filter === 'list_raw')}>List Raw</button>
                <button onClick={() => setFilter('bulk_bin')} style={getButtonStyle(filter === 'bulk_bin')}>Bulk Bin</button>
            </div>

            <div className="cg-components-batch-triagetable-2" >
                <table className="cg-components-batch-triagetable-3" >
                    <thead>
                        <tr className="cg-components-batch-triagetable-4" >
                            <th className="cg-components-batch-triagetable-5" >Cover</th>
                            <th className="cg-components-batch-triagetable-6" >File</th>
                            <th className="cg-components-batch-triagetable-7" >Status</th>
                            <th className="cg-components-batch-triagetable-8"  onClick={() => handleSort('current_grade')}>
                                Current Grade {sortField === 'current_grade' && (sortDirection === 'asc' ? '↑' : '↓')}
                            </th>
                            <th className="cg-components-batch-triagetable-9"  onClick={() => handleSort('potential_grade')}>
                                Potential Grade {sortField === 'potential_grade' && (sortDirection === 'asc' ? '↑' : '↓')}
                            </th>
                            <th className="cg-components-batch-triagetable-10"  onClick={() => handleSort('roi')}>
                                ROI {sortField === 'roi' && (sortDirection === 'asc' ? '↑' : '↓')}
                            </th>
                            <th className="cg-components-batch-triagetable-11" >Recommendation</th>
                            <th className="cg-components-batch-triagetable-12" >Actions</th>
                        </tr>
                    </thead>
                    <tbody>
                        {filteredAndSortedResults.map((item) => (
                            <tr key={item.id} className="cg-components-batch-triagetable-13" >
                                <td className="cg-components-batch-triagetable-14" >
                                    {item.thumbnailUrl && (
                                        <img src={item.thumbnailUrl} alt="thumbnail" className="cg-components-batch-triagetable-15"  />
                                    )}
                                </td>
                                <td className="cg-components-batch-triagetable-16" >{item.fileName}</td>
                                <td className="cg-components-batch-triagetable-17" >
                                    <StatusBadge status={item.status} />
                                </td>
                                <td className="cg-components-batch-triagetable-18" >{item.result?.current_grade || '-'}</td>
                                <td className="cg-components-batch-triagetable-19" >{item.result?.potential_grade || '-'}</td>
                                <td className="cg-components-batch-triagetable-20" >
                                    {(() => {
                                        const profit = item.roi?.estimatedProfit ?? item.result?.roi.estimated_profit;
                                        const isStale = item.roi?.isStale;
                                        return (
                                            <div>
                                                {profit !== null && profit !== undefined
                                                    ? `$${profit.toFixed(2)}`
                                                    : '-'}
                                                {isStale && (
                                                    <span title="Price data may be out of date" className="cg-components-batch-triagetable-21" >
                                                        ⚠️
                                                    </span>
                                                )}
                                            </div>
                                        );
                                    })()}
                                </td>
                                <td className="cg-components-batch-triagetable-22" >
                                    {(() => {
                                        const rec = item.roi?.recommendation || item.result?.roi.recommendation;
                                        return rec ? <RecommendationBadge recommendation={rec} /> : null;
                                    })()}
                                </td>
                                <td className="cg-components-batch-triagetable-23" >
                                    {item.status === 'complete' && item.result && (
                                        <button
                                            onClick={() => handleSave(item)}
                                            disabled={isAdding || savedIds.has(item.id)}
                                            className="cg-components-batch-triagetable-24" style={{ backgroundColor: savedIds.has(item.id) ? 'var(--color-success)' : 'var(--accent-teal)', cursor: savedIds.has(item.id) ? 'default' : 'pointer', opacity: isAdding ? 0.7 : 1 }}
                                        >
                                            {savedIds.has(item.id) ? 'Saved' : 'Save'}
                                        </button>
                                    )}
                                </td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
        </div>
    );
}

function getButtonStyle(isActive: boolean) {
    return {
        padding: '0.5rem 1rem',
        borderRadius: '0.25rem',
        border: '1px solid var(--color-border-dark)',
        backgroundColor: isActive ? 'var(--accent-teal)' : 'var(--color-surface)',
        color: isActive ? 'var(--accent-teal-on)' : 'var(--color-text-secondary)',
        cursor: 'pointer',
        fontSize: '0.875rem'
    };
}

function StatusBadge({ status }: { status: string }) {
    const colors: Record<string, string> = {
        pending: 'var(--color-text-muted)',
        processing: 'var(--accent-teal)',
        complete: 'var(--color-success)',
        error: 'var(--color-danger)',
        cancelled: 'var(--color-danger)'
    };
    return <span className="cg-components-batch-triagetable-25" style={{ color: colors[status] || 'var(--accent-blue)' }}>{status}</span>;
}

function RecommendationBadge({ recommendation }: { recommendation: string }) {
    let bg = 'var(--color-info-light)';
    let color = 'var(--accent-blue-soft)';

    if (recommendation === 'slab_candidate') {
        bg = 'var(--color-success-light)';
        color = 'var(--color-success)';
    } else if (recommendation === 'bulk_bin') {
        bg = 'var(--color-error-light)';
        color = 'var(--color-danger)';
    }

    return (
        <span className="cg-components-batch-triagetable-26" style={{ backgroundColor: bg, color: color }}>
            {recommendation.replace('_', ' ')}
        </span>
    );
}
