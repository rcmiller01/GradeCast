import {
    HealthResponse,
    ReadinessResponse,
    SupportSnapshotResponse,
    ConfigResponse,
    ConfigUpdateRequest,
    AnalyzeResponse,
    AnalyzeRequest,
    FullGradingSession,
    FullGradeRequest,
    FinalizeRequest,
    AnnotationStyles,
    UiAnnotationCreate,
    AnnotationsCreateResponse,
    CombineGradeRequest,
    CombineGradeResponse,
} from '../types/nodeTypes';
import { authFetchJson, authFetch, API_BASE_URL } from './apiClient';

export { API_BASE_URL };

async function fetchJson<T>(endpoint: string, options?: RequestInit): Promise<T> {
    return authFetchJson<T>(endpoint, options);
}

export const nodeApi = {
    getHealth: (signal?: AbortSignal) => fetchJson<HealthResponse>('/health', { signal, cache: 'no-store' }),

    getReadiness: () => fetchJson<ReadinessResponse>('/health/readiness'),

    getSupportSnapshot: () => fetchJson<SupportSnapshotResponse>('/health/support'),

    getConfig: () => fetchJson<ConfigResponse>('/config'),

    updateConfig: (updates: ConfigUpdateRequest) =>
        fetchJson<ConfigResponse>('/config', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(updates),
        }),

    analyzeImage: (request: AnalyzeRequest, signal?: AbortSignal) =>
        fetchJson<AnalyzeResponse>('/analyze', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(request),
            signal
        }),

    analyzeSession: (request: FullGradeRequest) =>
        fetchJson<FullGradingSession>('/analyze/session', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(request),
        }),

    combineGrades: (request: CombineGradeRequest) =>
        fetchJson<CombineGradeResponse>('/analyze/combine', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(request),
        }),

    async updatePrices(file: File): Promise<{ status: string; message: string; tiers: Record<string, number> }> {
        const formData = new FormData();
        formData.append('file', file);

        const response = await authFetch('/prices/update', {
            method: 'POST',
            body: formData
        });

        if (!response.ok) {
            const error = await response.json().catch(() => ({ detail: 'Upload failed' }));
            throw new Error(error.detail || 'Failed to update prices');
        }
        return response.json();
    },

    finalizeGrading: (request: FinalizeRequest) =>
        fetchJson<{ status: string; count: number }>('/grading/finalize', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(request),
        }),

    getAnnotationStyles: (): Promise<AnnotationStyles> =>
        fetchJson<AnnotationStyles>('/annotations/styles'),

    createAnnotations: (annotations: UiAnnotationCreate[]): Promise<AnnotationsCreateResponse> =>
        fetchJson<AnnotationsCreateResponse>('/annotations', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ annotations }),
        }),
};

// ============================================================================
// Collection Import/Export API
// ============================================================================

export interface CSVValidationResult {
    success: boolean;
    total_rows: number;
    valid_count: number;
    error_count: number;
    valid_items: Array<{
        row: number;
        data: Record<string, unknown>;
    }>;
    error_rows: Array<{
        row: number;
        data: Record<string, unknown>;
        errors: string[];
    }>;
    message: string;
}

export interface CSVImportResult {
    success: boolean;
    total: number;
    imported: number;
    failed: number;
    imported_items: Array<{
        id: number;
        title: string;
        row: number;
    }>;
    failed_items: Array<{
        title: string;
        row: number;
        error: string;
    }>;
    validation_errors: number;
    message: string;
}

export async function validateCSVImport(
    file: File,
    autoMatchGCD: boolean = true
): Promise<CSVValidationResult> {
    const formData = new FormData();
    formData.append('file', file);

    const url = `/api/export/import/csv/validate?auto_match_gcd=${autoMatchGCD}`;
    const response = await authFetch(url, {
        method: 'POST',
        body: formData
    });

    if (!response.ok) {
        const error = await response.json().catch(() => ({ detail: 'Validation failed' }));
        throw new Error(error.detail || 'CSV validation failed');
    }

    return response.json();
}

export async function uploadCSVForImport(
    file: File,
    autoMatchGCD: boolean = true,
    skipErrors: boolean = true
): Promise<CSVImportResult> {
    const formData = new FormData();
    formData.append('file', file);

    const url = `/api/export/import/csv?auto_match_gcd=${autoMatchGCD}&skip_errors=${skipErrors}`;
    const response = await authFetch(url, {
        method: 'POST',
        body: formData
    });

    if (!response.ok) {
        const error = await response.json().catch(() => ({ detail: 'Import failed' }));
        throw new Error(error.detail || 'CSV import failed');
    }

    return response.json();
}

// ============================================================================
// Image Quality Check API
// ============================================================================

export type {
    ImageQualityReport,
    QualityCheckIssue,
} from '../types/uploadQuality';
import type { ImageQualityReport } from '../types/uploadQuality';

/**
 * Check image quality before submitting for grading.
 * Uses base64 image data.
 */
export async function checkImageQuality(imageBase64: string): Promise<ImageQualityReport> {
    const response = await authFetch('/quality/check-base64', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ image_base64: imageBase64 })
    });

    if (!response.ok) {
        const error = await response.json().catch(() => ({ detail: 'Quality check failed' }));
        throw new Error(error.detail || 'Failed to check image quality');
    }

    return response.json();
}

/**
 * Check image quality by uploading a File directly.
 */
export async function checkImageQualityFile(file: File): Promise<ImageQualityReport> {
    const formData = new FormData();
    formData.append('file', file);

    const response = await authFetch('/quality/check', {
        method: 'POST',
        body: formData
    });

    if (!response.ok) {
        const error = await response.json().catch(() => ({ detail: 'Quality check failed' }));
        throw new Error(error.detail || 'Failed to check image quality');
    }

    return response.json();
}
