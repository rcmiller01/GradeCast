// The web's edit and export calls (alpha plan M2.4): PATCH /api/collection/{id} and GET /api/export/{csv,json}.
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('./apiClient', () => ({ API_BASE_URL: 'http://node.test', getAuthHeaders: async () => ({ Authorization: 'Bearer t' }) }));

import { CollectionEditRefused, collectionApi } from './collectionApi';

const row = (extra: Record<string, unknown> = {}) => ({
    id: 'c1', title: 'Hulk', issue_number: '181', publisher: 'Marvel', gcd_issue_id: null, state: 'owned', notes: 'signed',
    created_at: '2026-10-01T00:00:00Z', grade: 8.0, grade_source: 'ai_premium', purchase_price: 40, purchase_date: null,
    location: 'Box 2', certification_number: '4001-555-001', ...extra,
});
const answer = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

afterEach(() => vi.unstubAllGlobals());

describe('collectionApi: what the owner entered', () => {
    it('keeps a previous grade separate from current and potential grades', async () => {
        vi.stubGlobal('fetch', vi.fn(async () => answer(row({ grade: null, previous_grade: 8.0, grade_source: null }))));
        expect(await collectionApi.get('c1')).toMatchObject({ previousGrade: '8.0', currentGrade: '', potentialGrade: '' });
    });

    it('reads the price paid, the location, the cert number and where the grade came from', async () => {
        vi.stubGlobal('fetch', vi.fn(async () => answer({ items: [row()], total: 1, offset: 0, limit: 100 })));
        const [item] = await collectionApi.list();
        expect(item).toMatchObject({ purchasePrice: 40, location: 'Box 2', certNumber: '4001-555-001', gradeSource: 'ai_premium' });
        vi.stubGlobal('fetch', vi.fn(async () => answer(row({ purchase_price: null, location: null, certification_number: null }))));
        const bare = await collectionApi.get('c1');
        expect(bare?.purchasePrice).toBeUndefined();
        expect(bare?.location).toBeUndefined();
    });

    it('sends an edit with its id and the time it was made, and returns the saved comic', async () => {
        const fetchMock = vi.fn(async () => answer({ item: row({ notes: 'new note' }), ignored_fields: [] }));
        vi.stubGlobal('fetch', fetchMock);
        const saved = await collectionApi.edit('c1', { notes: 'new note', purchase_price: 40 }, 'web-123', Date.parse('2026-11-11T12:00:00Z'));
        const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
        expect(url).toBe('http://node.test/api/collection/c1');
        expect(init.method).toBe('PATCH');
        expect(JSON.parse(init.body as string)).toEqual({
            fields: { notes: 'new note', purchase_price: 40 }, op_id: 'web-123', edited_at: '2026-11-11T12:00:00.000Z' });
        expect((init.headers as Record<string, string>).Authorization).toBe('Bearer t');
        expect(saved).toMatchObject({ id: 'c1', notes: 'new note', purchasePrice: 40 });
    });

    it('tells a refusal by the server apart from a server that did not answer', async () => {
        vi.stubGlobal('fetch', vi.fn(async () => answer({ detail: { code: 'deleted', message: 'This comic is in Recently deleted. Restore it to change it.' } }, 409)));
        const refused = await collectionApi.edit('c1', { notes: 'x' }, 'web-1', 1).catch(error => error);
        expect(refused).toBeInstanceOf(CollectionEditRefused);
        expect(refused).toMatchObject({ code: 'deleted', message: 'This comic is in Recently deleted. Restore it to change it.' });

        vi.stubGlobal('fetch', vi.fn(async () => answer({ detail: 'Item not found' }, 404)));
        expect(await collectionApi.edit('c1', { notes: 'x' }, 'web-1', 1).catch(error => error)).toMatchObject({ code: 'not_found' });

        vi.stubGlobal('fetch', vi.fn(async () => answer({ detail: 'boom' }, 500)));
        const broken = await collectionApi.edit('c1', { notes: 'x' }, 'web-1', 1).catch(error => error);
        expect(broken).toBeInstanceOf(Error);
        expect(broken).not.toBeInstanceOf(CollectionEditRefused);       // worth sending again later

        vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
        expect(await collectionApi.edit('c1', { notes: 'x' }, 'web-1', 1).catch(error => error)).not.toBeInstanceOf(CollectionEditRefused);
    });
});

describe('collectionApi: the export', () => {
    it('asks the server for the whole collection and hands back its file and name', async () => {
        const fetchMock = vi.fn(async () => new Response('id,title\r\nc1,Hulk\r\n', { headers: {
            'Content-Type': 'text/csv; charset=utf-8', 'Content-Disposition': 'attachment; filename="gradecast-collection-20261111.csv"' } }));
        vi.stubGlobal('fetch', fetchMock);
        const file = await collectionApi.exportFile('csv');
        const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
        expect(url).toBe('http://node.test/api/export/csv');
        expect((init.headers as Record<string, string>).Authorization).toBe('Bearer t');
        expect(file.filename).toBe('gradecast-collection-20261111.csv');
        expect(file.blob.size).toBe('id,title\r\nc1,Hulk\r\n'.length);       // the server's bytes, untouched
    });

    it('fails with the reason when the server will not make it', async () => {
        vi.stubGlobal('fetch', vi.fn(async () => answer({ detail: 'Not found' }, 404)));
        await expect(collectionApi.exportFile('json')).rejects.toThrow('Not found');
    });
});
