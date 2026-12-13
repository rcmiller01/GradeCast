import { FlatMatchChoice } from '../components/FlatMatchChoice';
import { validMatch } from '../utils/viewMatch';
import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react';
import { VIRTUAL_CANVAS_SIZE } from '../constants/bbox';
import { markProposalHumanVerified } from '../services/auditTriageService';
import { PaperLossChoices } from '../components/PaperLossChoices';
import { retype, severityGuide, severityValue, sizeChoice, structuralLabel, withCountedBand } from '../utils/auditSeverity';
import type { AuditCase, AuditEventType, AuditFamily, AuditProposal, RejectionReason, SeverityBand } from '../types/audit';
import type { AuditGuide } from '../types/auditGuide';
import {
  BAND_NAMES, BY_EYE, NEW_BOX_FAMILY, REASONS, SMALLEST_DRAWN_BOX, VIEW_LABELS, buildQueue, duplicateTargets, isSettled, needsTester,
  whereOnCover,
  type Bbox, type QueueEntry,
} from '../utils/guidedAudit';
import { pageChoice } from '../utils/pageColor';
import { GuidedPaperChoice, makeAuditEvent, proposalSnapshot, type CaptureAuditAdapter } from './AuditPage';
import './GuidedAudit.css';
import { RulerOverlay, RulerToggle } from '../components/Ruler';
import { fitPolygon } from '../utils/annotationPolygon';
import { summarizeAiNote } from '../utils/aiNoteSummary';

/**
 * The guided audit (alpha plan M2.2): one box at a time, in plain words, for someone who has never
 * audited a comic. It works on the same review the full editor works on and saves through the same
 * adapter, so a book can be opened in either.
 */

const kindLabel = (family: string, guide?: AuditGuide) => guide?.kinds[family]?.label ?? family.replace(/_/g, ' ');
const clamp = (value: number) => Math.min(VIRTUAL_CANVAS_SIZE, Math.max(0, value));

/** How far a zoomed photo is moved, written for a CSS translate of the zoomed box (its own size is 100%). */
const shift = (at: number, zoom: number) => `${Number((-at * (zoom - 1) / zoom * 100).toFixed(3))}%`;
const between = (value: number) => Math.min(1, Math.max(0, value));

/**
 * The photo, cropped to the box with room around it and the box drawn on it, or the whole photo with every kept box
 * drawn on it. Zoom grows the photo inside a frame that keeps its size; drag it to see the rest (Robert, 14 Nov 2026).
 */
function BoxView({ imageUrl, bbox, label, outline, marks, view, onDraw }:
  { imageUrl: string; bbox?: Bbox; label: string; outline?: number[][]; marks?: Bbox[];
    /** The box the crop is built around; held still while the tester redraws (defaults to ``bbox``). */
    view?: Bbox;
    /** Redraw mode (Robert, 14 Nov 2026): a drag over the photo draws the box again instead of moving the photo. */
    onDraw?: (bbox: Bbox) => void }) {
  const [aspect, setAspect] = useState(2 / 3);
  const [ruler, setRuler] = useState(false);
  // Zoom (Robert, 13 Nov 2026: small ticks are missed at page size), and where in the zoomed photo the frame looks,
  // from 0 (left or top edge) to 1 (right or bottom edge).
  const [zoom, setZoom] = useState(1);
  const [at, setAt] = useState<[number, number]>([0.5, 0.5]);
  const drag = useRef<{ x: number; y: number; from: [number, number]; width: number; height: number }>();
  const inner = useRef<HTMLDivElement>(null);
  const [sketch, setSketch] = useState<{ from: [number, number]; to: [number, number] }>();
  const basis = view ?? bbox;
  const [x1, y1, x2, y2] = basis ?? [0, 0, VIRTUAL_CANVAS_SIZE, VIRTUAL_CANVAS_SIZE];
  const padX = basis ? Math.max((x2 - x1) * 0.6, 70) : 0; const padY = basis ? Math.max((y2 - y1) * 0.6, 70) : 0;
  // A box along a whole edge made a sliver of a view, too narrow to draw in (Robert, 14 Nov 2026): the view is at least
  // half as wide as it is tall on screen, and half as tall as it is wide, widened around the box's centre. Canvas
  // units are square while the photo is not, so the photo's own shape (``aspect``, width over height) is applied.
  const spanX = x2 - x1 + 2 * padX; const spanY = y2 - y1 + 2 * padY;
  const wantX = basis ? Math.max(spanX, (spanY * 0.5) / aspect) : spanX;
  const wantY = basis ? Math.max(spanY, spanX * 0.5 * aspect) : spanY;
  const left = clamp((x1 + x2) / 2 - wantX / 2); const top = clamp((y1 + y2) / 2 - wantY / 2);
  const width = Math.max(1, clamp((x1 + x2) / 2 + wantX / 2) - left); const height = Math.max(1, clamp((y1 + y2) / 2 + wantY / 2) - top);
  const ratio = (width * aspect) / height;
  const percent = (value: number, of: number) => `${(value / of) * 100}%`;
  const drawn = marks ?? (bbox ? [bbox] : []);
  /** A pointer position as canvas units, through the zoomed and moved crop. */
  const canvasPoint = (event: ReactPointerEvent<HTMLDivElement>): [number, number] => {
    const rect = (inner.current ?? event.currentTarget).getBoundingClientRect();
    return [clamp(left + ((event.clientX - rect.left) / Math.max(1, rect.width)) * width),
      clamp(top + ((event.clientY - rect.top) / Math.max(1, rect.height)) * height)];
  };
  const boxOf = (a: [number, number], b: [number, number]): Bbox =>
    [Math.round(Math.min(a[0], b[0])), Math.round(Math.min(a[1], b[1])), Math.round(Math.max(a[0], b[0])), Math.round(Math.max(a[1], b[1]))];
  const sketched = sketch ? boxOf(sketch.from, sketch.to) : undefined;
  return <><div className="guided-photo-tools" role="group" aria-label="Photo tools">
    <button type="button" className="guided-step" aria-label="Zoom out" disabled={zoom <= 1} onClick={() => setZoom(z => Math.max(1, z - 0.5))}>−</button>
    <span className="guided-zoom-value" aria-label="Photo zoom">{Math.round(zoom * 100)}%</span>
    <button type="button" className="guided-step" aria-label="Zoom in" disabled={zoom >= 4} onClick={() => setZoom(z => Math.min(4, z + 0.5))}>+</button>
    <RulerToggle shown={ruler} available={Boolean(outline)} onToggle={() => setRuler(shown => !shown)} />
    {zoom > 1 && <span className="guided-hint">{onDraw ? 'To move the photo, tap Done resizing first.' : 'Drag the photo to move it.'}</span>}
  </div>
  <div className={`guided-zoom${onDraw ? ' guided-zoom-draw' : zoom > 1 ? ' guided-zoom-pan' : ''}`}
    aria-label={onDraw ? 'Drag across just the damage' : 'Drag to move the photo'}
    style={{ maxWidth: `calc(46vh * ${ratio})`, aspectRatio: `${ratio}` }}
    onPointerDown={event => {
      if (onDraw) {
        event.currentTarget.setPointerCapture?.(event.pointerId);
        const point = canvasPoint(event); setSketch({ from: point, to: point }); return;
      }
      if (zoom <= 1) return;
      event.currentTarget.setPointerCapture?.(event.pointerId);
      const rect = event.currentTarget.getBoundingClientRect();
      drag.current = { x: event.clientX, y: event.clientY, from: at, width: Math.max(1, rect.width), height: Math.max(1, rect.height) };
    }}
    onPointerMove={event => {
      if (onDraw) { const point = canvasPoint(event); setSketch(current => (current ? { ...current, to: point } : current)); return; }
      const start = drag.current; if (!start || zoom <= 1) return;
      setAt([between(start.from[0] - (event.clientX - start.x) / ((zoom - 1) * start.width)),
        between(start.from[1] - (event.clientY - start.y) / ((zoom - 1) * start.height))]);
    }}
    onPointerUp={event => {
      drag.current = undefined;
      if (!onDraw || !sketch) return;
      const finished = boxOf(sketch.from, canvasPoint(event));
      setSketch(undefined);
      if (finished[2] - finished[0] >= SMALLEST_DRAWN_BOX && finished[3] - finished[1] >= SMALLEST_DRAWN_BOX) onDraw(finished);
    }}
    onPointerCancel={() => { drag.current = undefined; setSketch(undefined); }}>
  <div className="guided-box" ref={inner} style={{ width: `${zoom * 100}%`, height: `${zoom * 100}%`, transform: `translate(${shift(at[0], zoom)}, ${shift(at[1], zoom)})` }}>
    <img src={imageUrl} alt={label} draggable={false}
      onLoad={event => { const image = event.currentTarget; if (image.naturalWidth && image.naturalHeight) setAspect(image.naturalWidth / image.naturalHeight); }}
      style={{ width: percent(VIRTUAL_CANVAS_SIZE, width), height: percent(VIRTUAL_CANVAS_SIZE, height), left: percent(-left, width), top: percent(-top, height) }} />
    {drawn.map(([a1, b1, a2, b2], n) => <span key={n} className="guided-box-outline"
      style={{ left: percent(a1 - left, width), top: percent(b1 - top, height), width: percent(a2 - a1, width), height: percent(b2 - b1, height) }} />)}
    {sketched && <span className="guided-box-outline guided-box-sketch" style={{ left: percent(sketched[0] - left, width),
      top: percent(sketched[1] - top, height), width: percent(sketched[2] - sketched[0], width), height: percent(sketched[3] - sketched[1], height) }} />}
    {ruler && <RulerOverlay key={`${left}:${top}`} outline={outline} aspect={aspect} view={[left, top, width, height]} />}
  </div></div></>;
}

/** The whole photo, to draw a box on with a finger or a mouse. */
function DrawSurface({ imageUrl, onDrawn }: { imageUrl: string; onDrawn: (bbox: Bbox) => void }) {
  const [start, setStart] = useState<[number, number]>();
  const [end, setEnd] = useState<[number, number]>();
  const point = (event: ReactPointerEvent<HTMLDivElement>): [number, number] => {
    const rect = event.currentTarget.getBoundingClientRect();
    return [clamp(((event.clientX - rect.left) / Math.max(1, rect.width)) * VIRTUAL_CANVAS_SIZE),
      clamp(((event.clientY - rect.top) / Math.max(1, rect.height)) * VIRTUAL_CANVAS_SIZE)];
  };
  const box = (a: [number, number], b: [number, number]): Bbox =>
    [Math.round(Math.min(a[0], b[0])), Math.round(Math.min(a[1], b[1])), Math.round(Math.max(a[0], b[0])), Math.round(Math.max(a[1], b[1]))];
  const drawn = start && end ? box(start, end) : undefined;
  return <div className="guided-draw" aria-label="Draw a box around the damage" role="application"
    onPointerDown={event => { event.currentTarget.setPointerCapture?.(event.pointerId); const at = point(event); setStart(at); setEnd(at); }}
    onPointerMove={event => { if (start) setEnd(point(event)); }}
    onPointerUp={event => {
      if (!start) return;
      const finished = box(start, point(event));
      setStart(undefined); setEnd(undefined);
      if (finished[2] - finished[0] >= SMALLEST_DRAWN_BOX && finished[3] - finished[1] >= SMALLEST_DRAWN_BOX) onDrawn(finished);
    }}>
    <img src={imageUrl} alt="" draggable={false} />
    {drawn && <span className="guided-box-outline" style={{ left: `${drawn[0] / 10}%`, top: `${drawn[1] / 10}%`,
      width: `${(drawn[2] - drawn[0]) / 10}%`, height: `${(drawn[3] - drawn[1]) / 10}%` }} />}
  </div>;
}

/** What a box that is not a duplicate carries: nothing. Spread over a box to forget a link. */
const NO_DUPLICATE = { duplicateResolution: undefined, canonicalDuplicateAuditSessionId: undefined, canonicalDuplicateProposalId: undefined };

function Choice({ name, checked, onPick, children }: { name?: string; checked: boolean; onPick: () => void; children: React.ReactNode }) {
  return <button type="button" role="radio" aria-checked={checked} aria-label={name} className="guided-choice" onClick={onPick}>{children}</button>;
}

export function GuidedAudit({ capture, guide }: { capture: CaptureAuditAdapter; guide?: AuditGuide }) {
  const [cases, setCases] = useState<AuditCase[]>(capture.initialCases);
  const { reviewEverything } = capture;
  const [queue, setQueue] = useState<QueueEntry[]>(() => buildQueue(capture.initialCases, reviewEverything));
  const [start] = useState(() => queue.findIndex(item => {
    const view = cases.find(c => c.id === item.caseId);
    const box = view?.proposals.find(p => p.id === item.proposalId);
    return view && box && (!isSettled(box, view, reviewEverything) || !validMatch(cases, view, box));
  }));
  const [index, setIndex] = useState(Math.max(start, 0));
  const [phase, setPhase] = useState<'review' | 'photos' | 'checklist'>(start < 0 ? 'photos' : 'review');
  // The whole photos, one at a time, before the last screen (Robert, 14 Nov 2026); shown once on the way through.
  const [photoAt, setPhotoAt] = useState(0);
  const [lookedOver, setLookedOver] = useState(false);
  const [saidNo, setSaidNo] = useState<Record<string, boolean>>({});
  const [adding, setAdding] = useState<'choose' | string>();
  const [looked, setLooked] = useState(false);
  const [finishing, setFinishing] = useState(false);
  // A box opened from the last screen, or drawn while looking over a photo, goes back there on Next.
  const [returnTo, setReturnTo] = useState<'photos' | 'checklist'>();
  // Redrawing the box in front of the tester (Robert, 14 Nov 2026): the crop stays on the box as it was when they began.
  const [resizing, setResizing] = useState<Bbox>();
  const [error, setError] = useState<string>();
  const onChange = useRef(capture.onChange);
  const pristine = useRef(true);
  onChange.current = capture.onChange;

  const entry = queue[index];
  const auditCase = entry && cases.find(candidate => candidate.id === entry.caseId);
  const proposal = auditCase?.proposals.find(candidate => candidate.id === entry.proposalId);
  const key = entry ? `${entry.caseId}:${entry.proposalId}` : '';

  // Every change goes to the durable draft at once; the page that owns it decides when to send it.
  useEffect(() => {
    if (pristine.current) { pristine.current = false; return; }
    onChange.current(cases, entry?.caseId ?? null, reviewEverything);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- a change of box alone is not a change to save
  }, [cases]);

  // The boxes still waiting for an answer, in queue order. A box can lose its answer after the tester passed it
  // (a duplicate whose box is turned down later), so the last screen names them (Robert, 14 Nov 2026, ASM #70).
  const waiting = useMemo(() => queue.flatMap((item, at) => {
    const inCase = cases.find(c => c.id === item.caseId);
    const found = inCase?.proposals.find(p => p.id === item.proposalId);
    return inCase && found && isSettled(found, inCase, reviewEverything) && validMatch(cases, inCase, found) ? [] : [{ at, auditCase: inCase, proposal: found }];
  }), [queue, cases, reviewEverything]);
  const settled = queue.length - waiting.length;
  const automatic = useMemo(() => reviewEverything ? 0 : cases.reduce((count, c) => count + c.proposals.filter(p => !needsTester(p)).length, 0), [cases, reviewEverything]);
  // Every kept box, the way the grade will read it. "Automatic" is one the first pass kept that nobody has opened.
  const kept = useMemo(() => cases.flatMap(c => c.proposals
    .filter(p => p.status === 'accepted' && p.family !== 'custom')
    .map(p => ({ auditCase: c, proposal: p,
      automatic: !needsTester(p) && !queue.some(item => item.caseId === c.id && item.proposalId === p.id) }))), [cases, queue]);

  /** Change the box in front of the tester, with the event the audit log keeps when it is a decision. */
  const change = useCallback((updater: (current: AuditProposal) => AuditProposal, eventType?: AuditEventType, details = '') => {
    if (!entry) return;
    setCases(previous => previous.map(current => {
      if (current.id !== entry.caseId) return current;
      const before = current.proposals.find(p => p.id === entry.proposalId);
      if (!before) return current;
      const updatedAt = new Date().toISOString();
      const changed = updater(before);
      const after = { ...withCountedBand(changed, guide?.kinds[changed.family]?.count_bands), updatedAt };
      const event = eventType && makeAuditEvent({ auditCase: current, proposal: after, eventType,
        before: proposalSnapshot(before), after: proposalSnapshot(after), details });
      return { ...current, updatedAt,
        proposals: current.proposals.map(p => (p.id === entry.proposalId ? (event ? markProposalHumanVerified(after) : after) : p)),
        auditLog: event ? [event, ...current.auditLog] : current.auditLog };
    }));
  }, [entry, guide]);

  useEffect(() => { setResizing(undefined); }, [key]);
  function resize(next: Bbox) {
    if (!proposal) return;
    const [a1, b1, a2, b2] = proposal.bbox;
    const moved = a2 - a1 === next[2] - next[0] && b2 - b1 === next[3] - next[1];
    change(current => ({ ...current, bbox: next, polygon: current.polygon ? fitPolygon(current.polygon, next) : current.polygon }),
      moved ? 'bbox_moved' : 'bbox_resized', next.join(','));
  }
  function putBoxBack() {
    if (!proposal) return;
    change(current => ({ ...current, bbox: current.originalBbox, polygon: current.originalPolygon }), 'bbox_reset', proposal.originalBbox.join(','));
  }

  function keep() {
    if (!proposal || !auditCase) return;
    setSaidNo(previous => ({ ...previous, [key]: false }));
    if (proposal.status !== 'accepted' || !isSettled(proposal, auditCase, reviewEverything)) {
      change(current => ({ ...current, status: 'accepted', rejectionReason: undefined, ...NO_DUPLICATE }), 'proposal_accepted', 'Kept in the guided audit');
    }
  }
  function turnDown(reason: RejectionReason) {
    // The server takes a duplicate link with that reason only, and wants one of its two states with it.
    change(current => ({ ...current, status: 'rejected', viewMatch: null, rejectionReason: reason, ...NO_DUPLICATE,
      ...(reason === 'rejected_duplicate' ? { duplicateResolution: 'needs_canonical' as const } : {}) }), 'proposal_rejected', reason);
  }
  function sameAs(other: AuditProposal) {
    if (!auditCase) return;
    change(current => ({ ...current, duplicateResolution: 'linked', canonicalDuplicateAuditSessionId: auditCase.id,
      canonicalDuplicateProposalId: other.id }), 'proposal_rejected', `rejected_duplicate of ${other.id}`);
  }
  function addBox(caseId: string, bbox: Bbox) {
    const target = cases.find(c => c.id === caseId);
    if (!target) return;
    const createdAt = new Date().toISOString();
    const drawn: AuditProposal = {
      id: `manual-${crypto.randomUUID()}`, family: NEW_BOX_FAMILY, originalFamily: NEW_BOX_FAMILY, bbox, originalBbox: bbox,
      status: 'accepted', originalStatus: 'needs_review', source: 'manual', pressability: 'unknown', colorBreak: null,
      vlm: { mode: 'combined', model: 'human_added', confidence: 1, parsed: true, evidence: { human_verified: true } },
      vlmNotes: '', originalVlmNotes: '', vlmReviewReasons: [], originalVlmReviewReasons: [], reviewerNote: 'Human-added box.', updatedAt: createdAt,
    };
    const event = makeAuditEvent({ auditCase: target, proposal: drawn, eventType: 'box_added', before: { proposal_exists: false },
      after: proposalSnapshot(drawn), details: bbox.join(','), reason: 'Human-added box' });
    setCases(previous => previous.map(c => (c.id === caseId
      ? { ...c, updatedAt: createdAt, proposals: [...c.proposals, drawn], auditLog: [event, ...c.auditLog] } : c)));
    setQueue(previous => [...previous, { caseId, proposalId: drawn.id, doubtful: false }]);
    if (phase === 'photos') setReturnTo('photos');
    setIndex(queue.length); setPhase('review'); setAdding(undefined);
  }
  /** Open any box from the last screen, even one the first pass settled; Next comes back to the last screen. */
  function lookAt(caseId: string, proposalId: string) {
    const at = queue.findIndex(item => item.caseId === caseId && item.proposalId === proposalId);
    openFromLastScreen(at >= 0 ? at : queue.length);
    if (at < 0) setQueue(previous => [...previous, { caseId, proposalId, doubtful: false }]);
  }
  function openFromLastScreen(at: number) {
    setIndex(at); setReturnTo('checklist'); setPhase('review');
  }
  function next() {
    if (returnTo) { setPhase(returnTo); setReturnTo(undefined); }
    else if (waiting.length) setIndex((waiting.find(item => item.at > index) ?? waiting[0]).at);
    else if (!lookedOver) { setPhotoAt(0); setPhase('photos'); }
    else setPhase('checklist');
  }
  async function finish(destination?: 'grade') {
    setFinishing(true); setError(undefined);
    try {
      if (destination) await capture.onComplete(cases, reviewEverything, destination);
      else await capture.onComplete(cases, reviewEverything);
    }
    catch (reason) { setError(reason instanceof Error ? reason.message : 'The audit could not be finished. Try again.'); }
    finally { setFinishing(false); }
  }

  const progress = <p className="guided-progress" role="status">{settled} of {queue.length} checked</p>;
  const addButton = <button type="button" className="guided-secondary" onClick={() => setAdding('choose')}>Add a missed defect</button>;

  if (adding) {
    const target = adding === 'choose' ? undefined : cases.find(c => c.id === adding);
    return <section className="guided-audit" aria-label="Guided audit">
      {progress}
      <h2>{target ? `Draw a box on the ${VIEW_LABELS[target.view].toLowerCase()}` : 'Which photo is it on?'}</h2>
      {target ? <>
        <p className="guided-hint">Press and drag across the damage. You pick what it is next.</p>
        <DrawSurface imageUrl={target.imageUrl} onDrawn={bbox => addBox(target.id, bbox)} />
      </> : <div className="guided-views">{cases.map(c => <button type="button" key={c.id} className="guided-view" onClick={() => setAdding(c.id)}>
        <img src={c.imageUrl} alt="" />{VIEW_LABELS[c.view]}</button>)}</div>}
      <div className="guided-nav"><button type="button" className="guided-secondary" onClick={() => setAdding(undefined)}>Cancel</button></div>
    </section>;
  }

  const photo = cases[photoAt];
  if (phase === 'photos' && photo) {
    const keptHere = photo.proposals.filter(p => p.status === 'accepted' && p.family !== 'custom').map(p => p.bbox as Bbox);
    return <section className="guided-audit" aria-label="Guided audit">
      <p className="guided-progress" role="status">Photo {photoAt + 1} of {cases.length}</p>
      <h2>Look over the {VIEW_LABELS[photo.view].toLowerCase()}</h2>
      <p className="guided-hint">Every box you kept is drawn on it. Look for anything missed: {(guide?.check_by_eye ?? BY_EYE).join(', ')}, or damage with no box.</p>
      <BoxView key={photo.id} imageUrl={photo.imageUrl} label={`${VIEW_LABELS[photo.view]}, the whole photo`} marks={keptHere}
        outline={capture.coverOutlines?.[photo.id]} />
      <div className="guided-nav">
        <button type="button" className="guided-secondary" disabled={photoAt === 0 && queue.length === 0}
          onClick={() => { if (photoAt > 0) setPhotoAt(photoAt - 1); else { setIndex(queue.length - 1); setPhase('review'); } }}>Back</button>
        <button type="button" className="guided-secondary" onClick={() => setAdding(photo.id)}>Add something on this photo</button>
        <button type="button" className="guided-primary" onClick={() => {
          if (photoAt + 1 < cases.length) setPhotoAt(photoAt + 1); else { setLookedOver(true); setPhase('checklist'); }
        }}>Nothing more on this photo</button>
      </div>
    </section>;
  }

  if (phase === 'checklist' || !proposal || !auditCase) {
    const open = waiting.length;
    const rejected = cases.flatMap(c => c.proposals.filter(p => p.status === 'rejected').map(p => ({ c, p })));
    return <section className="guided-audit" aria-label="Guided audit">
      {progress}
      <h2>Before you finish</h2>
      <GuidedPaperChoice cases={cases} setCases={setCases} />
      {queue.length === 0 && <p>The app found nothing to check on this comic.</p>}
      {/* Robert, 13 Nov 2026: everything that lowers the grade is seen before finishing, kept automatically or not. */}
      <h3 id="guided-kept-heading">Everything that counts toward the grade ({kept.length})</h3>
      {kept.length === 0 ? <p className="guided-hint">Nothing is kept on this comic.</p>
        : <ul className="guided-kept" aria-label="Everything that counts toward the grade">
          {kept.map(({ auditCase: inCase, proposal: box, automatic: auto }) => {
            const kind = guide?.kinds[box.family];
            const amount = structuralLabel(box, guide) ?? (box.severityBand
              ? (guide?.bands ?? BAND_NAMES)[box.severityBand - 1] : 'answer needed');
            const many = (box.defectCount ?? 1) > 1 ? ` · ${box.defectCount}${kind?.count_bands ? ' ticks' : ' in the box'}` : '';
            return <li key={`${inCase.id}:${box.id}`}>
              <span>{VIEW_LABELS[inCase.view]} · {whereOnCover(box.bbox)} · {kindLabel(box.family, guide)} · {amount}{many}</span>
              {auto && <span className="guided-tag">kept automatically</span>}
              <button type="button" className="guided-secondary" onClick={() => lookAt(inCase.id, box.id)}>Look at it</button>
            </li>;
          })}
        </ul>}
      {rejected.length > 0 && <details className="guided-previous">
        <summary>Rejected boxes ({rejected.length})</summary>
        <ul className="guided-kept">{rejected.map(({ c, p }) => <li key={c.id + ':' + p.id}>
          <span>{VIEW_LABELS[c.view]} · {whereOnCover(p.bbox)} · {kindLabel(p.family, guide)}</span>
          <button type="button" className="guided-secondary" onClick={() => lookAt(c.id, p.id)}>Review rejected box</button>
        </li>)}</ul>
      </details>}
      <div className="guided-by-eye">
        <p><strong>Check by eye: {(guide?.check_by_eye ?? BY_EYE).join(', ')}.</strong> These can be easy to miss. Add any the app missed.</p>
        {addButton}
        <label className="guided-check"><input type="checkbox" checked={looked} onChange={event => setLooked(event.target.checked)} />I have looked for these</label>
      </div>
      {open > 0 && <>
        <p className="guided-hint">{open} {open === 1 ? 'box still needs' : 'boxes still need'} an answer.</p>
        <ul className="guided-kept" aria-label="Still needs an answer">
          {waiting.map(({ at, auditCase: inCase, proposal: box }) => <li key={at}>
            <span>{inCase ? VIEW_LABELS[inCase.view] : 'Photo'}{box ? ` · ${whereOnCover(box.bbox)} · ${kindLabel(box.family, guide)}` : ''}</span>
            <button type="button" className="guided-secondary" onClick={() => openFromLastScreen(at)}>Answer it</button>
          </li>)}
        </ul>
      </>}
      {error && <p className="guided-error" role="alert">{error}</p>}
      <div className="guided-nav">
        {cases.length > 0 && <button type="button" className="guided-secondary"
          onClick={() => { if (waiting.length) { setIndex(waiting[0].at); setPhase('review'); } else { setPhotoAt(cases.length - 1); setPhase('photos'); } }}>Back</button>}
        <button type="button" className="guided-secondary" disabled={!looked || !pageChoice(cases) || open > 0 || finishing || capture.blocked}
          onClick={() => void finish()}>Finish &amp; next</button>
        <button type="button" className="guided-primary" disabled={!looked || !pageChoice(cases) || open > 0 || finishing || capture.blocked}
          onClick={() => void finish('grade')}>Finish and see grade</button>
      </div>
    </section>;
  }

  const entryGuide = severityGuide(proposal.family, guide);
  const selectedSize = severityValue(proposal);
  const rejecting = proposal.status === 'rejected' || saidNo[key];
  const keeping = proposal.status === 'accepted' && !saidNo[key];
  const families = [...new Set([...(guide?.offered ?? []), proposal.family])];
  const others = duplicateTargets(auditCase, proposal);
  // A duplicate whose box was turned down or made a duplicate later (Robert, 14 Nov 2026, ASM #70): say so, or Next is
  // dark with no reason given.
  const lostLink = proposal.status === 'rejected' && proposal.rejectionReason === 'rejected_duplicate'
    && proposal.duplicateResolution === 'linked' && !isSettled(proposal, auditCase)
    ? auditCase.proposals.find(other => other.id === proposal.canonicalDuplicateProposalId) : undefined;
  const count = proposal.defectCount ?? 1;
  const colour = (value: boolean | null) => change(current => ({ ...current, colorBreak: value }),
    'severity_changed', 'Colour break · ' + (value == null ? 'Not sure' : value ? 'Yes' : 'No'));
  const setCount = (value: number) => change(current => ({ ...current, defectCount: value }),
    'severity_changed', `${entryGuide?.count_bands ? 'Ticks' : 'Marks'} · ${value}`);

  return <section className="guided-audit" aria-label="Guided audit">
    {progress}
    <header className="guided-heading">
      <p className="guided-view-name">{VIEW_LABELS[auditCase.view]}</p>
      <h2>{whereOnCover(proposal.bbox)} · {kindLabel(proposal.family, guide)}</h2>
      {entry.doubtful && <span className="guided-tag">Needs your eye</span>}
    </header>
    <BoxView key={proposal.id} imageUrl={auditCase.imageUrl} bbox={proposal.bbox as Bbox} label={`${VIEW_LABELS[auditCase.view]}, the boxed area`}
      outline={capture.coverOutlines?.[auditCase.id]} view={resizing} onDraw={resizing ? resize : undefined} />
    <div className="guided-resize" role="group" aria-label="Box size">
      {resizing ? <>
        <p className="guided-hint">Drag across just the damage. Draw again to change it.</p>
        <button type="button" className="guided-secondary" disabled={proposal.bbox.join(',') === proposal.originalBbox.join(',')}
          onClick={putBoxBack}>Put the box back as it was</button>
        <button type="button" className="guided-secondary" onClick={() => setResizing(undefined)}>Done resizing</button>
      </> : <button type="button" className="guided-secondary" onClick={() => setResizing(proposal.bbox as Bbox)}>Resize the box</button>}
    </div>
    {proposal.vlmNotes && <AiNote note={proposal.vlmNotes} />}

    <div className="guided-question" role="group" aria-label="Is this damage on the comic?">
      <p>Is this damage on the comic?</p>
      <div className="guided-row">
        <button type="button" className="guided-answer" aria-pressed={keeping} onClick={keep}>Yes, it is damage</button>
        <button type="button" className="guided-answer" aria-pressed={Boolean(rejecting)} onClick={() => setSaidNo(previous => ({ ...previous, [key]: true }))}>No</button>
      </div>
    </div>

    {rejecting && <div className="guided-question" role="radiogroup" aria-label="Why not?">
      <p>Why not?</p>
      {REASONS.map(reason => <Choice key={reason.id} checked={proposal.status === 'rejected' && proposal.rejectionReason === reason.id}
        onPick={() => turnDown(reason.id)}>{reason.label}</Choice>)}
      {lostLink && <p className="guided-error" role="alert">The box you said this is the same as
        ({whereOnCover(lostLink.bbox)} · {kindLabel(lostLink.family, guide)}) no longer counts. Pick the box it is the same as now, or another reason.</p>}
      {proposal.status === 'rejected' && proposal.rejectionReason === 'rejected_duplicate' && (others.length
        ? <div className="guided-question" role="radiogroup" aria-label="Which box is it the same as?">
          <p>Which box is it the same as?</p>
          {others.map(other => <Choice key={other.id} onPick={() => sameAs(other)}
            checked={proposal.duplicateResolution === 'linked' && proposal.canonicalDuplicateProposalId === other.id}>
            {whereOnCover(other.bbox)} · {kindLabel(other.family, guide)}</Choice>)}
        </div>
        : <p className="guided-hint">Keep the other box first, then come back to this one.</p>)}
      {proposal.status === 'rejected' && proposal.rejectionReason === 'other' && <label className="guided-field">What is it?
        <input type="text" value={proposal.reviewerNote} maxLength={200}
          onChange={event => change(current => ({ ...current, reviewerNote: event.target.value }))} /></label>}
    </div>}

    {keeping && <>
      <label className="guided-field">What kind of damage?
        <select value={proposal.family} onChange={event => change(current => retype(current, event.target.value as AuditFamily),
          'family_changed', event.target.value)}>
          {families.map(family => <option key={family} value={family}>{kindLabel(family, guide)}</option>)}
        </select></label>

      <FlatMatchChoice cases={cases} angle={auditCase} box={proposal} onChange={viewMatch =>
        change(current => ({ ...current, viewMatch }), 'view_match_changed', viewMatch?.mode ?? 'auto')} />
      {entryGuide?.guidance && <p className="guided-hint">{entryGuide.guidance}</p>}
      <PaperLossChoices family={proposal.family} choose={(family, band) =>
        change(current => sizeChoice(retype(current, family), band), 'family_changed', kindLabel(family, guide))} />
      {proposal.family === 'detached_cover'
        ? <div className="guided-question" role="radiogroup" aria-label="How far off is the cover?">
          <p>How far off is the cover?</p>
          {(entryGuide?.states ?? []).map(state => <Choice key={state.id} checked={proposal.attachmentState === state.id}
            onPick={() => change(current => sizeChoice(current, undefined, state.id), 'severity_changed', state.label)}>{state.label}</Choice>)}
        </div>
        : entryGuide?.count_bands ? <p className="guided-question guided-counted-band" aria-label="Band from the count">
          {proposal.defectCount && proposal.severityBand
            ? <><strong>{(guide?.bands ?? BAND_NAMES)[proposal.severityBand - 1]}</strong> · {entryGuide.descriptions?.[proposal.severityBand - 1]}</>
            : <strong>Count the ticks before continuing.</strong>}
          <span className="guided-hint"> The band comes from how many ticks you count.</span></p>
        : <div className="guided-question" role="radiogroup" aria-label="How bad is it?">
          <p>How bad is it?</p>
          {(guide?.bands ?? BAND_NAMES).map((name, position) => <Choice key={name} checked={selectedSize === String(position + 1)}
            onPick={() => { if (selectedSize !== String(position + 1)) change(current => sizeChoice(current, (position + 1) as SeverityBand), 'severity_changed', name); }}>
            <strong>{name}</strong>{entryGuide?.descriptions?.[position] && <span>{entryGuide.descriptions[position]}</span>}</Choice>)}
          {entryGuide?.states?.map(state => <Choice key={state.id} checked={selectedSize === state.id}
            onPick={() => change(current => sizeChoice(current, undefined, state.id), 'severity_changed', state.label)}>
            {state.label}</Choice>)}
        </div>}

      {entryGuide?.asks_colour_break && <div className="guided-question" role="radiogroup" aria-label="Is the colour broken along it?">
        <p>Is the colour broken along it? A white or pale line means it is.</p>
        <div className="guided-row">
          <Choice name="The colour is broken" checked={proposal.colorBreak === true} onPick={() => colour(true)}>Yes</Choice>
          <Choice name="The colour is not broken" checked={proposal.colorBreak === false} onPick={() => colour(false)}>No</Choice>
          <Choice name="Not sure" checked={proposal.colorBreak === null} onPick={() => colour(null)}>Not sure</Choice>
        </div>
      </div>}

      {proposal.family !== 'detached_cover' && !entryGuide?.states?.some(s => s.id === selectedSize)
        && <div className="guided-question guided-count">
        <p id="guided-count-label">{entryGuide?.count_bands ? 'How many ticks are in the box?' : 'How many like this are in the box?'}</p>
        <div className="guided-row">
          {entryGuide?.count_bands && !proposal.defectCount &&
            <button type="button" className="guided-secondary" onClick={() => setCount(1)}>Confirm 1 tick</button>}
          <button type="button" className="guided-step" aria-label="One fewer" disabled={count <= 1}
            onClick={() => setCount(Math.max(1, count - 1))}>−</button>
          <strong className="guided-count-value" aria-labelledby="guided-count-label">{count}</strong>
          <button type="button" className="guided-step" aria-label="One more" disabled={count >= 50}
            onClick={() => setCount(Math.min(50, count + 1))}>+</button>
        </div>
      </div>}
    </>}

    <div className="guided-nav">
      <button type="button" className="guided-secondary" disabled={index === 0} onClick={() => setIndex(index - 1)}>Back</button>
      <button type="button" className="guided-primary" disabled={!isSettled(proposal, auditCase, reviewEverything)
        || !validMatch(cases, auditCase, proposal) || (rejecting && proposal.status !== 'rejected')} onClick={next}>Next</button>
    </div>
    <footer className="guided-foot">
      {addButton}
      {automatic > 0 && <p className="guided-hint">{automatic} {automatic === 1 ? 'box was' : 'boxes were'} settled automatically.</p>}
    </footer>
  </section>;
}

/** The AI's note in plain words: what it saw, what the checker said, what found it; the note as sent folded away
 *  (Robert, 15 Nov: "the vlm text can be extremely verbose"). A note it cannot read is shown as it is. */
function AiNote({ note }: { note: string }) {
  const { saw, verdict, foundBy } = summarizeAiNote(note);
  const summarized = Boolean(saw || verdict || foundBy);
  const whole = !summarized || (saw === note.trim() && !verdict && !foundBy);
  return <div className="guided-note" role="group" aria-label="What the AI noted">
    {summarized ? <>
      {saw && <p className="guided-note__saw">{saw}</p>}
      {verdict && <p className="guided-note__verdict">{verdict}</p>}
      {foundBy && <p className="guided-note__by">Found by {foundBy}</p>}
    </> : <p className="guided-note__saw">{note}</p>}
    {!whole && <details className="guided-note__full">
      <summary>Show the full AI notes</summary>
      <p>{note}</p>
    </details>}
  </div>;
}
