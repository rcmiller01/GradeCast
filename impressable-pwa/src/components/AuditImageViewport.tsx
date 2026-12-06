import { useLayoutEffect, useRef, useState, type ComponentProps } from 'react';
import { DefectOverlayCanvas } from './Scan/DefectOverlayCanvas';
import { RulerOverlay, RulerToggle } from './Ruler';
import { VIRTUAL_CANVAS_SIZE } from '../constants/bbox';

/** Zoom the canvas container, not its CSS transform, so box coordinates still
 * round-trip through the existing ResizeObserver and virtual-coordinate mapping.
 * Mount with a view/image key to reset magnification when changing photos.
 *
 * `coverOutline` (the photo's cover outline in canvas units) sizes the ruler; without it the ruler is off.
 */
export function AuditImageViewport({ coverOutline, ...props }: ComponentProps<typeof DefectOverlayCanvas> & { coverOutline?: number[][] }) {
  const [zoom, setZoom] = useState(1);
  const [ruler, setRuler] = useState(false);
  const scroll = useRef<HTMLDivElement>(null);
  const surface = useRef<HTMLDivElement>(null);
  const [photo, setPhoto] = useState<{ top: number; left: number; width: number; height: number; aspect: number }>();
  function fitWidth() {
    setZoom(1);
    if (scroll.current) { scroll.current.scrollLeft = 0; scroll.current.scrollTop = 0; }
  }
  // The ruler lies exactly over the photo canvas, which may sit below a drawing hint, at every zoom.
  useLayoutEffect(() => {
    if (!ruler) return;
    const canvas = surface.current?.querySelector('canvas'); if (!canvas) return;
    const measure = () => {
      const w = canvas.clientWidth || canvas.width; const h = canvas.clientHeight || canvas.height;
      if (w > 0 && h > 0) setPhoto({ top: canvas.offsetTop, left: canvas.offsetLeft, width: w, height: h, aspect: w / h });
    };
    measure();
    const observer = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(measure);
    observer?.observe(canvas);
    return () => observer?.disconnect();
  }, [ruler, zoom]);
  return <>
    <div className="audit-image-tools" role="group" aria-label="Comic image zoom">
      <button className="audit-button" type="button" aria-label="Zoom out" disabled={zoom <= 1}
        onClick={() => setZoom(value => Math.max(1, value - 0.25))}>−</button>
      <output aria-label="Image zoom" title="Magnification relative to the available comic width">{Math.round(zoom * 100)}%</output>
      <button className="audit-button" type="button" aria-label="Zoom in" disabled={zoom >= 4}
        onClick={() => setZoom(value => Math.min(4, value + 0.25))}>+</button>
      <button className="audit-button" type="button" onClick={fitWidth}>Fit width</button>
      <RulerToggle shown={ruler} available={Boolean(coverOutline)} onToggle={() => setRuler(shown => !shown)} />
      <span className="audit-image-hint">Scroll to explore the enlarged photo.</span>
    </div>
    <div className="audit-canvas-wrap">
      <div className="audit-canvas-inner" ref={scroll} tabIndex={0} role="region" aria-label="Comic image viewport">
        <div className="audit-canvas-surface" ref={surface} style={{width:`${zoom * 100}%`, position: 'relative'}}>
          <DefectOverlayCanvas {...props} />
          {ruler && photo && <div className="audit-ruler-frame" style={{ top: photo.top, left: photo.left, width: photo.width, height: photo.height }}>
            <RulerOverlay outline={coverOutline} aspect={photo.aspect} view={[0, 0, VIRTUAL_CANVAS_SIZE, VIRTUAL_CANVAS_SIZE]} />
          </div>}
        </div>
      </div>
    </div>
  </>;
}
