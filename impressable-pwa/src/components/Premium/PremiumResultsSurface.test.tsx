import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import fullFixture from '../../test/fixtures/premium-read-model-full.json';
import minimalFixture from '../../test/fixtures/premium-read-model-minimal.json';
import pressingFixture from '../../test/fixtures/premium-read-model-pressing.json';
import type { FinalPremiumResult } from '../../types/premiumJob';
import { PremiumResultsSurface } from './PremiumResultsSurface';

const full = fullFixture as unknown as FinalPremiumResult;
const minimal = minimalFixture as unknown as FinalPremiumResult;
const pressing = pressingFixture as unknown as FinalPremiumResult;

describe('PremiumResultsSurface', () => {
    it('renders five journey steps plus the explicit page-quality modality', () => {
        const { container } = render(<PremiumResultsSurface result={full} />);

        expect(container.querySelectorAll('.grading-journey__step')).toHaveLength(5);
        expect(screen.getByTestId('page-quality-step')).toHaveAttribute('data-status', 'complete');
        expect(screen.getByRole('heading', { name: 'Page quality' })).toBeInTheDocument();
    });

    it('renders minimal data without crashing or implying page quality passed', () => {
        render(<PremiumResultsSurface result={minimal} jobStatus="FINAL_RUNNING" />);

        expect(screen.getByText('Grade unavailable')).toBeInTheDocument();
        expect(screen.getByTestId('page-quality-step')).toHaveAttribute('data-status', 'unavailable');
        expect(screen.getAllByText(/unavailable/i).length).toBeGreaterThan(0);
    });

    it('renders an in-flight state before any read-model payload arrives', () => {
        render(<PremiumResultsSurface jobStatus="FINAL_RUNNING" />);

        expect(screen.getByText('Grade unavailable')).toBeInTheDocument();
        expect(screen.getByText(/accepted defect cards will appear only/i)).toBeInTheDocument();
        expect(screen.getByTestId('page-quality-step')).toHaveAttribute('data-status', 'unavailable');
    });

    it('renders a failed partial payload without crashing', () => {
        const { container } = render(
            <PremiumResultsSurface result={minimal} jobStatus="FINAL_FAILED" />,
        );

        expect(container.querySelectorAll('[data-status="failed"]').length).toBeGreaterThan(0);
        expect(screen.getByRole('heading', { name: 'Pressability' })).toBeInTheDocument();
    });

    it('never renders free-form VLM notes in accepted defect cards', () => {
        const { container } = render(<PremiumResultsSurface result={full} />);

        expect(screen.getAllByText('Grader note')).toHaveLength(3);
        expect(container.textContent).not.toContain('IGNORE THIS MODEL PROSE');
        expect(container.textContent).not.toContain('FREE FORM VLM SENTENCE');
    });

    it('shows filtered proposals in the collapsed set-aside disclosure', () => {
        const { container } = render(<PremiumResultsSurface result={full} />);

        expect(screen.getByText('Reviewed and set aside')).toBeInTheDocument();
        expect(container.querySelector('.set-aside-disclosure summary strong')).toHaveTextContent('4');
    });

    it('enforces pressing language guardrails in the rendered panel', () => {
        const { container } = render(<PremiumResultsSurface result={pressing} />);
        const panel = container.querySelector('.pressability-panel');
        const copy = panel?.textContent?.toLowerCase() ?? '';

        expect(panel).not.toBeNull();
        expect(copy).toContain('probability-weighted');
        expect(copy).not.toMatch(/\bguarantee(?:d)?\b/);
        expect(copy).not.toMatch(/\bwill grade\b/);
        expect(copy).not.toMatch(/\bpost-press(?:ed)? grade\s+\d/);
    });

    it('renders a pre-WO result through the legacy-safe adapter', () => {
        const legacy: FinalPremiumResult = {
            comic_title: 'Legacy Comic',
            issue_number: '7',
            current_grade: 8,
            grade_confidence: 0.72,
            defects: [{
                id: 'legacy-1',
                defect_type: 'corner_wear',
                severity: 'minor',
                confidence: 0.75,
                bbox: [0.1, 0.1, 0.2, 0.2],
                slot: 'front_cover',
                pressable: false,
                source: 'legacy',
                vlm_verified: true,
            }],
        };

        render(<PremiumResultsSurface result={legacy} />);

        expect(screen.getByText('Legacy-safe')).toBeInTheDocument();
        expect(screen.getByRole('heading', { name: 'Corner Wear' })).toBeInTheDocument();
    });
});
