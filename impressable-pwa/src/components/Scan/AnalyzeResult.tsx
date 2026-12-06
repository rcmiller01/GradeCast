import { useState, useEffect } from 'react';
import { AnalyzeResponse, Defect } from '../../types/nodeTypes';
import { DefectList } from './DefectList';
import { DefectEditor } from './DefectEditor';
import { useCollection } from '../../hooks/useCollection';
import { toast } from 'sonner';
import { RoiResult } from '../../types/roi';
import { FeedbackModal } from './FeedbackModal';
import { GradeBreakdown } from './GradeBreakdown';
import { ProGate } from './ProGate';

interface AnalyzeResultProps {
    result: AnalyzeResponse;
    image?: string; // We need the image to save it
    roiResult?: RoiResult | null;
    onGradeUpdate?: (newGrade: string) => void;
    view?: string; // e.g. 'front_cover', 'back_cover'
    isPro?: boolean; // Whether user has Pro tier (gates pressing/potential grade)
}



export function AnalyzeResult({ result, image, roiResult, onGradeUpdate, isPro = false }: AnalyzeResultProps) {
    const { addToCollection, isAdding } = useCollection();

    const [isSaved, setIsSaved] = useState(false);
    const [isEditingGrade, setIsEditingGrade] = useState(false);
    const [editValue, setEditValue] = useState(result.current_grade);

    // Keep editValue in sync when the parent updates the grade (e.g. via CIL recompute)
    useEffect(() => {
        if (!isEditingGrade) {
            setEditValue(result.current_grade);
        }
    }, [result.current_grade, isEditingGrade]);

    // Editable defects for RL feedback loop
    const [editableDefects, setEditableDefects] = useState<Defect[]>(result.defects);
    const [editingDefect, setEditingDefect] = useState<Defect | null>(null);
    const [userHasEdited, setUserHasEdited] = useState(false);
    const hasEdits = userHasEdited;

    // Sync editableDefects when result.defects changes (e.g. ScanPage populates after mount)
    useEffect(() => {
        if (!userHasEdited) {
            setEditableDefects(result.defects);
        }
    }, [result.defects, userHasEdited]);

    const handleDefectClick = (defect: Defect) => {
        setEditingDefect(defect);
    };

    const handleDefectUpdate = (updated: Defect) => {
        setEditableDefects(prev => prev.map(d => d.id === updated.id ? updated : d));
        setEditingDefect(null);
        setUserHasEdited(true);
    };

    const handleDefectDelete = (id: string) => {
        setEditableDefects(prev => prev.filter(d => d.id !== id));
        setEditingDefect(null);
        setUserHasEdited(true);
    };

    const handleAddDefect = () => {
        const newDefect: Defect = {
            id: crypto.randomUUID(),
            type: 'spine_stress',
            severity: 'minor',
            description: 'Manually added defect',
            color_break: false,
            pressability: 'none',
            fix_method_category: 'none',
            safety_level: 'medium',
            expected_grade_delta_min: 0.1,
            expected_grade_delta_max: 0.3,
            bbox: [100, 100, 200, 200],
            confidence: 1.0,
        };
        setEditableDefects(prev => [...prev, newDefect]);
        setEditingDefect(newDefect);
    };

    // Map backend ROI to frontend structure if not provided
    // Determine pricing source from backend response
    const backendPricingSource = result.roi?.pricing_source;
    const hasLivePricing = backendPricingSource === 'live' || backendPricingSource === 'mixed';
    const roi: RoiResult = roiResult || {
        currentValue: result.roi.current_value || 0,
        potentialValue: result.roi.potential_value || 0,
        estimatedProfit: result.roi.estimated_profit || 0,
        priceSource: hasLivePricing ? (backendPricingSource as 'live' | 'mixed') : 'none',
        recommendation: result.roi.recommendation,
        isStale: false,
        currentGrade: result.current_grade,
        potentialGrade: result.potential_grade,
        reasoningTags: []
    };

    const handleSave = async () => {
        if (!image) return;
        const resultObj = await addToCollection(result, roi, image);
        if (resultObj.success) {
            setIsSaved(true);
            toast.success('Added to collection');

            // Also notify backend for RL tracking
            try {
                const { nodeApi } = await import('../../api/nodeApi');
                await nodeApi.finalizeGrading({
                    comic_id: result.comic_name || result.issue_id || 'unknown',
                    view: 'front_cover',
                    defects: editableDefects,
                    notes: 'Saved via Quick Scan'
                });
                console.log('[RL] Finalization sent to backend');
            } catch (e) {
                // Don't fail the save if backend call fails
                console.warn('[RL] Backend finalize failed (non-critical):', e);
            }
        } else if (resultObj.message === 'Item already in collection') {
            setIsSaved(true);
            toast.info('Item already in collection');
        } else {
            toast.error(resultObj.message || 'Failed to save');
        }
    };

    const handleGradeSubmit = () => {
        if (editValue !== result.current_grade) {
            onGradeUpdate?.(editValue);
        }
        setIsEditingGrade(false);
    };

    const [isFeedbackOpen, setIsFeedbackOpen] = useState(false);

    return (
        <div className="cg-components-scan-analyzeresult-1" >
            <div>
                <div className="cg-components-scan-analyzeresult-2" >
                    <h3 className="cg-components-scan-analyzeresult-3" >Grades</h3>
                    <div className="cg-components-scan-analyzeresult-4" >
                        {isPro ? (
                            <button
                                onClick={() => setIsFeedbackOpen(true)}
                                className="cg-components-scan-analyzeresult-5"
                            >
                                Report Press Result
                            </button>
                        ) : (
                            <button
                                disabled
                                title="Upgrade to Pro to report press results"
                                className="cg-components-scan-analyzeresult-6"
                            >
                                Report Press Result (Pro)
                            </button>
                        )}
                        {image && (
                            <button
                                onClick={handleSave}
                                disabled={isAdding || isSaved}
                                className="cg-components-scan-analyzeresult-7" style={{ backgroundColor: isSaved ? 'var(--color-success)' : 'var(--accent-teal)', cursor: isSaved ? 'default' : 'pointer', opacity: isAdding ? 0.7 : 1 }}
                            >
                                {isAdding ? 'Saving...' : isSaved ? 'Saved' : 'Save to Collection'}
                            </button>
                        )}
                    </div>
                </div>

                <div className="cg-components-scan-analyzeresult-8" >
                    <div className="cg-components-scan-analyzeresult-9" >
                        <div className="cg-components-scan-analyzeresult-10" >Current Grade</div>
                        <button
                            onClick={() => {
                                setEditValue(result.current_grade);
                                setIsEditingGrade(!isEditingGrade);
                            }}
                            className="cg-components-scan-analyzeresult-11"
                        >
                            {isEditingGrade ? 'Cancel' : 'Edit'}
                        </button>
                    </div>

                    {isEditingGrade ? (
                        <div className="cg-components-scan-analyzeresult-12" >
                            <input
                                type="text"
                                value={editValue}
                                onChange={(e) => setEditValue(e.target.value)}
                                className="cg-components-scan-analyzeresult-13"
                                onKeyDown={(e) => e.key === 'Enter' && handleGradeSubmit()}
                                autoFocus
                            />
                            <button
                                onClick={handleGradeSubmit}
                                className="cg-components-scan-analyzeresult-14"
                            >
                                ✓
                            </button>
                        </div>
                    ) : (
                        <div className="cg-components-scan-analyzeresult-15" >
                            {result.current_grade}
                        </div>
                    )}
                </div>
                <div className="cg-components-scan-analyzeresult-16" >
                    <div className="cg-components-scan-analyzeresult-17" >Potential Grade</div>
                    <div className="cg-components-scan-analyzeresult-18" >
                        <ProGate isPro={isPro}>{result.potential_grade}</ProGate>
                    </div>
                </div>

                {/* No value, profit or cost is shown: prices are off for the alpha (M2.8). */}

                {result.page_quality && (
                    <div className="cg-components-scan-analyzeresult-29" >
                        <div className="cg-components-scan-analyzeresult-30" >Page Quality</div>
                        <div className="cg-components-scan-analyzeresult-31" >
                            {result.page_quality}
                        </div>
                    </div>
                )}

                {/* Grade Breakdown */}
                <GradeBreakdown result={result} />

            </div>

            <div>
                <div className="cg-components-scan-analyzeresult-32" >
                    <h3 className="cg-components-scan-analyzeresult-33" >
                        Defects
                        {hasEdits && <span className="cg-components-scan-analyzeresult-34" >edited</span>}
                    </h3>
                    <button onClick={handleAddDefect} className="cg-components-scan-analyzeresult-35" >+ Add Defect</button>
                </div>
                <DefectList defects={editableDefects} onDefectClick={handleDefectClick} isPro={isPro} />

                {editingDefect && (
                    <div className="cg-components-scan-analyzeresult-36" >
                        <div className="cg-components-scan-analyzeresult-37" >
                            <DefectEditor
                                defect={editingDefect}
                                onSave={handleDefectUpdate}
                                onDelete={handleDefectDelete}
                                onCancel={() => setEditingDefect(null)}
                            />
                        </div>
                    </div>
                )}
            </div>

            <FeedbackModal
                isOpen={isFeedbackOpen}
                onClose={() => setIsFeedbackOpen(false)}
                defects={result.defects}
                currentGrade={result.current_grade}
                potentialGrade={result.potential_grade}
            />
        </div>
    );
}
