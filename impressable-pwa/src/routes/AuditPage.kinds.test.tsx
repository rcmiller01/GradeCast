// The kinds the full editor offers for a captured comic's box (alpha plan Track G, Robert 12 Nov): the
// same list the guided audit offers, from the server's audit guide. So spine roll and spine split are
// there, and spine ticks are not a choice of their own: a box kept as "Spine damage" is graded as ticks.
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { normalizeImportedAuditCases } from '../services/auditImportService';
import { AuditPage, type CaptureAuditAdapter } from './AuditPage';

vi.mock('../components/AuditImageViewport', () => ({ AuditImageViewport: () => <div>Photo</div> }));

const OFFERED = ['spine_issue', 'spine_roll', 'spine_split', 'corner_wear', 'tear_chip', 'detached_cover'];
function open(more: Partial<CaptureAuditAdapter> = {}) {
  const cases = normalizeImportedAuditCases([{ id: 'capture:one:front_flat', title: 'Synthetic comic', issue: '4', view: 'front_flat',
    imageUrl: 'blob:front', metadata: {},
    proposals: [{ id: 'spine-1', family: 'spine_issue', bbox: [10, 10, 40, 300], confidence: 0.8, status: 'pending' }] }]);
  render(<AuditPage capture={{ initialCases: cases, selectedCaseId: cases[0].id, reviewEverything: false, physicalComicId: 'one',
    onChange: vi.fn(), onComplete: vi.fn(async () => {}), ...more }} />);
}
const choices = () => Array.from((screen.getByLabelText('Family') as HTMLSelectElement).options).map(option => option.value);

describe('the kinds the full editor offers for a captured comic', () => {
  it('counts ticks even without a guide, allows clearing and records the count', () => {
    const onChange = vi.fn();
    open({ onChange });
    const input = screen.getByLabelText('Spine ticks');
    const saved = () => onChange.mock.calls.at(-1)![0][0];
    expect(screen.queryByLabelText('Severity')).toBeNull();
    for (const [count, band] of [[1, 1], [3, 2], [6, 3], [11, 4], [21, 5], [50, 5]]) {
      fireEvent.change(input, { target: { value: String(count) } });
      expect(saved().proposals[0]).toMatchObject({ defectCount: count, severityBand: band });
      expect(saved().auditLog[0].after).toMatchObject({ defect_count: count, severity_band: band });
    }
    fireEvent.change(input, { target: { value: '' } });
    expect(saved().proposals[0].severityBand).toBeUndefined();
    expect(saved().proposals[0].defectCount).toBeUndefined();
  });

  it('keeps page condition consistent across all views and through a resumed draft', () => {
    const onChange = vi.fn();
    const initialCases = normalizeImportedAuditCases(['front_flat', 'back_flat'].map(view => ({
      id: 'cap:' + view, title: 'Test', view, imageUrl: 'blob:' + view, proposals: [], pageColor: 'white',
    })));
    open({ onChange, initialCases, selectedCaseId: initialCases[0].id });
    fireEvent.change(screen.getByLabelText('Page color'), { target: { value: 'slightly_brittle' } });
    const reloaded = normalizeImportedAuditCases(onChange.mock.calls.at(-1)![0]);
    expect(reloaded.map(c => c.pageColor)).toEqual(['slightly_brittle', 'slightly_brittle']);
    expect(reloaded[1].auditLog[0].before).toMatchObject({ page_color: 'white' });
  });

  it('are the audit guide\'s, so spine roll and split are offered and ticks are not a choice', () => {
    open({ offeredKinds: OFFERED });
    expect(choices()).toEqual([...OFFERED, 'custom']);
  });

  it('still include the kind a box already has, when the guide does not offer it', () => {
    open({ offeredKinds: ['corner_wear', 'tear_chip'] });
    expect(choices()).toEqual(['corner_wear', 'tear_chip', 'spine_issue', 'custom']);
  });
});

it('asks for an attachment in the full editor and never carries it into the next kind', () => {
  const onChange = vi.fn();
  open({ offeredKinds: OFFERED, onChange });
  const family = screen.getByLabelText('Family');
  fireEvent.change(family, { target: { value: 'detached_cover' } });
  fireEvent.change(screen.getByLabelText('Cover attachment'), { target: { value: 'one_staple' } });
  const saved = () => onChange.mock.calls.at(-1)![0][0].proposals[0];
  expect(saved().attachmentState).toBe('one_staple');
  expect(saved().severityBand).toBeUndefined();
  fireEvent.change(family, { target: { value: 'spine_split' } });
  expect(saved().attachmentState).toBeUndefined();
  fireEvent.change(screen.getByLabelText('Severity'), { target: { value: '5' } });
  expect(saved()).toMatchObject({ family: 'spine_split', attachmentState: 'partial_split', severityBand: 5 });
  fireEvent.change(screen.getByLabelText('Severity'), { target: { value: 'through' } });
  expect(saved().attachmentState).toBe('through');
});

it('retains audit-specific kinds and answers through a remote save and reopen', () => {
  const rows = [
    ['spine_split', 'through'], ['spine_split', 'partial_split'], ['missing_piece', 'third_of_cover'],
    ['missing_piece', 'sized_piece'], ['edge_wear', undefined], ['spine_roll', undefined],
  ];
  const cases = normalizeImportedAuditCases([{ id: 'case', title: 'Test', imageUrl: 'blob:front', view: 'front_flat',
    proposals: rows.map(([family, attachmentState], i) => ({ id: 'p' + i, family, originalFamily: family,
      attachmentState, severityBand: 5, status: 'accepted', bbox: [10, 10, 30, 40] })) }]);
  expect(cases[0].proposals.map(p => [p.family, p.attachmentState])).toEqual(rows);
  expect(cases[0].proposals.map(p => p.originalFamily)).toEqual(rows.map(r => r[0]));
});
