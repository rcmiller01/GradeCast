import {
    qualityVerdict,
    type ImageQualityReport,
    type QualityCheckIssue,
} from '../../types/uploadQuality';

interface QualityWarningProps {
    report: ImageQualityReport;
    onProceed: () => void;
    onRetake: () => void;
    allowProceed?: boolean;
    warningAccent?: 'yellow' | 'blue';
}

const ISSUE_ICONS: Record<string, string> = {
    glare: '✨',
    skew: '↗️',
    shadow: '🌓',
    blur: '🔍',
    low_resolution: '📐',
    too_dark: '🌙',
    too_bright: '☀️'
};

const SEVERITY_COLORS: Record<string, { bg: string; border: string; text: string }> = {
    none: { bg: 'var(--color-success)', border: 'var(--color-success)', text: 'var(--color-success)' },
    mild: { bg: 'var(--accent-yellow)', border: 'var(--accent-yellow)', text: 'var(--accent-yellow)' },
    moderate: { bg: 'var(--accent-yellow)', border: 'var(--accent-yellow)', text: 'var(--accent-yellow)' },
    severe: { bg: 'var(--color-danger)', border: 'var(--color-danger)', text: 'var(--color-danger)' }
};

function IssueItem({
    issue,
    warningAccent,
}: {
    issue: QualityCheckIssue;
    warningAccent: 'yellow' | 'blue';
}) {
    if (issue.severity === 'none') return null;

    const colors =
        warningAccent === 'blue' && issue.severity === 'moderate'
            ? {
                bg: 'color-mix(in srgb, var(--accent-blue) 12%, transparent)',
                border: 'var(--accent-blue)',
                text: 'var(--accent-blue)',
            }
            : SEVERITY_COLORS[issue.severity];
    const icon = ISSUE_ICONS[issue.issue] || '⚠️';

    return (
        <div className="cg-components-scan-qualitywarning-1" style={{ backgroundColor: colors.bg, borderLeft: `3px solid ${colors.border}` }}>
            <span className="cg-components-scan-qualitywarning-2" >{icon}</span>
            <div className="cg-components-scan-qualitywarning-3" >
                <div className="cg-components-scan-qualitywarning-4" >
                    <span className="cg-components-scan-qualitywarning-5" style={{ color: colors.text }}>
                        {issue.issue.replace(/_/g, ' ')}
                    </span>
                    <span className="cg-components-scan-qualitywarning-6" style={{ backgroundColor: colors.border }}>
                        {issue.severity}
                    </span>
                </div>
                <p className="cg-components-scan-qualitywarning-7" >
                    {issue.message}
                </p>
            </div>
        </div>
    );
}

function ScoreMeter({
    score,
    warningAccent,
}: {
    score: number;
    warningAccent: 'yellow' | 'blue';
}) {
    const getColor = (s: number) => {
        if (s >= 80) return 'var(--color-success)';
        if (s >= 40) {
            return warningAccent === 'blue'
                ? 'var(--accent-blue)'
                : 'var(--accent-yellow)';
        }
        return 'var(--color-danger)';
    };

    return (
        <div className="cg-components-scan-qualitywarning-8" >
            <div className="cg-components-scan-qualitywarning-9" >
                <span className="cg-components-scan-qualitywarning-10" >Image Quality Score</span>
                <span className="cg-components-scan-qualitywarning-11" style={{ color: getColor(score) }}>
                    {Math.round(score)}/100
                </span>
            </div>
            <div className="cg-components-scan-qualitywarning-12" >
                <div className="cg-components-scan-qualitywarning-13" style={{ width: `${score}%`, backgroundColor: getColor(score) }} />
            </div>
        </div>
    );
}

export function QualityWarning({
    report,
    onProceed,
    onRetake,
    allowProceed = true,
    warningAccent = 'yellow',
}: QualityWarningProps) {
    const significantIssues = report.issues.filter(i => i.severity !== 'none');
    const severeCount = report.issues.filter(i => i.severity === 'severe').length;
    const moderateCount = report.issues.filter(i => i.severity === 'moderate').length;

    // Determine overall status
    const verdict = qualityVerdict(report);
    const isCritical = verdict === 'block' || severeCount > 0;
    const hasWarnings = verdict === 'warn' || moderateCount > 0;

    return (
        <div className="cg-components-scan-qualitywarning-14" >
            {/* Header */}
            <div className="cg-components-scan-qualitywarning-15" >
                <span className="cg-components-scan-qualitywarning-16" >
                    {isCritical ? '⚠️' : hasWarnings ? '⚡' : '✅'}
                </span>
                <h3 className="cg-components-scan-qualitywarning-17" >
                    {isCritical
                        ? 'Image Quality Issues Detected'
                        : hasWarnings
                            ? 'Image Quality Could Be Better'
                            : 'Image Quality Looks Good'
                    }
                </h3>
            </div>

            {/* Score */}
            <ScoreMeter score={report.overall_score} warningAccent={warningAccent} />

            {/* Issues */}
            {significantIssues.length > 0 && (
                <div className="cg-components-scan-qualitywarning-18" >
                    <p className="cg-components-scan-qualitywarning-19" >
                        The following issues may affect grading accuracy:
                    </p>
                    {significantIssues.map((issue, idx) => (
                        <IssueItem key={idx} issue={issue} warningAccent={warningAccent} />
                    ))}
                </div>
            )}

            {/* Recommendations */}
            {report.recommendations.length > 0 && (
                <div className="cg-components-scan-qualitywarning-20" >
                    <p className="cg-components-scan-qualitywarning-21" >
                        Recommendations
                    </p>
                    <ul className="cg-components-scan-qualitywarning-22" >
                        {report.recommendations.map((rec, idx) => (
                            <li key={idx} className="cg-components-scan-qualitywarning-23" >{rec}</li>
                        ))}
                    </ul>
                </div>
            )}

            {/* Metadata */}
            {report.metadata.width && report.metadata.height && (
                <p className="cg-components-scan-qualitywarning-24" >
                    Image: {report.metadata.width} x {report.metadata.height} px
                    {report.metadata.format && ` (${report.metadata.format})`}
                </p>
            )}

            {/* Actions */}
            <div className="cg-components-scan-qualitywarning-25" >
                <button
                    onClick={onRetake}
                    className="cg-components-scan-qualitywarning-26"
                >
                    Retake Photo
                </button>
                {allowProceed && (
                    <button
                        onClick={onProceed}
                        className="cg-components-scan-qualitywarning-27"
                        style={{ backgroundColor: warningAccent === 'blue' ? 'var(--accent-blue)' : isCritical ? 'var(--color-danger)' : 'var(--accent-teal)' }}
                    >
                        {isCritical
                            ? 'Proceed Anyway'
                            : warningAccent === 'blue'
                                ? 'Acknowledge & Continue'
                                : 'Continue'}
                    </button>
                )}
            </div>
        </div>
    );
}
