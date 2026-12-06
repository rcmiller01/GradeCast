import { useBatchProcessing } from '../hooks/useBatchProcessing';
import { BatchUpload } from '../components/Batch/BatchUpload';
import { TriageTable } from '../components/Batch/TriageTable';
import { BatchProgressBar } from '../components/Batch/BatchProgressBar';
import { BatchQueueList } from '../components/Batch/BatchQueueList';

/**
 * BatchPage Component
 *
 * Manages the batch processing workflow:
 * 1. Upload: Selects multiple images (limit 10).
 * 2. Processing: Sequentially analyzes images via `useBatchProcessing` hook.
 * 3. Results: Displays triage table with grades and ROI.
 *
 * Key Features:
 * - Cancellation: Can stop processing mid-batch (aborts network requests).
 * - Persistence: Saves progress to IndexedDB. Restores on reload.
 * - Interruption Handling: Pending items from a reloaded session are marked "Interrupted".
 */
export function BatchPage() {
    const {
        results,
        isProcessing,
        isCancelled,
        processQueue,
        cancelProcessing,
        clearBatch
    } = useBatchProcessing();

    const completedCount = results.filter(r => ['complete', 'error'].includes(r.status)).length;

    return (
        <div className="cg-routes-batchpage-1" >
            <div className="cg-routes-batchpage-2" >
                <h2 className="cg-routes-batchpage-3" >Batch Processing</h2>
                {isProcessing && (
                    <button
                        onClick={cancelProcessing}
                        className="cg-routes-batchpage-4"
                    >
                        Cancel Analysis
                    </button>
                )}
            </div>

            {!isProcessing && results.length === 0 && (
                <div className="cg-routes-batchpage-5" >
                    <BatchUpload onFilesSelected={processQueue} disabled={isProcessing} />
                </div>
            )}

            {results.length > 0 && (
                <div>
                    {isProcessing && (
                        <BatchProgressBar
                            current={completedCount}
                            total={results.length}
                            isCancelled={isCancelled}
                        />
                    )}

                    {isProcessing && (
                        <BatchQueueList items={results.filter(r => r.status === 'pending')} />
                    )}

                    <h3 className="cg-routes-batchpage-6" >Results</h3>
                    <TriageTable results={results} />

                    {!isProcessing && (
                        <div className="cg-routes-batchpage-7" >
                            <button
                                onClick={clearBatch}
                                className="cg-routes-batchpage-8"
                            >
                                Start New Batch
                            </button>
                        </div>
                    )}
                </div>
            )}
        </div>
    );
}
