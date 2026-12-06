import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { AuditImageViewport } from './AuditImageViewport';

vi.mock('./Scan/DefectOverlayCanvas', () => ({DefectOverlayCanvas: () => <canvas data-testid="comic-canvas" />}));

describe('audit image magnification', () => {
  it('zooms the image container without changing review data and resets with Fit width', () => {
    const onDefectUpdate=vi.fn();
    render(<AuditImageViewport imageUrl="/synthetic.png" defects={[]} mode="select" onDefectUpdate={onDefectUpdate} />);
    const viewport=screen.getByRole('region',{name:'Comic image viewport'});
    expect(screen.getByRole('button',{name:'Zoom out'})).toBeDisabled();
    fireEvent.click(screen.getByRole('button',{name:'Zoom in'}));
    expect(screen.getByLabelText('Image zoom')).toHaveTextContent('125%');
    expect(viewport.querySelector('.audit-canvas-surface')).toHaveStyle({width:'125%'});
    viewport.scrollTop=80; viewport.scrollLeft=50;
    fireEvent.click(screen.getByRole('button',{name:'Fit width'}));
    expect(screen.getByLabelText('Image zoom')).toHaveTextContent('100%');
    expect(viewport.scrollTop).toBe(0); expect(viewport.scrollLeft).toBe(0);
    expect(onDefectUpdate).not.toHaveBeenCalled();
  });

  it('bounds magnification and resets for a different captured view', () => {
    const page=render(<AuditImageViewport key="front" imageUrl="/front.png" defects={[]} mode="draw" />);
    for(let i=0;i<20;i++) fireEvent.click(screen.getByRole('button',{name:'Zoom in'}));
    expect(screen.getByLabelText('Image zoom')).toHaveTextContent('400%');
    expect(screen.getByRole('button',{name:'Zoom in'})).toBeDisabled();
    fireEvent.click(screen.getByRole('button',{name:'Zoom out'}));
    expect(screen.getByLabelText('Image zoom')).toHaveTextContent('375%');
    page.rerender(<AuditImageViewport key="back" imageUrl="/back.png" defects={[]} mode="draw" />);
    expect(screen.getByLabelText('Image zoom')).toHaveTextContent('100%');
  });
});
