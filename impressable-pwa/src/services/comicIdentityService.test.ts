// Saying what a captured comic is (alpha plan M2.7): PUT /capture-submissions/{id}/identity.
import { beforeEach, expect, it, vi } from 'vitest';
import { authFetchJson } from '../api/apiClient';
import { correctIdentity, searchCatalogue } from './comicIdentityService';

vi.mock('../api/apiClient', () => ({ authFetchJson: vi.fn(async () => ({ results: [] })) }));
beforeEach(() => vi.clearAllMocks());

it('sends the correction to the comic it is for', async () => {
    await correctIdentity('sub/1', { title: 'Sea Devils', issue_number: '12' });
    expect(authFetchJson).toHaveBeenCalledWith('/capture-submissions/sub%2F1/identity', {
        method: 'PUT', cache: 'no-store', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: 'Sea Devils', issue_number: '12' }) });
});

it('reads "Title #issue" as a title and an issue for the catalogue', async () => {
    await searchCatalogue('  Web of Spider-Man #32 ');
    expect(authFetchJson).toHaveBeenLastCalledWith('/account-settings/gcd-search?query=Web+of+Spider-Man&issue_number=32');
    await searchCatalogue('Sea Devils');
    expect(authFetchJson).toHaveBeenLastCalledWith('/account-settings/gcd-search?query=Sea+Devils');
});
