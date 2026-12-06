import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { AuditImageViewport } from './AuditImageViewport';

vi.mock('./Scan/DefectOverlayCanvas', () => ({ DefectOverlayCanvas: () => <canvas data-testid="photo" width={750} height={1000} /> }));

const props = { imageUrl: 'blob:x', defects: [], selectedIds: [], onDefectClick: () => {}, mode: 'select' as const };

describe('the full editor ruler', () => {
  it('shows and hides a ruler over the photo', () => {
    render(<AuditImageViewport {...props} coverOutline={[[100, 50], [900, 50], [900, 950], [100, 950]]} />);
    fireEvent.click(screen.getByRole('button', { name: 'Show ruler' }));
    expect(screen.getByRole('img', { name: /Ruler, 6 in/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Hide ruler' }));
    expect(screen.queryByRole('img', { name: /Ruler/ })).toBeNull();
  });

  it('turns the ruler off where the photo has no cover outline', () => {
    render(<AuditImageViewport {...props} />);
    expect(screen.getByRole('button', { name: 'Show ruler' })).toBeDisabled();
  });
});
