import { useMemo } from 'react';

interface DimensionScoreChartProps {
    dimensionScores?: Record<string, number>;
    confidenceDisplay?: string;
}

// Human-readable labels for dimension names
const DIMENSION_LABELS: Record<string, string> = {
    surface_integrity: 'Surface',
    edge_integrity: 'Edges',
    corner_integrity: 'Corners',
    structural_integrity: 'Structure',
    surface_contamination: 'Stains',
    manufacturing_anomalies: 'Defects',
    'derived.spine_integrity': 'Spine',
    'derived.staple_condition': 'Staples',
};

// Color based on score (0=green, 1=red)
function getScoreColor(score: number): string {
    if (score <= 0.1) return 'var(--color-success)'; // Green - excellent
    if (score <= 0.3) return 'var(--color-success)'; // Light green - good
    if (score <= 0.5) return 'var(--accent-yellow)'; // Yellow - fair
    if (score <= 0.7) return 'var(--accent-yellow)'; // Orange - poor
    return 'var(--color-danger)'; // Red - bad
}

function getScoreLabel(score: number): string {
    if (score <= 0.1) return 'Excellent';
    if (score <= 0.3) return 'Good';
    if (score <= 0.5) return 'Fair';
    if (score <= 0.7) return 'Poor';
    return 'Bad';
}

export function DimensionScoreChart({ dimensionScores, confidenceDisplay }: DimensionScoreChartProps) {
    const sortedDimensions = useMemo(() => {
        if (!dimensionScores) return [];

        return Object.entries(dimensionScores)
            .filter((entry) => entry[1] > 0) // Only show dimensions with issues
            .sort((a, b) => b[1] - a[1]) // Sort by score descending (worst first)
            .slice(0, 6); // Show top 6
    }, [dimensionScores]);

    if (!dimensionScores || Object.keys(dimensionScores).length === 0) {
        return null;
    }

    return (
        <div className="cg-components-scan-dimensionscorechart-1" >
            {/* Header with confidence display */}
            <div className="cg-components-scan-dimensionscorechart-2" >
                <span className="cg-components-scan-dimensionscorechart-3" >
                    📊 Condition Breakdown
                </span>
                {confidenceDisplay && (
                    <span className="cg-components-scan-dimensionscorechart-4" >
                        {confidenceDisplay}
                    </span>
                )}
            </div>

            {/* Dimension bars */}
            <div className="cg-components-scan-dimensionscorechart-5" >
                {sortedDimensions.map(([dimension, score]) => (
                    <div key={dimension} className="cg-components-scan-dimensionscorechart-6" >
                        {/* Label */}
                        <div className="cg-components-scan-dimensionscorechart-7" >
                            {DIMENSION_LABELS[dimension] || dimension.replace(/_/g, ' ').replace('derived.', '')}
                        </div>

                        {/* Bar container */}
                        <div className="cg-components-scan-dimensionscorechart-8" >
                            {/* Filled bar */}
                            <div className="cg-components-scan-dimensionscorechart-9" style={{ width: `${Math.min(score * 100, 100)}%`, backgroundColor: getScoreColor(score) }} />
                        </div>

                        {/* Score indicator */}
                        <div className="cg-components-scan-dimensionscorechart-10" style={{ color: getScoreColor(score) }}>
                            {getScoreLabel(score)}
                        </div>
                    </div>
                ))}
            </div>

            {/* All dimensions good message */}
            {sortedDimensions.length === 0 && (
                <div className="cg-components-scan-dimensionscorechart-11" >
                    ✅ All dimensions excellent
                </div>
            )}
        </div>
    );
}
