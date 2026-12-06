import { useRef, useState, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from 'react';
import { MM_PER_INCH, pixelsPerInch, rulerLengthInches, type Point } from '../utils/ruler';
import './Ruler.css';

/**
 * A standard ruler laid over an audit photo (Robert, 13 Nov 2026): at most six inches, inches on the top edge to
 * 1/16 in, millimetres on the bottom edge. Drag it to move it, drag the round knob to turn it; with the keyboard,
 * the arrow keys move it (Shift for 1/2 in) and R turns it 15 degrees (Shift+R back).
 *
 * `view` is the part of the photo on screen, in audit canvas units: [left, top, width, height]. The overlay fills
 * its positioned parent, which must show exactly that part of the photo.
 */
export function RulerOverlay({ outline, aspect, view }: {
  outline: number[][] | undefined; aspect: number; view: readonly [number, number, number, number];
}) {
  const [left, top, width, height] = view;
  const ppi = pixelsPerInch(outline, aspect);
  const svg = useRef<SVGSVGElement>(null);
  const [center, setCenter] = useState<Point>(() => [left + width / 2, (top + height / 2) / aspect]);
  const [angle, setAngle] = useState(0);
  const drag = useRef<{ kind: 'move' | 'turn'; from: Point; center: Point } | null>(null);
  if (!ppi) return null;

  const inches = rulerLengthInches(width, ppi);
  const length = inches * ppi; const breadth = 1 * ppi; const x0 = -length / 2; const y0 = -breadth / 2;
  const font = 0.13 * ppi; const stroke = Math.max(0.6, ppi / 160);

  const toUnits = (event: ReactPointerEvent): Point => {
    const rect = svg.current!.getBoundingClientRect();
    return [left + ((event.clientX - rect.left) / Math.max(1, rect.width)) * width,
      (top + ((event.clientY - rect.top) / Math.max(1, rect.height)) * height) / aspect];
  };
  const start = (kind: 'move' | 'turn') => (event: ReactPointerEvent<SVGElement>) => {
    event.stopPropagation(); event.preventDefault();
    (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
    drag.current = { kind, from: toUnits(event), center };
  };
  const moveTo = (event: ReactPointerEvent<SVGElement>) => {
    const d = drag.current; if (!d) return;
    const at = toUnits(event);
    if (d.kind === 'move') setCenter([d.center[0] + at[0] - d.from[0], d.center[1] + at[1] - d.from[1]]);
    else setAngle(Math.round((Math.atan2(at[1] - d.center[1], at[0] - d.center[0]) * 180) / Math.PI));
  };
  const onKey = (event: KeyboardEvent<SVGGElement>) => {
    const step = (event.shiftKey ? 0.5 : 1 / 16) * ppi;
    const moves: Record<string, Point> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
    if (moves[event.key]) { event.preventDefault(); setCenter(([x, y]) => [x + moves[event.key][0], y + moves[event.key][1]]); }
    else if (event.key.toLowerCase() === 'r') { event.preventDefault(); setAngle(a => (a + (event.shiftKey ? -15 : 15) + 360) % 360); }
  };

  const inchTicks = Array.from({ length: inches * 16 + 1 }, (_, i) => {
    const size = i % 16 === 0 ? 0.28 : i % 8 === 0 ? 0.2 : i % 4 === 0 ? 0.15 : i % 2 === 0 ? 0.1 : 0.06;
    const x = x0 + (i * ppi) / 16;
    return <line key={`i${i}`} x1={x} y1={y0} x2={x} y2={y0 + size * ppi} />;
  });
  const mm = Math.floor(inches * MM_PER_INCH);
  const mmTicks = Array.from({ length: mm + 1 }, (_, i) => {
    const size = i % 10 === 0 ? 0.25 : i % 5 === 0 ? 0.16 : 0.09;
    const x = x0 + (i * ppi) / MM_PER_INCH;
    return <line key={`m${i}`} x1={x} y1={-y0} x2={x} y2={-y0 - size * ppi} />;
  });
  const labels = [
    ...Array.from({ length: inches }, (_, i) => <text key={`il${i}`} data-inch={i + 1} x={x0 + (i + 1) * ppi} y={y0 + 0.45 * ppi}
      textAnchor="middle" fontSize={font}>{i + 1}</text>),
    ...Array.from({ length: Math.floor(mm / 10) }, (_, i) => <text key={`cl${i}`} data-cm={i + 1} x={x0 + ((i + 1) * 10 * ppi) / MM_PER_INCH}
      y={-y0 - 0.3 * ppi} textAnchor="middle" fontSize={font * 0.85}>{i + 1}</text>),
  ];

  return <svg ref={svg} className="audit-ruler-layer" viewBox={`${left} ${top / aspect} ${width} ${height / aspect}`}
    preserveAspectRatio="none" onPointerMove={moveTo} onPointerUp={() => { drag.current = null; }}
    onPointerCancel={() => { drag.current = null; }}>
    <g role="group" aria-label="Move the ruler: drag it, or use the arrow keys; R turns it" tabIndex={0}
      className="audit-ruler" transform={`translate(${center[0]} ${center[1]}) rotate(${angle})`} onKeyDown={onKey}>
      <g role="img" aria-label={`Ruler, ${inches} in, with a metric edge in cm`} onPointerDown={start('move')}>
        <rect x={x0 - 0.12 * ppi} y={y0} width={length + 0.24 * ppi} height={breadth} rx={0.04 * ppi} className="audit-ruler-body" />
        <g className="audit-ruler-ticks" strokeWidth={stroke}>{inchTicks}{mmTicks}</g>
        <g className="audit-ruler-labels">{labels}</g>
        <text x={x0 + 0.1 * ppi} y={y0 + 0.45 * ppi} fontSize={font * 0.75} className="audit-ruler-units">in</text>
        <text x={x0 + 0.1 * ppi} y={-y0 - 0.3 * ppi} fontSize={font * 0.75} className="audit-ruler-units">cm</text>
      </g>
      <circle cx={x0 + length + 0.32 * ppi} cy={0} r={0.13 * ppi} className="audit-ruler-knob" onPointerDown={start('turn')}>
        <title>Drag to turn the ruler</title>
      </circle>
    </g>
  </svg>;
}

/** The button that shows or hides the ruler, off with the reason when the photo has no cover outline. */
export function RulerToggle({ shown, available, onToggle }: { shown: boolean; available: boolean; onToggle: () => void }) {
  return <button type="button" className="audit-button" aria-pressed={shown} disabled={!available} onClick={onToggle}
    title={available ? 'A ruler sized from the cover in this photo (a cover is about 10 1/4 in tall)'
      : 'No ruler for this photo: grading did not find the cover outline in it'}>
    {shown ? 'Hide ruler' : 'Show ruler'}
  </button>;
}
