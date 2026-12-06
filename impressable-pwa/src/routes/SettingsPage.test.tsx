// Settings for an ordinary account (alpha plan M2.9): "account, books left on your key, training
// choice, export, delete account, appearance", and nothing that is a stub.
//
// Until now the page also showed every account the node's own panels: a privacy mode and a pricing form
// read from an operator-only route (so they showed "unavailable"), a price-list upload that answered
// "Not found", a support panel that called a working server "offline", and a key box for a key that
// grading does not use yet.
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SettingsPage } from './SettingsPage';

const dealer = vi.hoisted(() => ({ value: false }));
const node = vi.hoisted(() => ({ asked: 0 }));
vi.mock('../hooks/useAccountCapabilities', () => ({ useAccountCapabilities: () => ({ dealerImport: dealer.value }) }));
vi.mock('../hooks/useConfig', () => ({ useConfig: () => { node.asked += 1; return { config: null, loading: false, error: null, updateConfig: vi.fn() }; } }));
vi.mock('../components/Settings/AccountCard', () => ({ AccountCard: () => <section aria-label="Your account" /> }));
vi.mock('../components/Settings/BooksLeftCard', () => ({ BooksLeftCard: () => <section aria-label="Books on our key" /> }));
vi.mock('../components/Settings/TrainingChoiceCard', () => ({ TrainingChoiceCard: () => <section aria-label="Training" /> }));
vi.mock('../components/Settings/ResultEmailCard', () => ({ ResultEmailCard: () => <section aria-label="Emails" /> }));
vi.mock('../components/Settings/ExportCard', () => ({ ExportCard: () => <section aria-label="Export" /> }));
vi.mock('../components/Settings/AppearanceCard', () => ({ AppearanceCard: () => <section aria-label="Appearance" /> }));
vi.mock('../components/Settings/OwnKeyCard', () => ({ OwnKeyCard: () => <section aria-label="Model key" /> }));
vi.mock('../components/Settings/HelpCard', () => ({ HelpCard: () => <section aria-label="Help" /> }));
vi.mock('../components/Settings/ProblemReportsPanel', () => ({ ProblemReportsPanel: () => <div>Reports from testers</div> }));
vi.mock('../components/Settings/PrivacyModeSelector', () => ({ PrivacyModeSelector: () => <div>Privacy mode</div> }));
vi.mock('../components/Settings/CommunitySettings', () => ({ CommunitySettings: () => <div>Community sharing</div> }));
vi.mock('../components/Settings/PricingConfigForm', () => ({ PricingConfigForm: () => <div>Pricing form</div> }));
vi.mock('../components/Settings/PriceImport', () => ({ PriceImport: () => <div>Price list upload</div> }));
vi.mock('../components/Settings/RecoverySupportPanel', () => ({ RecoverySupportPanel: () => <div>Support panel</div> }));
vi.mock('../components/Settings/CacheManagement', () => ({ CacheManagement: () => <div>Cache buttons</div> }));

const open = () => render(<MemoryRouter><SettingsPage /></MemoryRouter>);
// The model-key card joined the account's own cards when grading began to use a stored key (M2.10).
// Help, with the support address, joined them in M2.11; the owner's list of reports is a node panel.
const ACCOUNT = ['Your account', 'Books on our key', 'Model key', 'Training', 'Emails', 'Export', 'Appearance', 'Help'];
const NODE = ['Reports from testers', 'Community sharing', 'Price list upload', 'Support panel', 'Cache buttons'];

beforeEach(() => { dealer.value = false; node.asked = 0; });

describe('Settings for an ordinary account', () => {
    it('shows the account its own cards, in that order', () => {
        open();
        expect(screen.getAllByRole('region').map(card => card.getAttribute('aria-label'))).toEqual(ACCOUNT);
    });

    it('shows none of the node panels, and does not ask for the node settings', () => {
        open();
        for (const words of NODE) expect(screen.queryByText(words)).toBeNull();
        for (const heading of ['Problem reports', 'Pricing reference', 'Privacy & community', 'Recovery & support', 'Local cache', 'Collection data'])
            expect(screen.queryByRole('heading', { name: heading })).toBeNull();
        expect(node.asked).toBe(0);                                  // GET /config is operator-only: not even tried
        expect(document.body.textContent).not.toMatch(/browser-only in this preview|Provider keys/);
    });
});

describe('Settings for an account with the dealer switch on', () => {
    it('keeps the node panels below the account cards', () => {
        dealer.value = true;
        open();
        const labels = screen.getAllByRole('region').map(card => card.getAttribute('aria-label'));
        expect(labels.slice(0, ACCOUNT.length)).toEqual(ACCOUNT);
        for (const words of NODE) expect(screen.getByText(words)).toBeInTheDocument();
        expect(node.asked).toBeGreaterThan(0);
    });
});
