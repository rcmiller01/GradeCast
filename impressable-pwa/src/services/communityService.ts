import { CommunityResult, CommunityStats } from '../types/community';

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || 'http://localhost:5031';
const STORAGE_KEY_USER_ID = 'impressable_user_id';
const STORAGE_KEY_QUEUE = 'impressable_community_queue';
const STORAGE_KEY_OPT_IN = 'impressable_community_opt_in';

class CommunityService {
    private userId: string | null = null;
    private isOnline: boolean = navigator.onLine;

    constructor() {
        this.initializeUserId();
        window.addEventListener('online', () => {
            this.isOnline = true;
            this.processQueue();
        });
        window.addEventListener('offline', () => {
            this.isOnline = false;
        });
    }

    private initializeUserId() {
        let id = localStorage.getItem(STORAGE_KEY_USER_ID);
        if (!id) {
            id = crypto.randomUUID();
            localStorage.setItem(STORAGE_KEY_USER_ID, id);
        }
        this.userId = id;
    }

    public isOptedIn(): boolean {
        return localStorage.getItem(STORAGE_KEY_OPT_IN) === 'true';
    }

    public setOptIn(enabled: boolean) {
        localStorage.setItem(STORAGE_KEY_OPT_IN, String(enabled));
        if (enabled) {
            this.processQueue();
        }
    }

    private async getHashedUserId(): Promise<string> {
        if (!this.userId) this.initializeUserId();
        const msgBuffer = new TextEncoder().encode(this.userId!);
        const hashBuffer = await crypto.subtle.digest('SHA-256', msgBuffer);
        const hashArray = Array.from(new Uint8Array(hashBuffer));
        return hashArray.map(b => b.toString(16).padStart(2, '0')).join('');
    }

    public async submitResult(result: Omit<CommunityResult, 'hashed_user_id' | 'timestamp'>): Promise<void> {
        if (!this.isOptedIn()) return;

        const hashedUserId = await this.getHashedUserId();
        const fullResult: CommunityResult = {
            ...result,
            hashed_user_id: hashedUserId,
            timestamp: new Date().toISOString()
        };

        if (this.isOnline) {
            try {
                await this.sendResult(fullResult);
            } catch (error) {
                console.error('Failed to send result, queueing:', error);
                this.queueResult(fullResult);
            }
        } else {
            this.queueResult(fullResult);
        }
    }

    private async sendResult(result: CommunityResult): Promise<void> {
        const response = await fetch(`${API_BASE_URL}/community/result`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify(result)
        });

        if (!response.ok) {
            throw new Error(`Failed to submit result: ${response.statusText}`);
        }
    }

    private queueResult(result: CommunityResult) {
        const queue = this.getQueue();
        queue.push(result);
        localStorage.setItem(STORAGE_KEY_QUEUE, JSON.stringify(queue));
    }

    private getQueue(): CommunityResult[] {
        const queueStr = localStorage.getItem(STORAGE_KEY_QUEUE);
        return queueStr ? JSON.parse(queueStr) : [];
    }

    private async processQueue() {
        if (!this.isOptedIn() || !this.isOnline) return;

        const queue = this.getQueue();
        if (queue.length === 0) return;

        const remaining: CommunityResult[] = [];

        for (const result of queue) {
            try {
                await this.sendResult(result);
            } catch (error) {
                console.error('Failed to process queued item:', error);
                remaining.push(result);
            }
        }

        localStorage.setItem(STORAGE_KEY_QUEUE, JSON.stringify(remaining));
    }

    public async getStats(defectType?: string): Promise<CommunityStats | null> {
        const cacheKey = `impressable_stats_${defectType || 'all'}`;

        if (this.isOnline) {
            try {
                const url = new URL(`${API_BASE_URL}/community/stats`);
                if (defectType) {
                    url.searchParams.append('defect_type', defectType);
                }

                const response = await fetch(url.toString());
                if (!response.ok) {
                    throw new Error(`Failed to fetch stats: ${response.statusText}`);
                }

                const data = await response.json();
                // Cache the fresh data
                localStorage.setItem(cacheKey, JSON.stringify({
                    data,
                    timestamp: Date.now()
                }));
                return data;
            } catch (error) {
                console.error('Error fetching community stats:', error);
                // Fallback to cache if fetch fails
                return this.getCachedStats(cacheKey);
            }
        } else {
            // Offline: return cached data
            return this.getCachedStats(cacheKey);
        }
    }

    private getCachedStats(key: string): CommunityStats | null {
        try {
            const cached = localStorage.getItem(key);
            if (!cached) return null;

            const { data } = JSON.parse(cached);
            // Optional: check for expiry (e.g. 24 hours)
            // if (Date.now() - timestamp > 24 * 60 * 60 * 1000) return null;

            return data;
        } catch {
            return null;
        }
    }
}

export const communityService = new CommunityService();
