export type QualitySeverity = 'none' | 'mild' | 'moderate' | 'severe';
export type UploadQualityVerdict = 'pass' | 'warn' | 'block';

export interface QualityCheckIssue {
    issue:
        | 'glare'
        | 'skew'
        | 'shadow'
        | 'blur'
        | 'low_resolution'
        | 'too_dark'
        | 'too_bright'
        | string;
    severity: QualitySeverity;
    score: number;
    message: string;
    details: Record<string, unknown>;
}

export interface ImageQualityReport {
    overall_score: number;
    passed: boolean;
    issues: QualityCheckIssue[];
    recommendations: string[];
    metadata: {
        width?: number;
        height?: number;
        format?: string;
        error?: string;
        [key: string]: unknown;
    };
    verdict?: UploadQualityVerdict;
    allowed?: boolean;
    requires_acknowledgment?: boolean;
    acknowledged?: boolean;
    acknowledged_at?: string | null;
    acknowledgment_source?: string | null;
    gate_enabled?: boolean;
    dry_run?: boolean;
    // 'unavailable' is client-assigned when the analyzer could not be reached;
    // it always accompanies allowed: true (screening never fails closed).
    enforcement_mode?: 'enforced' | 'dry_run' | 'disabled' | 'unavailable';
    policy_version?: string;
    checked_at?: string;
    analysis_ms?: number;
}

export interface ImageSelectionContext {
    qualityGate?: ImageQualityReport;
    acknowledged: boolean;
}

export function qualityVerdict(report: ImageQualityReport): UploadQualityVerdict {
    if (report.verdict) return report.verdict;
    if (report.issues.some((issue) => issue.severity === 'severe')) return 'block';
    if (report.issues.some((issue) => issue.severity === 'moderate')) return 'warn';
    return 'pass';
}
