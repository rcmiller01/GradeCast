import { useEffect, useState } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import { getScan } from '../db/db';
import { useAuth } from '../contexts/AuthContext';
import { AnalysisRecord } from '../types/dbTypes';
import { AnalyzeResult } from '../components/Scan/AnalyzeResult';
import { DefectOverlayCanvas } from '../components/Scan/DefectOverlayCanvas';
import { useAnnotationStyles } from '../hooks/useAnnotationStyles';

export function HistoryDetailPage() {
    const { id } = useParams<{ id: string }>();
    const navigate = useNavigate();
    const { user } = useAuth();
    const owner = user?.userId;
    const [storedScan, setScan] = useState<AnalysisRecord | null>(null);
    const [loading, setLoading] = useState(true);
    const { styles: annotationStyles } = useAnnotationStyles();

    const scan = storedScan?.ownerId === owner ? storedScan : null;
    useEffect(() => {
        let active = true;
        setScan(null);
        setLoading(true);
        void getScan(id ?? "", owner).then(record => {
            if (active) { setScan(record || null); setLoading(false); }
        });
        return () => { active = false; };
    }, [id, owner]);

    if (loading) return <div className="cg-routes-historydetailpage-1" >Loading...</div>;

    if (!scan) {
        return (
            <div className="cg-routes-historydetailpage-2" >
                <h2>Scan not found</h2>
                <button onClick={() => navigate('/history')} className="cg-routes-historydetailpage-3" >
                    Back to History
                </button>
            </div>
        );
    }

    return (
        <div className="cg-routes-historydetailpage-4" >
            <button
                onClick={() => navigate('/history')}
                className="cg-routes-historydetailpage-5"
            >
                &larr; Back to History
            </button>

            <div className="cg-routes-historydetailpage-6" >
                <h2 className="cg-routes-historydetailpage-7" >Scan Details</h2>
                <div className="cg-routes-historydetailpage-8" >
                    {new Date(scan.timestamp).toLocaleString()}
                </div>
            </div>

            {scan.filename && (
                <div className="cg-routes-historydetailpage-9" >
                    File: <strong>{scan.filename}</strong> ({scan.source || 'single'})
                </div>
            )}

            <div className="cg-routes-historydetailpage-10" >
                <DefectOverlayCanvas
                    imageUrl={scan.imageThumbnail}
                    defects={scan.result.defects}
                    defectStyles={annotationStyles || undefined}
                    mode="select"
                />
            </div>

            <AnalyzeResult result={scan.result} />
        </div>
    );
}
