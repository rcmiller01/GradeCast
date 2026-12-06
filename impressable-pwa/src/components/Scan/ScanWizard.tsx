import { useState, useRef } from 'react';
import { ImageUpload } from './ImageUpload';
import { FullGradingSession } from '../../types/nodeTypes';
import { ComicIdentityInput } from './ComicIdentityInput';
import { SaveToCollectionModal } from './SaveToCollectionModal';
import type { IdentityOverride } from '../../utils/collectionMappers';
import {
    uploadPremiumView,
    submitGradingJob,
    pollJobStatus,
    base64ToBlob,
    type ViewSlot,
    type PremiumGradeResult,
    type PremiumJobStatus,
    type PremiumReadModelDefect,
} from '../../api/premiumApi';
import type { ImageSelectionContext, ImageQualityReport } from '../../types/uploadQuality';
import { qualityVerdict } from '../../types/uploadQuality';
import { StatusPill, ActionBar } from '../UI';
import '../../styles/screen-restyle.css';

export type ImageRole = 'front_cover' | 'back_cover' | 'interior_page' | 'staples_centerfold';

interface ScanWizardProps {
    onSaveWithIdentity: (session: FullGradingSession, images: Record<ImageRole, string | null>, identity: IdentityOverride) => void;
    onReset: () => void;
}

// Premium pipeline view steps. Front/back are required; angled/centerfold add evidence.
export type AngledRole = 'front_angled' | 'back_angled';
const PREMIUM_STEPS: { role: ImageRole | AngledRole; viewSlot: ViewSlot; title: string; description: string; required: boolean }[] = [
    {
        role: 'front_cover',
        viewSlot: 'front_flat',
        title: 'Front Cover (Flat)',
        description: 'Capture the front cover, flat and square-on. Ensure good lighting — focus on corners and spine.',
        required: true,
    },
    {
        role: 'back_cover',
        viewSlot: 'back_flat',
        title: 'Back Cover (Flat)',
        description: 'Capture the back cover, flat and square-on. Look for foxing, stains, and hidden creases.',
        required: true,
    },
    {
        role: 'front_angled',
        viewSlot: 'front_angled',
        title: 'Front Cover (Angled)',
        description: 'Hold the comic at an angle (~30°) to reveal depth of creases, spine roll, and surface impressions. Full cover should be visible.',
        required: false,
    },
    {
        role: 'back_angled',
        viewSlot: 'back_angled',
        title: 'Back Cover (Angled)',
        description: 'Hold the back cover at an angle (~30°) to reveal hidden creases, ridges, and surface damage depth.',
        required: false,
    },
    {
        role: 'staples_centerfold',
        viewSlot: 'centerfold',
        title: 'Centerfold / Staples',
        description: 'Capture the centerfold area. Focus on staple rust, tears, and centerfold detachment.',
        required: false,
    },
];

interface DisplayDefect {
    defect_type: string;
    confidence: number;
    view: string;
    severity?: string;
}

function gradeValue(result: PremiumGradeResult): string {
    return String(result.current_grade ?? result.grade_report?.current_grade ?? '?');
}

function potentialGradeValue(result: PremiumGradeResult): string {
    return String(result.potential_grade ?? result.grade_report?.potential_grade ?? gradeValue(result));
}

function resultDefects(result: PremiumGradeResult): DisplayDefect[] {
    if (Array.isArray(result.defects)) {
        return result.defects.map((defect) => ({
            defect_type: defect.defect_type,
            confidence: defect.confidence ?? 0,
            view: defect.view,
            severity: defect.severity,
        }));
    }

    const readModelItems: PremiumReadModelDefect[] = [
        ...(result.accepted_defects?.items ?? []),
        ...(result.review_required?.items ?? []),
    ];
    return readModelItems.map((defect) => ({
        defect_type: defect.defect_type,
        confidence: defect.confidence ?? 0,
        view: String(defect.view || 'front_flat'),
        severity: defect.severity_label?.toLowerCase(),
    }));
}

function modelVersionValue(result: PremiumGradeResult): string {
    return (
        result.model_version ||
        result.provenance?.model_refs?.pipeline ||
        result.provenance?.model_refs?.yolo_sha256?.slice(0, 12) ||
        'premium harness'
    );
}

function pressingSummary(result: PremiumGradeResult): string | null {
    if (result.pressing_analysis) {
        return `${result.pressing_analysis.pressable_defects} pressable / ${result.pressing_analysis.non_pressable_defects} non-pressable — ${result.pressing_analysis.pressing_recommendation.replace(/_/g, ' ')}`;
    }
    const recommendation = result.grade_report?.pressing_recommendation;
    if (!recommendation) return null;
    const improvement = result.grade_report?.pressing_improvement;
    return `${recommendation.replace(/_/g, ' ')}${improvement ? ` — estimated +${improvement}` : ''}`;
}

export function ScanWizard({ onSaveWithIdentity, onReset }: ScanWizardProps) {
    // Session management
    const comicIdRef = useRef<string>(crypto.randomUUID());

    const [currentStepIndex, setCurrentStepIndex] = useState(0);
    const [images, setImages] = useState<Record<ImageRole | AngledRole, string | null>>({
        front_cover: null,
        back_cover: null,
        interior_page: null,
        staples_centerfold: null,
        front_angled: null,
        back_angled: null,
    });
    const [uploadedViews, setUploadedViews] = useState<Set<ViewSlot>>(new Set());
    const [qualityByView, setQualityByView] = useState<
        Partial<Record<ViewSlot, ImageQualityReport>>
    >({});

    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [statusMessage, setStatusMessage] = useState<string | null>(null);

    // Comic identity state
    const [comicTitle, setComicTitle] = useState('');
    const [comicIssueNumber, setComicIssueNumber] = useState('');
    const [enrichedIdentity, setEnrichedIdentity] = useState<Partial<IdentityOverride>>({});

    // Save modal state
    const [showSaveModal, setShowSaveModal] = useState(false);

    // Pipeline result
    const [premiumResult, setPremiumResult] = useState<PremiumGradeResult | null>(null);

    const currentStep = PREMIUM_STEPS[currentStepIndex];
    const requiredUploaded = PREMIUM_STEPS
        .filter(s => s.required)
        .every(s => uploadedViews.has(s.viewSlot));

    // Build identity for API calls
    const getIdentity = () => {
        const id: { series_name?: string; issue_number?: string } = {};
        if (comicTitle.trim()) id.series_name = comicTitle.trim();
        if (comicIssueNumber.trim()) id.issue_number = comicIssueNumber.trim();
        return Object.keys(id).length > 0 ? id : undefined;
    };

    // Upload image to premium session
    const handleImageSelected = async (
        base64: string,
        _file: File,
        context?: ImageSelectionContext,
    ) => {
        setLoading(true);
        setError(null);
        setStatusMessage('Uploading...');

        try {
            const blob = base64ToBlob(base64);
            const upload = await uploadPremiumView(
                comicIdRef.current,
                currentStep.viewSlot,
                blob,
                `${currentStep.viewSlot}.jpg`,
                getIdentity(),
                Boolean(context?.acknowledged),
            );

            setImages(prev => ({ ...prev, [currentStep.role]: base64 }));
            setUploadedViews(prev => new Set([...prev, currentStep.viewSlot]));
            const quality = upload.quality_gate ?? context?.qualityGate;
            if (quality) {
                setQualityByView((previous) => ({
                    ...previous,
                    [currentStep.viewSlot]: quality,
                }));
            }
            setStatusMessage(null);
        } catch (e) {
            console.error(e);
            setError(`Upload failed: ${e instanceof Error ? e.message : 'Unknown error'}`);
            setStatusMessage(null);
        } finally {
            setLoading(false);
        }
    };

    const handleNext = () => {
        if (currentStepIndex < PREMIUM_STEPS.length - 1) {
            setCurrentStepIndex(prev => prev + 1);
        }
    };

    const handleSkip = () => {
        if (!currentStep.required && currentStepIndex < PREMIUM_STEPS.length - 1) {
            setCurrentStepIndex(prev => prev + 1);
        }
    };

    // Submit the 3-step grading job and poll for results
    const handleRunGrading = async () => {
        setLoading(true);
        setError(null);
        setStatusMessage('Submitting grading job...');

        try {
            // Submit the job with identity
            const job = await submitGradingJob(comicIdRef.current, getIdentity());

            // Poll until complete
            let status: PremiumJobStatus = job;
            let attempts = 0;
            const maxAttempts = 120; // 2 minutes max

            while (status.status !== 'complete' && status.status !== 'failed' && attempts < maxAttempts) {
                await new Promise(r => setTimeout(r, 1000));
                status = await pollJobStatus(job.job_id);
                attempts++;

                // Update status message with progress
                if (status.progress !== undefined && status.progress !== null) {
                    setStatusMessage(`Processing... ${Math.round(status.progress * 100)}%`);
                } else {
                    setStatusMessage(`Processing... (${status.status})`);
                }
            }

            if (status.status === 'complete' && status.result) {
                setPremiumResult(status.result);
                setStatusMessage(null);
            } else if (status.status === 'failed') {
                setError(`Grading failed: ${status.message || 'Unknown error'}`);
                setStatusMessage(null);
            } else {
                setError('Grading timed out. Please try again.');
                setStatusMessage(null);
            }
        } catch (e) {
            console.error(e);
            setError(`Grading failed: ${e instanceof Error ? e.message : 'Unknown error'}`);
            setStatusMessage(null);
        } finally {
            setLoading(false);
        }
    };

    // Handle save from SaveToCollectionModal
    const handleSaveFromModal = (identity: IdentityOverride) => {
        if (!premiumResult) return;

        const defectCount = resultDefects(premiumResult).length;
        const currentGrade = gradeValue(premiumResult);
        const potentialGrade = potentialGradeValue(premiumResult);
        const session: FullGradingSession = {
            session_id: crypto.randomUUID(),
            front: null, back: null, interior: null, staples: null,
            final_grade: currentGrade,
            final_potential_grade: potentialGrade,
            page_quality: null,
            notes: [],
            deduction_breakdown: {},
            caps_applied: [],
            defect_risk_tags: [],
            defect_count_total: defectCount,
        };
        setShowSaveModal(false);
        // Pass only the ImageRole subset (exclude angled roles for collection storage)
        const collectionImages: Record<ImageRole, string | null> = {
            front_cover: images.front_cover,
            back_cover: images.back_cover,
            interior_page: images.interior_page,
            staples_centerfold: images.staples_centerfold,
        };
        onSaveWithIdentity(session, collectionImages, identity);
    };

    // ---------- Premium Result Display ----------
    if (premiumResult) {
        const displayDefects = resultDefects(premiumResult);
        const defectCount = displayDefects.length;
        const currentGrade = gradeValue(premiumResult);
        const potentialGrade = potentialGradeValue(premiumResult);
        const modelVersion = modelVersionValue(premiumResult);
        const pressing = pressingSummary(premiumResult);
        const health = premiumResult.bouncer_health;

        return (
            <div className="cg-components-scan-scanwizard-1" style={{ background: 'var(--bg-0)', color: 'var(--text-primary)' }}>
                <h2 className="cg-components-scan-scanwizard-2" >Premium Grading Report</h2>

                {/* Grade hero */}
                <div className="cg-components-scan-scanwizard-3" >
                    <div className="cg-components-scan-scanwizard-4" >
                        Current Grade
                    </div>
                    <div className="cg-components-scan-scanwizard-5" >
                        {currentGrade}
                    </div>
                    {potentialGrade && potentialGrade !== currentGrade && (
                        <div className="cg-components-scan-scanwizard-6" >
                            Potential after pressing: <strong>{potentialGrade}</strong>
                        </div>
                    )}
                </div>

                {/* Stats row */}
                <div className="cg-components-scan-scanwizard-7" >
                    <div className="cg-components-scan-scanwizard-8" >
                        <div className="cg-components-scan-scanwizard-9" >Defects Found</div>
                        <div className="cg-components-scan-scanwizard-10" >{defectCount}</div>
                    </div>
                    <div className="cg-components-scan-scanwizard-11" >
                        <div className="cg-components-scan-scanwizard-12" >Model Version</div>
                        <div className="cg-components-scan-scanwizard-13" >{modelVersion}</div>
                    </div>
                    <div className="cg-components-scan-scanwizard-14" >
                        <div className="cg-components-scan-scanwizard-15" >Processing</div>
                        <div className="cg-components-scan-scanwizard-16" >
                            {premiumResult.processing_time_ms
                                ? `${(premiumResult.processing_time_ms / 1000).toFixed(1)}s`
                                : '—'}
                        </div>
                    </div>
                </div>

                {/* Pressing analysis */}
                {pressing && (
                    <div className="cg-components-scan-scanwizard-17" >
                        <h4 className="cg-components-scan-scanwizard-18" >Pressing Analysis</h4>
                        <div className="cg-components-scan-scanwizard-19" >{pressing}</div>
                    </div>
                )}

                {/* Bouncer health */}
                {health && (
                    <div className="cg-components-scan-scanwizard-20" style={{ backgroundColor: health.override_share_alarm ? 'var(--color-danger)' : 'var(--color-surface-2)', border: `1px solid ${health.override_share_alarm ? 'var(--color-danger)' : 'var(--color-surface-2)'}` }}>
                        <strong>Pipeline Health:</strong>{' '}
                        M2F kept {health.m2f_kept}, rejected {health.m2f_rejected},
                        overrides {health.critical_overrides} ({(health.override_share * 100).toFixed(0)}% share)
                        {health.override_share_alarm && <span className="cg-components-scan-scanwizard-21" > — SLO ALARM</span>}
                    </div>
                )}

                {/* Defect list */}
                {defectCount > 0 && (
                    <div className="cg-components-scan-scanwizard-22" >
                        <h4>Detected Defects</h4>
                        <div className="cg-components-scan-scanwizard-23" >
                            {displayDefects.map((d, i) => {
                                const severity = d.severity?.toLowerCase();
                                return (
                                <div key={i} className="cg-components-scan-scanwizard-24" >
                                    <div>
                                        <span className="cg-components-scan-scanwizard-25" >
                                            {d.defect_type.replace(/_/g, ' ')}
                                        </span>
                                        <span className="cg-components-scan-scanwizard-26" >
                                            on {d.view.replace(/_/g, ' ')}
                                        </span>
                                    </div>
                                    <div className="cg-components-scan-scanwizard-27" >
                                        {severity && (
                                            <span className="cg-components-scan-scanwizard-28" style={{ backgroundColor: severity === 'severe' ? 'color-mix(in srgb, var(--color-danger) 15%, transparent)' : severity === 'moderate' ? 'color-mix(in srgb, var(--accent-yellow) 15%, transparent)' : 'color-mix(in srgb, var(--color-success) 15%, transparent)', color: severity === 'severe' ? 'var(--color-danger)' : severity === 'moderate' ? 'var(--accent-yellow)' : 'var(--color-success)' }}>
                                                {severity}
                                            </span>
                                        )}
                                        <span className="cg-components-scan-scanwizard-29" >
                                            {(d.confidence * 100).toFixed(0)}%
                                        </span>
                                    </div>
                                </div>
                                );
                            })}
                        </div>
                    </div>
                )}

                {/* Actions */}
                <div className="cg-components-scan-scanwizard-30" >
                    <button
                        onClick={onReset}
                        className="cg-components-scan-scanwizard-31"
                    >
                        Discard
                    </button>
                    <button
                        onClick={() => setShowSaveModal(true)}
                        className="cg-components-scan-scanwizard-32"
                    >
                        Save to Collection
                    </button>
                </div>

                {/* Save Modal */}
                {showSaveModal && (
                    <SaveToCollectionModal
                        initialTitle={comicTitle}
                        initialIssueNumber={comicIssueNumber}
                        enrichedIdentity={enrichedIdentity}
                        onSave={handleSaveFromModal}
                        onClose={() => setShowSaveModal(false)}
                    />
                )}
            </div>
        );
    }

    // ---------- Step UI (upload views) ----------
    const currentImage = images[currentStep.role];
    const isViewUploaded = uploadedViews.has(currentStep.viewSlot);
    const isLastStep = currentStepIndex === PREMIUM_STEPS.length - 1;

    return (
        <div className="cg-components-scan-scanwizard-33" style={{ background: 'var(--bg-0)', color: 'var(--text-primary)', minHeight: '100%', paddingBottom: '96px' }}>
            {/* Comic Identity Input */}
            <div className="cg-components-scan-scanwizard-34" >
                <div className="cg-components-scan-scanwizard-35" >
                    Comic Identity
                </div>
                <ComicIdentityInput
                    title={comicTitle}
                    issueNumber={comicIssueNumber}
                    onTitleChange={(val) => {
                        setComicTitle(val);
                        setEnrichedIdentity({});
                    }}
                    onIssueNumberChange={(val) => {
                        setComicIssueNumber(val);
                        setEnrichedIdentity({});
                    }}
                    onComicSelected={(catalogId, item) => {
                        setComicTitle(item.series_name);
                        setComicIssueNumber(item.issue_number);
                        setEnrichedIdentity({
                            publisher: item.publisher,
                            year: item.series_start_year ?? undefined,
                            variant: item.variant ?? undefined,
                            gcdIssueId: catalogId,
                        });
                    }}
                    disabled={loading}
                />
            </div>

            {/* Step indicators as slot pills */}
            <div className="slot-pills" role="tablist" aria-label="Capture slots">
                {PREMIUM_STEPS.map((step, idx) => {
                    const done = uploadedViews.has(step.viewSlot);
                    const active = idx === currentStepIndex;
                    const pillState = done ? 'complete' : active ? 'current' : 'incomplete';
                    return (
                        <button
                            key={step.role}
                            type="button"
                            onClick={() => setCurrentStepIndex(idx)}
                            className={`slot-pill slot-pill--${pillState}`}
                            aria-current={active ? 'step' : undefined}
                        >
                            {done ? '\u2713' : `${idx + 1}.`} {step.title}
                            {step.required && !done && (
                                <span className="slot-pill__required" aria-label="required">*</span>
                            )}
                        </button>
                    );
                })}
            </div>
                <h3>{currentStep.title}</h3>
                <p
                    className="cg-components-scan-scanwizard-40"
                    style={{ color: 'var(--text-secondary)', fontSize: '14px', lineHeight: 1.5 }}
                >
                    {currentStep.description}
                    {!currentStep.required && (
                        <span className="cg-components-scan-scanwizard-41" > (Optional)</span>
                    )}
                </p>
                <button
                    onClick={onReset}
                    className="cg-components-scan-scanwizard-42"
                >
                    Cancel Scan
                </button>

            {/* Upload or thumbnail */}
            {!isViewUploaded ? (
                <ImageUpload
                    onImageSelected={handleImageSelected}
                    disabled={loading}
                    qualityMode="premium"
                />
            ) : (
                <div className="cg-components-scan-scanwizard-43" >
                    {currentImage && (
                        <img
                            src={currentImage}
                            alt={currentStep.title}
                            className="cg-components-scan-scanwizard-44"
                        />
                    )}
                    <div className="cg-components-scan-scanwizard-45" >
                        {'\u2713'} {currentStep.title} uploaded
                        {qualityByView[currentStep.viewSlot] && (
                            <StatusPill
                                accentLane={
                                    qualityVerdict(qualityByView[currentStep.viewSlot]!) === 'warn'
                                        ? 'blue'
                                        : qualityVerdict(qualityByView[currentStep.viewSlot]!) === 'block'
                                            ? 'danger'
                                            : 'teal'
                                }
                            >
                                quality {qualityVerdict(qualityByView[currentStep.viewSlot]!)}
                            </StatusPill>
                        )}
                    </div>
                    <button
                        onClick={() => {
                            setUploadedViews(prev => {
                                const next = new Set(prev);
                                next.delete(currentStep.viewSlot);
                                return next;
                            });
                            setQualityByView((previous) => {
                                const next = { ...previous };
                                delete next[currentStep.viewSlot];
                                return next;
                            });
                            setImages(prev => ({ ...prev, [currentStep.role]: null }));
                        }}
                        className="cg-components-scan-scanwizard-46"
                    >
                        Re-upload
                    </button>
                </div>
            )}

            {/* Status / error */}
            {statusMessage && (
                <div className="cg-components-scan-scanwizard-47" >
                    {statusMessage}
                </div>
            )}
            {error && <p className="cg-components-scan-scanwizard-48" >{error}</p>}

            {/* Action bar: fixed bottom CTAs */}
            <ActionBar>
                {!currentStep.required && !isViewUploaded && (
                    <button
                        type="button"
                        onClick={handleSkip}
                        disabled={isLastStep}
                        className="action-bar__outline"
                    >
                        Skip
                    </button>
                )}

                {isViewUploaded && !isLastStep && (
                    <button
                        type="button"
                        onClick={handleNext}
                        className="action-bar__outline"
                    >
                        Next Step
                    </button>
                )}

                {/* Grade button — shown when required views are done */}
                {requiredUploaded && (isLastStep || isViewUploaded) && (
                    <button
                        type="button"
                        onClick={handleRunGrading}
                        disabled={loading}
                        className="action-bar__primary"
                        style={loading ? { background: 'var(--bg-2)', borderColor: 'var(--bg-2)', color: 'var(--text-secondary)', cursor: 'not-allowed' } : undefined}
                    >
                        {loading ? 'Grading...' : 'Run Premium Grade'}
                    </button>
                )}
            </ActionBar>
        </div>
    );
}
