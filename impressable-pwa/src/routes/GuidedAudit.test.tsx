import { fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { normalizeImportedAuditCases } from '../services/auditImportService';
import type { AuditCase, AuditProposal } from '../types/audit';
import type { AuditGuide } from '../types/auditGuide';
import type { CaptureAuditAdapter } from './AuditPage';
import { buildQueue } from '../utils/guidedAudit';
import { GuidedAudit } from './GuidedAudit';

// The guided audit (alpha plan M2.2): one box at a time, in plain words, for someone who has never audited.

const bands = (words: string[]) => words;
const guide: AuditGuide = {
  version: 'test', bands: ['Trace', 'Minor', 'Moderate', 'Major', 'Severe'],
  check_by_eye: ['stains', 'foxing', 'surface wear', 'fading', 'water damage'],
  offered: ['spine_stress', 'corner_wear', 'tear_chip', 'crease_bend', 'detached_cover', 'stain', 'missing_piece', 'spine_split'],
  kinds: {
    spine_stress: { label: 'Spine ticks', measured_by: 'run', asks_colour_break: true, descriptions: bands(['one or two ticks', 'a few, up to 1 in', 'a light run, up to 2 1/2 in', 'up to half the spine', 'most of the spine']) },
    corner_wear: { label: 'Corner wear', measured_by: 'each', asks_colour_break: false, descriptions: bands(['barely blunted', 'lightly blunted', 'blunted or rubbed, colour not broken', 'creased with the colour broken, or crushed', 'rounded, or paper gone at the tip']) },
    tear_chip: { label: 'Tear or chip', measured_by: 'length', asks_colour_break: false, descriptions: bands(['up to 1/8 in', 'up to 1/4 in', 'up to 1/2 in', 'up to 1 in', 'up to 2 in']) },
    crease_bend: { label: 'Crease or bend', measured_by: 'length', asks_colour_break: true, descriptions: bands(['up to 1/8 in', 'up to 1/4 in', 'up to 1/2 in', 'up to 1 in', 'up to 2 in']) },
    stain: { label: 'Stain', measured_by: 'area', asks_colour_break: false, descriptions: bands(['a faint spot under a dime', 'up to 1 sq in', 'up to 5%', 'up to 15%', 'up to 40%']) },
    spine_issue: { label: 'Spine damage', measured_by: 'count', asks_colour_break: true, count_bands: [2, 5, 10, 20],
      descriptions: bands(['1 or 2 ticks', '3 to 5 ticks', '6 to 10 ticks', '11 to 20 ticks', 'more than 20 ticks']) },
    missing_piece: { label: 'Missing piece', measured_by: 'length', asks_colour_break: false, band_state: 'sized_piece',
      descriptions: ['over 1/4 in to 1/2 in', 'over 1/2 in to 1 in', 'over 1 in to 2 in', 'over 2 in to 4 in', 'over 4 in'],
      states: [{ id: 'third_of_cover', label: 'At least a third of this cover is missing' }] },
    spine_split: { label: 'Spine split', measured_by: 'length', asks_colour_break: false, band_state: 'partial_split',
      states: [{ id: 'through', label: 'Split end to end' }] },
    detached_cover: { label: 'Detached cover', measured_by: 'state', asks_colour_break: false, states: [
      { id: 'one_staple', label: 'Off one staple' }, { id: 'detached', label: 'Fully off' },
      { id: 'detached_split', label: 'Fully off, and the spine is split through' }] },
  },
};

const box = (id: string, family: string, more: Record<string, unknown> = {}) =>
  ({ id, family, bbox: [800, 40, 900, 140], status: 'pending', source: 'detector', ...more });

function fixture(): AuditCase[] {
  return normalizeImportedAuditCases([
    { id: 'c-front', title: 'Synthetic comic', view: 'front_flat', imageUrl: 'blob:front', proposals: [
      box('tear', 'tear_chip', { severityBand: 2 }),
      box('eye', 'crease_bend', { status: 'needs_review', severityBand: 3, bbox: [100, 800, 400, 860], vlmNotes: 'Possible crease near the bottom edge.' }),
      box('auto', 'spine_stress', { status: 'rejected', vlm: { evidence: { audit_auto_resolved: true } } }),
    ] },
    { id: 'c-back', title: 'Synthetic comic', view: 'back_flat', imageUrl: 'blob:back', proposals: [box('cover', 'detached_cover', { bbox: [0, 0, 1000, 1000] })] },
  ]);
}

function open(cases = fixture(), coverOutlines?: Record<string, number[][]>, reviewEverything = false) {
  const onChange = vi.fn<CaptureAuditAdapter['onChange']>();
  const onComplete = vi.fn<CaptureAuditAdapter['onComplete']>(async () => {});
  const capture: CaptureAuditAdapter = { initialCases: cases, selectedCaseId: cases[0].id, reviewEverything,
    physicalComicId: 'one', onChange, onComplete, blocked: false, coverOutlines };
  render(<GuidedAudit capture={capture} guide={guide} />);
  const latest = (): AuditCase[] => onChange.mock.calls[onChange.mock.calls.length - 1][0];
  const find = (id: string): AuditProposal => latest().flatMap(c => c.proposals).find(p => p.id === id)!;
  return { onChange, onComplete, latest, find };
}
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const pick = (name: string | RegExp) => fireEvent.click(screen.getByRole('radio', { name }));
/** Walk past the whole-photo look-over (14 Nov 2026) to the last screen. */
const lookOver = () => { while (screen.queryByRole('button', { name: 'Nothing more on this photo' })) click('Nothing more on this photo'); };

describe('the guided audit', () => {
  beforeEach(() => { vi.restoreAllMocks(); });

  it('skips 109 completed items on resume, still requires all photos, and can revisit rejected items', () => {
    const cases = fixture().map(c => ({ ...c, proposals: [] as AuditProposal[] }));
    const previous = Array.from({ length: 109 }, (_, i) => box('done' + i, 'tear_chip',
      i ? { severityBand: 1, status: 'accepted' } : { status: 'rejected', rejectionReason: 'artwork' }));
    cases[0].proposals = normalizeImportedAuditCases([{ ...cases[0], proposals: [
      ...previous, box('last', 'crease_bend', { severityBand: 3 }),
    ] }])[0].proposals;
    const { onComplete } = open(cases);
    expect(screen.getByRole('status')).toHaveTextContent('109 of 110 checked');
    click('Yes, it is damage'); click('Next');
    expect(screen.getByRole('status')).toHaveTextContent('Photo 1 of 2');
    click('Nothing more on this photo');
    expect(screen.getByRole('status')).toHaveTextContent('Photo 2 of 2');
    click('Nothing more on this photo');
    fireEvent.click(screen.getByText('Rejected boxes (1)'));
    click('Review rejected box');
    expect(screen.getByRole('radio', { name: 'It is part of the artwork' })).toBeChecked();
    click('Next');
    expect(onComplete).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Finish & next' })).toBeDisabled();
  });

  it('finds a missing tick count after a settled answer even in an older auto-resolved draft', () => {
    const cases = normalizeImportedAuditCases([{ id: 'c-front', title: 'Test', view: 'front_flat', imageUrl: 'blob:front', proposals: [
      box('done', 'tear_chip', { status: 'accepted', severityBand: 1 }),
      box('ticks', 'spine_issue', { status: 'accepted', severityBand: 4, vlm: { evidence: { audit_auto_resolved: true } } }),
    ] }]);
    open(cases);
    expect(screen.getByText('How many ticks are in the box?')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    click('Confirm 1 tick'); click('Next');
    expect(screen.getByRole('status')).toHaveTextContent('Photo 1 of 1');
  });

  it('requires real confirmation of a pre-filled spot check', () => {
    const cases = normalizeImportedAuditCases([{ id: 'c-front', title: 'Test', view: 'front_flat', imageUrl: 'blob:front', proposals: [
      box('spot', 'corner_wear', { status: 'accepted', severityBand: 1,
        vlm: { evidence: { audit_auto_resolved: true, qa_sample: true } } }),
    ] }]);
    const { find } = open(cases);
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    click('Yes, it is damage');
    expect(find('spot').vlm.evidence?.human_verified).toBe(true);
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
  });

  it('retains review everything across a change of editors', () => {
    const cases = normalizeImportedAuditCases([{ id: 'c-front', title: 'Test', view: 'front_flat', imageUrl: 'blob:front', proposals: [
      box('auto', 'corner_wear', { status: 'accepted', severityBand: 1, vlm: { evidence: { audit_auto_resolved: true } } }),
    ] }]);
    const { onChange, onComplete, latest } = open(cases, undefined, true);
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    click('Yes, it is damage');
    expect(onChange).toHaveBeenCalledWith(latest(), 'c-front', true);
    click('Next'); lookOver();
    fireEvent.click(screen.getByLabelText('I have looked for these'));
    click('Finish & next');
    expect(onComplete).toHaveBeenCalledWith(latest(), true);
  });

  it('asks about the boxes that need a person, the doubtful one first, and leaves the settled ones out', () => {
    expect(buildQueue(fixture()).map(entry => entry.proposalId)).toEqual(['eye', 'tear', 'cover']);
    open();
    expect(screen.getByRole('status')).toHaveTextContent('0 of 3 checked');
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('Bottom left · Crease or bend');
    expect(screen.getByText('Front cover')).toBeInTheDocument();
    expect(screen.getByText('Needs your eye')).toBeInTheDocument();
    expect(screen.getByText('Possible crease near the bottom edge.')).toBeInTheDocument();
    expect(screen.getByText('1 box was settled automatically.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  });

  it('keeps a box with the band the tester picks, described in plain words, and records both decisions', () => {
    const { find, latest } = open();
    click('Yes, it is damage');
    const choices = within(screen.getByRole('radiogroup', { name: 'How bad is it?' })).getAllByRole('radio');
    expect(choices.map(choice => choice.textContent)).toEqual(['Traceup to 1/8 in', 'Minorup to 1/4 in', 'Moderateup to 1/2 in', 'Majorup to 1 in', 'Severeup to 2 in']);
    expect(screen.getByRole('radio', { name: /Moderate/ })).toBeChecked();              // the AI's band is the starting point
    pick(/Major/);
    expect(find('eye')).toMatchObject({ status: 'accepted', severityBand: 4, originalSeverityBand: 3 });
    expect(find('eye').vlm.evidence?.human_verified).toBe(true);
    const types = latest()[0].auditLog.filter(event => event.proposal_id === 'eye').map(event => event.event_type);
    expect(types).toEqual(['severity_changed', 'proposal_accepted']);
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
    expect(screen.getByRole('status')).toHaveTextContent('1 of 3 checked');
  });

  it('asks whether the colour is broken only where it matters, and how many the box holds', () => {
    const { find } = open();
    click('Yes, it is damage');
    pick('The colour is not broken');
    expect(find('eye').colorBreak).toBe(false);
    pick('The colour is broken');
    expect(find('eye').colorBreak).toBe(true);
    click('One more'); click('One more');
    expect(screen.getByLabelText('How many like this are in the box?')).toHaveTextContent('3');
    expect(find('eye').defectCount).toBe(3);
    click('Next');
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('Top right · Tear or chip');
    click('Yes, it is damage');
    expect(screen.queryByRole('radio', { name: 'The colour is broken' })).not.toBeInTheDocument();
  });

  it('turns a box down with a reason, and asks for a few words when the reason is something else', () => {
    const { find } = open();
    click('No');
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    pick('It is part of the artwork');
    expect(find('eye')).toMatchObject({ status: 'rejected', rejectionReason: 'artwork' });
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
    pick('Something else');
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    fireEvent.change(screen.getByLabelText('What is it?'), { target: { value: 'a price sticker' } });
    expect(find('eye')).toMatchObject({ rejectionReason: 'other', reviewerNote: 'a price sticker' });
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
  });

  it('marks a box as the same damage as another box the tester kept in that photo', () => {
    const { find } = open();
    click('Yes, it is damage'); click('Next');                              // the crease is kept
    click('No'); pick('It is the same damage as another box');
    expect(find('tear')).toMatchObject({ status: 'rejected', rejectionReason: 'rejected_duplicate', duplicateResolution: 'needs_canonical' });
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    const others = within(screen.getByRole('radiogroup', { name: 'Which box is it the same as?' })).getAllByRole('radio');
    expect(others.map(other => other.textContent)).toEqual(['Bottom left · Crease or bend']);     // not itself, not a box that was turned down
    fireEvent.click(others[0]);
    expect(find('tear')).toMatchObject({ rejectionReason: 'rejected_duplicate', duplicateResolution: 'linked',
      canonicalDuplicateAuditSessionId: 'c-front', canonicalDuplicateProposalId: 'eye' });
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
  });

  it('asks for the other box to be kept first when nothing in the photo is kept', () => {
    const { find } = open();
    click('No'); pick('It is the same damage as another box');
    expect(screen.getByText('Keep the other box first, then come back to this one.')).toBeInTheDocument();
    expect(screen.queryByRole('radiogroup', { name: 'Which box is it the same as?' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    expect(find('eye').canonicalDuplicateProposalId).toBeUndefined();
  });

  it('wants a new answer for a duplicate once the box it pointed at is turned down', () => {
    const { find } = open();
    click('Yes, it is damage'); click('Next');
    click('No'); pick('It is the same damage as another box'); pick('Bottom left · Crease or bend');
    expect(screen.getByRole('status')).toHaveTextContent('2 of 3 checked');
    click('Back'); click('No'); pick('It is part of the artwork');             // the crease it pointed at is turned down after all
    expect(find('eye').status).toBe('rejected');
    expect(screen.getByRole('status')).toHaveTextContent('1 of 3 checked');
    click('Next');
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('Tear or chip');
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    // Robert, 14 Nov 2026 (ASM #70): Next went dark with nothing saying why. The box says what it needs.
    expect(screen.getByRole('alert')).toHaveTextContent(
      'The box you said this is the same as (Bottom left · Crease or bend) no longer counts. Pick the box it is the same as now, or another reason.');
  });

  it('forgets the duplicate link when the tester keeps the box or gives another reason', () => {
    const { find } = open();
    click('Yes, it is damage'); click('Next');
    click('No'); pick('It is the same damage as another box'); pick('Bottom left · Crease or bend');
    pick('Nothing is there');
    expect(find('tear')).toMatchObject({ status: 'rejected', rejectionReason: 'nothing_there' });
    expect(find('tear').duplicateResolution).toBeUndefined();
    expect(find('tear').canonicalDuplicateProposalId).toBeUndefined();
    pick('It is the same damage as another box'); pick('Bottom left · Crease or bend');
    click('Yes, it is damage');
    expect(find('tear')).toMatchObject({ status: 'accepted' });
    expect(find('tear').rejectionReason).toBeUndefined();
    expect(find('tear').duplicateResolution).toBeUndefined();
    expect(find('tear').canonicalDuplicateAuditSessionId).toBeUndefined();
  });

  it('lets the tester change the kind, and asks a detached cover how far off it is instead of how bad', () => {
    const { find } = open();
    click('Yes, it is damage');
    fireEvent.change(screen.getByLabelText('What kind of damage?'), { target: { value: 'stain' } });
    expect(find('eye')).toMatchObject({ family: 'stain', originalFamily: 'crease_bend' });
    expect(screen.getByRole('radio', { name: /Minor/ })).toHaveTextContent('up to 1 sq in');
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    pick(/Minor/);
    click('Next'); click('Yes, it is damage'); click('Next');
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('Detached cover');
    click('Yes, it is damage');
    expect(screen.queryByRole('radiogroup', { name: 'How bad is it?' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    pick('Off one staple');
    expect(find('cover')).toMatchObject({ status: 'accepted', attachmentState: 'one_staple' });
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
  });

  it('offers the current grade after all required checks', () => {
    const { onComplete } = open(fixture().map(c => ({ ...c, proposals: [] })));
    lookOver();
    fireEvent.click(screen.getByRole('checkbox', { name: 'I have looked for these' }));
    click('Finish and see grade');
    expect(onComplete).toHaveBeenCalledWith(expect.any(Array), false, 'grade');
  });

  it('will not finish until every box is checked and the by-eye list is confirmed', async () => {
    const { onComplete } = open();
    click('Yes, it is damage'); click('Next');
    click('Yes, it is damage'); click('Next');
    click('No'); pick('Nothing is there'); click('Next');
    lookOver();                                                                 // the whole photos, one at a time
    expect(screen.getByRole('heading', { name: 'Before you finish' })).toBeInTheDocument();
    expect(screen.getByText(/stains, foxing, surface wear, fading, water damage/)).toBeInTheDocument();
    expect(screen.getByText(/easy to miss/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Finish and see grade' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Finish & next' })).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox', { name: 'I have looked for these' }));
    click('Finish & next');
    expect(onComplete).toHaveBeenCalledTimes(1);
    const [cases, everything] = onComplete.mock.calls[0];
    expect(everything).toBe(false);
    expect(cases.flatMap(c => c.proposals).filter(p => p.id !== 'auto').map(p => p.status)).toEqual(['accepted', 'accepted', 'rejected']);
    expect(await screen.findByRole('button', { name: 'Finish & next' })).toBeInTheDocument();
  });

  it('goes back to an earlier box without losing the answer', () => {
    open();
    click('Yes, it is damage'); pick(/Severe/); click('Next');
    click('Back');
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('Crease or bend');
    expect(screen.getByRole('radio', { name: /Severe/ })).toBeChecked();
  });

  it('adds a missed defect by drawing a box on a photo', () => {
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue({ left: 0, top: 0, width: 400, height: 600, right: 400, bottom: 600, x: 0, y: 0, toJSON: () => ({}) });
    const { find, latest } = open();
    click('Add a missed defect');
    click('Back cover');
    const surface = screen.getByLabelText('Draw a box around the damage');
    fireEvent.pointerDown(surface, { clientX: 40, clientY: 60 });
    fireEvent.pointerMove(surface, { clientX: 120, clientY: 180 });
    fireEvent.pointerUp(surface, { clientX: 120, clientY: 180 });
    expect(screen.getByRole('status')).toHaveTextContent('0 of 4 checked');
    const added = latest().find(c => c.id === 'c-back')!.proposals.find(p => p.source === 'manual')!;
    expect(added).toMatchObject({ status: 'accepted', bbox: [100, 100, 300, 300], colorBreak: null });
    expect(latest().find(c => c.id === 'c-back')!.auditLog[0]).toMatchObject({ event_type: 'box_added', proposal_id: added.id });
    fireEvent.change(screen.getByLabelText('What kind of damage?'), { target: { value: 'stain' } });
    pick(/Moderate/);
    expect(find(added.id)).toMatchObject({ family: 'stain', severityBand: 3 });
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
  });

  it('ignores a slip of the finger when drawing', () => {
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue({ left: 0, top: 0, width: 400, height: 600, right: 400, bottom: 600, x: 0, y: 0, toJSON: () => ({}) });
    const { onChange } = open();
    click('Add a missed defect'); click('Front cover');
    const surface = screen.getByLabelText('Draw a box around the damage');
    fireEvent.pointerDown(surface, { clientX: 40, clientY: 60 });
    fireEvent.pointerUp(surface, { clientX: 42, clientY: 61 });
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByLabelText('Draw a box around the damage')).toBeInTheDocument();
  });

  it('works without a guide, with the band names alone', () => {
    const cases = fixture();
    render(<GuidedAudit capture={{ initialCases: cases, selectedCaseId: cases[0].id, reviewEverything: false, physicalComicId: 'one',
      onChange: vi.fn(), onComplete: vi.fn(async () => {}), blocked: false }} />);
    click('Yes, it is damage');
    expect(within(screen.getByRole('radiogroup', { name: 'How bad is it?' })).getAllByRole('radio').map(choice => choice.textContent))
      .toEqual(['Trace', 'Minor', 'Moderate', 'Major', 'Severe']);
  });

  it('shows what went wrong when finishing fails, and lets the tester try again', async () => {
    const cases = normalizeImportedAuditCases([{ id: 'c-front', title: 'Synthetic comic', view: 'front_flat', imageUrl: 'blob:front', proposals: [] }]);
    const onComplete = vi.fn(async () => { throw new Error('Completion is still pending. Retry saving before moving on.'); });
    render(<GuidedAudit guide={guide} capture={{ initialCases: cases, selectedCaseId: cases[0].id, reviewEverything: false, physicalComicId: 'one',
      onChange: vi.fn(), onComplete, blocked: false }} />);
    lookOver();                                                                 // the whole photos, one at a time
    expect(screen.getByText('The app found nothing to check on this comic.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('checkbox', { name: 'I have looked for these' }));
    click('Finish & next');
    expect(await screen.findByRole('alert')).toHaveTextContent('Completion is still pending');
    expect(screen.getByRole('button', { name: 'Finish & next' })).toBeEnabled();
  });

  it('offers a ruler on a finding whose photo has a cover outline, and says why not otherwise', () => {
    open(fixture(), { 'c-front': [[100, 50], [900, 50], [900, 950], [100, 950]] });
    click('Show ruler');                                                      // the first finding is on the front
    expect(screen.getByRole('img', { name: /Ruler, \d in/ })).toBeInTheDocument();
    click('Hide ruler');
    expect(screen.queryByRole('img', { name: /Ruler/ })).toBeNull();
  });

  it('turns the ruler off where the photo has no cover outline', () => {
    open(fixture(), {});
    const button = screen.getByRole('button', { name: 'Show ruler' });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute('title', expect.stringMatching(/outline/));
  });

  it('counts spine damage as ticks: the band comes from the count, and it asks about the colour', () => {
    const cases = normalizeImportedAuditCases([{ id: 'c-front', title: 'Synthetic comic', view: 'front_flat', imageUrl: 'blob:front',
      proposals: [box('spine', 'spine_issue', { status: 'needs_review', bbox: [0, 100, 60, 900] })] }]);
    const { find, latest } = open(cases);
    click('Yes, it is damage');
    expect(screen.queryByRole('radiogroup', { name: 'How bad is it?' })).toBeNull();
    expect(screen.getByText('How many ticks are in the box?')).toBeInTheDocument();
    expect(find('spine').severityBand).toBeUndefined();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    click('Confirm 1 tick');
    expect(find('spine').severityBand).toBe(1);                                // 1 tick: Trace
    expect(screen.getByLabelText('Band from the count')).toHaveTextContent('Trace · 1 or 2 ticks');
    for (let i = 0; i < 7; i++) click('One more');                             // 8 ticks
    expect(find('spine').defectCount).toBe(8);
    expect(find('spine').severityBand).toBe(3);
    expect(screen.getByLabelText('Band from the count')).toHaveTextContent('Moderate · 6 to 10 ticks');
    pick('The colour is broken');
    expect(find('spine').colorBreak).toBe(true);
    expect(latest()[0].auditLog[0].after).toMatchObject({ color_break: true, defect_count: 8 });
    expect(latest()[0].auditLog[1].before).toMatchObject({ defect_count: 7 });
    click('Next');                                                             // settled with the band it got from the count
    lookOver();                                                                 // the whole photos, one at a time
    expect(screen.getByRole('button', { name: 'Finish & next' })).toBeInTheDocument();
  });

  it('shows one final paper answer, records it on each view and submits it', () => {
    const { latest, onComplete } = open(fixture().map(c => ({ ...c, proposals: [] })));
    lookOver();
    fireEvent.change(screen.getByLabelText('Page condition for this book'), { target: { value: 'slightly_brittle' } });
    expect(latest().map(c => c.pageColor)).toEqual(['slightly_brittle', 'slightly_brittle']);
    for (const c of latest()) expect(c.auditLog[0]).toMatchObject({ event_type: 'page_color_changed',
      proposal_id: null, before: { page_color: 'unknown' }, after: { page_color: 'slightly_brittle' } });
    fireEvent.click(screen.getByLabelText('I have looked for these'));
    click('Finish & next');
    expect(onComplete).toHaveBeenCalledWith(latest(), false);
  });

  it('zooms into the focused photo so small ticks are not missed', () => {
    open();
    expect(screen.getByLabelText('Photo zoom')).toHaveTextContent('100%');
    click('Zoom in'); click('Zoom in');
    expect(screen.getByLabelText('Photo zoom')).toHaveTextContent('200%');
    expect(screen.getByRole('img', { name: /the boxed area/ }).closest('.guided-box')).toHaveStyle({ width: '200%' });
    click('Zoom out');
    expect(screen.getByLabelText('Photo zoom')).toHaveTextContent('150%');
  });

  it('lists everything that counts toward the grade before finishing, including boxes kept automatically', () => {
    const settled = { vlm: { evidence: { audit_auto_resolved: true } } };
    const cases = normalizeImportedAuditCases([
      { id: 'c-front', title: 'Synthetic comic', view: 'front_flat', imageUrl: 'blob:front', proposals: [
        box('auto-corner', 'corner_wear', { status: 'accepted', severityBand: 2, ...settled }),
        box('auto-gone', 'stain', { status: 'rejected', rejectionReason: 'nothing_there', ...settled }),
      ] },
      { id: 'c-back', title: 'Synthetic comic', view: 'back_flat', imageUrl: 'blob:back', proposals: [
        box('auto-tear', 'tear_chip', { status: 'accepted', severityBand: 3, bbox: [100, 800, 200, 900], ...settled }),
      ] },
    ]);
    const { find } = open(cases);                                               // nothing to ask: it opens on the last screen
    lookOver();                                                                 // the whole photos, one at a time
    const list = screen.getByRole('list', { name: 'Everything that counts toward the grade' });
    const rows = within(list).getAllByRole('listitem');
    expect(rows).toHaveLength(2);                                              // the turned-down stain does not count
    expect(rows[0]).toHaveTextContent(/Front cover.*Corner wear.*Minor/);
    expect(rows[0]).toHaveTextContent('kept automatically');
    expect(rows[1]).toHaveTextContent(/Back cover.*Tear or chip.*Moderate/);
    fireEvent.click(within(rows[1]).getByRole('button', { name: 'Look at it' }));
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('Tear or chip');
    pick(/^Minor/);                                                            // the tester changes it
    expect(find('auto-tear').severityBand).toBe(2);
    click('Next');
    expect(screen.getByRole('list', { name: 'Everything that counts toward the grade' })).toBeInTheDocument();
  });

  it('names a box that lost its answer on the last screen and opens it, so the audit can still finish', () => {
    // Robert, 14 Nov 2026 (ASM #70 re-read): "40/41 checked and it never lights up the finish audit button". A box
    // marked as the same as another goes back to unanswered when that other box is turned down from the last screen.
    const cases = normalizeImportedAuditCases([
      { id: 'c-front', title: 'Synthetic comic', view: 'front_flat', imageUrl: 'blob:front', proposals: [
        box('dup', 'tear_chip', { severityBand: 2, bbox: [100, 40, 200, 140] }),
        box('kept', 'crease_bend', { status: 'accepted', severityBand: 3, bbox: [100, 800, 400, 860] }),
      ] },
    ]);
    const { onComplete, find } = open(cases);
    click('No'); pick('It is the same damage as another box'); pick('Bottom left · Crease or bend'); click('Next');
    lookOver();                                                                 // the whole photos, one at a time
    expect(screen.getByRole('status')).toHaveTextContent('2 of 2 checked');
    const kept = screen.getByRole('list', { name: 'Everything that counts toward the grade' });
    fireEvent.click(within(kept).getByRole('button', { name: 'Look at it' }));
    click('No'); pick('It is part of the artwork'); click('Next');                // turned down; the duplicate lost its target
    expect(screen.getByRole('status')).toHaveTextContent('1 of 2 checked');
    const waiting = screen.getByRole('list', { name: 'Still needs an answer' });
    const rows = within(waiting).getAllByRole('listitem');
    expect(rows).toHaveLength(1);
    expect(rows[0]).toHaveTextContent(/Front cover.*Top left.*Tear or chip/);
    fireEvent.click(within(rows[0]).getByRole('button', { name: 'Answer it' }));
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('Top left · Tear or chip');
    pick('Nothing is there'); click('Next');
    expect(find('dup')).toMatchObject({ status: 'rejected', rejectionReason: 'nothing_there' });
    expect(screen.queryByRole('list', { name: 'Still needs an answer' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('checkbox', { name: 'I have looked for these' }));
    click('Finish & next');
    expect(onComplete).toHaveBeenCalledTimes(1);
  });
});

describe('the guided audit, after Robert’s 14 Nov notes', () => {
  beforeEach(() => { vi.restoreAllMocks(); });
  const rect = { left: 0, top: 0, width: 400, height: 600, right: 400, bottom: 600, x: 0, y: 0, toJSON: () => ({}) };

  it('slides a zoomed photo inside its frame by dragging it', () => {
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(rect);
    open();
    const frame = screen.getByLabelText('Drag to move the photo');
    const box = () => screen.getByRole('img', { name: /the boxed area/ }).closest('.guided-box') as HTMLElement;
    expect(box().style.transform).toBe('translate(0%, 0%)');                  // at 100% there is nothing to slide
    click('Zoom in');                                                           // 150%: starts centred
    expect(box().style.transform).toBe('translate(-16.667%, -16.667%)');
    fireEvent.pointerDown(frame, { clientX: 200, clientY: 300, pointerId: 1 });
    fireEvent.pointerMove(frame, { clientX: 100, clientY: 300, pointerId: 1 }); // drag left: see further right
    fireEvent.pointerUp(frame, { clientX: 100, clientY: 300, pointerId: 1 });
    expect(box().style.transform).toBe('translate(-33.333%, -16.667%)');       // stops at the edge of the photo
    fireEvent.pointerMove(frame, { clientX: 0, clientY: 0, pointerId: 1 });     // not dragging any more
    expect(box().style.transform).toBe('translate(-33.333%, -16.667%)');
  });

  it('shows each whole photo, one at a time, with what was kept, before the last screen', () => {
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(rect);
    open();
    click('Yes, it is damage'); click('Next');
    click('Yes, it is damage'); click('Next');
    click('No'); pick('Nothing is there'); click('Next');
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('Look over the front cover');
    expect(screen.getByRole('status')).toHaveTextContent('Photo 1 of 2');
    expect(screen.getByRole('img', { name: 'Front cover, the whole photo' })).toBeInTheDocument();
    expect(document.querySelectorAll('.guided-box-outline')).toHaveLength(2);   // the two kept boxes on the front
    click('Add something on this photo');
    const surface = screen.getByLabelText('Draw a box around the damage');
    fireEvent.pointerDown(surface, { clientX: 40, clientY: 60 });
    fireEvent.pointerUp(surface, { clientX: 120, clientY: 180 });
    fireEvent.change(screen.getByLabelText('What kind of damage?'), { target: { value: 'stain' } });
    pick(/Moderate/); click('Next');
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('Look over the front cover');   // back where it was
    expect(document.querySelectorAll('.guided-box-outline')).toHaveLength(3);
    click('Nothing more on this photo');
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('Look over the back cover');
    click('Nothing more on this photo');
    expect(screen.getByRole('heading', { name: 'Before you finish' })).toBeInTheDocument();
  });

  // Robert, 14 Nov 2026 (Detective Comics #396): a tanning box ran the whole edge though the tanned area was small;
  // the boxes become training data, so the tester redraws the box tight around the damage.
  it('resizes the box by drawing it again over the photo, keeps the first box, and puts it back on request', () => {
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(rect);
    const { find, latest } = open();
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('Crease or bend');   // box [100, 800, 400, 860]
    click('Resize the box');
    const surface = screen.getByLabelText('Drag across just the damage');
    fireEvent.pointerDown(surface, { clientX: 0, clientY: 0, pointerId: 1 });
    fireEvent.pointerMove(surface, { clientX: 200, clientY: 300, pointerId: 1 });
    fireEvent.pointerUp(surface, { clientX: 200, clientY: 300, pointerId: 1 });
    // The view is the box with room around it, at least half as tall as wide on screen (photo 2:3): x 0..580,
    // y 720..940, over 400 x 600 px.
    expect(find('eye').bbox).toEqual([0, 720, 290, 830]);
    expect(find('eye').originalBbox).toEqual([100, 800, 400, 860]);              // the model's box is kept
    const caseLog = latest().find(c => c.id === 'c-front')!.auditLog;
    expect(caseLog[0]).toMatchObject({ event_type: 'bbox_resized', proposal_id: 'eye' });
    expect(screen.getByLabelText('Drag across just the damage')).toBeInTheDocument();   // redraw until it is right
    fireEvent.pointerDown(surface, { clientX: 10, clientY: 10, pointerId: 1 });
    fireEvent.pointerUp(surface, { clientX: 12, clientY: 11, pointerId: 1 });   // a slip of the finger changes nothing
    expect(find('eye').bbox).toEqual([0, 720, 290, 830]);
    click('Put the box back as it was');
    expect(find('eye').bbox).toEqual([100, 800, 400, 860]);
    expect(latest().find(c => c.id === 'c-front')!.auditLog[0]).toMatchObject({ event_type: 'bbox_reset', proposal_id: 'eye' });
    click('Done resizing');
    expect(screen.queryByLabelText('Drag across just the damage')).toBeNull();
  });
});

describe('the guided audit, the AI note in plain words (15 Nov)', () => {
  // Robert: "the vlm text can be extremely verbose ... summarize and clarify the source and notes".
  const LIVE = `Slight corner rounding and tiny edge abrasion/indentation right at the bottom-right corner tip.; review=context=Image 1 shows the bottom-right page corner., zoom=Image 2 confirms a small indentation.
VLM verdict: confirm
VLM evidence: Slight corner rounding and tiny edge abrasion/indentation right at the bottom-right corner tip.
Slight blunting and a small nick or wear mark along the paper edge at the bottom-right corner (corner_wear, damage=yes)
Consensus: rfdetr, vlm`;

  it('shows what the AI saw, what the checker said and what found it, with the full note folded away', () => {
    open(normalizeImportedAuditCases([{ id: 'c-one', title: 'Synthetic comic', view: 'front_flat', imageUrl: 'blob:front',
      proposals: [box('corner', 'corner_wear', { status: 'needs_review', vlmNotes: LIVE })] }]));
    const note = screen.getByRole('group', { name: 'What the AI noted' });
    expect(note).toHaveTextContent('Slight corner rounding and tiny edge abrasion/indentation right at the bottom-right corner tip.');
    expect(note).toHaveTextContent('The checker agreed this is damage.');
    expect(note).toHaveTextContent('Found by the damage finder and the AI checker');
    const full = screen.getByText('Show the full AI notes').closest('details')!;
    expect(full).not.toHaveAttribute('open');
    expect(full).toHaveTextContent('Consensus: rfdetr, vlm');                 // nothing is lost: the note as the node sent it
  });

  it('shows a short note it cannot read as it is, with nothing to unfold', () => {
    open(normalizeImportedAuditCases([{ id: 'c-one', title: 'Synthetic comic', view: 'front_flat', imageUrl: 'blob:front',
      proposals: [box('corner', 'corner_wear', { status: 'needs_review', vlmNotes: 'Possible crease near the bottom edge.' })] }]));
    expect(screen.getByRole('group', { name: 'What the AI noted' })).toHaveTextContent('Possible crease near the bottom edge.');
    expect(screen.queryByText('Show the full AI notes')).toBeNull();
  });
});

it('moves small losses to chips, clears stale sizes and saves a distinct answer for a large area', () => {
  const { find, latest } = open();
  click('Yes, it is damage');
  const family = () => screen.getByLabelText('What kind of damage?');
  fireEvent.change(family(), { target: { value: 'missing_piece' } });
  expect(find('eye').severityBand).toBeUndefined();
  expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  click(/Chip over 1\/8 in to 1\/4 in/);
  expect(find('eye')).toMatchObject({ family: 'tear_chip', severityBand: 2 });
  pick(/Major/);
  expect(find('eye')).toMatchObject({ family: 'tear_chip', severityBand: 4 });
  click(/Paper missing over 1\/4 in/);
  pick(/over 1\/4 in to 1\/2 in/);
  expect(find('eye')).toMatchObject({ family: 'missing_piece', severityBand: 1, attachmentState: 'sized_piece' });
  pick(/At least a third/);
  expect(find('eye')).toMatchObject({ severityBand: 5, attachmentState: 'third_of_cover' });
  expect(latest()[0].auditLog[0].after).toMatchObject({ attachment_state: 'third_of_cover' });
  pick(/Severe/);
  expect(find('eye')).toMatchObject({ severityBand: 5, attachmentState: 'sized_piece' });
  fireEvent.change(family(), { target: { value: 'spine_split' } });
  expect(find('eye').attachmentState).toBeUndefined();
  pick(/Split end to end/);
  expect(find('eye')).toMatchObject({ severityBand: 5, attachmentState: 'through' });
  fireEvent.change(family(), { target: { value: 'detached_cover' } });
  expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  pick('Off one staple');
  expect(find('eye').severityBand).toBeUndefined();
  expect(find('eye').attachmentState).toBe('one_staple');
});

it('lets a reviewer pair an angle with a kept flat of the same side and kind, or mark it separate', () => {
  const base = { title: 'Synthetic', imageUrl: 'blob:front', proposals: [] };
  const kept = { status: 'accepted', severityBand: 3 };
  const cases = normalizeImportedAuditCases([
    { ...base, id: 'flat', view: 'front_flat', proposals: [box('f', 'tear_chip', kept), box('corner', 'corner_wear', kept)] },
    { ...base, id: 'other', view: 'back_flat', proposals: [box('unrelated', 'tear_chip', kept)] },
    { ...base, id: 'angle', view: 'front_angled', proposals: [box('a', 'tear_chip', { severityBand: 2 })] },
  ]);
  const { find, latest } = open(cases);
  click('Yes, it is damage');
  const selector = screen.getByLabelText('Match to the flat photo') as HTMLSelectElement;
  expect(Array.from(selector.options).map(o => o.value)).toEqual(['auto', 'distinct', 'same:f']);
  fireEvent.change(selector, { target: { value: 'same:f' } });
  expect(find('a').viewMatch).toEqual({ mode: 'same', flatId: 'f' });
  expect(latest()[2].auditLog[0].event_type).toBe('view_match_changed');
  expect(screen.getByRole('img', { name: 'Selected flat box' })).toBeInTheDocument();
  fireEvent.change(selector, { target: { value: 'distinct' } });
  expect(normalizeImportedAuditCases(latest())[2].proposals[0].viewMatch).toEqual({ mode: 'distinct' });
  fireEvent.change(selector, { target: { value: 'auto' } });
  expect(find('a').viewMatch).toBeNull();
});
