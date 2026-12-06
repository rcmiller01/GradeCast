import {
    useCallback,
    useEffect,
    useMemo,
    useRef,
    useState,
    type CSSProperties,
    type ChangeEvent,
} from 'react';
import { toast } from 'sonner';
import { API_BASE_URL, nodeApi } from '../../api/nodeApi';
import { useAuth } from '../../contexts/AuthContext';
import {
    getAuditSyncQueueEntries,
    getAuditSyncSummary,
} from '../../db/auditDB';
import { getStorageCounts, getStorageUsage } from '../../db/db';
import {
    processAuditSyncQueue,
    resetSyncingAuditEvents,
} from '../../services/auditSyncService';
import {
    getCaptureReviewDiagnostics,
    type CaptureReviewDiagnosticRecord,
} from '../../services/captureQueueService';
import {
    buildRecoveryBundle,
    restoreRecoveryBundle,
} from '../../services/recoveryBundleService';
import type { AuditSyncQueueEntry, AuditSyncSummary } from '../../types/audit';
import type { ReadinessResponse, SupportSnapshotResponse } from '../../types/nodeTypes';
import { downloadTextFile } from '../../utils/download';

type StorageUsage = Awaited<ReturnType<typeof getStorageUsage>>;
type StorageCounts = Awaited<ReturnType<typeof getStorageCounts>>;

function formatBytes(bytes: number): string {
    if (bytes === 0) return '0 B';
    const units = ['B', 'KB', 'MB', 'GB'];
    const index = Math.min(
        Math.floor(Math.log(bytes) / Math.log(1024)),
        units.length - 1,
    );
    return `${Math.round((bytes / 1024 ** index) * 100) / 100} ${units[index]}`;
}

function statusColor(status: string): string {
    if (status === 'ok' || status === 'synced') return 'var(--color-success)';
    if (status === 'degraded' || status === 'queued' || status === 'syncing') return 'var(--accent-yellow)';
    return 'var(--color-danger)';
}

function compactDate(value?: string): string {
    if (!value) return '-';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return value;
    return date.toLocaleString();
}

export function RecoverySupportPanel() {
    const { user } = useAuth();
    const [readiness, setReadiness] = useState<ReadinessResponse | null>(null);
    const [readinessError, setReadinessError] = useState<string | null>(null);
    const [supportSnapshot, setSupportSnapshot] = useState<SupportSnapshotResponse | null>(null);
    const [supportError, setSupportError] = useState<string | null>(null);
    const [syncSummary, setSyncSummary] = useState<AuditSyncSummary | null>(null);
    const [queueEntries, setQueueEntries] = useState<AuditSyncQueueEntry[]>([]);
    const [usage, setUsage] = useState<StorageUsage | null>(null);
    const [counts, setCounts] = useState<StorageCounts | null>(null);
    const [reviewDiagnostics, setReviewDiagnostics] = useState<CaptureReviewDiagnosticRecord[]>([]);
    const [loading, setLoading] = useState(false);
    const importInputRef = useRef<HTMLInputElement | null>(null);

    const loadSupportState = useCallback(async () => {
        setLoading(true);
        try {
            const [summary, entries, usageData, countsData, diagnostics] = await Promise.all([
                getAuditSyncSummary(),
                getAuditSyncQueueEntries(),
                getStorageUsage(),
                getStorageCounts(),
                user ? getCaptureReviewDiagnostics(user.userId) : Promise.resolve([]),
            ]);

            setSyncSummary(summary);
            setQueueEntries(entries);
            setUsage(usageData);
            setCounts(countsData);
            setReviewDiagnostics(diagnostics);

            try {
                const [readinessData, supportData] = await Promise.all([
                    nodeApi.getReadiness(),
                    nodeApi.getSupportSnapshot(),
                ]);
                setReadiness(readinessData);
                setSupportSnapshot(supportData);
                setReadinessError(null);
                setSupportError(null);
            } catch (error) {
                setReadiness(null);
                setSupportSnapshot(null);
                const message = error instanceof Error ? error.message : String(error);
                setReadinessError(message);
                setSupportError(message);
            }
        } finally {
            setLoading(false);
        }
    }, [user]);

    useEffect(() => {
        void loadSupportState();
    }, [loadSupportState]);

    const visibleQueueEntries = useMemo(
        () =>
            [...queueEntries]
                .sort((a, b) => b.created_at.localeCompare(a.created_at))
                .slice(0, 8),
        [queueEntries],
    );

    const handleRetryNow = async () => {
        setLoading(true);
        try {
            const summary = await processAuditSyncQueue({ force: true });
            toast.success(`Sync queue: ${summary.queued} queued, ${summary.failed} failed`);
            await loadSupportState();
        } catch (error) {
            toast.error(error instanceof Error ? error.message : 'Sync retry failed');
        } finally {
            setLoading(false);
        }
    };

    const handleResetSyncing = async () => {
        setLoading(true);
        try {
            await resetSyncingAuditEvents();
            toast.success('Syncing events returned to queued');
            await loadSupportState();
        } catch (error) {
            toast.error(error instanceof Error ? error.message : 'Reset failed');
        } finally {
            setLoading(false);
        }
    };

    const handleExportBundle = async () => {
        setLoading(true);
        try {
            const bundle = await buildRecoveryBundle({
                apiBaseUrl: API_BASE_URL,
                readiness,
                owner: user?.userId,
            });
            downloadTextFile(
                `gradecast-recovery-${Date.now()}.json`,
                JSON.stringify(bundle, null, 2),
                'application/json',
            );
            toast.success('Recovery bundle exported');
        } catch (error) {
            toast.error(error instanceof Error ? error.message : 'Export failed');
        } finally {
            setLoading(false);
        }
    };

    const handleImportBundleClick = () => {
        if (importInputRef.current) {
            importInputRef.current.value = '';
            importInputRef.current.click();
        }
    };

    const handleImportBundle = async (event: ChangeEvent<HTMLInputElement>) => {
        const file = event.target.files?.[0];
        if (!file) return;

        const confirmed = window.confirm(
            'Importing a recovery bundle will replace the local audit workspace and audit sync queue. Continue?',
        );
        if (!confirmed) return;

        setLoading(true);
        try {
            const payload = JSON.parse(await file.text()) as unknown;
            const result = await restoreRecoveryBundle(payload);
            toast.success(
                `Restored ${result.restored_cases} audit cases and ${result.restored_queue_entries} queue entries`,
            );
            await loadSupportState();
        } catch (error) {
            toast.error(error instanceof Error ? error.message : 'Import failed');
        } finally {
            setLoading(false);
        }
    };

    return (
        <div
            className="cg-components-settings-recoverysupportpanel-1"
        >
            <div
                className="cg-components-settings-recoverysupportpanel-2"
            >
                <h3 className="cg-components-settings-recoverysupportpanel-3" >
                    Recovery & Support
                </h3>
                <input
                    ref={importInputRef}
                    type="file"
                    accept="application/json,.json"
                    onChange={handleImportBundle}
                    className="cg-components-settings-recoverysupportpanel-4"
                />
                <button
                    onClick={loadSupportState}
                    disabled={loading}
                    className="cg-components-settings-recoverysupportpanel-5" style={{ cursor: loading ? 'not-allowed' : 'pointer' }}
                >
                    Refresh
                </button>
            </div>

            <div
                className="cg-components-settings-recoverysupportpanel-6"
            >
                <Metric label="Backend" value={readiness?.status ?? (readinessError ? 'offline' : '-')} />
                <Metric label="Audit Queue" value={`${syncSummary?.total ?? 0} items`} />
                <Metric label="Failed Sync" value={`${syncSummary?.failed ?? 0}`} />
                <Metric label="Failed Jobs" value={`${supportSnapshot?.failed_jobs.length ?? 0}`} />
                <Metric label="Review Save Failures" value={`${reviewDiagnostics.reduce((sum, item) => sum + item.diagnostics.failure_count, 0)}`} />
                <Metric label="Local Storage" value={usage ? formatBytes(usage.total) : '-'} />
            </div>

            <section className="cg-components-settings-recoverysupportpanel-7" >
                <div className="cg-components-settings-recoverysupportpanel-8" >Service Readiness</div>
                {readinessError ? (
                    <div className="cg-components-settings-recoverysupportpanel-9" >{readinessError}</div>
                ) : (
                    <div className="cg-components-settings-recoverysupportpanel-10" >
                        {(readiness?.checks ?? []).map((check) => (
                            <div
                                key={check.name}
                                className="cg-components-settings-recoverysupportpanel-11"
                            >
                                <span>{check.name}</span>
                                <span className="cg-components-settings-recoverysupportpanel-12" style={{ color: statusColor(check.status) }}>
                                    {check.status}
                                </span>
                                <span className="cg-components-settings-recoverysupportpanel-13" >{check.detail}</span>
                            </div>
                        ))}
                    </div>
                )}
            </section>

            <section className="cg-components-settings-recoverysupportpanel-14" >
                <div className="cg-components-settings-recoverysupportpanel-15" >Backend Job Failures</div>
                {supportError ? (
                    <div className="cg-components-settings-recoverysupportpanel-16" >{supportError}</div>
                ) : supportSnapshot?.failed_jobs.length ? (
                    <div className="cg-components-settings-recoverysupportpanel-17" >
                        {supportSnapshot.failed_jobs.map((job) => (
                            <div
                                key={job.job_id}
                                className="cg-components-settings-recoverysupportpanel-18"
                            >
                                <div className="cg-components-settings-recoverysupportpanel-19" >
                                    <span className="cg-components-settings-recoverysupportpanel-20" >
                                        {job.comic_title || 'Untitled'} {job.issue_number ? `#${job.issue_number}` : ''}
                                    </span>
                                    <span className="cg-components-settings-recoverysupportpanel-21" >{job.status_final}</span>
                                </div>
                                <div className="cg-components-settings-recoverysupportpanel-22" >
                                    {job.job_id} · {job.stage_final || 'unknown stage'} · {job.progress_final}%
                                </div>
                                {job.error && (
                                    <div className="cg-components-settings-recoverysupportpanel-23" >
                                        {job.error}
                                    </div>
                                )}
                            </div>
                        ))}
                    </div>
                ) : (
                    <div className="cg-components-settings-recoverysupportpanel-24" >No failed backend jobs</div>
                )}
            </section>

            <section className="cg-components-settings-recoverysupportpanel-25" >
                <div className="cg-components-settings-recoverysupportpanel-26" >Audit Sync Queue</div>
                <div className="cg-components-settings-recoverysupportpanel-27" >
                    <button
                        onClick={handleRetryNow}
                        disabled={loading || queueEntries.length === 0}
                        style={actionButtonStyle(queueEntries.length > 0 && !loading)}
                    >
                        Retry Now
                    </button>
                    <button
                        onClick={handleResetSyncing}
                        disabled={loading || (syncSummary?.syncing ?? 0) === 0}
                        style={actionButtonStyle((syncSummary?.syncing ?? 0) > 0 && !loading)}
                    >
                        Reset Syncing
                    </button>
                    <button
                        onClick={handleExportBundle}
                        disabled={loading}
                        style={actionButtonStyle(!loading)}
                    >
                        Export Recovery Bundle
                    </button>
                    <button
                        onClick={handleImportBundleClick}
                        disabled={loading}
                        style={actionButtonStyle(!loading)}
                    >
                        Import Recovery Bundle
                    </button>
                </div>

                {visibleQueueEntries.length === 0 ? (
                    <div className="cg-components-settings-recoverysupportpanel-28" >No queued audit events</div>
                ) : (
                    <div className="cg-components-settings-recoverysupportpanel-29" >
                        {visibleQueueEntries.map((entry) => (
                            <div
                                key={entry.id}
                                className="cg-components-settings-recoverysupportpanel-30"
                            >
                                <div className="cg-components-settings-recoverysupportpanel-31" >
                                    <span className="cg-components-settings-recoverysupportpanel-32" >{entry.audit_session_id}</span>
                                    <span className="cg-components-settings-recoverysupportpanel-33" style={{ color: statusColor(entry.status) }}>
                                        {entry.status}
                                    </span>
                                </div>
                                <div className="cg-components-settings-recoverysupportpanel-34" >
                                    {compactDate(entry.created_at)} · retries {entry.retry_count}
                                    {entry.next_retry_at ? ` · next ${compactDate(entry.next_retry_at)}` : ''}
                                </div>
                                {entry.last_error && (
                                    <div className="cg-components-settings-recoverysupportpanel-35" >
                                        {entry.last_error}
                                    </div>
                                )}
                            </div>
                        ))}
                    </div>
                )}
            </section>

            <section className="cg-components-settings-recoverysupportpanel-25" >
                <div className="cg-components-settings-recoverysupportpanel-26" >Review Save Diagnostics</div>
                {reviewDiagnostics.length === 0 ? (
                    <div className="cg-components-settings-recoverysupportpanel-28" >No review save failures recorded in this browser</div>
                ) : (
                    <div className="cg-components-settings-recoverysupportpanel-29" >
                        {reviewDiagnostics.slice(0, 8).map((record) => {
                            const failure = record.diagnostics.recent_failures[record.diagnostics.recent_failures.length - 1];
                            if (!failure) return null;
                            return <div key={record.submission_id} className="cg-components-settings-recoverysupportpanel-30">
                                <div className="cg-components-settings-recoverysupportpanel-31">
                                    <span className="cg-components-settings-recoverysupportpanel-32">{record.submission_id}</span>
                                    <span className="cg-components-settings-recoverysupportpanel-33" style={{ color: statusColor(record.has_pending ? 'failed' : 'synced') }}>
                                        {record.has_pending ? 'pending' : 'recovered'}
                                    </span>
                                </div>
                                <div className="cg-components-settings-recoverysupportpanel-34">
                                    {compactDate(failure.occurred_at)} · {failure.category}
                                    {failure.http_status ? ` · HTTP ${failure.http_status}` : ''}
                                    {` · ${failure.duration_ms} ms · retry ${failure.retry_count}`}
                                    {` · browser ${failure.online ? 'online' : 'offline'}`}
                                    {failure.retry_after_seconds !== null ? ` · retry after ${failure.retry_after_seconds}s` : ''}
                                    {failure.edge_request_id ? ` · edge ${failure.edge_request_id}` : ''}
                                </div>
                            </div>;
                        })}
                    </div>
                )}
            </section>

            {usage && counts && (
                <section>
                    <div className="cg-components-settings-recoverysupportpanel-36" >Local Records</div>
                    <div className="cg-components-settings-recoverysupportpanel-37" >
                        <div>Audit events: {counts.auditEvents}</div>
                        <div>Audit proposals: {counts.auditProposals}</div>
                        <div>Audit sync queue: {counts.auditSyncQueue}</div>
                        <div>Premium jobs: {counts.premiumJobs}</div>
                        <div>
                            Cover import images: {counts.coverBlobRefs} files ·{' '}
                            {formatBytes(usage.coverBlobBytes)}
                        </div>
                        <div>
                            Cover import queue: {counts.coverImportBatches} batches ·{' '}
                            {counts.coverImportItems} items · {counts.coverImportPairs} pairs
                        </div>
                    </div>
                </section>
            )}
        </div>
    );
}

function Metric({ label, value }: { label: string; value: string }) {
    return (
        <div
            className="cg-components-settings-recoverysupportpanel-38"
        >
            <div className="cg-components-settings-recoverysupportpanel-39" >
                {label}
            </div>
            <div className="cg-components-settings-recoverysupportpanel-40" >{value}</div>
        </div>
    );
}

function actionButtonStyle(enabled: boolean): CSSProperties {
    return {
        padding: '0.5rem 0.75rem',
        borderRadius: '4px',
        border: '1px solid var(--color-border-dark)',
        backgroundColor: enabled ? 'var(--color-surface-2)' : 'var(--color-surface)',
        color: 'var(--color-text)',
        cursor: enabled ? 'pointer' : 'not-allowed',
        opacity: enabled ? 1 : 0.5,
    };
}
