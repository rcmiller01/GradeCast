import { ArrowLeft, RefreshCw } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';

import { getPremiumJob } from '../db/premiumJobDB';
import { OfflineBadge } from '../components/Premium/OfflineBadge';
import { PremiumResultsSurface } from '../components/Premium/PremiumResultsSurface';
import { Button, SectionHeading } from '../components/UI';
import { loadImageAsObjectURL } from '../services/captureBuffer';
import { loadCoverBlobAsObjectURL } from '../services/coverBlobStore';
import premiumSyncWorker from '../services/premiumSyncWorker';
import type {
    FinalPremiumResult,
    PremiumJobRecord,
    PremiumSlot,
} from '../types/premiumJob';
import '../components/Premium/PremiumResults.css';

export function JobDetailsPage() {
    const { job_id: jobId } = useParams<{ job_id: string }>();
    const navigate = useNavigate();
    const requestedFixture = import.meta.env.DEV
        ? new URLSearchParams(window.location.search).get('fixture')
        : null;
    const designQaFixture = requestedFixture === 'full'
        || requestedFixture === 'minimal'
        || requestedFixture === 'pressing'
        ? requestedFixture
        : null;
    const [job, setJob] = useState<PremiumJobRecord | null>(null);
    const [loading, setLoading] = useState(true);
    const [isOnline, setIsOnline] = useState(navigator.onLine);
    const [imageUrls, setImageUrls] = useState<Partial<Record<string, string>>>({});

    const loadJob = useCallback(async () => {
        if (!jobId) {
            setLoading(false);
            return;
        }
        let nextJob = await getPremiumJob(jobId);
        if (!nextJob && designQaFixture) {
            let fixtureResult: FinalPremiumResult;
            if (designQaFixture === 'minimal') {
                const fixture = await import('../test/fixtures/premium-read-model-minimal.json');
                fixtureResult = fixture.default as unknown as FinalPremiumResult;
            } else if (designQaFixture === 'pressing') {
                const fixture = await import('../test/fixtures/premium-read-model-pressing.json');
                fixtureResult = fixture.default as unknown as FinalPremiumResult;
            } else {
                const fixture = await import('../test/fixtures/premium-read-model-full.json');
                fixtureResult = fixture.default as unknown as FinalPremiumResult;
            }
            nextJob = {
                job_id: jobId,
                created_at: Date.now(),
                updated_at: Date.now(),
                comic_title: fixtureResult.metadata?.title || 'Design QA result',
                issue_number: fixtureResult.metadata?.issue_number || '',
                comic_key: `design-qa-${designQaFixture}`,
                slots: {},
                local_inference_status: 'complete',
                finalization_status: designQaFixture === 'minimal'
                    ? 'FINAL_RUNNING'
                    : 'FINAL_COMPLETE',
                finalization_attempts: 1,
                final_result: fixtureResult,
                pipeline_version: 'design-qa-fixture',
            };
        }
        setJob(nextJob ?? null);
        setLoading(false);
    }, [designQaFixture, jobId]);

    useEffect(() => {
        void loadJob();
    }, [loadJob]);

    useEffect(() => {
        if (!jobId) return;
        const handler = (updated: PremiumJobRecord) => {
            if (updated.job_id === jobId) setJob({ ...updated });
        };
        premiumSyncWorker.subscribe(jobId, handler);
        premiumSyncWorker.start();
        return () => premiumSyncWorker.unsubscribe(jobId, handler);
    }, [jobId]);

    useEffect(() => {
        const online = () => setIsOnline(true);
        const offline = () => setIsOnline(false);
        window.addEventListener('online', online);
        window.addEventListener('offline', offline);
        return () => {
            window.removeEventListener('online', online);
            window.removeEventListener('offline', offline);
        };
    }, []);

    useEffect(() => {
        if (!job) {
            setImageUrls({});
            return;
        }
        const currentJob = job;
        let active = true;
        const createdUrls: string[] = [];

        async function loadRetainedViews() {
            const nextUrls: Partial<Record<string, string>> = {};
            for (const [slot, capture] of Object.entries(currentJob.slots)) {
                if (!capture) continue;
                let url: string | null = null;
                if (capture.storage_source === 'cover_blob' && capture.cover_blob_id) {
                    url = await loadCoverBlobAsObjectURL(capture.cover_blob_id);
                } else {
                    url = await loadImageAsObjectURL(
                        currentJob.job_id,
                        capture.opfs_filename,
                        capture.content_type,
                    );
                }
                if (url) {
                    createdUrls.push(url);
                    nextUrls[slot] = url;
                }
            }
            if (active) {
                setImageUrls(nextUrls);
            } else {
                createdUrls.forEach((url) => URL.revokeObjectURL(url));
            }
        }

        void loadRetainedViews();
        return () => {
            active = false;
            createdUrls.forEach((url) => URL.revokeObjectURL(url));
        };
    }, [job]);

    const surfaceResult = useMemo<FinalPremiumResult | undefined>(() => {
        if (!job) return undefined;
        if (job.final_result) return job.final_result;
        return {
            metadata: {
                comic_id: job.job_id,
                title: job.comic_title || null,
                issue_number: job.issue_number || null,
                views_captured: Object.keys(job.slots).map(readModelViewForSlot),
                page_quality: null,
            },
        };
    }, [job]);
    const effectiveImageUrls = designQaFixture && designQaFixture !== 'minimal'
        ? {
            front_cover: '/audit-imports/legacy_gold_wave21_20260712/images/rank_198_2924fbbdb98c.jpg',
            back_cover: '/audit-imports/legacy_gold_wave21_20260712/images/rank_032_1d1bc96d3a5c.jpg',
            angled_front: '/audit-imports/legacy_gold_wave21_20260712/images/rank_087_77185a97bab4.jpg',
            centerfold: '/audit-imports/legacy_gold_wave21_20260712/images/rank_053_5a420cfef9a2.jpg',
        }
        : imageUrls;

    if (loading) {
        return (
            <div className="premium-job-page premium-job-page--loading" aria-live="polite">
                <RefreshCw className="premium-job-page__spinner" />
                <p>Loading premium result…</p>
            </div>
        );
    }

    if (!job) {
        return (
            <div className="premium-job-page premium-job-page--empty">
                <SectionHeading
                    overline="Premium grading"
                    title="Job not found"
                    description="This result is not available in local job history."
                />
                <Button
                    variant="outline"
                    accentLane="blue"
                    leftIcon={<ArrowLeft />}
                    onClick={() => navigate('/premium')}
                >
                    Start a new premium grade
                </Button>
            </div>
        );
    }

    const title = job.final_result?.metadata?.identity?.series_name
        || job.final_result?.metadata?.title
        || job.comic_title
        || 'Premium grade result';
    const issue = job.final_result?.metadata?.identity?.issue_number
        || job.final_result?.metadata?.issue_number
        || job.issue_number;

    return (
        <div className="premium-job-page">
            <header className="premium-job-page__header">
                <Button
                    variant="ghost"
                    accentLane="blue"
                    leftIcon={<ArrowLeft />}
                    onClick={() => navigate('/premium')}
                >
                    New grade
                </Button>
                <div className="premium-job-page__identity">
                    <span>Premium result · {job.job_id.slice(0, 8)}</span>
                    <h1>{title}{issue ? ` #${issue}` : ''}</h1>
                </div>
                <OfflineBadge status={job.finalization_status} isOnline={isOnline} />
            </header>

            <SyncStatusBanner job={job} isOnline={isOnline} />

            <PremiumResultsSurface
                result={surfaceResult}
                jobStatus={job.finalization_status}
                imageUrls={effectiveImageUrls}
            />

            {job.finalization_status === 'FINAL_FAILED' && (
                <div className="premium-job-page__retry">
                    <p>
                        The server result failed. Evidence already recorded remains visible;
                        unavailable stages are not treated as complete.
                    </p>
                    <Button
                        accentLane="danger"
                        leftIcon={<RefreshCw />}
                        onClick={() => premiumSyncWorker.triggerSync(job.job_id)}
                    >
                        Retry upload and finalize
                    </Button>
                </div>
            )}
        </div>
    );
}

function SyncStatusBanner({
    job,
    isOnline,
}: {
    job: PremiumJobRecord;
    isOnline: boolean;
}) {
    const messages: Partial<Record<PremiumJobRecord['finalization_status'], string>> = {
        SYNC_PENDING: isOnline
            ? 'Retained captures are queued for server analysis.'
            : 'Offline. Retained captures will upload after reconnection.',
        SYNC_UPLOADING: 'Uploading retained views to the premium pipeline.',
        SYNC_SUBMITTED: 'The premium analysis is queued on the server.',
        FINAL_RUNNING: job.triage_stage && job.triage_candidates_remaining != null
            ? `Analyzing ${job.triage_stage.replace(/^visual_review:/, '')}: ${job.triage_candidates_remaining} of ${job.triage_candidates_total ?? '?'} candidates remain. This continues in the background.`
            : 'Structured evidence is still refining on the server.',
        FINAL_FAILED: job.last_error
            ? `Server analysis failed: ${job.last_error}`
            : 'Server analysis failed before a complete read-model was returned.',
        SYNC_STALE: job.last_error
            ? `Sync is parked: ${job.last_error}`
            : 'Sync is parked and the visible result may remain partial.',
    };
    const message = messages[job.finalization_status];
    if (!message) return null;

    return (
        <div
            className={`premium-job-page__status premium-job-page__status--${job.finalization_status.toLowerCase()}`}
            role={job.finalization_status === 'FINAL_FAILED' ? 'alert' : 'status'}
        >
            <OfflineBadge status={job.finalization_status} isOnline={isOnline} compact />
            <span>{message}</span>
        </div>
    );
}

function readModelViewForSlot(slot: string): string {
    const views: Partial<Record<PremiumSlot, string>> = {
        front_cover: 'front_flat',
        back_cover: 'back_flat',
        angled_front: 'front_angled',
        centerfold: 'centerfold',
    };
    return views[slot as PremiumSlot] ?? slot;
}
