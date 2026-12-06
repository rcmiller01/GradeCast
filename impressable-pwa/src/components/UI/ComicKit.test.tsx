import { render, screen } from '@testing-library/react';
import { Calculator, Sparkles } from 'lucide-react';
import { describe, expect, it, vi } from 'vitest';
import { IconTile, NumberedCard, PremiumUpsellCard, ProTipBanner, SectionHeading, StatusPill } from '.';

describe('comic UI kit', () => {
  it('renders StatusPill', () => {
    render(<StatusPill accentLane="blue">Listed</StatusPill>);
    expect(screen.getByText('Listed')).toHaveClass('accent-blue');
  });

  it('renders SectionHeading', () => {
    render(<SectionHeading overline="Toolkit" title="Tools Directory" />);
    expect(screen.getByRole('heading', { name: 'Tools Directory' })).toBeInTheDocument();
  });

  it('renders IconTile', () => {
    const { container } = render(<IconTile icon={<Calculator />} accentLane="purple" />);
    expect(container.querySelector('.icon-tile')).toHaveClass('accent-purple');
  });

  it('renders NumberedCard', () => {
    render(<NumberedCard number="01" title="ROI Calculator" description="Estimate returns." features={['Live pricing']} icon={<Calculator />} actionLabel="Open tool" />);
    expect(screen.getByRole('button', { name: 'Open tool' })).toBeInTheDocument();
  });

  it('renders and dismisses ProTipBanner', () => {
    const onDismiss = vi.fn();
    render(<ProTipBanner onDismiss={onDismiss}>Use recent sales.</ProTipBanner>);
    screen.getByRole('button', { name: 'Dismiss pro tip' }).click();
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it('renders PremiumUpsellCard', () => {
    render(<PremiumUpsellCard title="Go premium" />);
    expect(screen.getByRole('heading', { name: 'Go premium' })).toBeInTheDocument();
  });
});
