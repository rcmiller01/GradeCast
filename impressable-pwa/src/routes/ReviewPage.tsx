import React, { useState, useEffect, useRef } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import { AnalyzeResponse } from '../types/nodeTypes';
import { Button } from '../components/UI/Button';
import { Card } from '../components/UI/Card';
import { nodeApi } from '../api/nodeApi';
import { toast } from 'sonner';
import { useAuth } from '../contexts/AuthContext';
import { getScan } from '../db/db';

export const ReviewPage: React.FC = () => {
    const { id } = useParams<{ id: string }>();
    const navigate = useNavigate();
    const { user } = useAuth();
    const owner = user?.userId;
    const [resultOwner, setResultOwner] = useState<string | undefined>();
    const [result, setResult] = useState<AnalyzeResponse | null>(null);
    const [imageSrc, setImageSrc] = useState<string | null>(null);
    const [selectedDefectId, setSelectedDefectId] = useState<string | null>(null);
    const [isFinalizing, setIsFinalizing] = useState(false);
    const [isLoading, setIsLoading] = useState(true);
    const canvasRef = useRef<HTMLCanvasElement>(null);

    useEffect(() => {
        let isMounted = true;
        setResult(null);
        setImageSrc(null);
        setIsLoading(true);

        const loadReviewData = async () => {
            if (id) {
                const record = await getScan(id, owner);
                if (record && isMounted) {
                    setResultOwner(owner);
                    setResult(record.result);
                    setImageSrc(record.imageThumbnail);
                    setIsLoading(false);
                    return;
                }
            }

            // Unowned legacy localStorage data is preserved but never assigned to a user.

            if (isMounted) {
                setIsLoading(false);
            }
        };

        void loadReviewData();

        return () => {
            isMounted = false;
        };
    }, [id, owner]);

    useEffect(() => {
        if (!result || !canvasRef.current || !imageSrc) return;

        const canvas = canvasRef.current;
        const ctx = canvas.getContext('2d');
        if (!ctx) return;

        const img = new Image();
        img.src = imageSrc;
        img.onload = () => {
            canvas.width = img.width;
            canvas.height = img.height;
            ctx.drawImage(img, 0, 0);

            // Draw overlays
            result.defects.forEach(defect => {
                const [x1, y1, x2, y2] = defect.bbox;
                const width = x2 - x1;
                const height = y2 - y1;

                ctx.strokeStyle = defect.id === selectedDefectId ? 'var(--accent-blue)' : 'var(--color-danger)';
                ctx.lineWidth = 3;
                ctx.strokeRect(x1, y1, width, height);

                // Label
                ctx.fillStyle = defect.id === selectedDefectId ? 'var(--accent-blue)' : 'var(--color-danger)';
                ctx.font = '20px Arial';
                ctx.fillText(defect.type, x1, y1 - 5);
            });
        };
    }, [result, imageSrc, selectedDefectId]);

    const handleDefectClick = (defectId: string) => {
        setSelectedDefectId(defectId);
    };

    const handleFinalize = async () => {
        if (!result) return;

        setIsFinalizing(true);
        try {
            await nodeApi.finalizeGrading({
                comic_id: result.issue_id || 'unknown', // Fallback
                view: 'front_cover', // Assuming front cover for now
                defects: result.defects,
                notes: 'Finalized via Review UI'
            });
            toast.success('Grading finalized and saved!');
            navigate(-1); // Go back
        } catch (error) {
            console.error('Finalize failed:', error);
            toast.error('Failed to finalize grading.');
        } finally {
            setIsFinalizing(false);
        }
    };

    if (isLoading) {
        return <div className="p-8">Loading...</div>;
    }

    if (!result || resultOwner !== owner) {
        return <div className="p-8">Loading or no result found...</div>;
    }

    return (
        <div className="container mx-auto p-4 flex gap-4 h-[calc(100vh-100px)]">
            {/* Image Canvas Area */}
            <div className="flex-1 bg-gray-100 rounded-lg overflow-auto flex items-center justify-center relative">
                <canvas
                    ref={canvasRef}
                    className="max-w-full max-h-full shadow-lg"
                />
                {!imageSrc && (
                    <div className="absolute inset-0 flex items-center justify-center text-gray-400">
                        Image source not available
                    </div>
                )}
            </div>

            {/* Sidebar Controls */}
            <div className="w-96 flex flex-col gap-4 overflow-y-auto">
                <Card className="p-4">
                    <h2 className="text-xl font-bold mb-2">Grading Result</h2>
                    <div className="flex justify-between items-center mb-4">
                        <div>
                            <div className="text-sm text-gray-500">Current</div>
                            <div className="text-3xl font-bold text-blue-600">{result.current_grade}</div>
                        </div>
                        <div>
                            <div className="text-sm text-gray-500">Potential</div>
                            <div className="text-3xl font-bold text-green-600">{result.potential_grade}</div>
                        </div>
                    </div>
                </Card>

                <div className="flex-1 overflow-y-auto">
                    <h3 className="font-semibold mb-2">Detected Defects ({result.defects.length})</h3>
                    <div className="space-y-2">
                        {result.defects.map(defect => (
                            <div
                                key={defect.id}
                                onClick={() => handleDefectClick(defect.id)}
                                className={`p-3 rounded border cursor-pointer transition-colors ${selectedDefectId === defect.id
                                    ? 'border-blue-500 bg-blue-50'
                                    : 'border-gray-200 hover:bg-gray-50'
                                    }`}
                            >
                                <div className="flex justify-between items-start">
                                    <span className="font-medium capitalize">{defect.type.replace('_', ' ')}</span>
                                    <span className={`text-xs px-2 py-1 rounded ${defect.severity === 'minor' ? 'bg-yellow-100 text-yellow-800' :
                                        defect.severity === 'moderate' ? 'bg-orange-100 text-orange-800' :
                                            'bg-red-100 text-red-800'
                                        }`}>
                                        {defect.severity || 'Unknown'}
                                    </span>
                                </div>
                                <div className="text-sm text-gray-500 mt-1">
                                    Conf: {(defect.confidence * 100).toFixed(0)}%
                                </div>
                            </div>
                        ))}
                    </div>
                </div>

                <div className="mt-auto pt-4 border-t">
                    <Button
                        className="w-full mb-2"
                        variant="primary"
                        onClick={handleFinalize}
                        disabled={isFinalizing}
                    >
                        {isFinalizing ? 'Saving...' : 'Finalize Grade'}
                    </Button>
                    <Button className="w-full" variant="secondary" onClick={() => navigate(-1)}>
                        Back
                    </Button>
                </div>
            </div>
        </div>
    );
};
