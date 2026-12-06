import { beforeEach, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { LegalPage } from './LegalPage';
import { legalDocument } from '../api/accountApi';

vi.mock('../api/accountApi', () => ({ legalDocument: vi.fn() }));
beforeEach(() => vi.clearAllMocks());
const at = (name: string) => render(<MemoryRouter initialEntries={[`/legal/${name}`]}><Routes><Route path="/legal/:name" element={<LegalPage />} /></Routes></MemoryRouter>);

it('shows a document as the server holds it, with its version', async () => {
  vi.mocked(legalDocument).mockResolvedValue({ name: 'privacy', title: 'Privacy Notice', version: 'p-1', status: 'final',
    text: '# Privacy Notice\n\n## What we keep\n\n- Your email address\n- Your photos\n\nWe do not sell it.\n\n<script>alert(1)</script>' });
  at('privacy');
  expect(await screen.findByRole('heading', { level: 1, name: 'Privacy Notice' })).toBeInTheDocument();
  expect(screen.getByRole('heading', { level: 2, name: 'What we keep' })).toBeInTheDocument();
  expect(screen.getAllByRole('listitem').map(item => item.textContent)).toEqual(['Your email address', 'Your photos']);
  expect(screen.getByText('Version p-1')).toBeInTheDocument();
  expect(screen.getByText('<script>alert(1)</script>')).toBeInTheDocument();      // shown as text, never run
  expect(document.querySelector('script')).toBeNull();
  expect(legalDocument).toHaveBeenCalledWith('privacy');
});

it('says when a document is a draft, and when it cannot be loaded', async () => {
  vi.mocked(legalDocument).mockResolvedValueOnce({ name: 'terms', title: 'Terms of Use', version: 'd-1', status: 'draft', text: '# Terms' });
  const first = at('terms');
  expect(await screen.findByText(/draft, not in force/)).toBeInTheDocument();
  first.unmount();
  vi.mocked(legalDocument).mockRejectedValueOnce(new Error('Not found'));
  at('nothing');
  expect(await screen.findByRole('alert')).toHaveTextContent('could not be loaded');
});
