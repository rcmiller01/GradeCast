import { useState, useEffect } from 'react';
import { Defect } from '../../types/nodeTypes';
import { DEFECT_TAXONOMY, SEVERITY_OPTIONS, TaxonomyDefectType } from '../../utils/taxonomy';

interface DefectEditorProps {
    defect: Defect;
    onSave: (updated: Defect) => void;
    onDelete: (id: string) => void;
    onCancel: () => void;
}

export function DefectEditor({ defect, onSave, onDelete, onCancel }: DefectEditorProps) {
    const [type, setType] = useState(defect.type);
    const [severity, setSeverity] = useState(defect.severity || 'minor');
    const [description, setDescription] = useState(defect.description || '');

    // Initialize state when defect changes
    useEffect(() => {
        setType(defect.type);
        setSeverity(defect.severity || 'minor');
        setDescription(defect.description || '');
    }, [defect]);

    const handleSave = () => {
        const updated: Defect = {
            ...defect,
            type,
            severity: severity as Defect['severity'],
            description
        };
        onSave(updated);
    };

    // Find current category/type meta for UI help
    let currentMeta: TaxonomyDefectType | undefined;
    for (const cat of DEFECT_TAXONOMY) {
        const found = cat.defect_types.find(d => d.id === type);
        if (found) {
            currentMeta = found;
            break;
        }
    }

    return (
        <div className="cg-components-scan-defecteditor-1" >
            <h3 className="cg-components-scan-defecteditor-2" >Edit Defect</h3>

            <div className="cg-components-scan-defecteditor-3" >
                <label className="cg-components-scan-defecteditor-4" >Type</label>
                <select
                    value={type}
                    onChange={e => setType(e.target.value)}
                    className="cg-components-scan-defecteditor-5"
                >
                    {DEFECT_TAXONOMY.map(cat => (
                        <optgroup key={cat.id} label={cat.label}>
                            {cat.defect_types.map(dt => (
                                <option key={dt.id} value={dt.id}>{dt.display_name}</option>
                            ))}
                        </optgroup>
                    ))}
                    {/* Fallback for unknown types */}
                    {!currentMeta && <option value={type}>{type}</option>}
                </select>
            </div>

            <div className="cg-components-scan-defecteditor-6" >
                <label className="cg-components-scan-defecteditor-7" >Severity</label>
                <select
                    value={severity}
                    onChange={e => setSeverity((e.target.value || 'minor') as NonNullable<Defect['severity']>)}
                    className="cg-components-scan-defecteditor-8"
                >
                    {SEVERITY_OPTIONS.map(opt => (
                        <option key={opt.value} value={opt.value}>{opt.label}</option>
                    ))}
                </select>
            </div>

            <div className="cg-components-scan-defecteditor-9" >
                <label className="cg-components-scan-defecteditor-10" >Description</label>
                <textarea
                    value={description}
                    onChange={e => setDescription(e.target.value)}
                    rows={3}
                    className="cg-components-scan-defecteditor-11"
                />
            </div>

            <div className="cg-components-scan-defecteditor-12" >
                <button
                    onClick={() => onDelete(defect.id)}
                    className="cg-components-scan-defecteditor-13"
                >
                    Delete
                </button>
                <div className="cg-components-scan-defecteditor-14" >
                    <button
                        onClick={onCancel}
                        className="cg-components-scan-defecteditor-15"
                    >
                        Cancel
                    </button>
                    <button
                        onClick={handleSave}
                        className="cg-components-scan-defecteditor-16"
                    >
                        Save
                    </button>
                </div>
            </div>
        </div>
    );
}
