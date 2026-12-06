/**
 * DisambiguationPanel
 *
 * Displays grouped comic ID candidates returned by POST /comics/resolve.
 * Groups are collapsible and sorted by series_start_year (newest first).
 * Each candidate shows confidence bar + "why" tooltip + Select button.
 */

import { useState } from 'react';
import type { ResolveResponse, CandidateItem, CandidateGroup } from '../../types/comicId';

// ---------------------------------------------------------------------------
// Props
// ---------------------------------------------------------------------------

interface DisambiguationPanelProps {
    response: ResolveResponse;
    onSelect: (catalogId: string, item: CandidateItem) => void;
    onClose: () => void;
    /** Show escalation progress banner */
    isRefining?: boolean;
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const FORMAT_LABELS: Record<string, string> = {
    regular: '',
    annual: 'Annual',
    facsimile: 'Facsimile',
    reprint: 'Reprint',
    special: 'Special',
};

function ConfidenceBar({ value }: { value: number }) {
    const pct = Math.round(value * 100);
    const color = value >= 0.70 ? 'var(--color-success)' : value >= 0.45 ? 'var(--accent-yellow)' : 'var(--color-danger)';
    return (
        <div className="cg-components-comicid-disambiguationpanel-1" >
            <div className="cg-components-comicid-disambiguationpanel-2" >
                <div className="cg-components-comicid-disambiguationpanel-3" style={{ width: `${pct}%`, backgroundColor: color }} />
            </div>
            <span className="cg-components-comicid-disambiguationpanel-4" >
                {pct}%
            </span>
        </div>
    );
}

function WhyTooltip({ reasons }: { reasons: string[] }) {
    const [show, setShow] = useState(false);
    if (!reasons.length) return null;
    return (
        <span
            className="cg-components-comicid-disambiguationpanel-5"
            onMouseEnter={() => setShow(true)}
            onMouseLeave={() => setShow(false)}
        >
            <span className="cg-components-comicid-disambiguationpanel-6" >
                why?
            </span>
            {show && (
                <div className="cg-components-comicid-disambiguationpanel-7" >
                    <ul className="cg-components-comicid-disambiguationpanel-8" >
                        {reasons.map((r, i) => <li key={i}>{r}</li>)}
                    </ul>
                </div>
            )}
        </span>
    );
}

function CandidateRow({
    item,
    onSelect,
}: {
    item: CandidateItem;
    onSelect: () => void;
}) {
    const yearPart = item.series_start_year ? ` (${item.series_start_year})` : '';
    const formatLabel = FORMAT_LABELS[item.format] || item.format;
    const variantLabel = item.variant ? ` · ${item.variant}` : '';

    return (
        <div className="cg-components-comicid-disambiguationpanel-9" >
            <div className="cg-components-comicid-disambiguationpanel-10" >
                <div className="cg-components-comicid-disambiguationpanel-11" >
                    <span className="cg-components-comicid-disambiguationpanel-12" >
                        {item.series_name}{yearPart} #{item.issue_number}
                    </span>
                    {formatLabel && (
                        <span className="cg-components-comicid-disambiguationpanel-13" >
                            {formatLabel}
                        </span>
                    )}
                    {variantLabel && (
                        <span className="cg-components-comicid-disambiguationpanel-14" >{variantLabel}</span>
                    )}
                </div>
                <div className="cg-components-comicid-disambiguationpanel-15" >
                    <span className="cg-components-comicid-disambiguationpanel-16" >{item.publisher}</span>
                    {item.cover_date && (
                        <span className="cg-components-comicid-disambiguationpanel-17" >{item.cover_date}</span>
                    )}
                    <ConfidenceBar value={item.confidence} />
                    <WhyTooltip reasons={item.why} />
                </div>
            </div>
            <button
                onClick={onSelect}
                className="cg-components-comicid-disambiguationpanel-18"
            >
                Select
            </button>
        </div>
    );
}

function GroupBlock({
    group,
    onSelect,
    defaultOpen,
}: {
    group: CandidateGroup;
    onSelect: (item: CandidateItem) => void;
    defaultOpen: boolean;
}) {
    const [open, setOpen] = useState(defaultOpen);

    return (
        <div className="cg-components-comicid-disambiguationpanel-19" >
            <button
                onClick={() => setOpen(!open)}
                className="cg-components-comicid-disambiguationpanel-20"
            >
                <span className="cg-components-comicid-disambiguationpanel-21" >
                    {group.group_key}
                </span>
                <span className="cg-components-comicid-disambiguationpanel-22" >
                    <span className="cg-components-comicid-disambiguationpanel-23" >
                        {group.items.length} match{group.items.length !== 1 ? 'es' : ''}
                    </span>
                    <span className="cg-components-comicid-disambiguationpanel-24" >{open ? '▲' : '▼'}</span>
                </span>
            </button>
            {open && (
                <div>
                    {group.items.map((item) => (
                        <CandidateRow
                            key={item.comic_catalog_id}
                            item={item}
                            onSelect={() => onSelect(item)}
                        />
                    ))}
                </div>
            )}
        </div>
    );
}

// ---------------------------------------------------------------------------
// Main panel
// ---------------------------------------------------------------------------

export function DisambiguationPanel({
    response,
    onSelect,
    onClose,
    isRefining = false,
}: DisambiguationPanelProps) {
    const hasResults = response.groups.length > 0;

    return (
        <div className="cg-components-comicid-disambiguationpanel-25" >
            {/* Header */}
            <div className="cg-components-comicid-disambiguationpanel-26" >
                <div>
                    <span className="cg-components-comicid-disambiguationpanel-27" >
                        {hasResults
                            ? `${response.candidate_count} candidate${response.candidate_count !== 1 ? 's' : ''} in ${response.groups.length} group${response.groups.length !== 1 ? 's' : ''}`
                            : 'No catalog matches found'}
                    </span>
                    <span className="cg-components-comicid-disambiguationpanel-28" >
                        — select the correct edition
                    </span>
                </div>
                <button
                    onClick={onClose}
                    className="cg-components-comicid-disambiguationpanel-29"
                    aria-label="Close disambiguation panel"
                >
                    ✕
                </button>
            </div>

            {/* Escalation banner */}
            {isRefining && (
                <div className="cg-components-comicid-disambiguationpanel-30" >
                    ⟳ Refining matches using image analysis…
                </div>
            )}

            {response.escalation.triggered && !isRefining && response.escalation.providers_used.length > 1 && (
                <div className="cg-components-comicid-disambiguationpanel-31" >
                    ✓ Enhanced with {response.escalation.providers_used.slice(1).join(' + ')}
                </div>
            )}

            {/* Groups */}
            <div className="cg-components-comicid-disambiguationpanel-32" >
                {!hasResults ? (
                    <div className="cg-components-comicid-disambiguationpanel-33" >
                        <p className="cg-components-comicid-disambiguationpanel-34" >No matches in the local catalog.</p>
                        <p className="cg-components-comicid-disambiguationpanel-35" >
                            GCD database may not be available, or the title/issue doesn't match.
                            You can still continue without a catalog ID.
                        </p>
                    </div>
                ) : (
                    response.groups.map((group, idx) => (
                        <GroupBlock
                            key={group.group_key}
                            group={group}
                            onSelect={(item) => onSelect(item.comic_catalog_id, item)}
                            defaultOpen={idx === 0}
                        />
                    ))
                )}
            </div>

            {/* Footer */}
            <div className="cg-components-comicid-disambiguationpanel-36" >
                <button
                    onClick={onClose}
                    className="cg-components-comicid-disambiguationpanel-37"
                >
                    Skip — continue without catalog ID
                </button>
            </div>
        </div>
    );
}
