import { describe, it, expect, vi, beforeEach } from 'vitest';
import { communityService } from './communityService';

// Mock fetch
const mockFetch = vi.fn();
global.fetch = mockFetch;

// Mock crypto
Object.defineProperty(globalThis, 'crypto', {
    value: {
        randomUUID: () => 'test-uuid',
        subtle: {
            digest: async () => new Uint8Array([1, 2, 3]).buffer
        }
    },
    writable: true
});

describe('CommunityService', () => {
    beforeEach(() => {
        localStorage.clear();
        mockFetch.mockReset();
        vi.clearAllMocks();

        // Reset service state if possible, or just rely on localStorage clearing
        // Since service is a singleton, we might need to be careful.
        // But it reads from localStorage on methods, so clearing LS should be enough for most things.
    });

    it('should not submit if not opted in', async () => {
        communityService.setOptIn(false);

        await communityService.submitResult({
            defect_type: 'test',
            before_grade: 9.0,
            press_outcome: 'improved'
        });

        expect(mockFetch).not.toHaveBeenCalled();
        expect(localStorage.getItem('impressable_community_queue')).toBeNull();
    });

    it('should submit immediately if online and opted in', async () => {
        communityService.setOptIn(true);
        mockFetch.mockResolvedValue({ ok: true });

        // Mock online status
        Object.defineProperty(communityService, 'isOnline', { value: true, writable: true });

        await communityService.submitResult({
            defect_type: 'test',
            before_grade: 9.0,
            press_outcome: 'improved'
        });

        expect(mockFetch).toHaveBeenCalledTimes(1);
        expect(mockFetch).toHaveBeenCalledWith(expect.stringContaining('/community/result'), expect.objectContaining({
            method: 'POST'
        }));
    });

    it('should queue result if offline', async () => {
        communityService.setOptIn(true);

        // Mock offline status
        // We can't easily change private property, but we can mock the behavior or use the public getter if it existed.
        // Since isOnline is private, we might need to cast to any or use a test helper.
        // For now, let's try casting to any to set the private property for testing.
        (communityService as { isOnline: boolean }).isOnline = false;

        await communityService.submitResult({
            defect_type: 'test',
            before_grade: 9.0,
            press_outcome: 'improved'
        });

        expect(mockFetch).not.toHaveBeenCalled();

        const queue = JSON.parse(localStorage.getItem('impressable_community_queue') || '[]');
        expect(queue).toHaveLength(1);
        expect(queue[0].defect_type).toBe('test');
    });

    it('should queue result if fetch fails', async () => {
        communityService.setOptIn(true);
        (communityService as { isOnline: boolean }).isOnline = true;
        mockFetch.mockRejectedValue(new Error('Network error'));

        await communityService.submitResult({
            defect_type: 'test',
            before_grade: 9.0,
            press_outcome: 'improved'
        });

        const queue = JSON.parse(localStorage.getItem('impressable_community_queue') || '[]');
        expect(queue).toHaveLength(1);
    });

    it('should cache stats', async () => {
        (communityService as { isOnline: boolean }).isOnline = true;
        const mockStats = { success_rate: 0.8, sample_size: 10, avg_grade_improvement: 0.5 };
        mockFetch.mockResolvedValue({
            ok: true,
            json: async () => mockStats
        });

        const stats = await communityService.getStats('test_defect');
        expect(stats).toEqual(mockStats);

        // Check cache
        const cached = JSON.parse(localStorage.getItem('impressable_stats_test_defect') || '{}');
        expect(cached.data).toEqual(mockStats);
    });

    it('should return cached stats if offline', async () => {
        (communityService as { isOnline: boolean }).isOnline = false;
        const mockStats = { success_rate: 0.8, sample_size: 10, avg_grade_improvement: 0.5 };

        localStorage.setItem('impressable_stats_test_defect', JSON.stringify({
            data: mockStats,
            timestamp: Date.now()
        }));

        const stats = await communityService.getStats('test_defect');
        expect(stats).toEqual(mockStats);
        expect(mockFetch).not.toHaveBeenCalled();
    });
});
