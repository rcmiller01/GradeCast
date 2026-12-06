import {
    BookOpenCheck,
    Calculator,
    CircleHelp,
    FileSearch,
    ListChecks,
    LockKeyhole,
} from 'lucide-react';
import type { ReactNode } from 'react';

import { IconTile, SectionHeading, StatusPill } from '../UI';
import type { FinalPremiumResult, SyncStatus } from '../../types/premiumJob';
import {
    buildGradingJourney,
    buildPageQuality,
    normalizePremiumResult,
    type JourneyStatus,
    type NormalizedPremiumResult,
} from './premiumResultsModel';
import './PremiumResults.css';

export interface GradingJourneyProps {
    result?: FinalPremiumResult | NormalizedPremiumResult | null;
    jobStatus?: SyncStatus;
}

const icons: Record<string, ReactNode> = {
    identify: <BookOpenCheck />,
    compare: <FileSearch />,
    assess: <ListChecks />,
    calculate: <Calculator />,
    confirm: <LockKeyhole />,
};

const statusLanes: Record<JourneyStatus, 'teal' | 'blue' | 'purple' | 'danger'> = {
    complete: 'teal',
    partial: 'blue',
    unavailable: 'purple',
    failed: 'danger',
};

export function GradingJourney({
    result,
    jobStatus = 'FINAL_COMPLETE',
}: GradingJourneyProps) {
    const normalized = 'isLegacy' in (result ?? {})
        ? result as NormalizedPremiumResult
        : normalizePremiumResult(result as FinalPremiumResult | null | undefined);
    const steps = buildGradingJourney(normalized, jobStatus);
    const pageQuality = buildPageQuality(normalized);

    return (
        <section className="premium-results__section grading-journey" aria-labelledby="grading-journey-title">
            <SectionHeading
                id="grading-journey-title"
                overline="How this result was built"
                title="Grading journey"
                description="Each status reflects evidence present in this result. Missing modalities stay visible."
            />

            <ol className="grading-journey__steps">
                {steps.map((step, index) => (
                    <li
                        className={`grading-journey__step grading-journey__step--${step.status}`}
                        data-status={step.status}
                        key={step.key}
                    >
                        <div className="grading-journey__marker">
                            <span className="grading-journey__number">{String(index + 1).padStart(2, '0')}</span>
                            <IconTile icon={icons[step.key]} accentLane={statusLanes[step.status]} size="sm" />
                        </div>
                        <div className="grading-journey__copy">
                            <div className="grading-journey__title-row">
                                <h3>{step.title}</h3>
                                <StatusPill accentLane={statusLanes[step.status]}>
                                    {step.status}
                                </StatusPill>
                            </div>
                            <p>{step.summary}</p>
                        </div>
                    </li>
                ))}
            </ol>

            <article
                className={`page-quality-step page-quality-step--${pageQuality.status}`}
                data-testid="page-quality-step"
                data-status={pageQuality.status}
            >
                <IconTile
                    icon={<CircleHelp />}
                    accentLane={statusLanes[pageQuality.status]}
                    size="sm"
                />
                <div>
                    <span className="page-quality-step__eyebrow">Capture modality</span>
                    <h3>Page quality</h3>
                    <p>{pageQuality.summary}</p>
                </div>
                <StatusPill accentLane={statusLanes[pageQuality.status]}>
                    {pageQuality.label}
                </StatusPill>
            </article>
        </section>
    );
}

export default GradingJourney;
