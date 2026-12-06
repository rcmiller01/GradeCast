import { useState } from 'react';
import { Activity,
    BadgeDollarSign,
    Crop,
    EyeOff,
    Gauge,
    Sparkles,
} from 'lucide-react';

import { IconTile, SectionHeading, StatusPill, DesignGradeBadge, DefectDot } from '../UI';
import type { DefectSeverity } from '../UI';
import type {
    FinalPremiumResult,
    PremiumGradeReport,
    SyncStatus,
} from '../../types/premiumJob';
import { GradingJourney } from './GradingJourney';
import {
    buildPressability,
    composeConditionSummary,
    composeDefectNote,
    gradeContribution,
    humanize,
    normalizePremiumResult,
    type NormalizedDefect,
    type NormalizedPremiumResult,
} from './premiumResultsModel';
import './PremiumResults.css';
import '../../styles/screen-restyle.css';
import { isFinalCollectionGrade, syncJobToCollection } from '../../services/collectionSyncService';
import { toast } from 'sonner';


export interface PremiumResultsSurfaceProps {
    result?: FinalPremiumResult | null;
    jobStatus?: SyncStatus;
    imageUrls?: Partial<Record<string, string>>;
    jobId?: string;
}

const familyLanes: Record<string, 'teal' | 'blue' | 'purple' | 'pink' | 'danger'> = {
    spine: 'teal',
    corner: 'blue',
    crease: 'purple',
    tear: 'pink',
    stain: 'blue',
    surface: 'teal',
    marking: 'purple',
    structural: 'danger',
    other: 'blue',
};

/** Map a grader severity label onto the design-system defect dot scale. */
function severityForDot(label: string): DefectSeverity {
    const normalized = label.toLowerCase();
    if (normalized.includes('severe') || normalized.includes('critical') || normalized.includes('high')) return 'high';
    if (normalized.includes('moderate') || normalized.includes('medium')) return 'medium';
    return 'low';
}

export function PremiumResultsSurface({
    result,
    jobStatus = 'FINAL_COMPLETE',
    imageUrls = {},
    jobId,
}: PremiumResultsSurfaceProps) {
    const normalized = normalizePremiumResult(result);
    const report = normalized.gradeReport;
    const grade = displayGrade(report);
    const confidence = report?.grade_confidence;
    const isRefining = jobStatus !== 'FINAL_COMPLETE' && jobStatus !== 'FINAL_FAILED';
    const [saved, setSaved] = useState(false);
    const [saving, setSaving] = useState(false);
    const save = async () => { if (!jobId || saved || saving) return; setSaving(true); try { const item = await syncJobToCollection(jobId); if (item) { setSaved(true); toast.success('Added to your Collection'); } } catch { toast.error('Could not save to Collection'); } finally { setSaving(false); } };

    return (
        <div className="premium-results" data-testid="premium-results-surface">
            <section className="condition-summary" aria-labelledby="condition-summary-title">
                <div className="condition-summary__grade">
                    <span className="condition-summary__eyebrow">
                        {isRefining ? 'Refining result' : 'AI Grade'}
                    </span>
                    <DesignGradeBadge
                        grade={grade === '—' ? null : Number.parseFloat(grade)}
                        source="ai"
                        size="hero"
                        data-testid="condition-summary-hero-badge"
                    />
                    <span>{grade === '—' ? 'Grade unavailable' : 'Premium grade'}</span>
                </div>
                <div className="condition-summary__copy">
                    <div className="condition-summary__heading">
                        <IconTile icon={<Activity />} accentLane="teal" size="sm" />
                        <div>
                            <span className="condition-summary__eyebrow">Whole-book summary</span>
                            <h2 id="condition-summary-title">Condition forecast</h2>
                        </div>
                        {normalized.isLegacy && (
                            <StatusPill accentLane="purple">Legacy-safe</StatusPill>
                        )}
                    </div>
                    <p>{composeConditionSummary(normalized)}</p>
                    <div className="condition-summary__metrics">
                        <span>
                            <strong>{normalized.defects.length}</strong>
                            accepted
                        </span>
                        <span>
                            <strong>{normalized.setAsideCount}</strong>
                            set aside
                        </span>
                        <span>
                            <strong>{typeof confidence === 'number' ? `${Math.round(confidence * 100)}%` : '—'}</strong>
                            confidence
                        </span>
                    </div>
                </div>
            </section>

            <GradingJourney result={normalized} jobStatus={jobStatus} />

            <section className="premium-results__section" aria-labelledby="defect-evidence-title">
                <SectionHeading
                    id="defect-evidence-title"
                    overline="Accepted evidence only"
                    title="Defect evidence"
                    description="Notes are composed from recorded family, severity, location, and geometry fields."
                />

                {normalized.defects.length ? (
                    <div className="defect-evidence-grid">
                        {normalized.defects.map((defect) => (
                            <DefectEvidenceCard
                                defect={defect}
                                report={report}
                                imageUrl={imageForView(imageUrls, defect.view)}
                                key={defect.id}
                            />
                        ))}
                    </div>
                ) : (
                    <div className="premium-results__empty">
                        <IconTile icon={<Crop />} accentLane="blue" />
                        <div>
                            <h3>Accepted evidence unavailable</h3>
                            <p>
                                {isRefining
                                    ? 'The job is still refining; accepted defect cards will appear only when structured evidence arrives.'
                                    : 'This result does not contain structured accepted-defect evidence.'}
                            </p>
                        </div>
                    </div>
                )}

                <SetAsideDisclosure result={normalized} />
            </section>

            <PressabilityPanel result={normalized} />
            <footer className="premium-results__footer">
                {jobStatus === 'FINAL_COMPLETE' && isFinalCollectionGrade(result) ? <button type="button" onClick={() => void save()} disabled={!jobId || saved || saving}>{saved ? 'Saved to Collection' : saving ? 'Saving…' : 'Save to Collection'}</button> : <><span>Result pending finalization.</span><a href="/scan">Back to Scan</a></>}
            </footer>
        </div>
    );
}

interface DefectEvidenceCardProps {
    defect: NormalizedDefect;
    report: PremiumGradeReport | null;
    imageUrl?: string;
}

export function DefectEvidenceCard({
    defect,
    report,
    imageUrl,
}: DefectEvidenceCardProps) {
    const contribution = gradeContribution(defect, report);
    const lane = familyLanes[defect.family] ?? 'blue';

    return (
        <article className={`defect-evidence-card accent-${lane}`} data-defect-id={defect.id}>
            <EvidenceCrop
                imageUrl={imageUrl}
                bbox={defect.bbox}
                label={`${humanize(defect.defect_type)} evidence crop`}
            />
            <div className="defect-evidence-card__body">
                <div className="defect-evidence-card__heading">
                    <div>
                        <span className="defect-evidence-card__family">{humanize(defect.family)} family</span>
                        <h3>
                            <DefectDot
                                severity={severityForDot(defect.severity_label)}
                                aria-hidden="true"
                            />
                            {humanize(defect.defect_type)}
                        </h3>
                    </div>
                    <StatusPill accentLane={lane}>{defect.severity_label}</StatusPill>
                </div>

                <dl className="defect-evidence-card__metrics">
                    <div>
                        <dt>Confidence</dt>
                        <dd>{Math.round(defect.confidence * 100)}%</dd>
                    </div>
                    <div>
                        <dt>Grade contribution</dt>
                        <dd>{contribution === null ? 'Not isolated' : `-${contribution.toFixed(1)}`}</dd>
                    </div>
                    <div>
                        <dt>View</dt>
                        <dd>{humanize(defect.view)}</dd>
                    </div>
                </dl>

                <p className="defect-evidence-card__note">
                    <strong>Grader note</strong>
                    {composeDefectNote(defect)}
                </p>
            </div>
        </article>
    );
}

function EvidenceCrop({
    imageUrl,
    bbox,
    label,
}: {
    imageUrl?: string;
    bbox: number[];
    label: string;
}) {
    if (!imageUrl) {
        return (
            <div className="evidence-crop evidence-crop--empty" role="img" aria-label={`${label} unavailable`}>
                <Crop />
                <span>Retained view unavailable</span>
            </div>
        );
    }

    const [x1 = 0, y1 = 0, x2 = 1000, y2 = 1000] = bbox;
    const width = Math.max(12, x2 - x1);
    const height = Math.max(12, y2 - y1);
    const cropStyle = {
        width: `${(1000 / width) * 100}%`,
        height: `${(1000 / height) * 100}%`,
        left: `${-(x1 / width) * 100}%`,
        top: `${-(y1 / height) * 100}%`,
    };

    return (
        <div className="evidence-crop">
            <img src={imageUrl} alt={label} style={cropStyle} />
            <span className="evidence-crop__label">Recorded crop</span>
        </div>
    );
}

function SetAsideDisclosure({ result }: { result: NormalizedPremiumResult }) {
    const reasons = Object.entries(result.setAsideReasons);
    return (
        <details className="set-aside-disclosure">
            <summary>
                <span>
                    <EyeOff />
                    Reviewed and set aside
                </span>
                <strong>{result.setAsideCount}</strong>
            </summary>
            <p>
                These proposals are not included in the accepted defect cards or their grade drivers.
                {result.pendingReviewCount
                    ? ` ${result.pendingReviewCount} remain marked for review in the read-model.`
                    : ''}
            </p>
            {reasons.length > 0 && (
                <ul>
                    {reasons.map(([reason, count]) => (
                        <li key={reason}>
                            <span>{humanize(reason)}</span>
                            <strong>{count}</strong>
                        </li>
                    ))}
                </ul>
            )}
        </details>
    );
}

export function PressabilityPanel({ result }: { result: NormalizedPremiumResult }) {
    const pressing = buildPressability(result);
    const upside = pressing.upsideRange
        ? `+${pressing.upsideRange[0].toFixed(1)} to +${pressing.upsideRange[1].toFixed(1)}`
        : 'Unavailable';

    return (
        <section className="pressability-panel" aria-labelledby="pressability-title">
            <div className="pressability-panel__heading">
                <IconTile icon={<Sparkles />} accentLane="yellow" />
                <div>
                    <span className="pressability-panel__eyebrow">GradeCast forecast</span>
                    <h2 id="pressability-title">Pressability</h2>
                </div>
                <StatusPill accentLane="yellow">
                    {pressing.status === 'available' ? pressing.recommendation : 'Unavailable'}
                </StatusPill>
            </div>

            <div className="pressability-panel__grid">
                <div className="pressability-panel__metric">
                    <Gauge />
                    <span>Modeled grade-point upside</span>
                    <strong>{upside}</strong>
                    <small>Probability-weighted range from recorded pressing analysis.</small>
                </div>
                <div className="pressability-panel__metric">
                    <BadgeDollarSign />
                    <span>Cost / benefit</span>
                    <p>{pressing.economics}</p>
                </div>
            </div>

            <div className="pressability-panel__defects">
                <h3>Likely pressable accepted defects</h3>
                {pressing.pressableDefects.length ? (
                    <ul>
                        {pressing.pressableDefects.map((defect) => (
                            <li key={defect.id}>
                                <span>{humanize(defect.defect_type)}</span>
                                <span>{defect.location ? humanize(defect.location) : humanize(defect.view)}</span>
                            </li>
                        ))}
                    </ul>
                ) : (
                    <p>No accepted defects are marked pressable in this read-model.</p>
                )}
            </div>

            <p className="pressability-panel__caveat">
                This is an uncertain forecast based on the recorded evidence, service assumptions, and value inputs.
            </p>
        </section>
    );
}

function imageForView(
    imageUrls: Partial<Record<string, string>>,
    view: string,
): string | undefined {
    const aliases: Record<string, string> = {
        front_flat: 'front_cover',
        back_flat: 'back_cover',
        front_angled: 'angled_front',
        centerfold: 'centerfold',
    };
    return imageUrls[view] ?? imageUrls[aliases[view]];
}

function displayGrade(report: PremiumGradeReport | null): string {
    const value = report?.current_grade;
    if (value === null || value === undefined || value === '') return '—';
    const numericValue = typeof value === 'number' ? value : Number.parseFloat(value);
    return Number.isFinite(numericValue) ? numericValue.toFixed(1) : '—';
}

export default PremiumResultsSurface;
