/**
 * Premium Grading API Client
 *
 * Wraps the /premium-grading endpoints for the 3-step pipeline:
 *   Stage 1: YOLO + SAHI proposals
 *   Stage 2: M2F bouncer (quality gate)
 *   Stage 3: VLM refinement
 */

import { authFetch } from './apiClient';
import type { ImageQualityReport } from '../types/uploadQuality';

// ---------- Types matching backend Pydantic models ----------

export type ViewSlot =
    | 'front_flat'
    | 'back_flat'
    | 'front_angled'
    | 'back_angled'
    | 'centerfold';

export interface ViewUploadStatus {
    view: ViewSlot;
    uploaded: boolean;
    filename?: string;
    validation_errors?: string[];
    quality_gate?: ImageQualityReport;
}

export interface PremiumSessionStatus {
    comic_id: string;
    views: ViewUploadStatus[];
    required_views: ViewSlot[];
    ready_to_grade: boolean;
}

export interface DefectEvidence {
    defect_type: string;
    confidence: number;
    bbox: [number, number, number, number];
    view: ViewSlot;
    severity?: string;
    mask_iou?: number;
}

export interface PremiumReadModelDefect {
    id?: string;
    defect_type: string;
    confidence: number;
    bbox?: [number, number, number, number];
    view: ViewSlot | string;
    severity_label?: string;
    severity_score?: number;
    trust_tier?: string;
    notes?: string | null;
    geometry_snap_applied?: boolean | null;
    geometry_snap_source?: string | null;
    geometry_snap_original_bbox?: [number, number, number, number] | null;
    geometry_snap_reason?: string | null;
}

export interface PremiumGradeResult {
    comic_id?: string;
    current_grade?: string;
    potential_grade?: string;
    defects?: DefectEvidence[];
    pressing_analysis?: {
        pressable_defects: number;
        non_pressable_defects: number;
        pressing_recommendation: string;
    };
    model_version?: string;
    processing_time_ms?: number;
    bouncer_health?: {
        m2f_selected: number;
        m2f_kept: number;
        m2f_rejected: number;
        critical_overrides: number;
        rejection_rate: number;
        override_share: number;
        override_share_alarm: boolean;
    };
    metadata?: {
        comic_id?: string;
        title?: string | null;
        issue_number?: string | null;
        page_quality?: string | null;
        views_captured?: string[];
    };
    accepted_defects?: {
        total_count?: number;
        items?: PremiumReadModelDefect[];
    };
    review_required?: {
        total_count?: number;
        items?: PremiumReadModelDefect[];
    };
    grade_report?: {
        current_grade?: string;
        potential_grade?: string;
        grade_confidence?: number;
        pressing_recommendation?: string | null;
        pressing_improvement?: number | null;
    };
    provenance?: {
        model_refs?: Record<string, string>;
        policy_version?: string;
    };
}

export interface PremiumJobStatus {
    job_id: string;
    comic_id: string;
    status: 'pending' | 'processing' | 'complete' | 'failed';
    progress?: number;
    message?: string;
    result?: PremiumGradeResult;
}

// ---------- API calls ----------

/**
 * Upload a single view image to the premium session.
 */
export async function uploadPremiumView(
    comicId: string,
    view: ViewSlot,
    imageBlob: Blob,
    filename: string = 'photo.jpg',
    identity?: { series_name?: string; issue_number?: string },
    qualityAcknowledged: boolean = false,
): Promise<ViewUploadStatus> {
    const form = new FormData();
    form.append('comic_id', comicId);
    form.append('view', view);
    form.append('file', imageBlob, filename);
    if (identity?.series_name) form.append('series_name', identity.series_name);
    if (identity?.issue_number) form.append('issue_number', identity.issue_number);
    form.append('quality_acknowledged', String(qualityAcknowledged));

    const res = await authFetch('/premium-grading/upload', {
        method: 'POST',
        body: form,
    });

    if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        throw new Error(typeof err.detail === 'string' ? err.detail : JSON.stringify(err.detail));
    }
    return res.json();
}

/**
 * Check which views have been uploaded for a session.
 */
export async function getSessionStatus(comicId: string): Promise<PremiumSessionStatus> {
    const res = await authFetch(`/premium-grading/session/${comicId}`);
    if (!res.ok) throw new Error(`Session status failed: ${res.statusText}`);
    return res.json();
}

/**
 * Submit the grading job (async — returns job_id to poll).
 */
export async function submitGradingJob(
    comicId: string,
    identity?: { series_name?: string; issue_number?: string },
): Promise<PremiumJobStatus> {
    const form = new FormData();
    form.append('comic_id', comicId);
    if (identity?.series_name) form.append('series_name', identity.series_name);
    if (identity?.issue_number) form.append('issue_number', identity.issue_number);

    const res = await authFetch('/premium-grading/grade', {
        method: 'POST',
        body: form,
    });

    if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        throw new Error(typeof err.detail === 'string' ? err.detail : JSON.stringify(err.detail));
    }
    return res.json();
}

/**
 * Poll job status until complete or failed.
 */
export async function pollJobStatus(jobId: string): Promise<PremiumJobStatus> {
    const res = await authFetch(`/premium-grading/job/${jobId}`);
    if (!res.ok) throw new Error(`Job poll failed: ${res.statusText}`);
    return res.json();
}

/**
 * Run synchronous grading (simpler for testing, slower).
 */
export async function gradeSynchronous(comicId: string): Promise<PremiumGradeResult> {
    const form = new FormData();
    form.append('comic_id', comicId);

    const res = await authFetch('/premium-grading/grade-sync', {
        method: 'POST',
        body: form,
    });

    if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        throw new Error(typeof err.detail === 'string' ? err.detail : JSON.stringify(err.detail));
    }
    return res.json();
}

// ---------- Helper: base64 → Blob ----------

export function base64ToBlob(base64: string, mimeType = 'image/jpeg'): Blob {
    // Strip data URL prefix if present
    const raw = base64.includes(',') ? base64.split(',')[1] : base64;
    const bytes = atob(raw);
    const arr = new Uint8Array(bytes.length);
    for (let i = 0; i < bytes.length; i++) arr[i] = bytes.charCodeAt(i);
    return new Blob([arr], { type: mimeType });
}

/**
 * Map ScanWizard view roles to premium ViewSlots.
 */
export function mapRoleToViewSlot(role: string): ViewSlot {
    switch (role) {
        case 'front_cover':
            return 'front_flat';
        case 'back_cover':
            return 'back_flat';
        case 'front_angled':
            return 'front_angled';
        case 'back_angled':
            return 'back_angled';
        case 'staples_centerfold':
            return 'centerfold';
        default:
            return 'front_flat'; // fallback
    }
}
