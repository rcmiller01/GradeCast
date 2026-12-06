// An emailed link opens a page that needs sign-in (alpha plan M2.3). A person who is signed out must
// end on that page after signing in, not on the dashboard.
import { expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { ProtectedRoute } from './ProtectedRoute';

const auth = { user: null as null | { userId: string }, loading: false };
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => auth }));
vi.mock('../../auth/authMode', () => ({ devAuthFallbackAllowed: () => false }));

function Where() { const { pathname, search } = useLocation(); return <p data-testid="where">{pathname}{search}</p>; }
const open = (entry: string) => render(<MemoryRouter initialEntries={[entry]}><Routes>
  <Route path="/results/:id" element={<ProtectedRoute><h1>The result</h1></ProtectedRoute>} />
  <Route path="/auth" element={<Where />} />
</Routes></MemoryRouter>);

it('sends a signed-out person to sign in and remembers the page they asked for', () => {
  auth.user = null;
  open('/results/abc-123?from=email');
  expect(screen.getByTestId('where')).toHaveTextContent('/auth?next=%2Fresults%2Fabc-123%3Ffrom%3Demail');
});

it('shows the page to a signed-in person', () => {
  auth.user = { userId: 'sam' };
  open('/results/abc-123');
  expect(screen.getByRole('heading', { name: 'The result' })).toBeInTheDocument();
});
