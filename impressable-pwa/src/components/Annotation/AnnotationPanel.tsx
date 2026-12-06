import { useState, useEffect } from 'react';
import { Defect } from '../../types/nodeTypes';
import { CANONICAL_DEFECT_TYPES } from '../../utils/defectNormalization';

export interface AnnotationData {
    defect: Defect;
    severity: 'critical' | 'major' | 'moderate' | 'minor' | 'trivial' | 'no_defect';
    notes: string;
}

export interface AnnotationPanelProps {
    selectedDefects: Defect[];
    defectTypes?: string[];  // Deprecated — canonical types now sourced from defectNormalization
    onSave: (data: AnnotationData[]) => void;
    onUpdate?: (id: string, field: keyof Defect, value: Defect[keyof Defect]) => void;
    onDelete?: (id: string) => void;
    onClose: () => void;
}

export function AnnotationPanel({ selectedDefects, onSave, onUpdate, onDelete, onClose }: AnnotationPanelProps) {
    const [edits, setEdits] = useState<Record<string, AnnotationData>>({});
    const [isSaving, setIsSaving] = useState(false);

    // Initialize edits from selected defects
    useEffect(() => {
        const newEdits: Record<string, AnnotationData> = {};
        selectedDefects.forEach((d, i) => {
            const key = d.id || `temp-${i}`;
            if (edits[key]) {
                newEdits[key] = edits[key];
            } else {
                newEdits[key] = {
                    defect: d,
                    severity: d.severity || 'minor',
                    notes: ''
                };
            }
        });
        setEdits(newEdits);
        // eslint-disable-next-line react-hooks/exhaustive-deps -- rebuild on a new selection only; edits is read to keep what was typed, and setting it here would loop
    }, [selectedDefects]);

    const handleSeverityChange = (id: string, severity: AnnotationData['severity']) => {
        setEdits(prev => ({
            ...prev,
            [id]: { ...prev[id], severity }
        }));
        onUpdate?.(id, 'severity', severity);
    };

    const handleTypeChange = (id: string, type: string) => {
        onUpdate?.(id, 'type', type);
        setEdits(prev => ({
            ...prev,
            [id]: { ...prev[id], defect: { ...prev[id].defect, type } }
        }));
    };

    const handleNotesChange = (id: string, notes: string) => {
        setEdits(prev => ({
            ...prev,
            [id]: { ...prev[id], notes }
        }));
    };

    const handleSaveClick = async () => {
        setIsSaving(true);
        try {
            const dataToSave: AnnotationData[] = selectedDefects.map((d, idx) => {
                const key = d.id || `temp-${idx}`;
                const edit = edits[key];
                // Actually my state is Record<string, AnnotationData>
                return {
                    defect: d,
                    severity: edit?.severity || 'minor',
                    notes: edit?.notes || ''
                };
            });
            await onSave(dataToSave);
        } finally {
            setIsSaving(false);
        }
    };

    if (selectedDefects.length === 0) return null;

    return (
        <div className="cg-components-annotation-annotationpanel-1" >
            {/* Header */}
            <div className="cg-components-annotation-annotationpanel-2" >
                <h3 className="cg-components-annotation-annotationpanel-3" >
                    Annotate ({selectedDefects.length})
                </h3>
                <button
                    onClick={onClose}
                    className="cg-components-annotation-annotationpanel-4"
                >
                    ×
                </button>
            </div>

            {/* List */}
            <div className="cg-components-annotation-annotationpanel-5" >
                {selectedDefects.map((d, idx) => {
                    const key = d.id || `temp-${idx}`;
                    const edit = edits[key] || { defect: d, severity: 'minor', notes: '' };

                    return (
                        <div key={key} className="cg-components-annotation-annotationpanel-6" style={{ borderBottom: idx < selectedDefects.length - 1 ? '1px solid var(--color-surface-2)' : 'none' }}>
                            <div className="cg-components-annotation-annotationpanel-7" >
                                <span className="cg-components-annotation-annotationpanel-8" >
                                    {d.type.split('_').map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ')}
                                </span>
                                <span className="cg-components-annotation-annotationpanel-9" >
                                    {(d.confidence * 100).toFixed(0)}%
                                </span>
                            </div>

                            {/* Defect Type — always show canonical 16 classes */}
                            <div className="cg-components-annotation-annotationpanel-10" >
                                <label className="cg-components-annotation-annotationpanel-11" >
                                    Type
                                </label>
                                <select
                                    value={d.type}
                                    onChange={(e) => handleTypeChange(key, e.target.value)}
                                    className="cg-components-annotation-annotationpanel-12"
                                >
                                    {CANONICAL_DEFECT_TYPES.map(type => (
                                        <option key={type} value={type}>
                                            {type.split('_').map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ')}
                                        </option>
                                    ))}
                                </select>
                            </div>

                            {/* Severity */}
                            <div className="cg-components-annotation-annotationpanel-13" >
                                <label className="cg-components-annotation-annotationpanel-14" >
                                    Severity
                                </label>
                                <select
                                    value={edit.severity}
                                    onChange={(e) => handleSeverityChange(key, e.target.value as AnnotationData['severity'])}
                                    className="cg-components-annotation-annotationpanel-15"
                                >
                                    <option value="minor">Minor</option>
                                    <option value="moderate">Moderate</option>
                                    <option value="major">Major</option>
                                    <option value="critical">Critical</option>
                                    <option value="trivial">Trivial</option>
                                    <option value="no_defect">No Defect</option>
                                </select>
                            </div>

                            {/* Notes */}
                            <div>
                                <textarea
                                    placeholder="Notes..."
                                    value={edit.notes}
                                    onChange={(e) => handleNotesChange(key, e.target.value)}
                                    className="cg-components-annotation-annotationpanel-16"
                                />
                            </div>

                            {onDelete && (
                                <div className="cg-components-annotation-annotationpanel-17" >
                                    <button
                                        onClick={() => onDelete(d.id!)}
                                        className="cg-components-annotation-annotationpanel-18"
                                    >
                                        Delete Defect
                                    </button>
                                </div>
                            )}
                        </div>
                    );
                })}
            </div>

            {/* Footer */}
            <div className="cg-components-annotation-annotationpanel-19" >
                <button
                    onClick={handleSaveClick}
                    disabled={isSaving}
                    className="cg-components-annotation-annotationpanel-20" style={{ cursor: isSaving ? 'not-allowed' : 'pointer', opacity: isSaving ? 0.7 : 1 }}
                >
                    {isSaving ? 'Saving...' : 'Save Changes'}
                </button>
            </div>
        </div>
    );
}
