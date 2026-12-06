import { useState } from 'react';
import { Defect } from '../types/nodeTypes';
import { DefectOverlayCanvas } from '../components/Scan/DefectOverlayCanvas';

export function AnnotationTestPage() {
    const [defects, setDefects] = useState<Defect[]>([]);


    // Placeholder image
    const imageUrl = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";

    const handleAdd = () => {
        const newDefect: Defect = {
            id: `test-${Date.now()}`,
            type: 'unknown',
            confidence: 1.0,
            bbox: [100, 100, 300, 300], // Fixed box
            label: 'Test Annotation',
            severity: 'moderate',
            description: 'Test',
            pressability: 'unknown',
            color_break: false,
            fix_method_category: 'none',
            safety_level: 'low',
            expected_grade_delta_min: 0,
            expected_grade_delta_max: 0
        };
        setDefects([...defects, newDefect]);
    };

    const handleUpdateType = () => {
        setDefects(prev => prev.map(d => ({ ...d, type: 'spine_tick' })));
    };

    return (
        <div className="cg-routes-annotationtestpage-1" >
            <h1>Annotation Test</h1>
            <div className="cg-routes-annotationtestpage-2" >
                <button onClick={handleAdd} id="add-btn">Add Defect (Unknown)</button>
                <button onClick={handleUpdateType} id="update-btn" className="cg-routes-annotationtestpage-3" >Update to Spine Tick</button>
            </div>

            <div className="cg-routes-annotationtestpage-4" >
                <DefectOverlayCanvas
                    imageUrl={imageUrl}
                    defects={defects}
                    mode="draw"
                    onDefectCreate={(bbox) => console.log('Created:', bbox)}
                />
            </div>

            <div className="cg-routes-annotationtestpage-5" >
                <h3>Current State:</h3>
                <pre>{JSON.stringify(defects, null, 2)}</pre>
            </div>
        </div>
    );
}
