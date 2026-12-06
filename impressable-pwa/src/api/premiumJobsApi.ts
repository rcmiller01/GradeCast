/**
 * Premium Jobs API Client
 *
 * Calls the three new backend endpoints:
 *   POST /premium/uploads/presign   → presigned S3 PUT URLs
 *   POST /premium/jobs/finalize     → trigger VLM worker
 *   GET  /jobs/{job_id}             → poll status + results
 *
 * Auth: attaches the self-hosted bearer token when available. Local development can
 * still use X-User-Id when dev fallbacks are enabled.
 */

import { devUserHeaderAllowed, strictAuthEnabled } from '../auth/authMode';
import { API_BASE_URL, getAuthHeaders } from './apiClient';
import type { FinalPremiumResult, PremiumJobMode, PremiumPipelineAction } from '../types/premiumJob';

// ---------------------------------------------------------------------------
// Dev user shim: read from localStorage or generate a session-stable UUID
// ---------------------------------------------------------------------------

function getDevUserId(): string {
    const key = 'dev_user_id';
    const envUserId = import.meta.env.VITE_DEV_USER_ID;
    if (envUserId) {
        localStorage.setItem(key, envUserId);
        return envUserId;
    }

    let id = localStorage.getItem(key);
    if (!id) {
        id = crypto.randomUUID();
        localStorage.setItem(key, id);
    }
    return id;
}

function normalizeHeaders(headers?: HeadersInit): Record<string, string> {
    if (!headers) {
        return {};
    }
    if (headers instanceof Headers) {
        return Object.fromEntries(headers.entries());
    }
    if (Array.isArray(headers)) {
        return Object.fromEntries(headers);
    }
    return headers as Record<string, string>;
}

async function _fetch(url: string, opts: RequestInit = {}): Promise<Response> {
    const authHeaders = await getAuthHeaders();
    if (strictAuthEnabled() && !authHeaders.Authorization) {
        throw new Error('Sign in required before starting grading jobs.');
    }

    const headers: Record<string, string> = {
        ...authHeaders,
        ...(devUserHeaderAllowed() && !authHeaders.Authorization
            ? { 'X-User-Id': getDevUserId() }
            : {}),
        ...normalizeHeaders(opts.headers),
    };
    const requestUrl = url.startsWith('http') ? url : `${API_BASE_URL}${url}`;
    return fetch(requestUrl, { ...opts, headers });
}

// ---------------------------------------------------------------------------
// Types (mirrors backend Pydantic models)
// ---------------------------------------------------------------------------

export interface SlotPresignInfo {
    url: string;
    s3_key: string;
    method: string;
    content_type: string;
    expires_in: number;
}

export interface PresignResponse {
    job_id: string;
    presigned_urls: Record<string, SlotPresignInfo>;
    comic_key: string;
    required_slots: string[];
}

export interface FinalizeResponse {
    job_id: string;
    status: string;
    message?: string;
}

export interface JobStatusResponse {
    job_id: string;
    user_id: string;
    status_final: string;
    stage_final: string;
    progress_final: number;
    triage_stage?: string | null;
    triage_candidates_total?: number | null;
    triage_candidates_remaining?: number | null;
    error: string;
    comic_title: string;
    issue_number: string;
    image_s3_keys: Record<string, string>;
    result_s3_key: string;
    pipeline_version: string;
    job_mode?: PremiumJobMode;
    pipeline_action?: PremiumPipelineAction;
    created_at: number;
    updated_at: number;
    final_result: FinalPremiumResult | null;
}

export interface PremiumJobImportSourceRef {
    relative_path?: string | null;
    original_filename?: string | null;
    sha256?: string | null;
    size_bytes?: number | null;
    mime_type?: string | null;
    side?: string | null;
    s3_key?: string | null;
}

export interface PremiumJobImportHistoryEntry {
    job_id: string;
    user_id: string;
    status_final: string;
    image_s3_keys: Record<string, string>;
    source_image_refs?: Record<string, PremiumJobImportSourceRef>;
    pipeline_version: string;
    job_mode?: PremiumJobMode;
    pipeline_action?: PremiumPipelineAction;
    created_at: number;
    updated_at: number;
}

export interface PremiumJobImportHistoryResponse {
    items: PremiumJobImportHistoryEntry[];
}

export interface PremiumJobImportReadyResultsResponse {
    items: JobStatusResponse[];
}

// ---------------------------------------------------------------------------
// POST /premium/uploads/presign
// ---------------------------------------------------------------------------

export async function presignUploads(params: {
    job_id?: string;
    comic_title?: string;
    issue_number?: string;
    slots?: string[];
}): Promise<PresignResponse> {
    const resp = await _fetch(`${API_BASE_URL}/premium/uploads/presign`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            job_id: params.job_id ?? null,
            comic_title: params.comic_title ?? '',
            issue_number: params.issue_number ?? '',
            slots: params.slots ?? ['front_cover', 'back_cover', 'angled_front', 'centerfold'],
        }),
    });
    if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(String(err.detail ?? resp.statusText));
    }
    return resp.json();
}

// ---------------------------------------------------------------------------
// PUT image to presigned URL (S3 or dev proxy)
// ---------------------------------------------------------------------------

export async function uploadImageToPresignedUrl(
    presignedUrl: string,
    imageBlob: Blob,
): Promise<void> {
    const resp = await fetch(presignedUrl, {
        method: 'PUT',
        headers: { 'Content-Type': imageBlob.type || 'image/jpeg' },
        body: imageBlob,
    });
    if (!resp.ok) {
        throw new Error(`Upload failed: HTTP ${resp.status}`);
    }
}

// ---------------------------------------------------------------------------
// POST /premium/jobs/finalize
// ---------------------------------------------------------------------------

export async function finalizeJob(params: {
    job_id: string;
    comic_title?: string;
    issue_number?: string;
    image_s3_keys?: Record<string, string>;
    local_summary?: object;
    job_mode?: PremiumJobMode;
    pipeline_action?: PremiumPipelineAction;
    pipeline_version?: string;
    quality_acknowledgments?: Record<string, boolean>;
}): Promise<FinalizeResponse> {
    const resp = await _fetch(`${API_BASE_URL}/premium/jobs/finalize`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            job_id: params.job_id,
            comic_title: params.comic_title ?? '',
            issue_number: params.issue_number ?? '',
            image_s3_keys: params.image_s3_keys ?? {},
            local_summary: params.local_summary ?? null,
            job_mode: params.job_mode ?? 'premium_grade',
            pipeline_action: params.pipeline_action ?? null,
            pipeline_version: params.pipeline_version ?? null,
            quality_acknowledgments: params.quality_acknowledgments ?? {},
        }),
    });
    if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(String(err.detail ?? resp.statusText));
    }
    return resp.json();
}

// ---------------------------------------------------------------------------
// GET /jobs/{job_id}
// ---------------------------------------------------------------------------

export async function getJobStatus(jobId: string): Promise<JobStatusResponse> {
    const resp = await _fetch(`${API_BASE_URL}/premium/jobs/${jobId}`);
    if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(String(err.detail ?? resp.statusText));
    }
    return resp.json();
}

export async function getPremiumJobImportHistory(params: {
    limit?: number;
    includeDevAllUsers?: boolean;
} = {}): Promise<PremiumJobImportHistoryEntry[]> {
    const searchParams = new URLSearchParams({
        limit: String(params.limit ?? 1000),
    });
    if (params.includeDevAllUsers) {
        searchParams.set('include_dev_all_users', 'true');
    }

    const resp = await _fetch(`${API_BASE_URL}/premium/jobs/import-history?${searchParams}`);
    if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(String(err.detail ?? resp.statusText));
    }
    const payload = await resp.json() as PremiumJobImportHistoryResponse;
    return payload.items ?? [];
}

export async function getPremiumJobImportReadyResults(params: {
    limit?: number;
    includeDevAllUsers?: boolean;
    excludeAudited?: boolean;
} = {}): Promise<JobStatusResponse[]> {
    const searchParams = new URLSearchParams({
        limit: String(params.limit ?? 10),
        exclude_audited: String(params.excludeAudited ?? true),
    });
    if (params.includeDevAllUsers) {
        searchParams.set('include_dev_all_users', 'true');
    }

    const resp = await _fetch(`${API_BASE_URL}/premium/jobs/import-ready-results?${searchParams}`);
    if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(String(err.detail ?? resp.statusText));
    }
    const payload = await resp.json() as PremiumJobImportReadyResultsResponse;
    return payload.items ?? [];
}

export async function fetchJobImageBlob(jobId: string, slot: string, params: {
    includeDevAllUsers?: boolean;
} = {}): Promise<Blob> {
    const searchParams = new URLSearchParams();
    if (params.includeDevAllUsers) {
        searchParams.set('include_dev_all_users', 'true');
    }
    const query = searchParams.toString();
    const suffix = query ? `?${query}` : '';
    const resp = await _fetch(
        `${API_BASE_URL}/premium/jobs/${encodeURIComponent(jobId)}/images/${encodeURIComponent(slot)}${suffix}`,
    );
    if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(String(err.detail ?? resp.statusText));
    }
    return resp.blob();
}

function uploadedObjectKeyFromUri(value: string): string {
    const trimmed = value.trim();
    if (trimmed.startsWith('s3://')) {
        const withoutScheme = trimmed.slice('s3://'.length);
        const slashIndex = withoutScheme.indexOf('/');
        return slashIndex >= 0 ? withoutScheme.slice(slashIndex + 1) : '';
    }
    return trimmed.replace(/^\/+/, '');
}

function encodeObjectKeyPath(key: string): string {
    return key.split('/').map(encodeURIComponent).join('/');
}

export async function fetchUploadedObjectBlob(uploadedObjectUri: string): Promise<Blob> {
    const objectKey = uploadedObjectKeyFromUri(uploadedObjectUri);
    if (!objectKey) {
        throw new Error('Uploaded image object key is missing.');
    }
    const resp = await _fetch(`${API_BASE_URL}/premium/uploads/object/${encodeObjectKeyPath(objectKey)}`);
    if (!resp.ok) {
        const err = await resp.json().catch(() => ({ detail: resp.statusText }));
        throw new Error(String(err.detail ?? resp.statusText));
    }
    return resp.blob();
}

// ---------------------------------------------------------------------------
// Polling helper
// ---------------------------------------------------------------------------

export type PollCallback = (status: JobStatusResponse) => void;

const TERMINAL = new Set(['FINAL_COMPLETE', 'FINAL_FAILED']);

/**
 * Poll GET /jobs/{job_id} at intervalMs until terminal state,
 * calling onUpdate for each response.  Resolves with the final response.
 * Rejects if maxAttempts is exceeded.
 */
export async function pollJobUntilComplete(
    jobId: string,
    onUpdate: PollCallback,
    intervalMs = 1500,
    maxAttempts = 90, // 90 × 1.5 s ≈ 2 min
): Promise<JobStatusResponse> {
    for (let attempt = 0; attempt < maxAttempts; attempt++) {
        await new Promise((r) => setTimeout(r, attempt === 0 ? 0 : intervalMs));
        try {
            const status = await getJobStatus(jobId);
            onUpdate(status);
            if (TERMINAL.has(status.status_final)) {
                return status;
            }
        } catch (err) {
            console.warn(`[pollJob] attempt ${attempt} failed:`, err);
        }
    }
    throw new Error(`Job ${jobId} did not complete within the polling timeout.`);
}

/** Retry the server's owner-checked, idempotent finalized-grade save. */
export async function savePremiumJobToCollection(jobId: string): Promise<{ collection_item_id: string; user_id: string }> {
    const response = await _fetch(`/premium/jobs/${encodeURIComponent(jobId)}/collection`, { method: 'POST' });
    if (!response.ok) throw new Error(`Collection save failed (${response.status}); retry is safe.`);
    return response.json();
}
