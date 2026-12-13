/**
 * Collection API Client
 * 
 * Connects frontend to backend PostgreSQL collection storage via REST API.
 * Uses /api/collection/ endpoints from the impressable-node backend.
 */

import { devUserHeaderAllowed, strictAuthEnabled } from '../auth/authMode';
import { API_BASE_URL, getAuthHeaders } from './apiClient';
import type { CollectionEditFields, CollectionItem, KeyIssue } from '../types/collection';

// Backend response types (match collection_models.py)
export interface BackendCollectionItem {
    id: string | number;
    issue?: string;
    job_id?: string | null;
    capture_submission_id?: string | null;
    fmv_value?: number | null;
    user_id?: string | null;
    title: string;
    issue_number: string | null;
    publisher: string | null;
    gcd_issue_id: number | null;
    grade?: number | string | null;
    previous_grade?: number | null;
    current_grade?: number | string | null;
    potential_grade?: number | string | null;
    pressability_score?: number | null;
    state: 'owned' | 'wishlist' | 'disposed';
    date_added?: string;
    created_at?: string;
    last_analyzed?: string | null;
    updated_at?: string | null;
    notes: string | null;
    tags?: string[];
    cover_image_url?: string | null;
    year?: number | null;
    variant?: string | null;
    /** Another live comic of yours has the same slab cert number. Computed by the node when read. */
    possible_duplicate?: boolean;
    /** Why the comic is a key, from the Grand Comics Database (M2.13); [] when it is not known to be one. */
    keys?: KeyIssue[];
    grade_source?: string | null;
    purchase_price?: number | null;
    purchase_date?: string | null;
    location?: string | null;
    certification_number?: string | null;
}

/** A comic to put on the wantlist. Only the title is needed; the catalogue's number names the exact issue. */
export interface WantedComic {
    title: string;
    issueNumber?: string;
    publisher?: string;
    year?: number;
    variant?: string;
    gcdIssueId?: number;
}

/** The server answered an edit and said no. Sending the same change again will get the same answer. */
export class CollectionEditRefused extends Error {
    code: string;
    constructor(code: string, message: string) {
        super(message);
        this.name = 'CollectionEditRefused';
        this.code = code;
    }
}

/** One row of Recently deleted, as returned by GET /api/collection/deleted. */
export interface BackendDeletedItem {
    id: string;
    title: string;
    issue_number: string | null;
    publisher: string | null;
    year: number | null;
    grade: number | null;
    fmv_value: number | null;
    deleted_at: string;
    expires_at: string;
    days_left: number;
}

export interface DeletedListResponse {
    items: BackendDeletedItem[];
    count: number;
    fmv_total: number;
}

export interface DeleteResult { deletedAt: number; expiresAt: number }
export interface RestoreResult { restored: boolean; possibleDuplicate: boolean }

export interface CollectionListResponse {
    items: BackendCollectionItem[];
    count?: number;
    total: number;
    offset: number;
    limit: number;
}

interface CollectionItemEnvelope {
    success?: boolean;
    item: BackendCollectionItem;
}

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

export interface CollectionStatsResponse {
    total_items: number;
    total_value: number;
    by_state: Record<string, number>;
}

/**
 * Convert backend response to frontend CollectionItem type
 */
function toFrontendItem(backendItem: BackendCollectionItem): CollectionItem {
    const currentGrade = backendItem.current_grade ?? backendItem.grade ?? '';
    const potentialGrade = backendItem.potential_grade ?? currentGrade;
    const createdAt = backendItem.date_added ?? backendItem.created_at ?? new Date().toISOString();
    const updatedAt = backendItem.last_analyzed ?? backendItem.updated_at ?? createdAt;
    const issue = backendItem.issue ?? (
        backendItem.issue_number
            ? `${backendItem.title} #${backendItem.issue_number}`
            : backendItem.title
    );

    return {
        id: String(backendItem.id),
        premiumJob: backendItem.job_id && backendItem.user_id ? { owner: backendItem.user_id, jobId: backendItem.job_id } : undefined,
        issue,
        captureSubmissionId: backendItem.capture_submission_id ?? undefined,
        previousGrade: currentGrade === '' ? backendItem.previous_grade?.toFixed(1) : undefined,
        collectionState: backendItem.state,
        filename: undefined,
        currentGrade: currentGrade?.toString() || '',
        potentialGrade: potentialGrade?.toString() || '',
        defects: [],
        pressabilityScore: backendItem.pressability_score || 0,
        roi: {
            currentValue: backendItem.fmv_value ?? 0,
            potentialValue: backendItem.fmv_value ?? 0,
            estimatedProfit: 0,
            priceSource: 'none',
            recommendation: 'unknown',
            isStale: false,
            currentGrade: currentGrade?.toString() || '',
            potentialGrade: potentialGrade?.toString() || '',
            reasoningTags: [],
        },
        currentPriceSource: null,
        potentialPriceSource: null,
        estimatedProfit: 0,
        recommendation: 'unknown',
        dateAdded: new Date(createdAt).getTime(),
        lastAnalyzed: new Date(updatedAt).getTime(),
        images: backendItem.cover_image_url ? [backendItem.cover_image_url] : [],
        notes: backendItem.notes || '',
        pageQuality: undefined,
        title: backendItem.title,
        issueNumber: backendItem.issue_number ?? undefined,
        publisher: backendItem.publisher ?? undefined,
        year: backendItem.year ?? undefined,
        variant: backendItem.variant ?? undefined,
        gcdIssueId: backendItem.gcd_issue_id ? String(backendItem.gcd_issue_id) : undefined,
        coverUrl: backendItem.cover_image_url ?? undefined,
        possibleDuplicate: backendItem.possible_duplicate ? true : undefined,
        keys: backendItem.keys?.length ? backendItem.keys : undefined,
        purchasePrice: backendItem.purchase_price ?? undefined,
        purchaseDate: backendItem.purchase_date ? Date.parse(backendItem.purchase_date) : undefined,
        location: backendItem.location ?? undefined,
        certNumber: backendItem.certification_number ?? undefined,
        gradeSource: backendItem.grade_source ?? undefined,
    };
}

/**
 * Convert frontend CollectionItem to backend create request
 */
function toBackendCreate(item: CollectionItem): Record<string, unknown> {
    return {
        title: item.title || item.issue,
        issue_number: item.issueNumber || '',
        publisher: item.publisher || '',
        year: item.year ?? null,
        variant: item.variant || null,
        gcd_issue_id: item.gcdIssueId ? Number(item.gcdIssueId) : null,
        state: 'owned',
        notes: item.notes || null,
        tags: item.tags || [],
    };
}

async function fetchJson<T>(endpoint: string, options?: RequestInit): Promise<T> {
    const authHeaders = await getAuthHeaders();
    if (strictAuthEnabled() && !authHeaders.Authorization) {
        throw new Error('Sign in required before syncing collection data.');
    }

    const response = await fetch(`${API_BASE_URL}${endpoint}`, {
        ...options,
        headers: {
            'Content-Type': 'application/json',
            ...authHeaders,
            ...(devUserHeaderAllowed() && !authHeaders.Authorization
                ? { 'X-User-Id': getDevUserId() }
                : {}),
            ...normalizeHeaders(options?.headers),
        },
    });
    if (!response.ok) {
        const error = await response.json().catch(() => ({ detail: response.statusText }));
        throw new Error(error.detail || `API call failed: ${response.statusText}`);
    }
    return response.json();
}

/** A request with the caller's sign-in, answered as the raw response. */
async function request(endpoint: string, options?: RequestInit): Promise<Response> {
    const authHeaders = await getAuthHeaders();
    if (strictAuthEnabled() && !authHeaders.Authorization) {
        throw new Error('Sign in required before syncing collection data.');
    }
    return fetch(`${API_BASE_URL}${endpoint}`, {
        ...options,
        headers: {
            ...authHeaders,
            ...(devUserHeaderAllowed() && !authHeaders.Authorization ? { 'X-User-Id': getDevUserId() } : {}),
            ...normalizeHeaders(options?.headers),
        },
    });
}

export const collectionApi = {
    /**
     * List all collection items from backend
     */
    async list(limit = 100, offset = 0, search?: string): Promise<CollectionItem[]> {
        let url = `/api/collection/?limit=${limit}&offset=${offset}`;
        if (search) {
            url += `&search=${encodeURIComponent(search)}`;
        }
        const response = await fetchJson<CollectionListResponse>(url);
        return response.items.map(toFrontendItem);
    },

    /**
     * Get a single collection item by ID
     */
    async get(id: string): Promise<CollectionItem | null> {
        try {
            const item = await fetchJson<BackendCollectionItem>(`/api/collection/${id}`);
            return toFrontendItem(item);
        } catch {
            return null;
        }
    },

    /**
     * Add a new item to the collection
     */
    async add(item: CollectionItem): Promise<CollectionItem> {
        const response = await fetchJson<BackendCollectionItem | CollectionItemEnvelope>('/api/collection/', {
            method: 'POST',
            body: JSON.stringify(toBackendCreate(item)),
        });
        return toFrontendItem('item' in response ? response.item : response);
    },

    /**
     * Update an existing collection item
     */
    async update(item: CollectionItem): Promise<CollectionItem> {
        const response = await fetchJson<BackendCollectionItem | CollectionItemEnvelope>(`/api/collection/${item.id}`, {
            method: 'PUT',
            body: JSON.stringify({
                title: item.title || item.issue,
                issue_number: item.issueNumber || '',
                publisher: item.publisher || '',
                year: item.year ?? null,
                variant: item.variant || null,
                gcd_issue_id: item.gcdIssueId ? Number(item.gcdIssueId) : null,
                notes: item.notes || null,
            }),
        });
        return toFrontendItem('item' in response ? response.item : response);
    },

    /**
     * Save the owner's own fields on one comic. ``opId`` is sent again unchanged on a retry, so the
     * server applies the edit once; ``editedAt`` is when the person made it (newest edit wins).
     * Throws CollectionEditRefused when the server answered and said no, any other error when it
     * could not be reached or failed.
     */
    async edit(id: string, fields: CollectionEditFields, opId: string, editedAt: number): Promise<CollectionItem> {
        const response = await request(`/api/collection/${encodeURIComponent(id)}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ fields, op_id: opId, edited_at: new Date(editedAt).toISOString() }),
        });
        if (response.ok) {
            const body = await response.json() as { item: BackendCollectionItem };
            return toFrontendItem(body.item);
        }
        const detail = (await response.json().catch(() => ({})) as { detail?: unknown }).detail;
        if (response.status >= 400 && response.status < 500 && response.status !== 401 && response.status !== 408 && response.status !== 429) {
            if (detail && typeof detail === 'object') {
                const refusal = detail as { code?: string; message?: string };
                throw new CollectionEditRefused(refusal.code ?? 'refused', refusal.message ?? 'The server did not take this change.');
            }
            throw new CollectionEditRefused(response.status === 404 ? 'not_found' : 'refused',
                response.status === 404 ? 'This comic is no longer in your collection.' : 'The server did not take this change.');
        }
        throw new Error(typeof detail === 'string' ? detail : `The server answered ${response.status}.`);
    },

    /** The account's wantlist: its comics in the state "wishlist" (alpha M2.5). */
    async listWanted(): Promise<CollectionItem[]> {
        const response = await fetchJson<CollectionListResponse>('/api/collection/?state=wishlist&limit=1000&offset=0');
        return response.items.map(toFrontendItem);
    },

    /**
     * Put a comic on the account's wantlist. The same issue added again, from this device or another,
     * is the same entry: ``created`` is then false and ``item`` is the entry as it already was.
     */
    async addWanted(comic: WantedComic): Promise<{ item: CollectionItem; created: boolean }> {
        const body: Record<string, unknown> = { title: comic.title };
        if (comic.issueNumber !== undefined) body.issue_number = comic.issueNumber;
        if (comic.publisher !== undefined) body.publisher = comic.publisher;
        if (comic.year !== undefined) body.year = comic.year;
        if (comic.variant !== undefined) body.variant = comic.variant;
        if (comic.gcdIssueId !== undefined) body.gcd_issue_id = comic.gcdIssueId;
        const response = await fetchJson<{ item: BackendCollectionItem; created: boolean }>('/api/collection/wantlist', {
            method: 'POST', body: JSON.stringify(body),
        });
        return { item: toFrontendItem(response.item), created: response.created };
    },

    /** The whole collection as a file the server made (not the rows loaded in this browser). */
    async exportFile(format: 'csv' | 'json'): Promise<{ blob: Blob; filename: string }> {
        const response = await request(`/api/export/${format}`, { cache: 'no-store' });
        if (!response.ok) {
            const detail = (await response.json().catch(() => ({})) as { detail?: unknown }).detail;
            throw new Error(typeof detail === 'string' ? detail : `The server answered ${response.status}.`);
        }
        const named = /filename="([^"]+)"/.exec(response.headers.get('Content-Disposition') ?? '');
        return { blob: await response.blob(), filename: named?.[1] ?? `gradecast-collection.${format}` };
    },

    /**
     * Delete a collection item. It moves to Recently deleted for 30 days.
     */
    async delete(id: string): Promise<DeleteResult> {
        const body = await fetchJson<{ deleted_at: string; expires_at: string }>(`/api/collection/${id}`, {
            method: 'DELETE',
        });
        return { deletedAt: Date.parse(body.deleted_at), expiresAt: Date.parse(body.expires_at) };
    },

    /** Delete several comics in one request. Returns the ids that were moved to Recently deleted. */
    async deleteMany(ids: string[]): Promise<string[]> {
        const body = await fetchJson<{ deleted: string[] }>('/api/collection/delete', {
            method: 'POST', body: JSON.stringify({ ids }),
        });
        return body.deleted;
    },

    /** Recently deleted, soonest to expire first. */
    async listDeleted(params: { q?: string; sort?: string; dir?: string; page?: number; size?: number } = {}): Promise<DeletedListResponse> {
        const query = new URLSearchParams();
        for (const [key, value] of Object.entries(params)) {
            if (value !== undefined && value !== '') query.set(key, String(value));
        }
        const suffix = query.toString();
        return fetchJson<DeletedListResponse>(`/api/collection/deleted${suffix ? `?${suffix}` : ''}`);
    },

    async restoreDeleted(ids: string[]): Promise<Record<string, RestoreResult>> {
        const body = await fetchJson<{ results: Record<string, { restored: boolean; possible_duplicate: boolean }> }>(
            '/api/collection/deleted/restore', { method: 'POST', body: JSON.stringify({ ids }) });
        return Object.fromEntries(Object.entries(body.results).map(([id, r]) =>
            [id, { restored: r.restored, possibleDuplicate: r.possible_duplicate }]));
    },

    /** Delete forever. Only comics already in Recently deleted are affected. */
    async purgeDeleted(ids: string[]): Promise<number> {
        const body = await fetchJson<{ purged: number }>(
            '/api/collection/deleted/purge', { method: 'POST', body: JSON.stringify({ ids }) });
        return body.purged;
    },

    async emptyDeleted(): Promise<number> {
        const body = await fetchJson<{ purged: number }>('/api/collection/deleted', { method: 'DELETE' });
        return body.purged;
    },

    /**
     * Get collection statistics
     */
    async getStats(): Promise<CollectionStatsResponse> {
        return fetchJson<CollectionStatsResponse>('/api/collection/stats');
    },

    /**
     * Check if backend is available
     */
    async isOnline(): Promise<boolean> {
        try {
            await fetchJson<CollectionStatsResponse>('/api/collection/stats');
            return true;
        } catch {
            return false;
        }
    },
};
