// Help in Settings (alpha plan M2.11): where to report a problem, and the one support address when
// the server has one.
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { HelpCard } from './HelpCard';

const support = vi.hoisted(() => ({ email: null as string | null }));
vi.mock('../../hooks/useAccountCapabilities', () => ({ useAccountCapabilities: () => ({ dealerImport: false, supportEmail: support.email }) }));

const open = () => render(<MemoryRouter><HelpCard /></MemoryRouter>);
beforeEach(() => { support.email = null; });

describe('Help in Settings', () => {
    it('says where a problem with a comic is reported, and links to the comics', () => {
        open();
        const card = screen.getByRole('region', { name: 'Help' });
        expect(card).toHaveTextContent('Report a problem');
        expect(card).toHaveTextContent('result');
        expect(screen.getByRole('link', { name: 'Open your comics' })).toHaveAttribute('href', '/history');
        expect(card.querySelector('a[href^="mailto:"]')).toBeNull();          // no address is made up
    });

    it('gives the support address when there is one', () => {
        support.email = 'help@gradecast.example';
        open();
        expect(screen.getByRole('link', { name: 'help@gradecast.example' })).toHaveAttribute('href', 'mailto:help@gradecast.example');
    });
});
