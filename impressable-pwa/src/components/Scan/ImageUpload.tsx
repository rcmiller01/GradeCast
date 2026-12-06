import React, { useCallback, useState } from 'react';
import { toast } from 'sonner';
import { validateImageFile } from '../../utils/fileValidation';
import { checkImageQuality } from '../../api/nodeApi';
import { QualityWarning } from './QualityWarning';
import {
    qualityVerdict,
    type ImageQualityReport,
    type ImageSelectionContext,
} from '../../types/uploadQuality';
import '../../styles/screen-restyle.css';

interface ImageUploadProps {
    onImageSelected: (base64: string, file: File, context?: ImageSelectionContext) => void;
    disabled?: boolean;
    /** Enable quality check before accepting image (default: true) */
    enableQualityCheck?: boolean;
    /** Minimum quality score to auto-proceed (0-100, default: 70) */
    qualityThreshold?: number;
    /** Premium mode enforces block/warn policy returned by the server. */
    qualityMode?: 'advisory' | 'premium';
}

export function ImageUpload({
    onImageSelected,
    disabled,
    enableQualityCheck = true,
    qualityThreshold = 70,
    qualityMode = 'advisory',
}: ImageUploadProps) {
    const [checking, setChecking] = useState(false);
    const [qualityReport, setQualityReport] = useState<ImageQualityReport | null>(null);
    const [pendingImage, setPendingImage] = useState<{ base64: string; file: File } | null>(null);

    const handleFileChange = useCallback(async (event: React.ChangeEvent<HTMLInputElement>) => {
        const file = event.target.files?.[0];
        if (!file) return;

        // Validate file
        const validation = validateImageFile(file);

        if (!validation.valid) {
            toast.error(validation.error || 'Invalid file');
            event.target.value = ''; // Reset input
            return;
        }

        if (validation.warning) {
            toast.warning(validation.warning);
        }

        // Read file as base64
        const base64 = await new Promise<string>((resolve, reject) => {
            const reader = new FileReader();
            reader.onloadend = () => resolve(reader.result as string);
            reader.onerror = reject;
            reader.readAsDataURL(file);
        });

        // If quality check is enabled, run it first
        if (enableQualityCheck) {
            setChecking(true);
            try {
                const report = await checkImageQuality(base64);

                const premiumCanProceed =
                    qualityMode === 'premium'
                    && report.allowed !== false
                    && !report.requires_acknowledgment;
                const advisoryCanProceed =
                    qualityMode === 'advisory'
                    && report.passed
                    && report.overall_score >= qualityThreshold;

                if (premiumCanProceed || advisoryCanProceed) {
                    onImageSelected(base64, file, {
                        qualityGate: report,
                        acknowledged: false,
                    });
                    setQualityReport(null);
                    setPendingImage(null);
                } else {
                    // Show quality warning and let user decide
                    setQualityReport(report);
                    setPendingImage({ base64, file });
                }
            } catch (err) {
                console.debug('Quality check unavailable:', err);
                if (qualityMode === 'premium') {
                    toast.error('Photo quality could not be verified. Reconnect and try again.');
                } else {
                    onImageSelected(base64, file);
                }
            } finally {
                setChecking(false);
            }
        } else {
            // No quality check, proceed directly
            onImageSelected(base64, file, { acknowledged: false });
        }

        event.target.value = ''; // Reset input for next upload
    }, [onImageSelected, enableQualityCheck, qualityThreshold, qualityMode]);

    const handleProceed = useCallback(() => {
        if (pendingImage) {
            const acknowledgedAt = new Date().toISOString();
            onImageSelected(pendingImage.base64, pendingImage.file, {
                qualityGate: qualityReport
                    ? {
                        ...qualityReport,
                        allowed: true,
                        requires_acknowledgment: false,
                        acknowledged: true,
                        acknowledged_at: acknowledgedAt,
                        acknowledgment_source: 'premium_upload_warning',
                    }
                    : undefined,
                acknowledged: true,
            });
            setQualityReport(null);
            setPendingImage(null);
        }
    }, [pendingImage, onImageSelected, qualityReport]);

    const handleRetake = useCallback(() => {
        setQualityReport(null);
        setPendingImage(null);
        // Reset file input so user can select a new file
        const input = document.getElementById('image-upload') as HTMLInputElement;
        if (input) input.value = '';
    }, []);

    // Show quality warning modal if we have a report
    if (qualityReport && pendingImage) {
        return (
            <div>
                {/* Preview thumbnail */}
                <div className="cg-components-scan-imageupload-1" >
                    <img
                        src={pendingImage.base64}
                        alt="Preview"
                        className="cg-components-scan-imageupload-2"
                    />
                </div>
                <QualityWarning
                    report={qualityReport}
                    onProceed={handleProceed}
                    onRetake={handleRetake}
                    allowProceed={
                        qualityMode !== 'premium'
                        || qualityVerdict(qualityReport) === 'warn'
                    }
                    warningAccent={qualityMode === 'premium' ? 'blue' : 'yellow'}
                />
            </div>
        );
    }

    return (
        <div className="cg-components-scan-imageupload-3 capture-viewport" style={{ cursor: disabled || checking ? 'not-allowed' : 'pointer' }}>
            {/* Alignment corner brackets (subtle, toned-down glow) */}
            <span aria-hidden="true" className="capture-viewport__bracket capture-viewport__bracket--tl" />
            <span aria-hidden="true" className="capture-viewport__bracket capture-viewport__bracket--tr" />
            <span aria-hidden="true" className="capture-viewport__bracket capture-viewport__bracket--bl" />
            <span aria-hidden="true" className="capture-viewport__bracket capture-viewport__bracket--br" />
            <input
                type="file"
                accept="image/*"
                capture="environment"
                onChange={handleFileChange}
                disabled={disabled || checking}
                className="cg-components-scan-imageupload-4"
                id="image-upload"
            />
            <label htmlFor="image-upload" style={{ cursor: disabled || checking ? 'not-allowed' : 'pointer' }}>
                {checking ? (
                    <>
                        <div className="cg-components-scan-imageupload-5"  />
                        <style>{`
                            @keyframes spin {
                                to { transform: rotate(360deg); }
                            }
                        `}</style>
                        <p className="cg-components-scan-imageupload-6" >
                            Checking image quality...
                        </p>
                    </>
                ) : (
                    <>
                        <p className="cg-components-scan-imageupload-7" >
                            {disabled ? 'Processing...' : 'Click to upload or drag and drop'}
                        </p>
                        <p className="cg-components-scan-imageupload-8" >
                            JPEG or PNG (max 10 MB)
                        </p>
                        {enableQualityCheck && (
                            <p className="cg-components-scan-imageupload-9" >
                                Quality check enabled
                            </p>
                        )}
                    </>
                )}
            </label>
        </div>
    );
}
