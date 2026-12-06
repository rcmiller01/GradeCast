/**
 * OfflineBadge — status indicator for premium job sync state.
 *
 * Displayed inline next to grade results to communicate:
 *   - OFFLINE / LOCAL RESULT: device-only inference, not yet VLM-verified
 *   - Queued: waiting to connect
 *   - Syncing: uploading images
 *   - Processing: server VLM running
 *   - Premium Verified: final result from server pipeline
 *   - Failed: server-side error
 */

import type { SyncStatus } from '../../types/premiumJob';

interface OfflineBadgeProps {
    /** Current finalization status */
    status: SyncStatus;
    /** If true, device is online (navigator.onLine) */
    isOnline: boolean;
    /** Show compact version without icon labels */
    compact?: boolean;
}

const STATUS_CONFIG: Record<SyncStatus, {
    label: string;
    bg: string;
    color: string;
    icon: string;
    pulse?: boolean;
}> = {
    SYNC_PENDING: {
        label: 'LOCAL RESULT',
        bg: 'var(--color-warning-light)',
        color: 'var(--accent-yellow)',
        icon: '⚡',
    },
    SYNC_UPLOADING: {
        label: 'UPLOADING…',
        bg: 'var(--color-info-light)',
        color: 'var(--accent-blue-soft)',
        icon: '⬆',
        pulse: true,
    },
    SYNC_SUBMITTED: {
        label: 'QUEUED',
        bg: 'var(--color-info-light)',
        color: 'var(--accent-blue-soft)',
        icon: '⏳',
        pulse: true,
    },
    FINAL_RUNNING: {
        label: 'ANALYZING…',
        bg: 'var(--offline-subtle)',
        color: 'var(--offline)',
        icon: '🔬',
        pulse: true,
    },
    FINAL_COMPLETE: {
        label: 'PREMIUM VERIFIED',
        bg: 'var(--color-success-light)',
        color: 'var(--color-success)',
        icon: '✓',
    },
    FINAL_FAILED: {
        label: 'SYNC FAILED',
        bg: 'var(--color-error-light)',
        color: 'var(--color-danger)',
        icon: '✕',
    },
    SYNC_STALE: {
        label: 'SYNC STALE',
        bg: 'var(--color-border-dark)',
        color: 'var(--color-text)',
        icon: '⏸',
    },
};

export function OfflineBadge({ status, isOnline, compact = false }: OfflineBadgeProps) {
    const cfg = STATUS_CONFIG[status] ?? STATUS_CONFIG.SYNC_PENDING;

    // If we're offline and pending, emphasise the offline status
    const label = (!isOnline && status === 'SYNC_PENDING') ? 'OFFLINE · LOCAL RESULT' : cfg.label;
    const bg = (!isOnline && status === 'SYNC_PENDING') ? 'var(--color-warning-light)' : cfg.bg;

    return (
        <span
            aria-label={`Grade status: ${label}`}
            title={`Pipeline: ${status}`}
            className="cg-components-premium-offlinebadge-1" style={{ padding: compact ? '0.15rem 0.4rem' : '0.2rem 0.6rem', fontSize: compact ? '0.6rem' : '0.7rem', backgroundColor: bg, color: cfg.color, animation: cfg.pulse ? 'pulse 1.5s ease-in-out infinite' : undefined }}
        >
            <span role="img" aria-hidden>{cfg.icon}</span>
            {!compact && label}
            {compact && status === 'FINAL_COMPLETE' && '✓'}
        </span>
    );
}

/** CSS keyframes injected once (avoids styled-components dependency). */
if (typeof document !== 'undefined') {
    const style = document.getElementById('offline-badge-style');
    if (!style) {
        const el = document.createElement('style');
        el.id = 'offline-badge-style';
        el.textContent = `
            @keyframes pulse {
                0%, 100% { opacity: 1; }
                50%       { opacity: 0.6; }
            }
        `;
        document.head.appendChild(el);
    }
}
