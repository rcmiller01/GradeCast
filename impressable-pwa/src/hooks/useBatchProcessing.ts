import { useState, useRef, useEffect, useCallback } from 'react';
import { useAuth } from '../contexts/AuthContext';
import { assertSession, sessionGeneration } from '../auth/session';
import { nodeApi } from '../api/nodeApi';
import { saveScan, saveBatchState, getBatchState, clearBatchState } from '../db/db';
import { BatchResult } from '../types/batch';
import { compressImage } from '../utils/compression';
import { measureAsync } from '../utils/perf';
import { fetchPrice } from '../api/pricing';
import { calculateRoi } from '../utils/roiCalc';

const BATCH_STATE_KEY = 'current_batch';

export function useBatchProcessing() {
    const { user } = useAuth();
    const owner = user?.userId;
    const [resultsOwner, setResultsOwner] = useState(owner);
    const [results, setResults] = useState<BatchResult[]>([]);
    const [isProcessing, setIsProcessing] = useState(false);
    const [isCancelled, setIsCancelled] = useState(false);
    const abortControllerRef = useRef<AbortController | null>(null);

    // Load persisted state on mount
    useEffect(() => {
        let active = true;
        setResults([]);
        setResultsOwner(owner);
        setIsProcessing(false);
        setIsCancelled(false);
        const loadState = async () => {
            try {
                const state = await getBatchState(BATCH_STATE_KEY, owner);
                if (active && state && state.results.length > 0) {
                    // Mark any pending/processing items as 'interrupted' because we can't resume them without the File object
                    const restoredResults = state.results.map(r =>
                        (r.status === 'processing' || r.status === 'pending')
                            ? { ...r, status: 'cancelled' as const, error: 'Interrupted by reload' }
                            : r
                    );
                    setResults(restoredResults);
                }
            } catch (e) {
                console.error("Failed to load batch state", e);
            }
        };
        void loadState();
        return () => { active = false; abortControllerRef.current?.abort(); };
    }, [owner]);

    // Save state on change
    useEffect(() => {
        if (resultsOwner === owner && results.length > 0) {
            // Create a lightweight version for persistence (strip File objects)
            const persistedResults = results.map(({ file, ...rest }) => {
                void file;
                return rest;
            });
            saveBatchState(BATCH_STATE_KEY, persistedResults, owner).catch(e => console.error("Failed to save batch state", e));
        }
    }, [results, resultsOwner, owner]);

    const generateThumbnail = async (file: File): Promise<string> => {
        try {
            return await compressImage(file, 0.6, 200);
        } catch (e) {
            console.warn("Thumbnail generation failed, using placeholder", e);
            return "";
        }
    };

    const processQueue = useCallback(async (files: File[]) => {
        const expectedSession = sessionGeneration();
        const checkAccount = () => assertSession(expectedSession, owner);
        checkAccount();
        setResultsOwner(owner);
        setIsProcessing(true);
        setIsCancelled(false);
        abortControllerRef.current = new AbortController();

        // Initialize queue
        const initialResults: BatchResult[] = [];
        for (const file of files) {
            initialResults.push({
                id: crypto.randomUUID(),
                file,
                fileName: file.name,
                status: 'pending'
            });
        }
        setResults(initialResults);

        // Generate thumbnails first (fast)
        for (let i = 0; i < initialResults.length; i++) {
            if (abortControllerRef.current?.signal.aborted) break;
            // Use the file from the local initialResults array which definitely has it
            const file = initialResults[i].file;
            if (file) {
                const thumb = await generateThumbnail(file);
                if (expectedSession !== sessionGeneration()) return;
                setResults(prev => prev.map((r, idx) => idx === i ? { ...r, thumbnailUrl: thumb } : r));
            }
        }

        // Process sequentially
        for (let i = 0; i < files.length; i++) {
            if (expectedSession !== sessionGeneration()) break;
            // Check cancellation
            if (abortControllerRef.current?.signal.aborted) {
                setResults(prev => prev.map((r, idx) => idx >= i ? { ...r, status: 'cancelled' } : r));
                break;
            }

            const file = files[i];

            // Update status to processing
            setResults(prev => prev.map((r, idx) =>
                idx === i ? { ...r, status: 'processing' } : r
            ));

            try {
                const base64Original = await new Promise<string>((resolve, reject) => {
                    const reader = new FileReader();
                    reader.onload = () => resolve(reader.result as string);
                    reader.onerror = reject;
                    reader.readAsDataURL(file);
                });

                // Analyze (send original)
                // Pass signal to allow network cancellation
                const data = await measureAsync('Analyze ' + file.name, () => nodeApi.analyzeImage({
                    image: base64Original,
                    options: { deep_grade: false, include_defect_map: false }
                }, abortControllerRef.current?.signal));

                // Compress for storage
                let compressedImage = base64Original;
                try {
                    compressedImage = await measureAsync('Compress ' + file.name, () => compressImage(file, 0.7, 1024));
                } catch (e) {
                    console.warn(`Compression failed for ${file.name}, saving original.`, e);
                }

                // Save to history
                checkAccount();
                await saveScan({
                    id: crypto.randomUUID(),
                    timestamp: Date.now(),
                    imageThumbnail: compressedImage,
                    result: data,
                    source: 'batch',
                    filename: file.name
                }, owner);

                // Fetch prices and calculate ROI
                let roiResult: ReturnType<typeof calculateRoi> | undefined;
                try {
                    const [currentPrice, potentialPrice] = await Promise.all([
                        fetchPrice(data.issue_id || '', data.current_grade),
                        fetchPrice(data.issue_id || '', data.potential_grade)
                    ]);

                    roiResult = calculateRoi({
                        issue: data.issue_id || '',
                        livePrice: currentPrice,
                        potentialLivePrice: potentialPrice,
                        currentGrade: data.current_grade,
                        potentialGrade: data.potential_grade,
                        costs: {
                            pressing: 15, // Default pressing cost
                            grading: 40   // Default grading cost
                        }
                    });
                } catch (e) {
                    console.warn('Failed to calculate ROI', e);
                }

                checkAccount();
                // Update success
                setResults(prev => prev.map((r, idx) =>
                    idx === i ? {
                        ...r,
                        status: 'complete',
                        result: data,
                        roi: roiResult
                    } : r
                ));

            } catch (error) {
                if (expectedSession !== sessionGeneration()) break;
                const err = error instanceof Error ? error : new Error('Unknown error');
                if (err.name === 'AbortError' || abortControllerRef.current?.signal.aborted) {
                    setResults(prev => prev.map((r, idx) => idx >= i ? { ...r, status: 'cancelled' } : r));
                    break;
                }
                console.error(err);
                // Update error
                setResults(prev => prev.map((r, idx) =>
                    idx === i ? { ...r, status: 'error', error: err.message || 'Failed' } : r
                ));
            }
        }

        if (expectedSession !== sessionGeneration()) return;
        setIsProcessing(false);
        setIsCancelled(false);
        abortControllerRef.current = null;
    }, [owner]);

    const cancelProcessing = useCallback(() => {
        if (abortControllerRef.current) {
            abortControllerRef.current.abort();
            setIsCancelled(true);
        }
    }, []);

    const clearBatch = useCallback(async () => {
        setResults([]);
        await clearBatchState(BATCH_STATE_KEY, owner);
    }, [owner]);

    return {
        results: resultsOwner === owner ? results : [],
        isProcessing,
        isCancelled,
        processQueue,
        cancelProcessing,
        clearBatch
    };
}
