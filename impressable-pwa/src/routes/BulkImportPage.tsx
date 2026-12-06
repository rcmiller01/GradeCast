import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { toast } from 'sonner';
import {
    deleteCoverImportBatchState,
    getCoverImportBatchState,
    listCoverImportBatches,
    listCoverImportItems,
    listCoverImportPairs,
    type CoverImportBatchState,
} from '../db/coverImportDB';
import {
    getAllPremiumJobs,
    getPremiumJob,
    markStaleCoverImportJobsNotInActiveBatch,
} from '../db/premiumJobDB';
import { API_BASE_URL } from '../api/apiClient';
import { getPremiumJobImportHistory } from '../api/premiumJobsApi';
import { clearCoverBlobs } from '../services/coverBlobStore';
import {
    queueReadyCoverImportPairsForGrading,
    queueReadyCoverImportSinglesForAudit,
} from '../services/coverImportGradingService';
import {
    CoverImportSelectionError,
    coverImportReferencesFromCoverImportItems,
    coverImportReferencesFromPremiumJobs,
    coverImportReferencesFromServerJobHistory,
    createCoverImportBatch,
    fileToCoverImportInput,
    filterPreviouslyImportedCoverFiles,
    prepareCoverImportSelection,
} from '../services/coverImportService';
import premiumSyncWorker from '../services/premiumSyncWorker';
import { screenCoverImportFiles } from '../services/uploadQualityScreening';
import { qualityVerdict } from '../types/uploadQuality';
import type {
    CoverImportItemRecord,
    CoverImportPairRecord,
    CoverImportSourceType,
} from '../types/coverImport';
import type { SyncStatus } from '../types/premiumJob';

type ImportCap = 10 | 25 | 50 | 100 | 500 | 'all';

interface JobDiagnostics {
    trackedCount: number;
    missingCount: number;
    staleDismissableCount: number;
    statusCounts: Partial<Record<SyncStatus, number>>;
    errorSamples: string[];
    pageUrl: string;
    apiBaseUrl: string;
    online: boolean;
    serviceWorker: string;
    probeResult?: string;
}

const emptyJobDiagnostics: JobDiagnostics = {
    trackedCount: 0,
    missingCount: 0,
    staleDismissableCount: 0,
    statusCounts: {},
    errorSamples: [],
    pageUrl: '',
    apiBaseUrl: API_BASE_URL,
    online: true,
    serviceWorker: 'unknown',
};

function formatBytes(bytes: number): string {
    if (bytes === 0) return '0 B';
    const units = ['B', 'KB', 'MB', 'GB'];
    const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
    return `${Math.round((bytes / 1024 ** index) * 100) / 100} ${units[index]}`;
}

function statusColor(status: string): string {
    if (status === 'ready' || status === 'single_ready' || status === 'complete' || status === 'audit_ready') return 'var(--color-success)';
    if (status === 'needs_review' || status === 'queued' || status === 'grading' || status === 'auditing') return 'var(--accent-yellow)';
    if (status === 'failed') return 'var(--color-danger)';
    return 'var(--color-text-secondary)';
}

function fileLabel(item?: CoverImportItemRecord): string {
    if (!item) return '-';
    const name = item.relative_path || item.original_filename;
    if (!item.quality_gate) return name;
    const verdict = qualityVerdict(item.quality_gate);
    return verdict === 'block' && item.quality_gate.allowed !== true
        ? `${name} · BLOCK — RE-SHOOT`
        : verdict === 'block'
            ? `${name} · BLOCK (DRY RUN)`
        : `${name} · ${verdict.toUpperCase()}`;
}

function groupItems(items: CoverImportItemRecord[]): Map<string, CoverImportItemRecord[]> {
    const groups = new Map<string, CoverImportItemRecord[]>();
    for (const item of items) {
        const group = groups.get(item.pair_group_key) ?? [];
        group.push(item);
        groups.set(item.pair_group_key, group);
    }
    return groups;
}

function displayNames(items: CoverImportItemRecord[], side: CoverImportItemRecord['side']): string {
    const names = items.filter((item) => item.side === side).map(fileLabel);
    if (names.length === 0) return '-';
    return names.slice(0, 3).join('\n') + (names.length > 3 ? `\n+${names.length - 3} more` : '');
}

async function loadPreviouslyImportedCoverReferences() {
    const serverHistory = getPremiumJobImportHistory({
        limit: 5000,
        includeDevAllUsers: true,
    }).catch((error) => {
        console.warn('Failed to load server import history for duplicate filtering', error);
        return [];
    });
    const [items, pairs, jobs, serverJobs] = await Promise.all([
        listCoverImportItems(),
        listCoverImportPairs(),
        getAllPremiumJobs(),
        serverHistory,
    ]);
    return [
        ...coverImportReferencesFromCoverImportItems(items, pairs),
        ...coverImportReferencesFromPremiumJobs(jobs),
        ...coverImportReferencesFromServerJobHistory(serverJobs),
    ];
}

export function BulkImportPage() {
    // TODO(retailer-tier): replace route-level exposure with the retailer
    // entitlement flag when account-tier plumbing is available.
    const fileInputRef = useRef<HTMLInputElement | null>(null);
    const folderInputRef = useRef<HTMLInputElement | null>(null);
    const singlesFolderInputRef = useRef<HTMLInputElement | null>(null);
    const [importCap, setImportCap] = useState<ImportCap>(25);
    const [skipPreviouslyImported, setSkipPreviouslyImported] = useState(true);
    const [batchState, setBatchState] = useState<CoverImportBatchState | null>(null);
    const [jobDiagnostics, setJobDiagnostics] = useState<JobDiagnostics>(emptyJobDiagnostics);
    const [probeResult, setProbeResult] = useState<string>('');
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const refreshJobDiagnostics = useCallback(async (state: CoverImportBatchState | null) => {
        if (!state) {
            setJobDiagnostics(emptyJobDiagnostics);
            return;
        }
        const jobIds = state.pairs
            .map((pair) => pair.premium_job_id)
            .filter((jobId): jobId is string => Boolean(jobId));
        if (jobIds.length === 0) {
            setJobDiagnostics(emptyJobDiagnostics);
            return;
        }

        const [jobs, allJobs] = await Promise.all([
            Promise.all(jobIds.map((jobId) => getPremiumJob(jobId))),
            getAllPremiumJobs(),
        ]);
        const statusCounts: Partial<Record<SyncStatus, number>> = {};
        const errorSamples: string[] = [];
        const activeJobIdSet = new Set(jobIds);
        const staleDismissableCount = allJobs.filter((job) =>
            job.source === 'cover_import' &&
            (job.finalization_status === 'SYNC_PENDING' || job.finalization_status === 'SYNC_UPLOADING') &&
            job.cover_import_batch_id !== state.batch.batch_id &&
            !activeJobIdSet.has(job.job_id),
        ).length;
        let missingCount = 0;
        jobs.forEach((job) => {
            if (!job) {
                missingCount += 1;
                return;
            }
            statusCounts[job.finalization_status] = (statusCounts[job.finalization_status] ?? 0) + 1;
            if (job.last_error && errorSamples.length < 3) {
                errorSamples.push(job.last_error);
            }
        });
        setJobDiagnostics({
            trackedCount: jobIds.length,
            missingCount,
            staleDismissableCount,
            statusCounts,
            errorSamples,
            pageUrl: window.location.href,
            apiBaseUrl: API_BASE_URL,
            online: navigator.onLine,
            serviceWorker: navigator.serviceWorker?.controller?.scriptURL ?? 'none',
            ...(probeResult ? { probeResult } : {}),
        });
    }, [probeResult]);

    const loadLatestBatch = useCallback(async (options: { showLoading?: boolean } = {}) => {
        const showLoading = options.showLoading !== false;
        if (showLoading) setLoading(true);
        try {
            const [latest] = await listCoverImportBatches();
            if (!latest) {
                setBatchState(null);
                setJobDiagnostics(emptyJobDiagnostics);
                return;
            }
            const state = await getCoverImportBatchState(latest.batch_id);
            setBatchState(state ?? null);
            await refreshJobDiagnostics(state ?? null);
        } catch (loadError) {
            setError(loadError instanceof Error ? loadError.message : 'Failed to load bulk import state');
        } finally {
            if (showLoading) setLoading(false);
        }
    }, [refreshJobDiagnostics]);

    useEffect(() => {
        folderInputRef.current?.setAttribute('webkitdirectory', '');
        folderInputRef.current?.setAttribute('directory', '');
        singlesFolderInputRef.current?.setAttribute('webkitdirectory', '');
        singlesFolderInputRef.current?.setAttribute('directory', '');
        void loadLatestBatch();
    }, [loadLatestBatch]);

    const itemById = useMemo(() => {
        return new Map(batchState?.items.map((item) => [item.item_id, item]) ?? []);
    }, [batchState]);

    const itemsByGroup = useMemo(() => {
        return groupItems(batchState?.items ?? []);
    }, [batchState]);

    const visiblePairs = useMemo(() => {
        return (batchState?.pairs ?? []).slice(0, 120);
    }, [batchState]);

    const isSinglesBatch = batchState?.batch.import_mode === 'singles';

    const reviewPairs = useMemo(() => {
        return (batchState?.pairs ?? []).filter((pair) => pair.status === 'needs_review');
    }, [batchState]);

    const queueablePairs = useMemo(() => {
        return (batchState?.pairs ?? []).filter((pair) => pair.status === 'ready' && !pair.premium_job_id);
    }, [batchState]);

    const queueableSingles = useMemo(() => {
        return (batchState?.pairs ?? []).filter((pair) =>
            pair.status === 'single_ready' && !pair.premium_job_id,
        );
    }, [batchState]);

    const queuedOrGradingPairs = useMemo(() => {
        return (batchState?.pairs ?? []).filter((pair) =>
            pair.status === 'queued' || pair.status === 'grading' || pair.status === 'auditing',
        );
    }, [batchState]);

    const auditReadyPairs = useMemo(() => {
        return (batchState?.pairs ?? []).filter((pair) => pair.status === 'audit_ready');
    }, [batchState]);

    useEffect(() => {
        if (queuedOrGradingPairs.length === 0) return;
        premiumSyncWorker.start();
    }, [queuedOrGradingPairs.length]);

    useEffect(() => {
        const batchId = batchState?.batch.batch_id;
        if (!batchId) return undefined;

        const handleJobUpdate = (job: { cover_import_batch_id?: string }) => {
            if (job.cover_import_batch_id !== batchId) return;
            void loadLatestBatch({ showLoading: false });
        };

        premiumSyncWorker.subscribe('*', handleJobUpdate);
        return () => premiumSyncWorker.unsubscribe('*', handleJobUpdate);
    }, [batchState?.batch.batch_id, loadLatestBatch]);

    const handleImport = async (files: FileList | null, sourceType: CoverImportSourceType) => {
        if (!files || files.length === 0) return;
        const sortedFiles = Array.from(files).sort((a, b) => {
            const aPath = (a as File & { webkitRelativePath?: string }).webkitRelativePath || a.name;
            const bPath = (b as File & { webkitRelativePath?: string }).webkitRelativePath || b.name;
            return aPath.localeCompare(bPath);
        });
        const cap = importCap === 'all' ? 'all' : importCap;

        setLoading(true);
        setError(null);
        try {
            const importFiles = sortedFiles.map(fileToCoverImportInput);
            const filtered = skipPreviouslyImported && sourceType === 'folder'
                ? filterPreviouslyImportedCoverFiles(importFiles, await loadPreviouslyImportedCoverReferences())
                : { files: importFiles, skippedCount: 0, skippedPaths: [] };
            if (filtered.files.length === 0) {
                throw new Error(`All ${importFiles.length} selected file${importFiles.length === 1 ? '' : 's'} were already imported.`);
            }
            const plan = prepareCoverImportSelection({
                sourceType,
                files: filtered.files,
                cap,
            });
            const screenedFiles = await screenCoverImportFiles(plan.files);
            const state = await createCoverImportBatch({
                sourceType,
                files: screenedFiles,
                rlGroupSize: 100,
            });
            setBatchState(state);
            if (filtered.skippedCount > 0) {
                toast.info(`Skipped ${filtered.skippedCount} already imported file${filtered.skippedCount === 1 ? '' : 's'}`);
            }
            plan.warnings.forEach((warning) => toast.info(warning));
            toast.success(
                `${state.batch.imported_count} images, ${state.batch.paired_count} ready pairs, `
                + `${state.batch.quality_block_count ?? 0} re-shoots`,
            );
        } catch (importError) {
            const message = importError instanceof CoverImportSelectionError
                ? `${importError.message} No batch was created. (${importError.summary.readyPairs} ready pairs, ${importError.summary.reviewGroups} review groups, ${importError.summary.selectedFiles} usable images.)`
                : importError instanceof Error ? importError.message : 'Bulk import failed';
            setError(message);
            toast.error(message);
        } finally {
            setLoading(false);
            if (fileInputRef.current) fileInputRef.current.value = '';
            if (folderInputRef.current) folderInputRef.current.value = '';
        }
    };

    const handleImportSingles = async (files: FileList | null) => {
        if (!files || files.length === 0) return;
        const sortedFiles = Array.from(files).sort((a, b) => {
            const aPath = (a as File & { webkitRelativePath?: string }).webkitRelativePath || a.name;
            const bPath = (b as File & { webkitRelativePath?: string }).webkitRelativePath || b.name;
            return aPath.localeCompare(bPath);
        });
        const cap = importCap === 'all' ? 'all' : importCap;

        setLoading(true);
        setError(null);
        try {
            const importFiles = sortedFiles.map(fileToCoverImportInput);
            const filtered = skipPreviouslyImported
                ? filterPreviouslyImportedCoverFiles(importFiles, await loadPreviouslyImportedCoverReferences())
                : { files: importFiles, skippedCount: 0, skippedPaths: [] };
            if (filtered.files.length === 0) {
                throw new Error(`All ${importFiles.length} selected single${importFiles.length === 1 ? '' : 's'} were already imported.`);
            }
            const plan = prepareCoverImportSelection({
                sourceType: 'folder',
                importMode: 'singles',
                files: filtered.files,
                cap,
            });
            const screenedFiles = await screenCoverImportFiles(plan.files);
            const state = await createCoverImportBatch({
                sourceType: 'folder',
                importMode: 'singles',
                files: screenedFiles,
                rlGroupSize: importCap === 'all' ? plan.files.length : importCap,
            });
            setBatchState(state);
            if (filtered.skippedCount > 0) {
                toast.info(`Skipped ${filtered.skippedCount} already imported single${filtered.skippedCount === 1 ? '' : 's'}`);
            }
            plan.warnings.forEach((warning) => toast.info(warning));
            toast.success(
                `${state.batch.single_count ?? 0} single covers ready for audit, `
                + `${state.batch.quality_block_count ?? 0} re-shoots`,
            );
        } catch (importError) {
            const message = importError instanceof CoverImportSelectionError
                ? `${importError.message} No batch was created. (${importError.summary.readySingles} ready singles, ${importError.summary.selectedFiles} usable images.)`
                : importError instanceof Error ? importError.message : 'Single import failed';
            setError(message);
            toast.error(message);
        } finally {
            setLoading(false);
            if (singlesFolderInputRef.current) singlesFolderInputRef.current.value = '';
        }
    };

    const handleClear = async () => {
        if (!batchState) return;
        const confirmed = window.confirm('Clear the current bulk import batch and local cover image cache?');
        if (!confirmed) return;

        setLoading(true);
        try {
            await clearCoverBlobs(batchState.batch.batch_id);
            await deleteCoverImportBatchState(batchState.batch.batch_id, { preserveItemsForSkipHistory: true });
            setBatchState(null);
            toast.success('Bulk import cleared');
        } catch (clearError) {
            toast.error(clearError instanceof Error ? clearError.message : 'Clear failed');
        } finally {
            setLoading(false);
        }
    };

    const handleQueueReadyPairs = async () => {
        if (!batchState || queueablePairs.length === 0) return;

        setLoading(true);
        setError(null);
        try {
            const result = await queueReadyCoverImportPairsForGrading(batchState);
            setBatchState(result.state);
            await refreshJobDiagnostics(result.state);
            if (result.queuedCount > 0) {
                premiumSyncWorker.start();
            }
            if (result.failedCount > 0) {
                toast.warning(`${result.failedCount} pair${result.failedCount === 1 ? '' : 's'} could not be queued`);
            }
            toast.success(`${result.queuedCount} grading job${result.queuedCount === 1 ? '' : 's'} queued`);
        } catch (queueError) {
            const message = queueError instanceof Error ? queueError.message : 'Failed to queue grading jobs';
            setError(message);
            toast.error(message);
        } finally {
            setLoading(false);
        }
    };

    const handleQueueReadySingles = async () => {
        if (!batchState || queueableSingles.length === 0) return;

        setLoading(true);
        setError(null);
        try {
            const result = await queueReadyCoverImportSinglesForAudit(batchState);
            setBatchState(result.state);
            await refreshJobDiagnostics(result.state);
            if (result.queuedCount > 0) {
                premiumSyncWorker.start();
            }
            if (result.failedCount > 0) {
                toast.warning(`${result.failedCount} single${result.failedCount === 1 ? '' : 's'} could not be queued`);
            }
            toast.success(`${result.queuedCount} single-cover audit job${result.queuedCount === 1 ? '' : 's'} queued`);
        } catch (queueError) {
            const message = queueError instanceof Error ? queueError.message : 'Failed to queue single-cover audit jobs';
            setError(message);
            toast.error(message);
        } finally {
            setLoading(false);
        }
    };

    const handleRetryQueuedSync = async () => {
        if (!batchState) return;
        const jobIds = batchState.pairs
            .filter((pair) =>
                pair.premium_job_id &&
                (pair.status === 'queued' || pair.status === 'grading' || pair.status === 'auditing'),
            )
            .map((pair) => pair.premium_job_id!)
            .slice(0, 10);
        if (jobIds.length === 0) return;

        setLoading(true);
        setError(null);
        try {
            premiumSyncWorker.start();
            for (const jobId of jobIds) {
                await premiumSyncWorker.triggerSync(jobId);
            }
            const refreshed = await getCoverImportBatchState(batchState.batch.batch_id);
            setBatchState(refreshed ?? batchState);
            await refreshJobDiagnostics(refreshed ?? batchState);
            toast.success(`Sync retry triggered for ${jobIds.length} job${jobIds.length === 1 ? '' : 's'}`);
        } catch (retryError) {
            const message = retryError instanceof Error ? retryError.message : 'Failed to retry sync';
            setError(message);
            toast.error(message);
        } finally {
            setLoading(false);
        }
    };

    const handleDismissStaleJobs = async () => {
        if (!batchState) return;
        const confirmed = window.confirm(
            `Mark ${jobDiagnostics.staleDismissableCount} stale sync job${jobDiagnostics.staleDismissableCount === 1 ? '' : 's'} outside this batch as SYNC_STALE?`,
        );
        if (!confirmed) return;

        setLoading(true);
        setError(null);
        try {
            const activeJobIds = batchState.pairs
                .map((pair) => pair.premium_job_id)
                .filter((jobId): jobId is string => Boolean(jobId));
            const staleCount = await markStaleCoverImportJobsNotInActiveBatch(
                batchState.batch.batch_id,
                activeJobIds,
                'Dismissed as stale from Bulk Import diagnostics.',
            );
            await refreshJobDiagnostics(batchState);
            toast.success(`Marked ${staleCount} stale sync job${staleCount === 1 ? '' : 's'}`);
        } catch (dismissError) {
            const message = dismissError instanceof Error ? dismissError.message : 'Failed to dismiss stale jobs';
            setError(message);
            toast.error(message);
        } finally {
            setLoading(false);
        }
    };

    const handleProbePresign = async () => {
        const firstJobId = batchState?.pairs.find((pair) => pair.premium_job_id)?.premium_job_id;
        if (!firstJobId) return;

        setLoading(true);
        setError(null);
        try {
            const job = await getPremiumJob(firstJobId);
            if (!job) {
                throw new Error(`Local job not found: ${firstJobId}`);
            }
            const devUserId = localStorage.getItem('dev_user_id') || 'anonymous';
            const url = `${API_BASE_URL}/premium/uploads/presign`;
            const response = await fetch(url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-User-Id': devUserId,
                },
                body: JSON.stringify({
                    job_id: job.job_id,
                    comic_title: job.comic_title,
                    issue_number: job.issue_number,
                    slots: Object.keys(job.slots),
                }),
            });
            const body = await response.text();
            const nextProbe = `${response.status} ${response.statusText} ${url}\n${body.slice(0, 400)}`;
            setProbeResult(nextProbe);
            await refreshJobDiagnostics(batchState);
            if (!response.ok) {
                toast.error(`Presign probe failed: ${response.status}`);
            } else {
                toast.success('Presign probe reached backend');
            }
        } catch (probeError) {
            const message = probeError instanceof Error ? probeError.message : 'Presign probe failed';
            setProbeResult(message);
            setError(message);
            toast.error(message);
        } finally {
            setLoading(false);
        }
    };

    return (
        <div className="cg-routes-bulkimportpage-1" >
            <div className="cg-routes-bulkimportpage-2" >
                <h2 className="cg-routes-bulkimportpage-3" >Bulk Cover Import</h2>
                <div className="cg-routes-bulkimportpage-4" >
                    <button onClick={() => void loadLatestBatch()} disabled={loading} style={buttonStyle(!loading)}>
                        Refresh
                    </button>
                    <button onClick={handleClear} disabled={loading || !batchState} style={buttonStyle(!loading && !!batchState)}>
                        Clear Batch
                    </button>
                    <button
                        onClick={handleQueueReadyPairs}
                        disabled={loading || queueablePairs.length === 0}
                        style={buttonStyle(
                            !loading && queueablePairs.length > 0,
                            queueablePairs.length > 0 ? 'success' : 'default',
                        )}
                    >
                        {queueablePairs.length > 0 ? `Queue Ready (${queueablePairs.length})` : 'Queue Ready'}
                    </button>
                    <button
                        onClick={handleQueueReadySingles}
                        disabled={loading || queueableSingles.length === 0}
                        style={buttonStyle(
                            !loading && queueableSingles.length > 0,
                            queueableSingles.length > 0 ? 'success' : 'default',
                        )}
                    >
                        {queueableSingles.length > 0 ? `Audit Singles (${queueableSingles.length})` : 'Audit Singles'}
                    </button>
                    <button
                        onClick={handleRetryQueuedSync}
                        disabled={loading || queuedOrGradingPairs.length === 0}
                        style={buttonStyle(!loading && queuedOrGradingPairs.length > 0)}
                    >
                        Retry Sync
                    </button>
                    <button
                        onClick={handleDismissStaleJobs}
                        disabled={loading || jobDiagnostics.staleDismissableCount === 0}
                        style={buttonStyle(!loading && jobDiagnostics.staleDismissableCount > 0)}
                    >
                        {jobDiagnostics.staleDismissableCount > 0
                            ? `Dismiss Stale (${jobDiagnostics.staleDismissableCount})`
                            : 'Dismiss Stale'}
                    </button>
                    <button
                        onClick={handleProbePresign}
                        disabled={loading || queuedOrGradingPairs.length === 0}
                        style={buttonStyle(!loading && queuedOrGradingPairs.length > 0)}
                    >
                        Probe Presign
                    </button>
                </div>
            </div>

            <div style={panelStyle}>
                <input
                    ref={fileInputRef}
                    type="file"
                    accept="image/*"
                    multiple
                    className="cg-routes-bulkimportpage-5"
                    onChange={(event) => void handleImport(event.target.files, 'files')}
                />
                <input
                    ref={folderInputRef}
                    type="file"
                    multiple
                    className="cg-routes-bulkimportpage-6"
                    onChange={(event) => void handleImport(event.target.files, 'folder')}
                />
                <input
                    ref={singlesFolderInputRef}
                    type="file"
                    multiple
                    className="cg-routes-bulkimportpage-7"
                    onChange={(event) => void handleImportSingles(event.target.files)}
                />

                <div className="cg-routes-bulkimportpage-8" >
                    <div>
                        <div className="cg-routes-bulkimportpage-9" >Import Size</div>
                        <div className="cg-routes-bulkimportpage-10" >
                            {[10, 25, 50, 100, 500, 'all'].map((cap) => (
                                <button
                                    key={cap}
                                    onClick={() => setImportCap(cap as ImportCap)}
                                    disabled={loading}
                                    style={segmentedButtonStyle(importCap === cap)}
                                >
                                    {cap === 'all' ? 'All' : cap}
                                </button>
                            ))}
                        </div>
                    </div>
                    <div className="cg-routes-bulkimportpage-11" >
                        <label className="cg-routes-bulkimportpage-12" >
                            <input
                                type="checkbox"
                                checked={skipPreviouslyImported}
                                disabled={loading}
                                onChange={(event) => setSkipPreviouslyImported(event.target.checked)}
                            />
                            Skip imported
                        </label>
                        <div className="cg-routes-bulkimportpage-13" >
                            <button onClick={() => fileInputRef.current?.click()} disabled={loading} style={buttonStyle(!loading)}>
                                Import Files
                            </button>
                            <button onClick={() => folderInputRef.current?.click()} disabled={loading} style={buttonStyle(!loading)}>
                                Import Folder
                            </button>
                            <button onClick={() => singlesFolderInputRef.current?.click()} disabled={loading} style={buttonStyle(!loading)}>
                                Import Singles
                            </button>
                        </div>
                    </div>
                </div>
            </div>

            {error && (
                <div className="cg-routes-bulkimportpage-14" >
                    {error}
                </div>
            )}

            <div className="cg-routes-bulkimportpage-15" >
                <Metric label="Images" value={`${batchState?.batch.imported_count ?? 0}`} />
                <Metric label={isSinglesBatch ? 'Ready Singles' : 'Ready Pairs'} value={`${isSinglesBatch ? queueableSingles.length : queueablePairs.length}`} />
                <Metric label={isSinglesBatch ? 'Prepared Singles' : 'Review Pairs'} value={`${isSinglesBatch ? auditReadyPairs.length : batchState?.batch.needs_review_count ?? 0}`} />
                <Metric label="Queued Jobs" value={`${queuedOrGradingPairs.length}`} />
                <Metric label="Audit Ready" value={`${auditReadyPairs.length}`} />
                <Metric label="Storage" value={batchState ? formatBytes(batchState.batch.storage_bytes) : '0 B'} />
                <Metric label="Status" value={batchState?.batch.status ?? '-'} />
            </div>

            {jobDiagnostics.trackedCount > 0 && (
                <div className="cg-routes-bulkimportpage-16" style={{ ...panelStyle }}>
                    <div className="cg-routes-bulkimportpage-17" >Sync Diagnostics</div>
                    <div className="cg-routes-bulkimportpage-18" >
                        {jobDiagnostics.trackedCount} local job{jobDiagnostics.trackedCount === 1 ? '' : 's'} tracked
                        {jobDiagnostics.missingCount > 0 ? `, ${jobDiagnostics.missingCount} missing job record${jobDiagnostics.missingCount === 1 ? '' : 's'}` : ''}
                        {jobDiagnostics.staleDismissableCount > 0 ? `, ${jobDiagnostics.staleDismissableCount} stale outside active batch` : ''}
                        {' · '}
                        {Object.entries(jobDiagnostics.statusCounts).map(([status, count]) => `${status}: ${count}`).join(' · ') || 'no statuses'}
                    </div>
                    <div className="cg-routes-bulkimportpage-19" >
                        API: {jobDiagnostics.apiBaseUrl} · Page: {jobDiagnostics.pageUrl || '-'} · Online: {String(jobDiagnostics.online)} · SW: {jobDiagnostics.serviceWorker}
                    </div>
                    {jobDiagnostics.errorSamples.length > 0 && (
                        <div className="cg-routes-bulkimportpage-20" >
                            {jobDiagnostics.errorSamples.join('\n')}
                        </div>
                    )}
                    {jobDiagnostics.probeResult && (
                        <div className="cg-routes-bulkimportpage-21" >
                            {jobDiagnostics.probeResult}
                        </div>
                    )}
                </div>
            )}

            {batchState && (
                <>
                    <section className="cg-routes-bulkimportpage-22" >
                        <div className="cg-routes-bulkimportpage-23" >
                            <h3 className="cg-routes-bulkimportpage-24" >
                                {isSinglesBatch ? 'Singles' : 'Pairs'}
                            </h3>
                            <span className="cg-routes-bulkimportpage-25" >
                                {visiblePairs.length} of {batchState.pairs.length}
                            </span>
                        </div>
                        <PairTable
                            pairs={visiblePairs}
                            itemById={itemById}
                            itemsByGroup={itemsByGroup}
                            mode={isSinglesBatch ? 'singles' : 'pairs'}
                        />
                    </section>

                    {reviewPairs.length > 0 && (
                        <section className="cg-routes-bulkimportpage-26" >
                            <h3 className="cg-routes-bulkimportpage-27" >Needs Review</h3>
                            <PairTable
                                pairs={reviewPairs.slice(0, 80)}
                                itemById={itemById}
                                itemsByGroup={itemsByGroup}
                                mode="pairs"
                            />
                        </section>
                    )}
                </>
            )}
        </div>
    );
}

function PairTable({
    pairs,
    itemById,
    itemsByGroup,
    mode,
}: {
    pairs: CoverImportPairRecord[];
    itemById: Map<string, CoverImportItemRecord>;
    itemsByGroup: Map<string, CoverImportItemRecord[]>;
    mode: 'pairs' | 'singles';
}) {
    if (pairs.length === 0) {
        return <div className="cg-routes-bulkimportpage-28" >{mode === 'singles' ? 'No singles' : 'No pairs'}</div>;
    }

    const isSingles = mode === 'singles';

    return (
        <div className="cg-routes-bulkimportpage-29" >
            <table className="cg-routes-bulkimportpage-30" >
                <thead className="cg-routes-bulkimportpage-31" >
                    <tr>
                        <HeaderCell width={isSingles ? '34%' : '20%'}>Group</HeaderCell>
                        <HeaderCell width="10%">Status</HeaderCell>
                        <HeaderCell width={isSingles ? '34%' : '24%'}>{isSingles ? 'Single' : 'Front'}</HeaderCell>
                        {!isSingles && <HeaderCell width="24%">Back</HeaderCell>}
                        <HeaderCell width={isSingles ? '10%' : '10%'}>{isSingles ? 'Side' : 'Unknown'}</HeaderCell>
                        <HeaderCell width="12%">{isSingles ? 'Audit' : 'Job'}</HeaderCell>
                    </tr>
                </thead>
                <tbody>
                    {pairs.map((pair) => {
                        const group = itemsByGroup.get(pair.pair_group_key) ?? [];
                        const front = pair.front_item_id ? itemById.get(pair.front_item_id) : undefined;
                        const back = pair.back_item_id ? itemById.get(pair.back_item_id) : undefined;
                        const single = pair.single_item_id ? itemById.get(pair.single_item_id) : front ?? back ?? group[0];
                        return (
                            <tr key={pair.pair_id} className="cg-routes-bulkimportpage-32" >
                                <BodyCell strong>{pair.pair_group_key}</BodyCell>
                                <BodyCell>
                                    <span className="cg-routes-bulkimportpage-33" style={{ color: statusColor(pair.status) }}>
                                        {pair.status}
                                    </span>
                                </BodyCell>
                                <BodyCell>{isSingles ? fileLabel(single) : front ? fileLabel(front) : displayNames(group, 'front')}</BodyCell>
                                {!isSingles && <BodyCell>{back ? fileLabel(back) : displayNames(group, 'back')}</BodyCell>}
                                <BodyCell>{isSingles ? single?.side ?? '-' : displayNames(group, 'unknown')}</BodyCell>
                                <BodyCell>
                                    {isSingles ? (
                                        pair.audit_session_ids.length > 0 ? (
                                            <a
                                                href="/audit"
                                                className="cg-routes-bulkimportpage-34"
                                            >
                                                audit
                                            </a>
                                        ) : pair.premium_job_id ? (
                                            <a
                                                href={`/premium/job/${pair.premium_job_id}`}
                                                className="cg-routes-bulkimportpage-35"
                                            >
                                                {pair.premium_job_id.slice(0, 8)}
                                            </a>
                                        ) : '-'
                                    ) : pair.premium_job_id ? (
                                        <a
                                            href={`/premium/job/${pair.premium_job_id}`}
                                            className="cg-routes-bulkimportpage-36"
                                        >
                                            {pair.premium_job_id.slice(0, 8)}
                                        </a>
                                    ) : '-'}
                                </BodyCell>
                            </tr>
                        );
                    })}
                </tbody>
            </table>
        </div>
    );
}

function Metric({ label, value }: { label: string; value: string }) {
    return (
        <div className="cg-routes-bulkimportpage-37" >
            <div className="cg-routes-bulkimportpage-38" >{label}</div>
            <div className="cg-routes-bulkimportpage-39" >{value}</div>
        </div>
    );
}

function HeaderCell({ children, width }: { children: string; width: string }) {
    return (
        <th className="cg-routes-bulkimportpage-40" style={{ width }}>
            {children}
        </th>
    );
}

function BodyCell({ children, strong = false }: { children: string | ReactNode; strong?: boolean }) {
    return (
        <td
            className="cg-routes-bulkimportpage-41" style={{ color: strong ? 'var(--color-text)' : 'var(--color-text-secondary)' }}
        >
            {children}
        </td>
    );
}

const panelStyle: CSSProperties = {
    border: '1px solid var(--color-border)',
    borderRadius: '8px',
    padding: '1rem',
    backgroundColor: 'var(--color-surface)',
};

function buttonStyle(enabled: boolean, variant: 'default' | 'success' = 'default'): CSSProperties {
    const isSuccess = enabled && variant === 'success';
    return {
        padding: '0.55rem 0.8rem',
        borderRadius: '4px',
        border: isSuccess ? '1px solid var(--color-success)' : '1px solid var(--color-border-dark)',
        backgroundColor: isSuccess ? 'var(--color-success)' : enabled ? 'var(--color-surface-2)' : 'var(--color-surface)',
        color: isSuccess ? 'var(--color-success)' : 'var(--color-text)',
        cursor: enabled ? 'pointer' : 'not-allowed',
        opacity: enabled ? 1 : 0.5,
        minWidth: '108px',
        fontWeight: isSuccess ? 700 : 500,
    };
}

function segmentedButtonStyle(active: boolean): CSSProperties {
    return {
        padding: '0.45rem 0.75rem',
        borderRadius: '4px',
        border: active ? '1px solid var(--accent-teal)' : '1px solid var(--color-border-dark)',
        backgroundColor: active ? 'var(--accent-teal)' : 'var(--color-surface-2)',
        color: active ? 'var(--accent-teal-on)' : 'var(--color-text-secondary)',
        cursor: 'pointer',
        minWidth: '64px',
        fontWeight: active ? 700 : 500,
    };
}
