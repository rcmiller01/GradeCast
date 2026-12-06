import { useEffect, useState } from 'react';
import { communityService } from '../../services/communityService';
import { CommunityStats } from '../../types/community';

interface CommunityStatsBadgeProps {
    defectType: string;
}

export function CommunityStatsBadge({ defectType }: CommunityStatsBadgeProps) {
    const [stats, setStats] = useState<CommunityStats | null>(null);
    const [loading, setLoading] = useState(true);

    useEffect(() => {
        let mounted = true;

        const fetchStats = async () => {
            if (!communityService.isOptedIn()) {
                setLoading(false);
                return;
            }

            try {
                const data = await communityService.getStats(defectType);
                if (mounted) {
                    setStats(data);
                }
            } catch (error) {
                console.error('Failed to fetch stats', error);
            } finally {
                if (mounted) {
                    setLoading(false);
                }
            }
        };

        fetchStats();

        return () => {
            mounted = false;
        };
    }, [defectType]);

    if (loading || !stats || stats.sample_size < 5) {
        return null; // Don't show if loading, no data, or low sample size
    }

    const isGood = stats.success_rate >= 0.7;
    const isBad = stats.success_rate <= 0.3;

    const color = isGood ? 'var(--color-success)' : isBad ? 'var(--color-danger)' : 'var(--accent-yellow)';
    const bg = isGood ? 'var(--color-success-light)' : isBad ? 'var(--color-error-light)' : 'var(--color-warning-light)';
    const border = isGood ? 'var(--color-success)' : isBad ? 'var(--color-danger)' : 'var(--accent-yellow)';

    return (
        <div className="cg-components-scan-communitystatsbadge-1" style={{ backgroundColor: bg, border: `1px solid ${border}`, color: color }}>
            <span className="cg-components-scan-communitystatsbadge-2" >
                {isGood ? '🚀' : isBad ? '⚠️' : '📊'}
            </span>
            <div>
                <strong>Community:</strong> {Math.round(stats.success_rate * 100)}% improved
                (Avg +{stats.avg_grade_improvement.toFixed(1)})
                <span className="cg-components-scan-communitystatsbadge-3" >
                    (n={stats.sample_size})
                </span>
            </div>
        </div>
    );
}
