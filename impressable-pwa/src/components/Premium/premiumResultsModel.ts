import type {
    FinalDefect,
    FinalPremiumResult,
    PremiumGradeReport,
    PremiumReadModelDefect,
    PremiumResultMetadata,
    SyncStatus,
} from '../../types/premiumJob';

export type JourneyStatus = 'complete' | 'partial' | 'unavailable' | 'failed';

export interface JourneyStepModel {
    key: 'identify' | 'compare' | 'assess' | 'calculate' | 'confirm';
    title: string;
    status: JourneyStatus;
    summary: string;
}

export interface PageQualityModel {
    status: JourneyStatus;
    label: string;
    summary: string;
}

export interface NormalizedDefect extends PremiumReadModelDefect {
    legacyPressable?: boolean;
}

export interface NormalizedPremiumResult {
    metadata: PremiumResultMetadata;
    defects: NormalizedDefect[];
    setAsideCount: number;
    setAsideReasons: Record<string, number>;
    pendingReviewCount: number;
    gradeReport: PremiumGradeReport | null;
    provenance: FinalPremiumResult['provenance'];
    isLegacy: boolean;
}

export interface PressabilityModel {
    status: 'available' | 'unavailable';
    recommendation: string;
    pressableDefects: NormalizedDefect[];
    upsideRange: [number, number] | null;
    economics: string;
}

const severityScores: Record<string, number> = {
    negligible: 1,
    trace: 1,
    minor: 3,
    moderate: 5,
    major: 7,
    severe: 10,
};

const familyByType: Record<string, string> = {
    spine_stress: 'spine',
    spine_split: 'spine',
    spine_issue: 'spine',
    corner_wear: 'corner',
    crease_bend: 'crease',
    tear_chip: 'tear',
    missing_piece: 'tear',
    stain: 'stain',
    foxing: 'stain',
    water_damage: 'stain',
    surface_wear: 'surface',
    color_fading: 'surface',
    writing_marking: 'marking',
    tape: 'structural',
    staple_detached: 'structural',
    staple_issue: 'structural',
    detached_cover: 'structural',
};

function familyFor(defectType: string): string {
    return familyByType[defectType] ?? 'other';
}

function normalizeBbox(bbox: number[]): number[] {
    if (bbox.length < 4) return [0, 0, 1000, 1000];
    const values = bbox.slice(0, 4).map((value) => Number(value) || 0);
    if (Math.max(...values.map(Math.abs)) <= 1) {
        return values.map((value) => Math.round(value * 1000));
    }
    return values;
}

function legacyDefect(defect: FinalDefect): NormalizedDefect {
    const severity = defect.severity || 'minor';
    return {
        id: defect.id,
        defect_type: defect.defect_type,
        family: familyFor(defect.defect_type),
        trust_tier: defect.vlm_verified ? 'confirmed' : 'legacy',
        view: defect.slot,
        location: humanize(defect.slot),
        bbox: normalizeBbox(defect.bbox),
        severity_label: humanize(severity),
        severity_score: severityScores[severity.toLowerCase()] ?? 3,
        confidence: defect.confidence,
        color_break: false,
        detection_sources: defect.source ? [defect.source] : [],
        proposal_sources: defect.proposal_sources,
        proposal_source_count: defect.proposal_source_count ?? undefined,
        fused_group_size: defect.fused_group_size ?? undefined,
        geometry_snap_applied: defect.geometry_snap_applied ?? undefined,
        geometry_snap_source: defect.geometry_snap_source,
        geometry_snap_reason: defect.geometry_snap_reason,
        clean_reference_vlm: defect.clean_reference_vlm,
        legacyPressable: defect.pressable,
    };
}

export function normalizePremiumResult(
    result: FinalPremiumResult | null | undefined,
): NormalizedPremiumResult {
    if (!result) {
        return {
            metadata: {},
            defects: [],
            setAsideCount: 0,
            setAsideReasons: {},
            pendingReviewCount: 0,
            gradeReport: null,
            provenance: undefined,
            isLegacy: false,
        };
    }

    const canonicalItems = result.accepted_defects?.items;
    const isCanonical = Array.isArray(canonicalItems) || Boolean(result.grade_report);
    if (isCanonical) {
        return {
            metadata: result.metadata ?? {},
            defects: (canonicalItems ?? []).map((defect) => ({
                ...defect,
                bbox: normalizeBbox(defect.bbox),
            })),
            setAsideCount: result.set_aside_summary?.total_count
                ?? result.review_required?.total_count
                ?? 0,
            setAsideReasons: result.set_aside_summary?.reasons ?? {},
            pendingReviewCount: result.review_required?.total_count ?? 0,
            gradeReport: result.grade_report ?? null,
            provenance: result.provenance,
            isLegacy: false,
        };
    }

    const defects = (result.defects ?? []).map(legacyDefect);
    const gradeAvailable = Number.isFinite(result.current_grade);
    const pressingIds = defects
        .filter((defect) => defect.legacyPressable)
        .map((defect) => defect.id);
    const legacyReport: PremiumGradeReport | null = gradeAvailable
        || result.grading_status
        || result.pressing_analysis
        ? {
            current_grade: result.current_grade ?? null,
            potential_grade: result.potential_grade ?? null,
            grade_confidence: result.grade_confidence ?? null,
            grading_status: result.grading_status ?? (gradeAvailable ? 'complete' : 'partial'),
            analysis_complete: gradeAvailable,
            defects_accepted: defects.length,
            pressing_recommendation: result.pressing_analysis?.recommendation,
            pressing_improvement: result.pressing_analysis?.grade_lift_estimate,
            pressable_defect_ids: pressingIds,
        }
        : null;

    return {
        metadata: result.metadata ?? {
            title: result.comic_title ?? null,
            issue_number: result.issue_number ?? null,
            views_captured: result.slots_processed ?? [],
            page_quality: result.vlm_assessment?.page_quality ?? null,
        },
        defects,
        setAsideCount: result.bouncer_health?.m2f_rejected ?? 0,
        setAsideReasons: result.bouncer_health?.m2f_rejected
            ? { legacy_filter: result.bouncer_health.m2f_rejected }
            : {},
        pendingReviewCount: 0,
        gradeReport: legacyReport,
        provenance: result.provenance,
        isLegacy: true,
    };
}

function hasIdentityEvidence(metadata: PremiumResultMetadata): boolean {
    const identity = metadata.identity;
    return Boolean(
        (identity?.series_name && identity?.issue_number)
        || (metadata.cover_identity_evidence?.series_title
            && metadata.cover_identity_evidence?.issue_number),
    );
}

function hasReferenceEvidence(result: NormalizedPremiumResult): boolean {
    const defectReference = result.defects.some((defect) => {
        const signal = defect.clean_reference_vlm;
        return Boolean(signal && (
            signal.reference_available === true
            || signal.decision
            || signal.match_quality
        ));
    });
    const modelRefs = {
        ...(result.provenance?.model_refs ?? {}),
        ...(result.gradeReport?.provenance?.model_refs ?? {}),
    };
    const modelReference = Object.entries(modelRefs).some(([key, value]) =>
        /clean|reference|dino/i.test(`${key} ${value}`),
    );
    return defectReference || modelReference;
}

function failedGradeStatus(status: string | undefined): boolean {
    return Boolean(status && /failed|error|invalid/i.test(status));
}

export function buildGradingJourney(
    input: FinalPremiumResult | NormalizedPremiumResult | null | undefined,
    jobStatus: SyncStatus = 'FINAL_COMPLETE',
): JourneyStepModel[] {
    const result = 'isLegacy' in (input ?? {})
        ? input as NormalizedPremiumResult
        : normalizePremiumResult(input as FinalPremiumResult | null | undefined);
    const metadata = result.metadata;
    const report = result.gradeReport;
    const identityVerdict = metadata.identity_match_verdict;
    const jobFailed = jobStatus === 'FINAL_FAILED';
    const identityFailed = Boolean(identityVerdict?.error)
        || /different|mismatch|failed/i.test(identityVerdict?.verdict ?? '');
    const identityComplete = metadata.confirmed === true || hasIdentityEvidence(metadata);
    const identityPartial = Boolean(metadata.title || metadata.issue_number || metadata.identity);
    const referencePresent = hasReferenceEvidence(result);
    const acceptedContractPresent = Array.isArray(
        (input as FinalPremiumResult | undefined)?.accepted_defects?.items,
    ) || result.defects.length > 0;
    const gradePresent = report?.current_grade !== null
        && report?.current_grade !== undefined
        && report.current_grade !== '';
    const gradeFailed = jobFailed || failedGradeStatus(report?.grading_status);

    const identifyStatus: JourneyStatus = identityFailed && !identityComplete
        ? 'failed'
        : identityComplete
            ? 'complete'
            : identityPartial
                ? 'partial'
                : 'unavailable';
    const identifySummary = identityComplete
        ? `${identitySource(metadata)} identity evidence matched ${identityLabel(metadata)}.`
        : identityPartial
            ? `Partial identity fields recorded for ${identityLabel(metadata)}.`
            : identityFailed
                ? 'Identity evidence failed validation.'
                : 'No OCR, catalog, or confirmed identity evidence is available.';

    const compareStatus: JourneyStatus = identityFailed
        ? 'failed'
        : referencePresent
            ? 'complete'
            : result.isLegacy && identityVerdict?.verdict
                ? 'partial'
                : 'unavailable';
    const compareSummary = referencePresent
        ? 'Clean-reference or DINO comparison evidence is recorded in the read-model.'
        : identityFailed
            ? 'Reference comparison did not match the submitted issue.'
            : 'No clean-reference or DINO comparison evidence is available.';

    const assessStatus: JourneyStatus = gradeFailed
        ? 'failed'
        : acceptedContractPresent && report?.analysis_complete === true
            ? 'complete'
            : acceptedContractPresent || report
                ? 'partial'
                : 'unavailable';
    const assessSummary = assessStatus === 'complete'
        ? `${result.defects.length} accepted defect${result.defects.length === 1 ? '' : 's'} assessed; ${result.setAsideCount} set aside from accepted evidence.`
        : assessStatus === 'partial'
            ? `${result.defects.length} accepted defect${result.defects.length === 1 ? '' : 's'} recorded while analysis remains partial.`
            : assessStatus === 'failed'
                ? 'Defect assessment did not complete.'
                : 'No structured accepted-defect assessment is available.';

    const calculateStatus: JourneyStatus = gradeFailed
        ? 'failed'
        : gradePresent && report?.analysis_complete === true
            ? 'complete'
            : report
                ? 'partial'
                : 'unavailable';
    const calculateSummary = calculateStatus === 'complete'
        ? report?.audit_locked
            ? `Confirmed grade ${formatGrade(report.current_grade)} from the reviewed defects.`
            : typeof report?.grade_confidence === 'number'
                ? `Structured grade ${formatGrade(report.current_grade)} calculated at ${formatPercent(report.grade_confidence)} confidence.`
                : `Structured grade ${formatGrade(report?.current_grade)}.`
        : calculateStatus === 'partial'
            ? 'Grade calculation is present but still refining or awaiting audit.'
            : calculateStatus === 'failed'
                ? 'Grade calculation failed.'
                : 'No structured grade calculation is available.';

    const confirmStatus: JourneyStatus = report?.audit_locked === true
        ? 'complete'
        : gradeFailed
            ? 'failed'
            : report
                ? 'partial'
                : 'unavailable';
    const confirmSummary = confirmStatus === 'complete'
        ? 'The deterministic audit lock is recorded for this grade.'
        : confirmStatus === 'partial'
            ? report?.audit_lock_required
                ? 'Grade confirmation is pending the required audit lock.'
                : 'Grade confirmation is pending; no completed lock is recorded.'
            : confirmStatus === 'failed'
                ? 'Grade confirmation could not be completed.'
                : 'No grade-lock status is available.';

    return [
        { key: 'identify', title: 'Identify book', status: identifyStatus, summary: identifySummary },
        { key: 'compare', title: 'Compare to reference', status: compareStatus, summary: compareSummary },
        { key: 'assess', title: 'Assess defects', status: assessStatus, summary: assessSummary },
        { key: 'calculate', title: 'Calculate grade', status: calculateStatus, summary: calculateSummary },
        { key: 'confirm', title: 'Confirm grade', status: confirmStatus, summary: confirmSummary },
    ];
}

export function buildPageQuality(
    input: FinalPremiumResult | NormalizedPremiumResult | null | undefined,
): PageQualityModel {
    const result = 'isLegacy' in (input ?? {})
        ? input as NormalizedPremiumResult
        : normalizePremiumResult(input as FinalPremiumResult | null | undefined);
    const pageQuality = result.metadata.page_quality?.trim();
    const validQuality = pageQuality
        && !/unknown|unavailable|not[_ ]?captured|none/i.test(pageQuality);
    if (validQuality) {
        return {
            status: 'complete',
            label: humanize(pageQuality),
            summary: `Page quality was recorded as ${humanize(pageQuality)} from captured evidence.`,
        };
    }
    const centerfoldCaptured = result.metadata.views_captured?.some((view) =>
        /centerfold|interior|page/i.test(view),
    );
    return {
        status: centerfoldCaptured ? 'partial' : 'unavailable',
        label: centerfoldCaptured ? 'Not resolved' : 'Unavailable',
        summary: centerfoldCaptured
            ? 'An interior view exists, but no page-quality conclusion is recorded.'
            : 'No page-quality capture modality was supplied; no page-quality conclusion was made.',
    };
}

export function composeDefectNote(defect: NormalizedDefect): string {
    const family = humanize(defect.family);
    const severity = defect.severity_label || 'Recorded';
    const location = defect.location ? ` at ${humanize(defect.location)}` : '';
    const geometry = describeGeometry(defect.bbox);
    const details = [
        `${geometry} geometry`,
        defect.geometry_snap_applied ? 'aligned to recorded structural geometry' : null,
        defect.color_break ? 'color break recorded' : null,
    ].filter(Boolean);
    return `${severity} ${family} evidence${location}. ${sentence(details.join('; '))}`;
}

export function gradeContribution(
    defect: NormalizedDefect,
    report: PremiumGradeReport | null,
): number | null {
    const driver = report?.worst_defects?.find((item) => item.defect_id === defect.id);
    return typeof driver?.grade_impact === 'number' ? driver.grade_impact : null;
}

export function composeConditionSummary(
    input: FinalPremiumResult | NormalizedPremiumResult | null | undefined,
): string {
    const result = 'isLegacy' in (input ?? {})
        ? input as NormalizedPremiumResult
        : normalizePremiumResult(input as FinalPremiumResult | null | undefined);
    const report = result.gradeReport;
    const numericGrade = numeric(report?.current_grade);
    const gradeSentence = numericGrade === null
        ? 'The final condition grade is unavailable.'
        : `The recorded ${numericGrade.toFixed(1)} grade sits in the ${gradeBand(numericGrade)} range.`;
    const drivers = [...(report?.worst_defects ?? [])]
        .filter((driver) => Number.isFinite(driver.grade_impact))
        .sort((a, b) => b.grade_impact - a.grade_impact)
        .slice(0, 2);
    const driverSentence = drivers.length
        ? `The strongest structured drivers are ${drivers.map((driver) =>
            `${humanize(driver.severity_label)} ${humanize(driver.defect_type)} (-${driver.grade_impact.toFixed(1)})`,
        ).join(' and ')}.`
        : result.defects.length
            ? `${result.defects.length} accepted defect${result.defects.length === 1 ? '' : 's'} are recorded, but isolated grade contributions are unavailable.`
            : 'No accepted defects are recorded.';
    const confidence = report?.grade_confidence;
    const confidenceSentence = typeof confidence === 'number'
        ? `Grade confidence is ${confidenceBand(confidence)} at ${formatPercent(confidence)}${result.pendingReviewCount ? `, with ${result.pendingReviewCount} proposal${result.pendingReviewCount === 1 ? '' : 's'} still pending review` : ''}.`
        : 'Grade confidence is unavailable.';
    return `${gradeSentence} ${driverSentence} ${confidenceSentence}`;
}

export function buildPressability(
    input: FinalPremiumResult | NormalizedPremiumResult | null | undefined,
): PressabilityModel {
    const result = 'isLegacy' in (input ?? {})
        ? input as NormalizedPremiumResult
        : normalizePremiumResult(input as FinalPremiumResult | null | undefined);
    const report = result.gradeReport;
    const ids = new Set(report?.pressable_defect_ids ?? []);
    const pressableDefects = result.defects.filter((defect) =>
        ids.has(defect.id) || defect.legacyPressable === true,
    );
    const improvement = numeric(report?.pressing_improvement);
    const upsideRange: [number, number] | null = improvement === null || improvement <= 0
        ? null
        : [
            roundTenth(Math.max(0.1, improvement * 0.6)),
            roundTenth(Math.max(0.1, improvement * 1.25)),
        ];
    const recommendation = humanize(report?.pressing_recommendation ?? 'uncertain');
    const hasPressingEvidence = Boolean(
        report?.pressing_recommendation
        || report?.pressable_defect_ids?.length
        || report?.pressing_improvement,
    );

    return {
        status: hasPressingEvidence ? 'available' : 'unavailable',
        recommendation,
        pressableDefects,
        upsideRange,
        economics: composeEconomics(report),
    };
}

function composeEconomics(report: PremiumGradeReport | null): string {
    const cost = (numeric(report?.estimated_pressing_cost) ?? 0)
        + (numeric(report?.estimated_grading_fee) ?? 0);
    const currentValue = numeric(report?.estimated_current_value);
    const improvedValue = numeric(report?.estimated_pressed_value);
    const roi = numeric(report?.pressing_roi_percentage);
    if (roi !== null && cost > 0) {
        return `Probability-weighted ROI is ${Math.round(roi)}% against ${currency(cost)} in listed pressing and grading costs.`;
    }
    if (currentValue !== null && improvedValue !== null && cost > 0) {
        const spread = improvedValue - currentValue;
        return `The modeled value spread is ${currency(spread)} against ${currency(cost)} in listed pressing and grading costs.`;
    }
    return 'Cost/benefit is unavailable because the read-model does not include both value and service-cost evidence.';
}

export function humanize(value: string): string {
    return value.replace(/_/g, ' ').replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function sentence(value: string): string {
    if (!value) return 'No additional geometry attributes were recorded.';
    return `${value.charAt(0).toUpperCase()}${value.slice(1)}.`;
}

function describeGeometry(bbox: number[]): string {
    const [x1 = 0, y1 = 0, x2 = 0, y2 = 0] = bbox;
    const width = Math.max(1, x2 - x1);
    const height = Math.max(1, y2 - y1);
    const area = (width * height) / 1_000_000;
    const scale = area < 0.01 ? 'compact' : area > 0.08 ? 'broad' : 'localized';
    const shape = height > width * 1.7
        ? 'vertical'
        : width > height * 1.7
            ? 'horizontal'
            : 'regional';
    return `${scale} ${shape}`;
}

function identitySource(metadata: PremiumResultMetadata): string {
    const source = metadata.identity?.source;
    if (source === 'cert_lookup') return 'Certificate lookup';
    if (source === 'label_ocr') return 'Label OCR';
    if (source === 'cover_ocr') return metadata.identity?.gcd_issue_id ? 'Cover OCR + GCD' : 'Cover OCR';
    if (metadata.cover_identity_evidence) {
        return metadata.identity?.gcd_issue_id ? 'OCR + GCD' : 'OCR';
    }
    if (metadata.confirmed) return 'Confirmed metadata';
    return 'Structured';
}

function identityLabel(metadata: PremiumResultMetadata): string {
    const title = metadata.identity?.series_name
        || metadata.cover_identity_evidence?.series_title
        || metadata.title
        || 'the submitted book';
    const issue = metadata.identity?.issue_number
        || metadata.cover_identity_evidence?.issue_number
        || metadata.issue_number;
    return issue ? `${title} #${issue}` : title;
}

function formatGrade(value: string | number | null | undefined): string {
    const parsed = numeric(value);
    return parsed === null ? 'pending' : parsed.toFixed(1);
}

function formatPercent(value: number | null | undefined): string {
    return typeof value === 'number' ? `${Math.round(value * 100)}%` : 'unavailable';
}

function numeric(value: string | number | null | undefined): number | null {
    if (value === null || value === undefined || value === '') return null;
    const parsed = typeof value === 'number' ? value : Number.parseFloat(value);
    return Number.isFinite(parsed) ? parsed : null;
}

function gradeBand(grade: number): string {
    if (grade >= 9.2) return 'Near Mint';
    if (grade >= 8.0) return 'Very Fine';
    if (grade >= 6.0) return 'Fine';
    if (grade >= 4.0) return 'Very Good';
    if (grade >= 2.0) return 'Good';
    if (grade >= 1.0) return 'Fair';
    return 'Poor';
}

function confidenceBand(confidence: number): string {
    if (confidence >= 0.85) return 'high';
    if (confidence >= 0.65) return 'moderate';
    return 'limited';
}

function currency(value: number): string {
    return new Intl.NumberFormat('en-US', {
        style: 'currency',
        currency: 'USD',
        maximumFractionDigits: 0,
    }).format(value);
}

function roundTenth(value: number): number {
    return Math.round(value * 10) / 10;
}
