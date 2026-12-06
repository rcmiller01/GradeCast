// The kinds the full editor offers for a captured comic's box (alpha plan Track G, Robert 12 Nov): the
// same list the guided audit offers, from the server's audit guide. So spine roll and spine split are
// there, and spine ticks are not a choice of their own: a box kept as "Spine damage" is graded as ticks.
import { render, screen } from '@testing-library/react';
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
  it('are the audit guide\'s, so spine roll and split are offered and ticks are not a choice', () => {
    open({ offeredKinds: OFFERED });
    expect(choices()).toEqual([...OFFERED, 'custom']);
  });

  it('still include the kind a box already has, when the guide does not offer it', () => {
    open({ offeredKinds: ['corner_wear', 'tear_chip'] });
    expect(choices()).toEqual(['corner_wear', 'tear_chip', 'spine_issue', 'custom']);
  });
});
