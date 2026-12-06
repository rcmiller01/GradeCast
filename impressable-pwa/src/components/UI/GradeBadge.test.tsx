import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import GradeBadge from './GradeBadge';
import { GradeBadge as KitGradeBadge } from './Badge';
import { parseGradeScale, setGradeScale } from '../../api/gradeScale';

const SCALE = parseGradeScale({
  version: 1,
  rungs: [
    { grade: 10, grade_str: '10.0', label: 'Gem Mint', short: 'GM' },
    { grade: 9.8, grade_str: '9.8', label: 'Near Mint/Mint', short: 'NM/M' },
    { grade: 7.5, grade_str: '7.5', label: 'Very Fine-', short: 'VF-' },
    { grade: 0.5, grade_str: '0.5', label: 'Poor', short: 'PR' },
  ],
})!;

beforeEach(() => { localStorage.clear(); setGradeScale(SCALE); });
afterEach(() => setGradeScale(null));

describe('GradeBadge pill with the served scale', () => {
  it('prints the served short label beside the number, sets the band, and speaks the full name', () => {
    const { container } = render(<GradeBadge grade={7.5} source="ai" />);
    const badge = container.querySelector('.grade-badge') as HTMLElement;
    expect(badge.dataset.band).toBe('4');
    expect(screen.getByText('7.5')).toBeTruthy();
    expect(screen.getByText('VF-')).toBeTruthy();
    expect(badge.getAttribute('aria-label')).toBe('AI grade 7.5, Very Fine-');
  });

  it('prints the label at every size', () => {
    for (const size of ['small', 'large', 'hero'] as const) {
      const { unmount } = render(<GradeBadge grade={9.8} size={size} />);
      expect(screen.getByText('NM/M')).toBeTruthy();
      unmount();
    }
  });

  it('shows RAW with no band, and a dash with no label when ungraded or blocked', () => {
    const raw = render(<GradeBadge grade={9.0} source="raw" />);
    expect(screen.getByText('RAW')).toBeTruthy();
    expect((raw.container.querySelector('.grade-badge') as HTMLElement).dataset.band).toBeUndefined();
    raw.unmount();
    const none = render(<GradeBadge grade={null} />);
    expect(none.container.querySelector('.grade-badge__label')).toBeNull();
    expect(screen.getByText('—')).toBeTruthy();
    none.unmount();
    const blocked = render(<GradeBadge grade={8} source="blocked" />);
    expect(blocked.container.querySelector('.grade-badge__label')).toBeNull();
  });

  it('a grade under the lowest rung gets no label rather than a made-up one', () => {
    const { container } = render(<GradeBadge grade={0.2} />);
    expect(container.querySelector('.grade-badge__label')).toBeNull();
  });
});

describe('GradeBadge pill without the scale', () => {
  it('prints the number alone and invents no label, then adds it when the scale arrives', () => {
    setGradeScale(null);
    const { container } = render(<GradeBadge grade={9.8} />);
    expect(container.querySelector('.grade-badge__label')).toBeNull();
    expect(container.querySelector('.grade-badge')?.getAttribute('aria-label')).toBe('Grade 9.8');
    act(() => setGradeScale(SCALE));
    expect(screen.getByText('NM/M')).toBeTruthy();
  });
});

describe('badge-kit GradeBadge', () => {
  it('shows the served full name, and nothing before the scale loads', () => {
    const withScale = render(<KitGradeBadge grade={9.8} />);
    expect(screen.getByText('Near Mint/Mint')).toBeTruthy();
    withScale.unmount();
    setGradeScale(null);
    const without = render(<KitGradeBadge grade={9.8} />);
    expect(without.container.querySelector('.grade-label')).toBeNull();
  });
});
