/**
 * PremiumUploadPage
 *
 * Workflow:
 *   1. User enters comic title + issue number (optional but improves S3 naming)
 *   2. User captures the five premium views
 *   3. Production submits those views for server-side grading
 *   4. An explicitly enabled development build may run the synthetic local stub
 *   5. Navigates to /premium/job/:job_id
 */

import React, { useCallback, useRef, useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';

import { PREMIUM_SLOTS, SLOT_LABELS, SLOT_HINTS } from '../types/premiumJob';
import type { PremiumSlot, PremiumJobRecord, CapturedSlot, LocalInferenceStatus, LocalPremiumResult } from '../types/premiumJob';
import { storeImage } from '../services/captureBuffer';
import { runLocalPremiumInference } from '../services/localPremiumInference';
import { premiumComicKey } from '../services/premiumComicKey';
import { savePremiumJob } from '../db/premiumJobDB';
import premiumSyncWorker from '../services/premiumSyncWorker';
import { ComicSearchTypeahead } from '../components/ComicID/ComicSearchTypeahead';
import type { CandidateItem } from '../types/comicId';
import { checkImageQualityFile } from '../api/nodeApi';
import { QualityWarning } from '../components/Scan/QualityWarning';
import { StatusPill } from '../components/UI';
import {
    qualityVerdict,
    type ImageQualityReport,
} from '../types/uploadQuality';

// ---------------------------------------------------------------------------
// Stage label map for inference progress UI
// ---------------------------------------------------------------------------

const STAGE_LABELS: Record<string, string> = {
    preprocessing: 'Preparing images…',
    yolo_inference: 'Detecting defects (YOLO)…',
    mask2former_inference: 'Refining detections (Mask2Former)…',
    postprocess: 'Computing grade estimate…',
    done: 'Analysis complete',
};

const LOCAL_PREMIUM_STUB_ENABLED =
    import.meta.env.DEV &&
    ['1', 'true', 'yes', 'on'].includes(
        String(import.meta.env.VITE_ENABLE_LOCAL_PREMIUM_STUB ?? '').toLowerCase(),
    );

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export function PremiumUploadPage() {
    const navigate = useNavigate();
    const fileInputRef = useRef<HTMLInputElement>(null);
    const [activeSlot, setActiveSlot] = useState<PremiumSlot | null>(null);

    // Comic metadata
    const [comicTitle, setComicTitle] = useState('');
    const [issueNumber, setIssueNumber] = useState('');
    const [comicCatalogId, setComicCatalogId] = useState<string | null>(null);

    // Per-slot state: preview URL (objectURL) + captured metadata
    const [slotPreviews, setSlotPreviews] = useState<Partial<Record<PremiumSlot, string>>>({});
    const [slotCaptures, setSlotCaptures] = useState<Partial<Record<PremiumSlot, CapturedSlot>>>({});
    const [captureBuffers, setCaptureBuffers] = useState<Partial<Record<PremiumSlot, ArrayBuffer>>>({});
    const [pendingQuality, setPendingQuality] = useState<{
        slot: PremiumSlot;
        file: File;
        report: ImageQualityReport;
        previewUrl: string;
    } | null>(null);
    const [qualityCheckingSlot, setQualityCheckingSlot] = useState<PremiumSlot | null>(null);
    const [qualityError, setQualityError] = useState<string | null>(null);

    // Inference status
    const [inferenceStatus, setInferenceStatus] = useState<LocalInferenceStatus>('idle');
    const [inferenceStage, setInferenceStage] = useState('');
    const [inferenceResult, setInferenceResult] = useState<LocalPremiumResult | null>(null);

    // Job creation
    const [jobId] = useState(() => crypto.randomUUID());
    const [isOnline, setIsOnline] = useState(navigator.onLine);
    const [submitted, setSubmitted] = useState(false);

    useEffect(() => {
        const on = () => setIsOnline(true);
        const off = () => setIsOnline(false);
        window.addEventListener('online', on);
        window.addEventListener('offline', off);
        return () => {
            window.removeEventListener('online', on);
            window.removeEventListener('offline', off);
        };
    }, []);

    // Revoke object URLs on unmount. The cleanup reads the latest previews through a ref: with an
    // empty dependency list it would otherwise see the first render's (empty) previews.
    const slotPreviewsRef = useRef(slotPreviews);
    slotPreviewsRef.current = slotPreviews;
    useEffect(() => {
        return () => {
            Object.values(slotPreviewsRef.current).forEach((url) => {
                if (url) URL.revokeObjectURL(url);
            });
        };
    }, []);

    const allSlotsCaptured = PREMIUM_SLOTS.every((s) => slotCaptures[s]);
    const canRunInference =
        LOCAL_PREMIUM_STUB_ENABLED &&
        allSlotsCaptured &&
        inferenceStatus === 'idle';
    const canSubmit =
        allSlotsCaptured &&
        (!LOCAL_PREMIUM_STUB_ENABLED ||
            inferenceStatus === 'complete' ||
            inferenceStatus === 'failed');

    // ---------------------------------------------------------------------------
    // Slot tap handler
    // ---------------------------------------------------------------------------

    const handleSlotClick = (slot: PremiumSlot) => {
        if (qualityCheckingSlot || pendingQuality) return;
        setActiveSlot(slot);
        fileInputRef.current?.click();
    };

    const acceptFile = useCallback(
        async (
            slot: PremiumSlot,
            file: File,
            qualityGate: ImageQualityReport,
            acknowledged: boolean,
        ) => {
            const arrayBuf = await file.arrayBuffer();
            const { opfs_filename, hash, size_bytes } = await storeImage(
                jobId,
                slot,
                arrayBuf,
                file.type || 'image/jpeg',
            );
            const previousPreview = slotPreviews[slot];
            if (previousPreview) URL.revokeObjectURL(previousPreview);
            const previewUrl = URL.createObjectURL(
                new Blob([arrayBuf], { type: file.type }),
            );
            const recordedQuality = acknowledged
                ? {
                    ...qualityGate,
                    allowed: true,
                    requires_acknowledgment: false,
                    acknowledged: true,
                    acknowledged_at: new Date().toISOString(),
                    acknowledgment_source: 'premium_offline_capture',
                }
                : qualityGate;

            setSlotPreviews((previous) => ({ ...previous, [slot]: previewUrl }));
            setCaptureBuffers((previous) => ({ ...previous, [slot]: arrayBuf }));
            setSlotCaptures((previous) => ({
                ...previous,
                [slot]: {
                    slot,
                    opfs_filename,
                    hash,
                    captured_at: Date.now(),
                    s3_key: undefined,
                    uploaded: false,
                    content_type: file.type || 'image/jpeg',
                    size_bytes,
                    quality_gate: recordedQuality,
                },
            }));
            setPendingQuality(null);
            setActiveSlot(null);
        },
        [jobId, slotPreviews],
    );

    const handleFileChange = useCallback(
        async (e: React.ChangeEvent<HTMLInputElement>) => {
            const file = e.target.files?.[0];
            if (!file || !activeSlot) return;
            e.target.value = ''; // reset so same file can be re-selected
            const slot = activeSlot;
            setQualityCheckingSlot(slot);
            setQualityError(null);
            try {
                const report = await checkImageQualityFile(file);
                if (report.allowed !== false && !report.requires_acknowledgment) {
                    await acceptFile(slot, file, report, false);
                    return;
                }
                setPendingQuality({
                    slot,
                    file,
                    report,
                    previewUrl: URL.createObjectURL(file),
                });
            } catch (error) {
                console.error('[PremiumUpload] quality check failed:', error);
                setQualityError(
                    'Photo quality could not be verified. Reconnect and try this slot again.',
                );
                setActiveSlot(null);
            } finally {
                setQualityCheckingSlot(null);
            }
        },
        [acceptFile, activeSlot],
    );

    const handleQualityRetake = useCallback(() => {
        if (pendingQuality?.previewUrl) {
            URL.revokeObjectURL(pendingQuality.previewUrl);
        }
        setPendingQuality(null);
        setActiveSlot(null);
    }, [pendingQuality]);

    // ---------------------------------------------------------------------------
    // Run local inference
    // ---------------------------------------------------------------------------

    const handleRunInference = async () => {
        if (!canRunInference) return;
        setInferenceStatus('running');
        setInferenceStage('preprocessing');

        try {
            const result = await runLocalPremiumInference(
                jobId,
                captureBuffers as Record<PremiumSlot, ArrayBuffer>,
                {
                    onPreprocessing: () => setInferenceStage('preprocessing'),
                    onYoloInference: () => setInferenceStage(`yolo_inference`),
                    onMask2FormerInference: () => setInferenceStage(`mask2former_inference`),
                    onPostprocess: () => setInferenceStage('postprocess'),
                },
            );
            setInferenceResult(result);
            setInferenceStatus('complete');
            setInferenceStage('done');
        } catch (err) {
            console.error('[PremiumUpload] inference error:', err);
            setInferenceStatus('failed');
            setInferenceStage('');
        }
    };

    // ---------------------------------------------------------------------------
    // Submit job (save to IndexedDB + kick sync worker)
    // ---------------------------------------------------------------------------

    const handleSubmit = async () => {
        const job: PremiumJobRecord = {
            job_id: jobId,
            created_at: Date.now(),
            updated_at: Date.now(),
            comic_title: comicTitle,
            issue_number: issueNumber,
            comic_catalog_id: comicCatalogId ?? undefined,
            comic_key: premiumComicKey(comicTitle, issueNumber),
            slots: slotCaptures as Partial<Record<PremiumSlot, CapturedSlot>>,
            local_inference_status: inferenceResult ? 'complete' : 'idle',
            local_result: inferenceResult ?? undefined,
            finalization_status: 'SYNC_PENDING',
            finalization_attempts: 0,
            pipeline_version: 'premium_v1',
        };

        await savePremiumJob(job);
        premiumSyncWorker.start();
        setSubmitted(true);
        navigate(`/premium/job/${jobId}`);
    };

    // ---------------------------------------------------------------------------
    // Render
    // ---------------------------------------------------------------------------

    return (
        <div className="cg-routes-premiumuploadpage-1" >
            <h1 className="cg-routes-premiumuploadpage-2" >
                Premium Grade
            </h1>
            <p className="cg-routes-premiumuploadpage-3" >
                5 photos · Secure upload · Server-side grading
            </p>

            {/* Online / Offline indicator */}
            <div className="cg-routes-premiumuploadpage-4" >
                <span
                    className="cg-routes-premiumuploadpage-5" style={{ backgroundColor: isOnline ? 'var(--color-success)' : 'var(--accent-yellow)' }}
                />
                <span className="cg-routes-premiumuploadpage-6" >
                    {isOnline ? 'Online — will upload automatically' : 'Offline — results queued for sync'}
                </span>
            </div>

            {/* Comic metadata */}
            <div className="cg-routes-premiumuploadpage-7" >
                <ComicSearchTypeahead
                    title={comicTitle}
                    issueNumber={issueNumber}
                    onTitleChange={setComicTitle}
                    onIssueNumberChange={setIssueNumber}
                    onComicSelected={(catalogId: string, item: CandidateItem) => {
                        setComicCatalogId(catalogId);
                        setComicTitle(item.series_name);
                        setIssueNumber(item.issue_number);
                    }}
                />
            </div>

            {/* Hidden file input */}
            <input
                ref={fileInputRef}
                type="file"
                accept="image/*"
                capture="environment"
                className="cg-routes-premiumuploadpage-8"
                onChange={handleFileChange}
            />

            {/* Slot grid */}
            <div className="cg-routes-premiumuploadpage-9" >
                {PREMIUM_SLOTS.map((slot) => {
                    const preview = slotPreviews[slot];
                    const captured = !!slotCaptures[slot];
                    const quality = slotCaptures[slot]?.quality_gate;
                    return (
                        <div
                            key={slot}
                            onClick={() => handleSlotClick(slot)}
                            className="cg-routes-premiumuploadpage-10" style={{ border: `2px solid ${captured ? 'var(--color-success)' : 'var(--color-surface-2)'}` }}
                            title={SLOT_HINTS[slot]}
                        >
                            {preview ? (
                                <img
                                    src={preview}
                                    alt={SLOT_LABELS[slot]}
                                    className="cg-routes-premiumuploadpage-11"
                                />
                            ) : (
                                <div className="cg-routes-premiumuploadpage-12" >
                                    <span className="cg-routes-premiumuploadpage-13" >📷</span>
                                    <span className="cg-routes-premiumuploadpage-14" >
                                        {SLOT_LABELS[slot]}
                                    </span>
                                </div>
                            )}
                            {/* Slot label overlay */}
                            <div className="cg-routes-premiumuploadpage-15" >
                                <span>{SLOT_LABELS[slot]}</span>
                                {captured && <span className="cg-routes-premiumuploadpage-16" >✓</span>}
                            </div>
                            {quality && (
                                <StatusPill
                                    accentLane={
                                        qualityVerdict(quality) === 'warn'
                                            ? 'blue'
                                            : qualityVerdict(quality) === 'block'
                                                ? 'danger'
                                                : 'teal'
                                    }
                                >
                                    {qualityVerdict(quality)}
                                </StatusPill>
                            )}
                            {qualityCheckingSlot === slot && (
                                <StatusPill accentLane="blue">checking</StatusPill>
                            )}
                        </div>
                    );
                })}
            </div>

            {qualityError && (
                <p role="alert" style={{ color: 'var(--color-danger)' }}>
                    {qualityError}
                </p>
            )}

            {pendingQuality && (
                <div>
                    <img
                        src={pendingQuality.previewUrl}
                        alt={`${SLOT_LABELS[pendingQuality.slot]} preview`}
                        style={{ width: '100%', maxHeight: 280, objectFit: 'contain' }}
                    />
                    <StatusPill
                        accentLane={
                            qualityVerdict(pendingQuality.report) === 'block'
                                ? 'danger'
                                : 'blue'
                        }
                    >
                        {qualityVerdict(pendingQuality.report)}
                    </StatusPill>
                    <QualityWarning
                        report={pendingQuality.report}
                        onRetake={handleQualityRetake}
                        onProceed={() => {
                            URL.revokeObjectURL(pendingQuality.previewUrl);
                            void acceptFile(
                                pendingQuality.slot,
                                pendingQuality.file,
                                pendingQuality.report,
                                true,
                            );
                        }}
                        allowProceed={qualityVerdict(pendingQuality.report) === 'warn'}
                        warningAccent="blue"
                    />
                </div>
            )}

            {/* Progress: not all slots filled */}
            {!allSlotsCaptured && (
                <p className="cg-routes-premiumuploadpage-17" >
                    {PREMIUM_SLOTS.filter((s) => slotCaptures[s]).length} / {PREMIUM_SLOTS.length} photos captured
                </p>
            )}

            {/* Run inference button */}
            {LOCAL_PREMIUM_STUB_ENABLED && allSlotsCaptured && inferenceStatus === 'idle' && (
                <button style={primaryButtonStyle} onClick={handleRunInference}>
                    Run Synthetic Local Analysis (Development)
                </button>
            )}

            {/* Inference progress */}
            {LOCAL_PREMIUM_STUB_ENABLED && inferenceStatus === 'running' && (
                <InferenceProgress stage={inferenceStage} />
            )}

            {/* Local result summary */}
            {LOCAL_PREMIUM_STUB_ENABLED && inferenceStatus === 'complete' && inferenceResult && (
                <div className="cg-routes-premiumuploadpage-18" >
                    <LocalResultSummary result={inferenceResult} isOnline={isOnline} />
                </div>
            )}

            {/* Submit / queue */}
            {canSubmit && !submitted && (
                <button style={primaryButtonStyle} onClick={handleSubmit}>
                    {isOnline ? 'Upload & Finalize' : 'Queue for Sync'}
                </button>
            )}
        </div>
    );
}

// ---------------------------------------------------------------------------
// Sub-components
// ---------------------------------------------------------------------------

function InferenceProgress({ stage }: { stage: string }) {
    return (
        <div className="cg-routes-premiumuploadpage-19" >
            <div className="cg-routes-premiumuploadpage-20" >
                <span className="cg-routes-premiumuploadpage-21" >⚙</span>
                <span className="cg-routes-premiumuploadpage-22" >Running on-device analysis…</span>
            </div>
            <p className="cg-routes-premiumuploadpage-23" >
                {STAGE_LABELS[stage] ?? stage}
            </p>
            <style>{`@keyframes spin { from{transform:rotate(0deg)} to{transform:rotate(360deg)} }`}</style>
        </div>
    );
}

function LocalResultSummary({ result, isOnline }: { result: import('../types/premiumJob').LocalPremiumResult; isOnline: boolean }) {
    return (
        <div className="cg-routes-premiumuploadpage-24" >
            <div className="cg-routes-premiumuploadpage-25" >
                <div>
                    <div className="cg-routes-premiumuploadpage-26" >Synthetic development estimate</div>
                    <div className="cg-routes-premiumuploadpage-27" >
                        {result.current_grade_estimate.toFixed(1)}
                    </div>
                    {result.potential_grade_estimate > result.current_grade_estimate && (
                        <div className="cg-routes-premiumuploadpage-28" >
                            → {result.potential_grade_estimate.toFixed(1)} potential after pressing
                        </div>
                    )}
                </div>
                <div className="cg-routes-premiumuploadpage-29" >
                    <span className="cg-routes-premiumuploadpage-30" style={{ backgroundColor: isOnline ? 'var(--accent-yellow)' : 'var(--accent-yellow)' }}>
                        {isOnline ? '⚡ LOCAL RESULT' : '⚡ OFFLINE · LOCAL RESULT'}
                    </span>
                    <span className="cg-routes-premiumuploadpage-31" >
                        Confidence: {(result.confidence * 100).toFixed(0)}%
                    </span>
                </div>
            </div>

            <div className="cg-routes-premiumuploadpage-32" >
                <strong>{result.derived_defects.length}</strong> defect{result.derived_defects.length !== 1 ? 's' : ''} detected ·{' '}
                <strong>{result.derived_defects.filter((d) => d.pressable).length}</strong> pressable
            </div>

            {!isOnline && (
                <p className="cg-routes-premiumuploadpage-33" >
                    VLM enhancement will run automatically when your device reconnects.
                </p>
            )}
        </div>
    );
}

// ---------------------------------------------------------------------------
// Shared styles
// ---------------------------------------------------------------------------

const primaryButtonStyle: React.CSSProperties = {
    width: '100%',
    padding: '0.75rem',
    backgroundColor: 'var(--accent-blue)',
    color: 'var(--color-bg-deep)',
    border: 'none',
    borderRadius: '0.5rem',
    fontSize: '1rem',
    fontWeight: 700,
    cursor: 'pointer',
    marginBottom: '0.5rem',
};
