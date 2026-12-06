
import { useState, useEffect, useCallback } from 'react';
import { nodeApi } from '../api/nodeApi';
import { AnalyzeResponse, FullGradingSession, UiAnnotationCreate, Defect, CombineGradeResponse } from '../types/nodeTypes';
import { API_BASE_URL } from '../api/nodeApi';
import { AnalyzeResult } from '../components/Scan/AnalyzeResult';
import { DefectOverlayCanvas } from '../components/Scan/DefectOverlayCanvas';
import { assertSession, sessionGeneration, sessionOwner } from '../auth/session';
import { saveScan } from '../db/db';
import { compressImage } from '../utils/compression';
import { ScanWizard, ImageRole } from '../components/Scan/ScanWizard';
import { useCollection } from '../hooks/useCollection';
import { useAnnotationStyles } from '../hooks/useAnnotationStyles';
import { toast } from 'sonner';
import { calculateRoi } from '../utils/roiCalc';

import { AnnotationPanel, AnnotationData } from '../components/Annotation/AnnotationPanel';
import { IdentityDisplay } from '../components/Scan/IdentityDisplay';
import { VariantSelector } from '../components/Scan/VariantSelector';
import { ComicIdentity } from '../types/nodeTypes';
import { ComicIdentityInput } from '../components/Scan/ComicIdentityInput';
import { LabeledImageUpload } from '../components/Scan/LabeledImageUpload';
import { SaveToCollectionModal } from '../components/Scan/SaveToCollectionModal';
import { createCollectionItemFromAnalysis, type IdentityOverride } from '../utils/collectionMappers';
import { normalizeDefectType } from '../utils/defectNormalization';

// Type for managing independent view states
interface ViewState {
    imageSrc: string | null;
    result: AnalyzeResponse | null;
    loading: boolean;
    error: string | null;
    defects: Defect[];
    selectedDefectIds: Set<string>;
    manualGrade: string | null;
    showHeatmap: boolean;
}

const initialViewState: ViewState = {
    imageSrc: null,
    result: null,
    loading: false,
    error: null,
    defects: [],
    selectedDefectIds: new Set(),
    manualGrade: null,
    showHeatmap: false
};

export function ScanPage() {
    // Top Level State
    const [scanMode, setScanMode] = useState<'quick' | 'full'>('full');
    const [wizardResetKey, setWizardResetKey] = useState(0);
    const [_activeView, setActiveView] = useState<'front' | 'back'>('front');

    // View States
    const [frontState, setFrontState] = useState<ViewState>(initialViewState);
    const [backState, setBackState] = useState<ViewState>(initialViewState);

    // Comic identity input (user-editable)
    const [comicTitle, setComicTitle] = useState('');
    const [comicIssueNumber, setComicIssueNumber] = useState('');
    const [_comicCatalogId, setComicCatalogId] = useState<string | null>(null);
    const [enrichedIdentity, setEnrichedIdentity] = useState<Partial<IdentityOverride>>({});
    const [showSaveModal, setShowSaveModal] = useState(false);

    // Global Hooks
    const { addSessionToCollection, addItem } = useCollection();
    const { styles: annotationStyles } = useAnnotationStyles();
    const [selectionMode, setSelectionMode] = useState<'select' | 'draw'>('select');
    const [showVariantSelector, setShowVariantSelector] = useState(false);

    // Track whether user has manually edited identity fields
    const [userEditedTitle, setUserEditedTitle] = useState(false);
    const [userEditedIssue, setUserEditedIssue] = useState(false);

    // Combined CIL grading state
    const [combinedResult, setCombinedResult] = useState<CombineGradeResponse | null>(null);
    const [combineLoading, setCombineLoading] = useState(false);
    const [combineError, setCombineError] = useState<string | null>(null);

    // View-specific state setter (avoids stale activeView in closures)
    const setViewState = useCallback((view: 'front' | 'back', updater: ViewState | ((prev: ViewState) => ViewState)) => {
        if (view === 'front') {
            setFrontState(prev => typeof updater === 'function' ? updater(prev) : updater);
        } else {
            setBackState(prev => typeof updater === 'function' ? updater(prev) : updater);
        }
    }, []);

    // Initialize local defects when result changes + VLM auto-fill
    // Normalize defect types from VLM raw names to canonical 16-class taxonomy
    // Quick scan: default severity to "minor" — user adjusts manually.
    // VLM severity is too non-deterministic without angled depth images.
    useEffect(() => {
        if (frontState.result?.defects && frontState.defects.length === 0) {
            setFrontState(prev => ({
                ...prev,
                defects: prev.result!.defects.map((d, i) => ({
                    ...d,
                    type: normalizeDefectType(d.type),
                    severity: 'minor',
                    id: d.id || `defect-front-${Date.now()}-${i}`,
                }))
            }));

            // VLM auto-fill: only populate if user hasn't manually typed
            if (!userEditedTitle && frontState.result.comic_name) {
                setComicTitle(frontState.result.comic_name);
            }
            if (!userEditedIssue && frontState.result.issue_number) {
                setComicIssueNumber(frontState.result.issue_number);
            }
        }
    }, [frontState.result]);

    useEffect(() => {
        if (backState.result?.defects && backState.defects.length === 0) {
            setBackState(prev => ({
                ...prev,
                defects: prev.result!.defects.map((d, i) => ({
                    ...d,
                    type: normalizeDefectType(d.type),
                    severity: 'minor',
                    id: d.id || `defect-back-${Date.now()}-${i}`,
                }))
            }));
        }
    }, [backState.result]);

    // CIL grade — triggers when any view has results or defects change
    useEffect(() => {
        if (!frontState.result && !backState.result) {
            setCombinedResult(null);
            return;
        }

        // Use defects arrays (which may have user edits), falling back to raw result defects
        const front = frontState.result
            ? (frontState.defects.length > 0 ? frontState.defects : frontState.result.defects)
            : [];
        const back = backState.result
            ? (backState.defects.length > 0 ? backState.defects : backState.result.defects)
            : [];

        // Debounce rapid edits (type/severity changes)
        const timer = setTimeout(async () => {
            setCombineLoading(true);
            setCombineError(null);
            try {
                const result = await nodeApi.combineGrades({
                    front_defects: front,
                    back_defects: back,
                    comic_name: comicTitle || frontState.result?.comic_name || undefined,
                });
                setCombinedResult(result);
            } catch (err) {
                console.error('[CIL Combine] Failed:', err);
                setCombineError('Grade computation unavailable — using backend grade');
            } finally {
                setCombineLoading(false);
            }
        }, 300);

        return () => clearTimeout(timer);
    }, [frontState.result, frontState.defects, backState.result, backState.defects, comicTitle]);

    // Image analysis handler — view-aware (no dependency on activeView)
    const handleImageSelectedForView = useCallback(async (view: 'front' | 'back', base64: string, file: File) => {
        const owner = sessionOwner();
        const expectedSession = sessionGeneration();
        setActiveView(view);
        setViewState(view, prev => ({ ...prev, loading: true, error: null, imageSrc: base64 }));

        try {
            const role = view === 'front' ? 'front_cover' : 'back_cover';
            // Offline there is nothing to do with the photo. It used to be put in a queue whose answer was
            // thrown away when it was sent later (gap G7); the person was shown a "pending" grade for ever.
            if (!navigator.onLine) throw new Error('offline');
            const data: AnalyzeResponse = await nodeApi.analyzeImage({
                image: base64,
                image_role: role,
                options: { deep_grade: false, include_defect_map: true }
            });

            assertSession(expectedSession);
            setViewState(view, prev => ({ ...prev, result: data, loading: false }));

            // Compress & save to scan history
            let compressedImage = base64;
            try { compressedImage = await compressImage(file, 0.7, 1024); } catch { /* ignored */ }

            const scanId = crypto.randomUUID();
            assertSession(expectedSession);
            await saveScan({
                id: scanId, timestamp: Date.now(), imageThumbnail: compressedImage,
                result: data, source: 'single', filename: `${role}_${file.name}`
            }, owner ?? undefined);

        } catch {
            setViewState(view, prev => ({ ...prev, loading: false, error: 'Analysis failed. Check backend.' }));
        }
    }, [setViewState]);

    const handleVariantSelect = (variant: ComicIdentity) => {
        setFrontState(prev => {
            if (!prev.result) return prev;
            return {
                ...prev,
                result: {
                    ...prev.result,
                    issue_id: variant.id,
                    comic_name: variant.name.split('#')[0].trim(),
                }
            };
        });
        setShowVariantSelector(false);
        toast.success(`Identity updated to: ${variant.name}`);
    };

    const handleFullScanComplete = async (session: FullGradingSession, images: Record<ImageRole, string | null>, identity: IdentityOverride) => {
        const validImages: string[] = [];
        if (images.front_cover) validImages.push(images.front_cover);
        if (images.back_cover) validImages.push(images.back_cover);
        if (images.interior_page) validImages.push(images.interior_page);
        if (images.staples_centerfold) validImages.push(images.staples_centerfold);
        const result = await addSessionToCollection(session, validImages, identity);
        if (result.success) {
            const displayName = identity?.title && identity?.issueNumber
                ? `${identity.title} #${identity.issueNumber}`
                : session.final_grade;
            toast.success(`Saved full grading session! ${displayName} — Grade: ${session.final_grade}`);
            setScanMode('full');
            setWizardResetKey(prev => prev + 1);
        } else {
            toast.error(result.message || 'Failed to save session');
        }
    };

    const handlePremiumReset = () => {
        setScanMode('full');
        setWizardResetKey(prev => prev + 1);
    };

    const handleReset = () => {
        setFrontState(initialViewState);
        setBackState(initialViewState);
        setComicTitle('');
        setComicIssueNumber('');
        setComicCatalogId(null);
        setEnrichedIdentity({});
        setUserEditedTitle(false);
        setUserEditedIssue(false);
        setShowSaveModal(false);
        setCombinedResult(null);
        setCombineError(null);
    };

    // Combined grade computation — must be above handleSaveToCollection which references these
    const hasBothResults = !!(frontState.result && backState.result);
    const hasAnyResult = !!(frontState.result || backState.result);

    const fallbackGrade = hasBothResults
        ? Math.min(
            parseFloat(frontState.manualGrade || frontState.result!.current_grade) || 0,
            parseFloat(backState.manualGrade || backState.result!.current_grade) || 0
        ).toFixed(1)
        : null;
    const fallbackPotentialGrade = hasBothResults
        ? Math.min(
            parseFloat(frontState.result!.potential_grade) || 0,
            parseFloat(backState.result!.potential_grade) || 0
        ).toFixed(1)
        : null;

    // Manual grade override takes priority (user clicked Edit on the grade display)
    const combinedGrade = frontState.manualGrade || combinedResult?.current_grade || fallbackGrade;
    const combinedPotentialGrade = combinedResult?.potential_grade || fallbackPotentialGrade;

    // Merge defects from both views for the combined display
    const allDefects = [
        ...frontState.defects.map(d => ({ ...d, _view: 'front' as const })),
        ...backState.defects.map(d => ({ ...d, _view: 'back' as const })),
    ];

    // Save to collection handler
    const handleSaveToCollection = useCallback(async (identity: IdentityOverride) => {
        const analysis = frontState.result;
        if (!analysis) return;

        // Merge defects from both views
        const mergedDefects = [...frontState.defects, ...(backState.defects || [])];
        const grade = combinedResult?.current_grade || combinedGrade || frontState.manualGrade || analysis.current_grade;
        const potGrade = combinedResult?.potential_grade || combinedPotentialGrade || analysis.potential_grade;
        const mergedAnalysis: AnalyzeResponse = { ...analysis, defects: mergedDefects, current_grade: grade, potential_grade: potGrade };

        const roi = calculateRoi({
            issue: identity.title ? `${identity.title} #${identity.issueNumber}` : 'Unknown',
            currentGrade: grade,
            potentialGrade: potGrade,
            costs: { grading: 30, pressing: 15, shipping: 15 }
        }, {
            finalGrade: grade,
            finalPotentialGrade: potGrade
        });

        const images: string[] = [];
        if (frontState.imageSrc) images.push(frontState.imageSrc);
        if (backState.imageSrc) images.push(backState.imageSrc);

        const item = createCollectionItemFromAnalysis(mergedAnalysis, roi, images, identity);
        const result = await addItem(item);

        if (result.success) {
            toast.success(`Saved ${identity.title || 'comic'} #${identity.issueNumber || ''} to collection!`);
            setShowSaveModal(false);
        } else {
            toast.error(result.message || 'Failed to save');
        }
    }, [frontState, backState, addItem, combinedResult, combinedGrade, combinedPotentialGrade]);

    // User-editable title/issue handlers (track manual edits)
    const handleTitleChange = useCallback((val: string) => {
        setComicTitle(val);
        setComicCatalogId(null);
        setEnrichedIdentity({});
        if (val) setUserEditedTitle(true);
    }, []);

    const handleIssueNumberChange = useCallback((val: string) => {
        setComicIssueNumber(val);
        setComicCatalogId(null);
        setEnrichedIdentity({});
        if (val) setUserEditedIssue(true);
    }, []);

    const handleComicSelected = useCallback((catalogId: string, item: import('../types/comicId').CandidateItem) => {
        setComicCatalogId(catalogId);
        setComicTitle(item.series_name);
        setComicIssueNumber(item.issue_number);
        setUserEditedTitle(true);
        setUserEditedIssue(true);
        setEnrichedIdentity({
            publisher: item.publisher,
            year: item.series_start_year ?? undefined,
            variant: item.variant ?? undefined,
            gcdIssueId: catalogId,
        });
    }, []);

    /* ============ Per-Panel Render ============ */
    const renderPanel = (state: ViewState, view: 'front' | 'back') => {
        const label = view === 'front' ? 'Front Cover' : 'Back Cover';
        const description = view === 'front'
            ? 'Focus on corners and spine'
            : 'Check for foxing, stains, and hidden damage';
        const isRequired = true; // Both covers required for quick scan

        // View-specific defect handlers
        const onDefectClick = (id: string) => {
            setActiveView(view);
            setViewState(view, prev => {
                const next = new Set(prev.selectedDefectIds);
                if (next.has(id)) next.delete(id); else next.add(id);
                return { ...prev, selectedDefectIds: next };
            });
        };

        const onDefectUpdate = (id: string, field: keyof Defect, value: Defect[keyof Defect]) => {
            setViewState(view, prev => ({
                ...prev,
                defects: prev.defects.map(d => d.id === id ? { ...d, [field]: value } : d)
            }));
        };

        const onDefectDelete = (id: string) => {
            setViewState(view, prev => {
                const nextIds = new Set(prev.selectedDefectIds);
                nextIds.delete(id);
                return {
                    ...prev,
                    defects: prev.defects.filter(d => d.id !== id),
                    selectedDefectIds: nextIds
                };
            });
        };

        const onDefectCreate = (bbox: [number, number, number, number]) => {
            const newDefect: Defect = {
                id: `user-defect-${Date.now()}`,
                type: 'unknown', confidence: 1.0, bbox, label: 'Manual',
                severity: 'moderate', color_break: false, pressability: 'unknown',
                fix_method_category: 'none', safety_level: 'low',
                expected_grade_delta_min: 0, expected_grade_delta_max: 0
            };
            setViewState(view, prev => ({
                ...prev,
                defects: [...prev.defects, newDefect],
                selectedDefectIds: new Set([newDefect.id])
            }));
        };

        const handleSaveAnnotations = async (data: AnnotationData[]) => {
            try {
                const issueId = state.result?.issue_id || `scan-${Date.now()}`;
                const annotations: UiAnnotationCreate[] = data.map(item => ({
                    comicId: issueId,
                    filename: `scan_${Date.now()}.jpg`,
                    view: view === 'front' ? 'front_cover' : 'back_cover',
                    defectType: item.defect.type,
                    bbox: item.defect.bbox,
                    severity: item.severity,
                    notes: item.notes
                }));
                const response = await nodeApi.createAnnotations(annotations);
                toast.success(`Saved ${response.saved} annotation(s)!`);
                setViewState(view, prev => ({ ...prev, selectedDefectIds: new Set() }));
            } catch {
                toast.error('Failed to save annotations');
            }
        };

        const selectedDefects = state.defects.filter(d => d.id && state.selectedDefectIds.has(d.id));

        const heatmapUrl = (state.showHeatmap && state.result?.issue_id)
            ? `${API_BASE_URL}/grading/${state.result.issue_id}/${view === 'front' ? 'front_cover' : 'back_cover'}/heatmap`
            : null;

        // ---------- No image yet → show upload zone ----------
        if (!state.imageSrc) {
            return (
                <LabeledImageUpload
                    label={label}
                    description={description}
                    required={isRequired}
                    onImageSelected={(b64, file) => handleImageSelectedForView(view, b64, file)}
                    disabled={state.loading}
                />
            );
        }

        // ---------- Image uploaded → show result or loading ----------
        return (
            <div className="cg-routes-scanpage-1" >
                {/* Panel header */}
                <div className="cg-routes-scanpage-2" >
                    <h4 className="cg-routes-scanpage-3" >
                        {label}
                        {isRequired && (
                            <span className="cg-routes-scanpage-4" >
                                Uploaded
                            </span>
                        )}
                    </h4>
                    <div className="cg-routes-scanpage-5" >
                        {/* Heatmap toggle */}
                        {state.result && (
                            <div className="cg-routes-scanpage-6" >
                                <label className="cg-routes-scanpage-7" >Heatmap</label>
                                <input
                                    type="checkbox"
                                    checked={state.showHeatmap}
                                    onChange={e => setViewState(view, prev => ({ ...prev, showHeatmap: e.target.checked }))}
                                    className="cg-routes-scanpage-8"
                                />
                            </div>
                        )}

                        {/* Mode toggle */}
                        <div className="cg-routes-scanpage-9" >
                            <button onClick={() => setSelectionMode('select')} className="cg-routes-scanpage-10" style={{ backgroundColor: selectionMode === 'select' ? 'var(--accent-teal)' : 'transparent', color: selectionMode === 'select' ? 'var(--accent-teal-on)' : 'var(--accent-blue-soft)' }}>Select</button>
                            <button onClick={() => setSelectionMode('draw')} className="cg-routes-scanpage-11" style={{ backgroundColor: selectionMode === 'draw' ? 'var(--accent-teal)' : 'transparent', color: selectionMode === 'draw' ? 'var(--accent-teal-on)' : 'var(--accent-blue-soft)' }}>Draw +</button>
                        </div>

                        {/* Re-upload */}
                        <button
                            onClick={() => setViewState(view, initialViewState)}
                            className="cg-routes-scanpage-12"
                        >
                            Re-upload
                        </button>
                    </div>
                </div>

                {/* Loading indicator */}
                {state.loading && (
                    <div className="cg-routes-scanpage-13" >
                        <div className="cg-routes-scanpage-14" >Analyzing...</div>
                        <div className="cg-routes-scanpage-15" >Processing {label.toLowerCase()}</div>
                    </div>
                )}

                {/* Error */}
                {state.error && (
                    <div className="cg-routes-scanpage-16" >
                        {state.error}
                    </div>
                )}

                {/* Defect overlay canvas */}
                {state.result && state.imageSrc && (
                    <DefectOverlayCanvas
                        imageUrl={state.imageSrc}
                        defects={state.defects}
                        defectStyles={annotationStyles || undefined}
                        selectedIds={state.selectedDefectIds}
                        onDefectClick={onDefectClick}
                        onDefectUpdate={onDefectUpdate}
                        mode={selectionMode}
                        heatmapUrl={heatmapUrl}
                        onDefectCreate={onDefectCreate}
                    />
                )}

                {/* Identity display (front only) */}
                {view === 'front' && state.result && (
                    <div className="cg-routes-scanpage-17" >
                        <IdentityDisplay
                            result={state.result}
                            onChangeEdition={() => setShowVariantSelector(true)}
                        />
                    </div>
                )}

                {/* Annotation panel (when defects selected) */}
                {state.selectedDefectIds.size > 0 && (
                    <div className="cg-routes-scanpage-18" >
                        <AnnotationPanel
                            selectedDefects={selectedDefects}
                            defectTypes={annotationStyles ? Object.keys(annotationStyles) : []}
                            onSave={handleSaveAnnotations}
                            onUpdate={onDefectUpdate}
                            onDelete={onDefectDelete}
                            onClose={() => setViewState(view, prev => ({ ...prev, selectedDefectIds: new Set() }))}
                        />
                    </div>
                )}

                {/* Per-panel defect summary (no grades — grades are in combined section below) */}
                {state.result && state.defects.length > 0 && state.selectedDefectIds.size === 0 && (
                    <div className="cg-routes-scanpage-19" >
                        <strong>{state.defects.length}</strong> defect{state.defects.length !== 1 ? 's' : ''} detected on {label.toLowerCase()}
                    </div>
                )}
            </div>
        );
    };

    return (
        <div className="cg-routes-scanpage-20" >
            {/* Header */}
            <div className="cg-routes-scanpage-21" >
                <h2 className="cg-routes-scanpage-22" >Scan Comic</h2>
                <div className="cg-routes-scanpage-23" >
                    <button onClick={() => setScanMode('quick')} className="cg-routes-scanpage-24" style={{ backgroundColor: scanMode === 'quick' ? 'var(--accent-teal)' : 'var(--color-surface-2)', color: scanMode === 'quick' ? 'var(--accent-teal-on)' : 'var(--accent-blue-soft)' }}>Legacy Quick Scan</button>
                    <button onClick={() => setScanMode('full')} className="cg-routes-scanpage-25" style={{ backgroundColor: scanMode === 'full' ? 'var(--accent-teal)' : 'var(--color-surface-2)', color: scanMode === 'full' ? 'var(--accent-teal-on)' : 'var(--accent-blue-soft)' }}>Premium Scan</button>
                    {hasAnyResult && <button onClick={handleReset} className="cg-routes-scanpage-26" >New Scan</button>}
                </div>
            </div>

            {scanMode === 'quick' ? (
                <>
                    {/* Comic Identity Input */}
                    <div className="cg-routes-scanpage-27" >
                        <ComicIdentityInput
                            title={comicTitle}
                            issueNumber={comicIssueNumber}
                            onTitleChange={handleTitleChange}
                            onIssueNumberChange={handleIssueNumberChange}
                            onComicSelected={handleComicSelected}
                        />
                    </div>

                    {/* Quick Scan Disclaimer */}
                    <div className="cg-routes-scanpage-28" >
                        <span className="cg-routes-scanpage-29" >&var(--color-danger);</span>
                        <span>
                            Quick Scan provides an <strong>estimated grade</strong> using YOLO defect detection with CIL combined grading.
                            Upload both covers to see a unified grade computed from all detected defects.
                        </span>
                    </div>

                    {/* Side-by-side upload panels */}
                    <div className="cg-routes-scanpage-30" >
                        {/* Front Cover Panel */}
                        <div>
                            {renderPanel(frontState, 'front')}
                        </div>

                        {/* Back Cover Panel */}
                        <div>
                            {renderPanel(backState, 'back')}
                        </div>
                    </div>

                    {/* Grade Report — shows when any cover is graded */}
                    {hasAnyResult && (combineLoading || combinedGrade) && (
                        <div className="cg-routes-scanpage-31" >
                            <h3 className="cg-routes-scanpage-32" >
                                {hasBothResults ? 'Combined Grade Report' : 'Grade Report'}
                                <span className="cg-routes-scanpage-33" >
                                    {combinedResult
                                        ? `${combinedResult.total_defect_count} defect${combinedResult.total_defect_count !== 1 ? 's' : ''}${hasBothResults ? ' across both covers' : ''} (CIL)`
                                        : combineLoading
                                            ? 'Computing grade...'
                                            : `${allDefects.length} defect${allDefects.length !== 1 ? 's' : ''}`
                                    }
                                </span>
                            </h3>
                            {!hasBothResults && (
                                <div className="cg-routes-scanpage-34" >
                                    Upload {!frontState.result ? 'front' : 'back'} cover for a more accurate combined grade
                                </div>
                            )}

                            {combineLoading ? (
                                <div className="cg-routes-scanpage-35" >
                                    <div className="cg-routes-scanpage-36" >Computing combined CIL grade...</div>
                                    <div className="cg-routes-scanpage-37" >Merging {allDefects.length} defects from both covers</div>
                                </div>
                            ) : (
                                <AnalyzeResult
                                    result={{
                                        ...frontState.result!,
                                        current_grade: combinedGrade!,
                                        potential_grade: combinedPotentialGrade || combinedGrade!,
                                        defects: allDefects,
                                        comic_name: comicTitle || frontState.result!.comic_name,
                                        issue_number: comicIssueNumber || frontState.result!.issue_number,
                                        // Enrich with CIL data when available
                                        ...(combinedResult ? {
                                            confidence_score: combinedResult.confidence_score,
                                            grade_range: combinedResult.grade_range as [number, number] | undefined,
                                            confidence_display: combinedResult.confidence_display ?? undefined,
                                            dimension_scores: combinedResult.dimension_scores ?? undefined,
                                            roi: combinedResult.roi ? {
                                                current_value: combinedResult.roi.current_value,
                                                potential_value: combinedResult.roi.potential_value,
                                                estimated_profit: combinedResult.roi.estimated_profit,
                                                press_cost: combinedResult.roi.pressing_cost ?? frontState.result!.roi.press_cost,
                                                grading_fee: frontState.result!.roi.grading_fee,
                                                recommendation: combinedResult.roi.recommendation as 'slab_candidate' | 'list_raw' | 'bulk_bin' | 'unknown',
                                            } : frontState.result!.roi,
                                            grading_meta: {
                                                calculated_score: parseFloat(combinedResult.current_grade),
                                                cap_applied: (combinedResult.caps_applied?.length || 0) > 0,
                                                cap_reason: combinedResult.caps_applied?.[0],
                                                deduction_breakdown: combinedResult.deduction_breakdown || undefined,
                                                dimension_scores: combinedResult.dimension_scores || undefined,
                                                confidence_display: combinedResult.confidence_display || undefined,
                                            },
                                        } : {}),
                                    }}
                                    image={frontState.imageSrc || undefined}
                                    onGradeUpdate={(val) => setFrontState(prev => ({ ...prev, manualGrade: val }))}
                                />
                            )}

                            {combineError && (
                                <div className="cg-routes-scanpage-38" >
                                    {combineError}
                                </div>
                            )}
                        </div>
                    )}

                    {/* Save to Collection button removed — save is available in the grade report above */}
                </>
            ) : (
                <ScanWizard key={wizardResetKey} onSaveWithIdentity={handleFullScanComplete} onReset={handlePremiumReset} />
            )}

            {/* Save Modal */}
            {showSaveModal && (
                <SaveToCollectionModal
                    initialTitle={comicTitle}
                    initialIssueNumber={comicIssueNumber}
                    enrichedIdentity={enrichedIdentity}
                    onSave={handleSaveToCollection}
                    onClose={() => setShowSaveModal(false)}
                />
            )}

            {/* Variant Selector */}
            {showVariantSelector && frontState.result?.candidates && (
                <VariantSelector
                    candidates={frontState.result.candidates}
                    currentSelection={frontState.result.candidates.find(c => c.id === frontState.result!.issue_id) || null}
                    onSelect={handleVariantSelect}
                    onClose={() => setShowVariantSelector(false)}
                />
            )}
        </div>
    );
}
