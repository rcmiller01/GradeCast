import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';
import { describe, it, expect } from 'vitest';
import { PricingDisplay } from './PricingDisplay';
import { RoiResult } from '../../types/roi';

describe('PricingDisplay', () => {
    const baseRoi: RoiResult = {
        currentValue: 100,
        potentialValue: 300,
        estimatedProfit: 150,
        priceSource: 'static',
        recommendation: 'slab_candidate',
        isStale: false,
        currentGrade: '9.0',
        potentialGrade: '9.8',
        reasoningTags: []
    };

    it('renders static pricing correctly', () => {
        render(<PricingDisplay roi={baseRoi} />);

        expect(screen.getByText('Static Price')).toBeInTheDocument();
        expect(screen.getByText('$100.00')).toBeInTheDocument();
        expect(screen.getByText('$300.00')).toBeInTheDocument();
        expect(screen.getByText('$150.00')).toBeInTheDocument();
        expect(screen.queryByText(/out of date/i)).not.toBeInTheDocument();
    });

    it('renders live pricing correctly', () => {
        render(<PricingDisplay roi={{ ...baseRoi, priceSource: 'live' }} />);

        expect(screen.getByText('Live Price')).toBeInTheDocument();
    });

    it('renders mixed pricing correctly', () => {
        render(<PricingDisplay roi={{ ...baseRoi, priceSource: 'mixed' }} />);

        expect(screen.getByText('Mixed Pricing')).toBeInTheDocument();
    });

    it('shows stale warning when isStale is true', () => {
        render(<PricingDisplay roi={{ ...baseRoi, priceSource: 'live', isStale: true }} />);

        expect(screen.getByText(/Price data may be out of date/i)).toBeInTheDocument();
    });

    it('renders no data state correctly', () => {
        render(<PricingDisplay roi={{ ...baseRoi, priceSource: 'none' }} />);

        expect(screen.getByText('No price data available for this issue/grade.')).toBeInTheDocument();
        expect(screen.queryByText('$100.00')).not.toBeInTheDocument();
    });

    it('renders recommendation badge', () => {
        render(<PricingDisplay roi={baseRoi} />);

        expect(screen.getByText('slab candidate')).toBeInTheDocument();
    });
});
