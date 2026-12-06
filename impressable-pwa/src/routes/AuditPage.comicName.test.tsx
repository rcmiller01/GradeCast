// The comic's name in the full editor of a captured comic (alpha plan M2.7).
// The owner says what comic it is in the "This comic" card above the editor, and the server uses that
// everywhere. The full editor's own title, issue, publisher and year boxes would be overwritten by it,
// so they show the name and are not edited there.
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { normalizeImportedAuditCases } from '../services/auditImportService';
import { AuditPage, type CaptureAuditAdapter } from './AuditPage';

vi.mock('../components/AuditImageViewport', () => ({ AuditImageViewport: () => <div>Photo</div> }));

function open(more: Partial<CaptureAuditAdapter> = {}) {
  const cases = normalizeImportedAuditCases([{ id: 'capture:one:front_flat', title: 'Synthetic comic', issue: '4', view: 'front_flat',
    imageUrl: 'blob:front', proposals: [],
    metadata: { seriesTitle: 'Synthetic comic', issueNumber: '4', publisher: 'Example', year: 1988, identitySource: 'cover_ocr' } }]);
  render(<AuditPage capture={{ initialCases: cases, selectedCaseId: cases[0].id, reviewEverything: false, physicalComicId: 'one',
    onChange: vi.fn(), onComplete: vi.fn(async () => {}), ...more }} />);
}
const NAME = ['Series title', 'Issue number', 'Publisher', 'Year'];

describe("the comic's name in the full editor of a captured comic", () => {
  it('is shown but not edited there when the card above sets it', () => {
    open({ comicNamedAbove: true });
    for (const label of NAME) expect(screen.getByLabelText(label)).toHaveAttribute('readonly');
    expect(screen.getByLabelText('Series title')).toHaveValue('Synthetic comic');
    expect(screen.getByLabelText('Year')).toHaveValue(1988);
    expect(screen.getByText(/are set in “This comic” above/)).toBeInTheDocument();
    for (const label of ['Label grade', 'Cert number', 'Page quality']) expect(screen.getByLabelText(label)).not.toHaveAttribute('readonly');
  });

  it('stays editable when there is no card above', () => {
    open();
    for (const label of NAME) expect(screen.getByLabelText(label)).not.toHaveAttribute('readonly');
    expect(screen.queryByText(/are set in “This comic” above/)).toBeNull();
  });
});
