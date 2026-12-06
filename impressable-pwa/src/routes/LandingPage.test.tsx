// The first page a signed-out person sees (alpha plan M2.9: nothing a tester can reach is a stub).
//
// It was a marketing page for a product the alpha is not: "real-time market data", an "AI ROI
// calculator", pressing prices, marketplace listings "with AI-powered descriptions and pricing",
// availability notifications. Nine of its links went nowhere, and others went to pages an ordinary
// account cannot open. It now says what the alpha does, and offers the two things a visitor can do.
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { LandingPage } from './LandingPage';

const auth = vi.hoisted(() => ({ user: null as { userId: string } | null, loading: false }));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => auth }));

const open = () => render(<MemoryRouter initialEntries={['/']}><Routes>
    <Route path="/" element={<LandingPage />} />
    <Route path="/collection/list" element={<h1>My collection</h1>} />
</Routes></MemoryRouter>);
const hrefs = () => screen.getAllByRole('link').map(link => link.getAttribute('href'));

beforeEach(() => { auth.user = null; auth.loading = false; });

describe('the page a signed-out visitor sees', () => {
    it('offers signing in and joining with an invite code, and nothing that goes nowhere', () => {
        open();
        expect(screen.getByRole('link', { name: 'Sign in' })).toHaveAttribute('href', '/auth');
        expect(screen.getByRole('link', { name: 'I have an invite code' })).toHaveAttribute('href', '/auth?mode=signup');
        expect(hrefs()).not.toContain('#');
        expect(document.querySelectorAll('button').length).toBe(0);            // no control without a destination
    });

    it('links only to pages a visitor can open', () => {
        open();
        const allowed = new Set(['/auth', '/auth?mode=signup', '/legal/terms', '/legal/privacy']);
        expect(hrefs().filter(href => !allowed.has(href ?? ''))).toEqual([]);
        expect(hrefs()).toContain('/legal/terms');
        expect(hrefs()).toContain('/legal/privacy');
    });

    it('says what the alpha does and claims nothing it does not do', () => {
        open();
        const text = document.body.textContent ?? '';
        expect(text).toMatch(/photograph/i);
        expect(text).toMatch(/you check/i);
        expect(text).toMatch(/not a certified grade/i);
        expect(text).toMatch(/invite/i);
        expect(text).not.toMatch(/market data|ROI|pressing|pricing|price|dealer|marketplace|notified|AI-powered|real-time/i);
    });

    it('names the kinds of damage it does not look for yet', () => {
        open();
        expect(document.body.textContent).toMatch(/stains, foxing, surface wear, fading and water damage/i);
    });
});

describe('a signed-in person', () => {
    it('is taken to their collection', async () => {
        auth.user = { userId: 'tester' };
        open();
        expect(await screen.findByRole('heading', { name: 'My collection' })).toBeInTheDocument();
    });
});
