import { useState } from 'react';
import { AnalyzeResponse } from '../../types/nodeTypes';
import { DimensionScoreChart } from './DimensionScoreChart';

interface GradeBreakdownProps {
    result: AnalyzeResponse;
}

export function GradeBreakdown({ result }: GradeBreakdownProps) {
    const { grading_meta, defects, current_grade, dimension_scores, confidence_display } = result;
    const [isExpanded, setIsExpanded] = useState(false);

    if (!grading_meta) return null;

    // Calculate top 5 defects by grade impact
    const rankedDefects = [...defects]
        .filter(d => d.expected_grade_delta_max > 0)
        .sort((a, b) => b.expected_grade_delta_max - a.expected_grade_delta_max)
        .slice(0, 5);

    return (
        <div className="cg-components-scan-gradebreakdown-1" >
            {/* Header - Always visible */}
            <button
                onClick={() => setIsExpanded(!isExpanded)}
                className="cg-components-scan-gradebreakdown-2"
            >
                <span>📊 Grade Calculation Breakdown</span>
                <span className="cg-components-scan-gradebreakdown-3" >
                    {isExpanded ? '▼' : '▶'}
                </span>
            </button>

            {/* Expandable Content */}
            {isExpanded && (
                <div className="cg-components-scan-gradebreakdown-4" >
                    <div className="cg-components-scan-gradebreakdown-5" >
                        <div className="cg-components-scan-gradebreakdown-6" >
                            <span>Base Score:</span>
                            <span className="cg-components-scan-gradebreakdown-7" >10.0</span>
                        </div>
                        <div className="cg-components-scan-gradebreakdown-8" >
                            <span>After Defects:</span>
                            <span className="cg-components-scan-gradebreakdown-9" >{grading_meta.calculated_score.toFixed(2)}</span>
                        </div>
                        <div className="cg-components-scan-gradebreakdown-10" >
                            <span>Final Grade (snapped):</span>
                            <span className="cg-components-scan-gradebreakdown-11" >{current_grade}</span>
                        </div>
                    </div>

                    {grading_meta.cap_applied && (
                        <div className="cg-components-scan-gradebreakdown-12" >
                            ⚠ Grade capped at {grading_meta.cap_value} due to: <strong>{grading_meta.cap_reason}</strong>
                        </div>
                    )}

                    {rankedDefects.length > 0 && (
                        <div>
                            <div className="cg-components-scan-gradebreakdown-13" >
                                Top Contributing Defects:
                            </div>
                            <ul className="cg-components-scan-gradebreakdown-14" >
                                {rankedDefects.map(d => (
                                    <li key={d.id} className="cg-components-scan-gradebreakdown-15" >
                                        <span className="cg-components-scan-gradebreakdown-16" >
                                            {d.type.replace(/_/g, ' ')}
                                        </span>
                                        {d.severity && (
                                            <span className="cg-components-scan-gradebreakdown-17" style={{ backgroundColor: getSeverityColor(d.severity) }}>
                                                {d.severity.toUpperCase()}
                                            </span>
                                        )}
                                        <span className="cg-components-scan-gradebreakdown-18" >
                                            Impact: {d.expected_grade_delta_min.toFixed(1)}-{d.expected_grade_delta_max.toFixed(1)} pts
                                        </span>
                                    </li>
                                ))}
                            </ul>
                        </div>
                    )}

                    {rankedDefects.length === 0 && (
                        <div className="cg-components-scan-gradebreakdown-19" >
                            No significant defects detected
                        </div>
                    )}

                    {/* Dimension Score Visualization */}
                    <DimensionScoreChart
                        dimensionScores={dimension_scores || grading_meta.dimension_scores}
                        confidenceDisplay={confidence_display || grading_meta.confidence_display}
                    />
                </div>
            )}
        </div>
    );
}

function getSeverityColor(severity: string): string {
    const colors: Record<string, string> = {
        'minor': 'var(--color-success)',
        'moderate': 'var(--accent-yellow)',
        'major': 'var(--color-danger)',
        'critical': 'var(--color-danger)',
        'severe': 'var(--color-danger)'
    };
    return colors[severity.toLowerCase()] || 'var(--accent-blue)';
}
