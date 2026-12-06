import type { ReactNode } from 'react';

/**
 * Halftone-style empty state illustration (line-art, not photography).
 * Uses inline SVG so no external image files are needed.
 * Designed for the comic-noir dark theme: thin strokes on bg-0, accent-ink highlights.
 */

export type EmptyStateVariant = 'collection' | 'wantlist' | 'history';

export interface EmptyStateProps {
    variant: EmptyStateVariant;
    /** Optional override for the heading copy. Defaults are wired per variant. */
    title?: string;
    /** Optional CTA node rendered beneath the heading. */
    action?: ReactNode;
    /** Optional className passthrough. */
    className?: string;
}

const DEFAULT_COPY: Record<EmptyStateVariant, string> = {
    collection: "Start by scanning your first comic.",
    wantlist: "Add comics you're hunting for.",
    history: "No scans yet. Your audit trail will appear here.",
};

/**
 * A single comic-panel line-art illustration rendered as inline SVG.
 * Halftone dot fill is applied via a <pattern> so it tiles without an asset.
 * Stroke color uses currentColor so callers can theme via wrapper color.
 */
function HalftonePanel() {
    return (
        <svg
            width="120"
            height="120"
            viewBox="0 0 120 120"
            fill="none"
            xmlns="http://www.w3.org/2000/svg"
            aria-hidden="true"
            role="presentation"
            style={{ display: 'block', margin: '0 auto 16px', opacity: 0.7 }}
        >
            <defs>
                <pattern id="empty-halftone" width="6" height="6" patternUnits="userSpaceOnUse">
                    <circle cx="3" cy="3" r="1.1" fill="currentColor" opacity="0.4" />
                </pattern>
            </defs>
            {/* Panel frame */}
            <rect
                x="18"
                y="14"
                width="84"
                height="92"
                rx="6"
                stroke="currentColor"
                strokeWidth="1.5"
                opacity="0.55"
            />
            {/* Halftone fill inside panel */}
            <rect x="20" y="16" width="80" height="88" rx="5" fill="url(#empty-halftone)" />
            {/* Comic burst/star in center */}
            <path
                d="M60 38 L64 52 L78 50 L66 58 L72 72 L60 64 L48 72 L54 58 L42 50 L56 52 Z"
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinejoin="round"
                opacity="0.75"
            />
            {/* Caption line */}
            <line x1="30" y1="86" x2="90" y2="86" stroke="currentColor" strokeWidth="1.2" opacity="0.4" />
            <line x1="30" y1="92" x2="74" y2="92" stroke="currentColor" strokeWidth="1.2" opacity="0.3" />
        </svg>
    );
}

/**
 * Wantlist variant: a bookmark/star motif instead of a panel.
 */
function HalftoneBookmark() {
    return (
        <svg
            width="120"
            height="120"
            viewBox="0 0 120 120"
            fill="none"
            xmlns="http://www.w3.org/2000/svg"
            aria-hidden="true"
            role="presentation"
            style={{ display: 'block', margin: '0 auto 16px', opacity: 0.7 }}
        >
            <defs>
                <pattern id="empty-halftone-want" width="6" height="6" patternUnits="userSpaceOnUse">
                    <circle cx="3" cy="3" r="1.1" fill="currentColor" opacity="0.4" />
                </pattern>
            </defs>
            {/* Bookmark outline */}
            <path
                d="M40 16 H80 V104 L60 88 L40 104 Z"
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinejoin="round"
                opacity="0.6"
            />
            <path
                d="M42 18 H78 V100 L60 85 L42 100 Z"
                fill="url(#empty-halftone-want)"
            />
            {/* Copper star */}
            <path
                d="M60 36 L64 50 L78 48 L67 57 L72 71 L60 63 L48 71 L53 57 L42 48 L56 50 Z"
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinejoin="round"
                opacity="0.75"
            />
        </svg>
    );
}

/**
 * History variant: a clock/log motif.
 */
function HalftoneClock() {
    return (
        <svg
            width="120"
            height="120"
            viewBox="0 0 120 120"
            fill="none"
            xmlns="http://www.w3.org/2000/svg"
            aria-hidden="true"
            role="presentation"
            style={{ display: 'block', margin: '0 auto 16px', opacity: 0.7 }}
        >
            <defs>
                <pattern id="empty-halftone-hist" width="6" height="6" patternUnits="userSpaceOnUse">
                    <circle cx="3" cy="3" r="1.1" fill="currentColor" opacity="0.4" />
                </pattern>
            </defs>
            <circle cx="60" cy="60" r="40" stroke="currentColor" strokeWidth="1.5" opacity="0.55" />
            <circle cx="60" cy="60" r="38" fill="url(#empty-halftone-hist)" />
            {/* Tick marks */}
            {[0, 30, 60, 90, 120, 150, 180, 210, 240, 270, 300, 330].map((deg) => {
                const rad = (deg * Math.PI) / 180;
                const x1 = 60 + Math.sin(rad) * 36;
                const y1 = 60 - Math.cos(rad) * 36;
                const x2 = 60 + Math.sin(rad) * 40;
                const y2 = 60 - Math.cos(rad) * 40;
                return (
                    <line
                        key={deg}
                        x1={x1}
                        y1={y1}
                        x2={x2}
                        y2={y2}
                        stroke="currentColor"
                        strokeWidth="1"
                        opacity="0.4"
                    />
                );
            })}
            {/* Hands */}
            <line x1="60" y1="60" x2="60" y2="38" stroke="currentColor" strokeWidth="1.8" opacity="0.7" />
            <line x1="60" y1="60" x2="78" y2="60" stroke="currentColor" strokeWidth="1.5" opacity="0.6" />
            <circle cx="60" cy="60" r="2.5" fill="currentColor" opacity="0.7" />
        </svg>
    );
}

function Illustration({ variant }: { variant: EmptyStateVariant }) {
    switch (variant) {
        case 'wantlist':
            return <HalftoneBookmark />;
        case 'history':
            return <HalftoneClock />;
        case 'collection':
        default:
            return <HalftonePanel />;
    }
}

export function EmptyState({ variant, title, action, className }: EmptyStateProps) {
    const heading = title ?? DEFAULT_COPY[variant];
    return (
        <div
            className={className}
            style={{
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                justifyContent: 'center',
                textAlign: 'center',
                padding: '2.5rem 1rem',
                color: 'var(--text-secondary)',
                minHeight: '240px',
            }}
            role="status"
        >
            <Illustration variant={variant} />
            <p
                style={{
                    margin: 0,
                    fontSize: '0.95rem',
                    maxWidth: '320px',
                    lineHeight: 1.5,
                }}
            >
                {heading}
            </p>
            {action && <div style={{ marginTop: '1rem' }}>{action}</div>}
        </div>
    );
}

export default EmptyState;