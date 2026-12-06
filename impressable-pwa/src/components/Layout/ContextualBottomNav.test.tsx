// The phone's bottom bar (alpha plan M2.8). Its first tab was "Dashboard", a portfolio of estimated
// values. Prices are off for the alpha, so the tab is gone and uploading a comic takes its place.
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it } from 'vitest';
import ContextualBottomNav from './ContextualBottomNav';

const open = (path: string) => render(<MemoryRouter initialEntries={[path]}><ContextualBottomNav /></MemoryRouter>);
// The bar is drawn only at phone width, by a media query a test page does not apply, so its links are asked for as hidden.
const links = () => screen.getAllByRole('link', { hidden: true });

it('has no dashboard of values, and starts with uploading a comic', () => {
    open('/collection/list');
    expect(links().map(link => link.textContent)).toEqual(['Upload', 'Collection', 'Wantlist', 'History', 'Settings']);
    expect(links()[0]).toHaveAttribute('href', '/scan');
    expect(screen.queryByRole('link', { name: 'Dashboard', hidden: true })).toBeNull();
});

// "Guides" opened the tools directory, not guides, and three of its targets are dealer-only (M2.9).
it('keeps its own tabs while uploading, without a Guides tab that is not guides', () => {
    open('/scan');
    expect(links().map(link => link.textContent)).toEqual(['Capture', 'History', 'Settings']);
});
