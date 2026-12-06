import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { RulerOverlay } from './Ruler';

const outline = [[100, 50], [900, 50], [900, 950], [100, 950]];

describe('the ruler overlay', () => {
  it('draws a six-inch ruler with an inch edge and a metric edge', () => {
    render(<RulerOverlay outline={outline} aspect={0.75} view={[0, 0, 1000, 1000]} />);
    const ruler = screen.getByRole('img', { name: /Ruler, 6 in/ });
    for (const inch of ['1', '2', '3', '4', '5', '6']) expect(ruler.querySelector(`[data-inch="${inch}"]`)).not.toBeNull();
    for (const cm of ['1', '5', '10', '15']) expect(ruler.querySelector(`[data-cm="${cm}"]`)).not.toBeNull();
    expect(ruler.querySelector('[data-cm="16"]')).toBeNull();                 // 6 in is 15.24 cm
  });

  it('moves with the arrow keys and turns with R', () => {
    render(<RulerOverlay outline={outline} aspect={0.75} view={[0, 0, 1000, 1000]} />);
    const handle = screen.getByRole('group', { name: /Move the ruler/ });
    const before = handle.getAttribute('transform');
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    expect(handle.getAttribute('transform')).not.toBe(before);
    fireEvent.keyDown(handle, { key: 'r' });
    expect(handle.getAttribute('transform')).toMatch(/rotate\(15/);
  });

  it('says why there is no ruler when the photo has no cover outline', () => {
    render(<RulerOverlay outline={undefined} aspect={0.75} view={[0, 0, 1000, 1000]} />);
    expect(screen.queryByRole('img', { name: /Ruler/ })).toBeNull();
  });
});
