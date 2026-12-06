import { polygonBounds, pointInPolygon, movePolygon, tracePolygon, validPolygon, type AnnotationPolygon, type OutlinePoint } from '../../utils/annotationPolygon';
import { useRef, useEffect, useState, useCallback } from 'react';
import { Defect, AnnotationStyles } from '../../types/nodeTypes';
import { getAnnotationStyleFor } from '../../data/annotationStyles';
import { VIRTUAL_CANVAS_SIZE } from '../../constants/bbox';

/* ──────────────────────── Handle / Drag Types ──────────────────────── */

type HandlePosition = 'nw' | 'n' | 'ne' | 'e' | 'se' | 's' | 'sw' | 'w';

interface DragOperation {
    type: 'move' | 'resize';
    defectId: string;
    handle?: HandlePosition | number;
    originalPolygon?: AnnotationPolygon;
    /** Mouse position when drag started (canvas pixels) */
    startMouseX: number;
    startMouseY: number;
    /** Original bbox in virtual coords (0-1000) */
    originalBbox: [number, number, number, number];
    /** Has the mouse moved beyond the drag threshold? */
    active: boolean;
}

/* ──────────────────────── Constants ──────────────────────── */

const HANDLE_VISUAL_SIZE = 7;      // handle square side (canvas px)
const HANDLE_HIT_RADIUS = 9;       // hit-test radius (canvas px)
const DRAG_THRESHOLD = 4;          // px movement before drag engages
const MIN_BBOX_SIZE = 12;          // minimum bbox edge (virtual units)

const HANDLE_CURSORS: Record<HandlePosition, string> = {
    nw: 'nw-resize', n: 'n-resize', ne: 'ne-resize',
    w: 'ew-resize',                  e: 'ew-resize',
    sw: 'sw-resize', s: 's-resize', se: 'se-resize',
};

/* ──────────────────────── Helper Functions ──────────────────────── */

function getHandlePositions(
    bbox: [number, number, number, number],
    sx: number,
    sy: number,
): Record<HandlePosition, { x: number; y: number }> {
    const [x1, y1, x2, y2] = bbox;
    const l = x1 * sx, t = y1 * sy, r = x2 * sx, b = y2 * sy;
    const mx = (l + r) / 2, my = (t + b) / 2;
    return {
        nw: { x: l, y: t }, n: { x: mx, y: t }, ne: { x: r, y: t },
        w:  { x: l, y: my },                     e:  { x: r, y: my },
        sw: { x: l, y: b }, s: { x: mx, y: b }, se: { x: r, y: b },
    };
}

function applyMove(
    original: [number, number, number, number],
    dvx: number,
    dvy: number,
): [number, number, number, number] {
    const w = original[2] - original[0];
    const h = original[3] - original[1];
    let x1 = original[0] + dvx;
    let y1 = original[1] + dvy;
    // Clamp so the entire box stays inside the canvas
    x1 = Math.max(0, Math.min(VIRTUAL_CANVAS_SIZE - w, x1));
    y1 = Math.max(0, Math.min(VIRTUAL_CANVAS_SIZE - h, y1));
    return [x1, y1, x1 + w, y1 + h];
}

function applyResize(
    original: [number, number, number, number],
    handle: HandlePosition,
    dvx: number,
    dvy: number,
): [number, number, number, number] {
    let [x1, y1, x2, y2] = original;

    switch (handle) {
        case 'nw': x1 += dvx; y1 += dvy; break;
        case 'n':  y1 += dvy; break;
        case 'ne': x2 += dvx; y1 += dvy; break;
        case 'w':  x1 += dvx; break;
        case 'e':  x2 += dvx; break;
        case 'sw': x1 += dvx; y2 += dvy; break;
        case 's':  y2 += dvy; break;
        case 'se': x2 += dvx; y2 += dvy; break;
    }

    // Enforce minimum size
    if (x2 - x1 < MIN_BBOX_SIZE) {
        if (handle === 'w' || handle === 'nw' || handle === 'sw') x1 = x2 - MIN_BBOX_SIZE;
        else x2 = x1 + MIN_BBOX_SIZE;
    }
    if (y2 - y1 < MIN_BBOX_SIZE) {
        if (handle === 'n' || handle === 'nw' || handle === 'ne') y1 = y2 - MIN_BBOX_SIZE;
        else y2 = y1 + MIN_BBOX_SIZE;
    }

    // Clamp to canvas
    x1 = Math.max(0, x1);
    y1 = Math.max(0, y1);
    x2 = Math.min(VIRTUAL_CANVAS_SIZE, x2);
    y2 = Math.min(VIRTUAL_CANVAS_SIZE, y2);

    return [x1, y1, x2, y2];
}

/* ──────────────────────── Component ──────────────────────── */

interface DefectOverlayCanvasProps {
    imageUrl: string;
    defects: Defect[];
    defectStyles?: AnnotationStyles;
    selectedIds?: Set<string>;
    mutedIds?: Set<string>;
    onDefectClick?: (id: string) => void;
    mode: 'select' | 'draw';
    drawShape?: 'rectangle' | 'outline';
    onDefectCreate?: (bbox: [number, number, number, number], polygon?: AnnotationPolygon) => void;
    onDefectUpdate?: (id: string, field: keyof Defect, value: Defect[keyof Defect]) => void;
    showRoiGrid?: boolean;
    heatmapUrl?: string | null;
}

export function DefectOverlayCanvas({
    imageUrl,
    defects,
    defectStyles,
    selectedIds,
    mutedIds,
    onDefectClick,
    mode,
    drawShape = 'rectangle',
    onDefectCreate,
    onDefectUpdate,
    showRoiGrid = false,
    heatmapUrl
}: DefectOverlayCanvasProps) {
    const canvasRef = useRef<HTMLCanvasElement>(null);
    const containerRef = useRef<HTMLDivElement>(null);
    const loadedImageRef = useRef<HTMLImageElement | null>(null);
    const [scaleX, setScaleX] = useState(1);
    const [scaleY, setScaleY] = useState(1);
    const [hoveredId, setHoveredId] = useState<string | null>(null);
    const [imageLoadVersion, setImageLoadVersion] = useState(0);

    const traceRef = useRef<AnnotationPolygon>([]);
    const [trace, setTrace] = useState<AnnotationPolygon>([]);
    const [outlineError, setOutlineError] = useState<string | null>(null);
    const toPoint = useCallback((pos: {x: number; y: number}): OutlinePoint => [
        Math.max(0, Math.min(1000, pos.x / scaleX)), Math.max(0, Math.min(1000, pos.y / scaleY)),
    ], [scaleX, scaleY]);
    // Drawing state (draw mode)
    const [isDrawing, setIsDrawing] = useState(false);
    const [startPos, setStartPos] = useState<{ x: number, y: number } | null>(null);
    const [currentPos, setCurrentPos] = useState<{ x: number, y: number } | null>(null);
    const [cursorPos, setCursorPos] = useState<{ x: number, y: number } | null>(null);

    // Drag/resize state (select mode)
    const dragOpRef = useRef<DragOperation | null>(null);
    const resizeFrameRef = useRef<number | null>(null);
    const lastCanvasSizeRef = useRef<{ width: number; height: number } | null>(null);
    const [dragPreview, setDragPreview] = useState<{
        defectId: string;
        bbox: [number, number, number, number];
        polygon?: AnnotationPolygon;
    } | null>(null);
    const wasDraggingRef = useRef(false);

    const cancelGesture = useCallback(() => {
        traceRef.current = []; setTrace([]); setIsDrawing(false); setStartPos(null); setCurrentPos(null);
        dragOpRef.current = null; setDragPreview(null);
    }, []);
    useEffect(() => { cancelGesture(); setOutlineError(null); }, [mode, drawShape, imageUrl, cancelGesture]);

    // Heatmap state
    const [heatmapImage, setHeatmapImage] = useState<HTMLImageElement | null>(null);

    // ──── Canvas sizing ────

    const resizeCanvas = useCallback((observedWidth?: number) => {
        const img = loadedImageRef.current;
        if (!img || !img.complete || !canvasRef.current || !containerRef.current) return;
        if (img.width <= 0 || img.height <= 0) return;

        const containerWidth = Math.floor(observedWidth ?? containerRef.current.clientWidth);
        if (containerWidth === 0) return;

        const aspect = img.height / img.width;
        const canvasHeight = Math.max(1, Math.round(containerWidth * aspect));
        // Canvas dimensions are device pixels, while its CSS width is the
        // available panel width. Keep enough backing pixels for a sharp review
        // on high-density displays without enlarging beyond the source photo.
        const sourceWidth = img.naturalWidth || img.width;
        const sourceHeight = img.naturalHeight || img.height;
        const pixelRatio = Math.max(1, Math.min(
            window.devicePixelRatio || 1, 2,
            sourceWidth / containerWidth,
            sourceHeight / canvasHeight,
        ));
        const backingWidth = Math.max(1, Math.round(containerWidth * pixelRatio));
        const backingHeight = Math.max(1, Math.round(canvasHeight * pixelRatio));

        const lastSize = lastCanvasSizeRef.current;
        if (lastSize?.width === backingWidth && lastSize.height === backingHeight) return;

        canvasRef.current.width = backingWidth;
        canvasRef.current.height = backingHeight;
        lastCanvasSizeRef.current = { width: backingWidth, height: backingHeight };

        const nextScaleX = backingWidth / VIRTUAL_CANVAS_SIZE;
        const nextScaleY = backingHeight / VIRTUAL_CANVAS_SIZE;

        setScaleX((prev) => (Math.abs(prev - nextScaleX) < 0.0001 ? prev : nextScaleX));
        setScaleY((prev) => (Math.abs(prev - nextScaleY) < 0.0001 ? prev : nextScaleY));
    }, []);

    const scheduleResizeCanvas = useCallback((observedWidth?: number) => {
        if (resizeFrameRef.current !== null) {
            window.cancelAnimationFrame(resizeFrameRef.current);
        }
        resizeFrameRef.current = window.requestAnimationFrame(() => {
            resizeFrameRef.current = null;
            resizeCanvas(observedWidth);
        });
    }, [resizeCanvas]);

    // ──── Heatmap loading ────

    useEffect(() => {
        if (!heatmapUrl) {
            setHeatmapImage(null);
            return;
        }
        const img = new Image();
        img.crossOrigin = "Anonymous";
        img.src = heatmapUrl;
        img.onload = () => { setHeatmapImage(img); };
    }, [heatmapUrl]);

    // ──── Mouse / Touch position helper ────

    const getPointerPos = useCallback((e: React.MouseEvent | React.TouchEvent | MouseEvent | TouchEvent) => {
        const rect = canvasRef.current?.getBoundingClientRect();
        if (!rect || !canvasRef.current) return { x: 0, y: 0 };
        const sxLocal = canvasRef.current.width / rect.width;
        const syLocal = canvasRef.current.height / rect.height;

        let clientX: number, clientY: number;
        if ('touches' in e) {
            const touch = e.touches[0] || e.changedTouches[0];
            if (!touch) return { x: 0, y: 0 };
            clientX = touch.clientX;
            clientY = touch.clientY;
        } else {
            clientX = e.clientX;
            clientY = e.clientY;
        }

        return {
            x: (clientX - rect.left) * sxLocal,
            y: (clientY - rect.top) * syLocal,
        };
    }, []);

    // ──── Hit testing ────

    /** Check if canvas-pixel position hits a handle of any selected defect */
    const hitTestHandle = useCallback((cx: number, cy: number): { defectId: string; handle: HandlePosition | number } | null => {
        if (!selectedIds || selectedIds.size === 0) return null;
        // Iterate in reverse so topmost (last-drawn) wins
        for (let i = defects.length - 1; i >= 0; i--) {
            const d = defects[i];
            const id = d.id || `unknown-${i}`;
            if (!selectedIds.has(id)) continue;

            const bbox = (dragPreview && dragPreview.defectId === id) ? dragPreview.bbox : d.bbox;
            const polygon = dragPreview?.defectId === id ? dragPreview.polygon : d.polygon;
            if (polygon) {
                const vertex = polygon.findIndex(p => Math.abs(cx - p[0] * scaleX) <= HANDLE_HIT_RADIUS && Math.abs(cy - p[1] * scaleY) <= HANDLE_HIT_RADIUS);
                if (vertex >= 0) return {defectId: id, handle: vertex};
                continue;
            }
            const handles = getHandlePositions(bbox, scaleX, scaleY);
            for (const [pos, pt] of Object.entries(handles)) {
                if (Math.abs(cx - pt.x) <= HANDLE_HIT_RADIUS && Math.abs(cy - pt.y) <= HANDLE_HIT_RADIUS) {
                    return { defectId: id, handle: pos as HandlePosition };
                }
            }
        }
        return null;
    }, [defects, selectedIds, scaleX, scaleY, dragPreview]);

    /** Check if virtual-coord position hits any defect body */
    const hitTestDefect = useCallback((vx: number, vy: number): string | null => {
        for (let i = defects.length - 1; i >= 0; i--) {
            const d = defects[i];
            const bbox = (dragPreview && dragPreview.defectId === (d.id || `unknown-${i}`))
                ? dragPreview.bbox : d.bbox;
            const polygon = dragPreview?.defectId === d.id ? dragPreview.polygon : d.polygon;
            if (polygon ? pointInPolygon(vx, vy, polygon) : vx >= bbox[0] && vx <= bbox[2] && vy >= bbox[1] && vy <= bbox[3]) {
                return d.id || `unknown-${i}`;
            }
        }
        return null;
    }, [defects, dragPreview]);

    // ──── Draw function ────

    const draw = useCallback(() => {
        const canvas = canvasRef.current;
        if (!canvas) return;
        const ctx = canvas.getContext('2d');
        if (!ctx) return;
        ctx.clearRect(0, 0, canvas.width, canvas.height);

        const image = loadedImageRef.current;
        if (!image || !image.complete) return;

        ctx.drawImage(image, 0, 0, canvas.width, canvas.height);

        // Heatmap overlay
        if (heatmapImage && heatmapImage.complete && heatmapUrl) {
            ctx.save();
            ctx.globalAlpha = 0.7;
            ctx.drawImage(heatmapImage, 0, 0, canvas.width, canvas.height);
            ctx.restore();
        }

        // ROI grid
        if (showRoiGrid) {
            const w = canvas.width, h = canvas.height;
            ctx.save();
            ctx.strokeStyle = 'rgba(0, 255, 255, 0.5)';
            ctx.lineWidth = 1;
            ctx.setLineDash([10, 5]);
            ctx.beginPath();
            ctx.moveTo(w / 2, 0); ctx.lineTo(w / 2, h);
            ctx.moveTo(0, h / 2); ctx.lineTo(w, h / 2);
            ctx.stroke();
            ctx.font = '14px Arial';
            ctx.fillStyle = 'rgba(0, 255, 255, 0.7)';
            ctx.fillText("ROI: TL", 10, 20);
            ctx.fillText("ROI: TR", w / 2 + 10, 20);
            ctx.fillText("ROI: BL", 10, h / 2 + 20);
            ctx.fillText("ROI: BR", w / 2 + 10, h / 2 + 20);
            ctx.restore();
        }

        // ── Defect bboxes ──
        const drawOrderedDefects = defects
            .map((defect, index) => ({ defect, index }))
            .sort((left, right) => {
                const leftSelected = selectedIds?.has(left.defect.id || `unknown-${left.index}`) ? 1 : 0;
                const rightSelected = selectedIds?.has(right.defect.id || `unknown-${right.index}`) ? 1 : 0;
                return leftSelected - rightSelected;
            });
        drawOrderedDefects.forEach(({ defect, index }) => {
            const id = defect.id || `unknown-${index}`;
            // Use drag preview bbox if this defect is being dragged
            const bbox = (dragPreview && dragPreview.defectId === id) ? dragPreview.bbox : defect.bbox;
            const polygon = dragPreview?.defectId === id ? dragPreview.polygon : defect.polygon;
            const outlinePath = () => {
                ctx.beginPath();
                polygon?.forEach(([px, py], i) => i ? ctx.lineTo(px * scaleX, py * scaleY) : ctx.moveTo(px * scaleX, py * scaleY));
                ctx.closePath();
            };
            const [bx1, by1, bx2, by2] = bbox;

            const x = bx1 * scaleX;
            const y = by1 * scaleY;
            const w = (bx2 - bx1) * scaleX;
            const h = (by2 - by1) * scaleY;

            const isSelected = selectedIds?.has(id);
            const isHovered = hoveredId === id;
            const isMuted = mutedIds?.has(id) && !isSelected;

            let color = 'var(--color-danger)';
            let fillColor = 'rgba(245,101,101,0.25)';
            let labelText = defect.type.split('_').map(s => s.charAt(0).toUpperCase() + s.slice(1)).join(' ');

            if (defectStyles) {
                const normalizedKey = defect.type.toLowerCase().replace(/ /g, '_');
                const providedColor = defectStyles[defect.type] || defectStyles[normalizedKey];
                if (typeof providedColor === 'string') {
                    color = providedColor;
                    fillColor = `${providedColor}33`;
                }
            } else {
                const style = getAnnotationStyleFor(defect.type);
                color = style.stroke;
                fillColor = style.fill || `${style.stroke}33`;
                if (style.label) labelText = style.label;
            }
            if (isMuted) {
                color = 'var(--color-text-muted)';
                fillColor = 'rgba(115,115,115,0.12)';
                labelText = `Auto · ${labelText}`;
            }

            // Bbox outline
            ctx.save();
            ctx.lineWidth = isSelected ? 3 : isMuted ? 1 : 2;
            ctx.strokeStyle = color;
            // Dashed outline when being actively dragged
            if (isMuted || (dragPreview && dragPreview.defectId === id && dragOpRef.current?.active)) {
                ctx.setLineDash([6, 3]);
            }
            if (polygon) { outlinePath(); ctx.stroke(); } else ctx.strokeRect(x, y, w, h);
            ctx.setLineDash([]);
            ctx.restore();

            // Fill if selected or hovered
            if (isSelected || isHovered) {
                ctx.fillStyle = fillColor;
                ctx.globalAlpha = 0.6;
                if (polygon) { outlinePath(); ctx.fill(); } else ctx.fillRect(x, y, w, h);
                ctx.globalAlpha = 1.0;
            }

            // Label
            ctx.font = 'bold 12px Arial';
            const metrics = ctx.measureText(labelText);
            ctx.fillStyle = color;
            ctx.fillRect(x, y - 18, metrics.width + 8, 18);
            ctx.fillStyle = 'white';
            ctx.fillText(labelText, x + 4, y - 5);

            // ── Resize handles (selected defects only) ──
            if (isSelected && onDefectUpdate) {
                const handles = polygon ? polygon.map(([px, py]) => ({x: px * scaleX, y: py * scaleY})) : getHandlePositions(bbox, scaleX, scaleY);
                const half = HANDLE_VISUAL_SIZE / 2;
                for (const pt of Object.values(handles)) {
                    // White fill with colored border
                    ctx.fillStyle = 'var(--color-text)';
                    ctx.fillRect(pt.x - half, pt.y - half, HANDLE_VISUAL_SIZE, HANDLE_VISUAL_SIZE);
                    ctx.strokeStyle = color;
                    ctx.lineWidth = 1.5;
                    ctx.strokeRect(pt.x - half, pt.y - half, HANDLE_VISUAL_SIZE, HANDLE_VISUAL_SIZE);
                }
            }
        });

        // ── In-progress draw box ──
        if (isDrawing && drawShape === 'outline' && trace.length) {
            ctx.beginPath();
            trace.forEach(([px, py], i) => i ? ctx.lineTo(px * scaleX, py * scaleY) : ctx.moveTo(px * scaleX, py * scaleY));
            ctx.strokeStyle = '#22c55e'; ctx.lineWidth = 2; ctx.stroke();
        }
        if (isDrawing && drawShape === 'rectangle' && startPos && currentPos) {
            const x = Math.min(startPos.x, currentPos.x);
            const y = Math.min(startPos.y, currentPos.y);
            const w = Math.abs(currentPos.x - startPos.x);
            const h = Math.abs(currentPos.y - startPos.y);

            ctx.strokeStyle = 'var(--color-success)';
            ctx.lineWidth = 2;
            ctx.setLineDash([5, 5]);
            ctx.strokeRect(x, y, w, h);
            ctx.setLineDash([]);

            ctx.fillStyle = 'var(--color-success)';
            ctx.globalAlpha = 0.1;
            ctx.fillRect(x, y, w, h);
            ctx.globalAlpha = 1.0;
        }

        // ── Draw-mode crosshairs ──
        if (mode === 'draw' && cursorPos) {
            const { x, y } = cursorPos;
            ctx.strokeStyle = 'color-mix(in srgb, var(--color-text) 80%, transparent)';
            ctx.lineWidth = 1;
            ctx.setLineDash([4, 4]);
            ctx.beginPath();
            ctx.moveTo(x, 0); ctx.lineTo(x, canvas.height);
            ctx.moveTo(0, y); ctx.lineTo(canvas.width, y);
            ctx.stroke();
            ctx.setLineDash([]);
        }
    }, [
        cursorPos,
        defects,
        defectStyles,
        dragPreview,
        heatmapImage,
        heatmapUrl,
        hoveredId,
        isDrawing,
        mode,
        mutedIds,
        onDefectUpdate,
        scaleX,
        scaleY,
        selectedIds,
        showRoiGrid,
        startPos,
        currentPos,
        drawShape,
        trace,
    ]);

    // ──── Image loading ────

    useEffect(() => {
        if (!imageUrl) {
            loadedImageRef.current = null;
            lastCanvasSizeRef.current = null;
            setImageLoadVersion((version) => version + 1);
            return;
        }

        const image = new Image();
        image.src = imageUrl;
        image.onload = () => {
            loadedImageRef.current = image;
            lastCanvasSizeRef.current = null;
            scheduleResizeCanvas();
            setImageLoadVersion((version) => version + 1);
        };
        image.onerror = () => {
            loadedImageRef.current = null;
            lastCanvasSizeRef.current = null;
            setImageLoadVersion((version) => version + 1);
        };
        return () => { loadedImageRef.current = null; };
    }, [imageUrl, scheduleResizeCanvas]);

    // ──── Resize observer ────

    useEffect(() => {
        const container = containerRef.current;
        if (!container) return;
        const observer = new ResizeObserver((entries) => {
            const width = entries[0]?.contentRect.width;
            scheduleResizeCanvas(width);
        });
        observer.observe(container);
        return () => {
            observer.disconnect();
            if (resizeFrameRef.current !== null) {
                window.cancelAnimationFrame(resizeFrameRef.current);
                resizeFrameRef.current = null;
            }
        };
    }, [scheduleResizeCanvas]);

    // ──── Redraw on state changes ────

    useEffect(() => {
        draw();
    }, [draw, imageLoadVersion, imageUrl]);

    // ──── Cursor management ────

    const updateCursor = useCallback((canvasX: number, canvasY: number) => {
        const canvas = canvasRef.current;
        if (!canvas) return;

        if (mode === 'draw') {
            canvas.style.cursor = 'crosshair';
            return;
        }

        // Dragging in progress
        if (dragOpRef.current?.active) {
            canvas.style.cursor = dragOpRef.current.type === 'move' ? 'grabbing' : (
                typeof dragOpRef.current.handle === 'number' ? 'move' : HANDLE_CURSORS[dragOpRef.current.handle!] || 'default'
            );
            return;
        }

        // Check handles first (only if we can update defects)
        if (onDefectUpdate) {
            const handleHit = hitTestHandle(canvasX, canvasY);
            if (handleHit) {
                canvas.style.cursor = typeof handleHit.handle === 'number' ? 'move' : HANDLE_CURSORS[handleHit.handle];
                return;
            }
        }

        // Check defect bodies
        const vx = canvasX / scaleX;
        const vy = canvasY / scaleY;
        const defectHit = hitTestDefect(vx, vy);
        if (defectHit) {
            const isSelected = selectedIds?.has(defectHit);
            canvas.style.cursor = (isSelected && onDefectUpdate) ? 'grab' : 'pointer';
            setHoveredId(defectHit);
            return;
        }

        canvas.style.cursor = 'default';
        setHoveredId(null);
    }, [mode, scaleX, scaleY, hitTestHandle, hitTestDefect, selectedIds, onDefectUpdate]);

    // ──── Pointer event handlers ────

    const handlePointerDown = useCallback((e: React.MouseEvent | React.TouchEvent) => {
        if ('touches' in e) e.preventDefault(); // prevent scroll on touch
        const pos = getPointerPos(e);
        wasDraggingRef.current = false;

        if (mode === 'draw') {
            setOutlineError(null);
            traceRef.current = [toPoint(pos)]; setTrace(traceRef.current);
            setIsDrawing(true);
            setStartPos(pos);
            setCurrentPos(pos);
            return;
        }

        // ─ Select mode ─

        if (!onDefectUpdate) return; // no move/resize without callback

        // 1. Check handles (resize)
        const handleHit = hitTestHandle(pos.x, pos.y);
        if (handleHit) {
            const defect = defects.find(d => (d.id || '') === handleHit.defectId);
            if (defect) {
                dragOpRef.current = {
                    type: 'resize',
                    defectId: handleHit.defectId,
                    handle: handleHit.handle,
                    startMouseX: pos.x,
                    startMouseY: pos.y,
                    originalBbox: [...defect.bbox],
                    originalPolygon: defect.polygon?.map(p => [...p]),
                    active: false, // activate immediately for handles
                };
                // Resize starts immediately (no threshold for handles)
                dragOpRef.current.active = true;
                return;
            }
        }

        // 2. Check selected defect body (move)
        const vx = pos.x / scaleX;
        const vy = pos.y / scaleY;
        const defectId = hitTestDefect(vx, vy);
        if (defectId && selectedIds?.has(defectId)) {
            const defect = defects.find(d => d.id === defectId);
            if (defect) {
                dragOpRef.current = {
                    type: 'move',
                    defectId,
                    startMouseX: pos.x,
                    startMouseY: pos.y,
                    originalBbox: [...defect.bbox],
                    originalPolygon: defect.polygon?.map(p => [...p]),
                    active: false, // wait for threshold
                };
                return;
            }
        }
    }, [mode, toPoint, getPointerPos, hitTestHandle, hitTestDefect, defects, selectedIds, scaleX, scaleY, onDefectUpdate]);

    const handlePointerMove = useCallback((e: React.MouseEvent | React.TouchEvent) => {
        if ('touches' in e) e.preventDefault();
        const pos = getPointerPos(e);

        // Draw mode
        if (mode === 'draw') {
            setCursorPos(pos);
            if (isDrawing) {
                setCurrentPos(pos);
                if (drawShape === 'outline' && traceRef.current.length < 4096) {
                    const p = toPoint(pos), last = traceRef.current[traceRef.current.length - 1];
                    if (Math.hypot(p[0] - last[0], p[1] - last[1]) >= 0.5) {
                        traceRef.current = [...traceRef.current, p]; setTrace(traceRef.current);
                    }
                }
            }
            return;
        }

        // Drag/resize in progress
        const op = dragOpRef.current;
        if (op) {
            const dx = pos.x - op.startMouseX;
            const dy = pos.y - op.startMouseY;

            // Check threshold for move (resize is always active)
            if (!op.active) {
                if (Math.abs(dx) > DRAG_THRESHOLD || Math.abs(dy) > DRAG_THRESHOLD) {
                    op.active = true;
                    wasDraggingRef.current = true;
                } else {
                    updateCursor(pos.x, pos.y);
                    return;
                }
            }

            // Convert pixel deltas to virtual-coord deltas
            const dvx = scaleX > 0 ? dx / scaleX : 0;
            const dvy = scaleY > 0 ? dy / scaleY : 0;

            if (op.originalPolygon) {
                let polygon = op.originalPolygon.map(p => [...p] as OutlinePoint);
                if (op.type === 'move') polygon = movePolygon(polygon, dvx, dvy);
                else if (typeof op.handle === 'number') polygon[op.handle] = [
                    Math.max(0, Math.min(1000, polygon[op.handle][0] + dvx)),
                    Math.max(0, Math.min(1000, polygon[op.handle][1] + dvy)),
                ];
                if (validPolygon(polygon)) setDragPreview({defectId: op.defectId, polygon, bbox: polygonBounds(polygon)});
                return;
            }
            const newBbox = op.type === 'move'
                ? applyMove(op.originalBbox, dvx, dvy)
                : applyResize(op.originalBbox, op.handle as HandlePosition, dvx, dvy);

            setDragPreview({ defectId: op.defectId, bbox: newBbox });
            updateCursor(pos.x, pos.y);
            return;
        }

        // Hover detection
        updateCursor(pos.x, pos.y);

        // Update hoveredId for highlight
        const vx = pos.x / scaleX;
        const vy = pos.y / scaleY;
        const defectHit = hitTestDefect(vx, vy);
        if (defectHit) {
            setHoveredId(defectHit);
        } else {
            setHoveredId(null);
        }
    }, [mode, drawShape, toPoint, getPointerPos, isDrawing, scaleX, scaleY, updateCursor, hitTestDefect]);

    const handlePointerUp = useCallback((e: React.MouseEvent | React.TouchEvent) => {
        // A trace closes on release; crossings remain an explicit correction.
        if (mode === 'draw' && drawShape === 'outline' && isDrawing) {
            const polygon = tracePolygon([...traceRef.current, toPoint(getPointerPos(e))]);
            if (polygon) onDefectCreate?.(polygonBounds(polygon), polygon);
            else setOutlineError('Trace a closed area without crossing the outline, then release.');
            traceRef.current = []; setTrace([]); setIsDrawing(false); setStartPos(null); setCurrentPos(null);
            return;
        }
        // Draw mode — finish drawing
        if (mode === 'draw' && isDrawing && startPos && currentPos) {
            setIsDrawing(false);

            const x1_canv = Math.min(startPos.x, currentPos.x);
            const y1_canv = Math.min(startPos.y, currentPos.y);
            const x2_canv = Math.max(startPos.x, currentPos.x);
            const y2_canv = Math.max(startPos.y, currentPos.y);

            const x1 = Math.max(0, Math.min(VIRTUAL_CANVAS_SIZE, x1_canv / scaleX));
            const y1 = Math.max(0, Math.min(VIRTUAL_CANVAS_SIZE, y1_canv / scaleY));
            const x2 = Math.max(0, Math.min(VIRTUAL_CANVAS_SIZE, x2_canv / scaleX));
            const y2 = Math.max(0, Math.min(VIRTUAL_CANVAS_SIZE, y2_canv / scaleY));

            if (x2 - x1 > 5 && y2 - y1 > 5) {
                onDefectCreate?.([x1, y1, x2, y2]);
            }
            setStartPos(null);
            setCurrentPos(null);
        }

        // Drag/resize — commit
        const op = dragOpRef.current;
        if (op && op.active && dragPreview && onDefectUpdate) {
            wasDraggingRef.current = true;
            onDefectUpdate(op.defectId, dragPreview.polygon ? 'polygon' : 'bbox', dragPreview.polygon ?? dragPreview.bbox);
        }

        // Clean up drag state
        dragOpRef.current = null;
        setDragPreview(null);

        // Clear crosshair on mouse leave
        if ('type' in e && (e as React.MouseEvent).type === 'mouseleave') {
            setCursorPos(null);
        }
    }, [mode, drawShape, toPoint, getPointerPos, isDrawing, startPos, currentPos, scaleX, scaleY, onDefectCreate, dragPreview, onDefectUpdate]);

    const handleClick = useCallback((e: React.MouseEvent) => {
        // Suppress click if we just finished a drag
        if (wasDraggingRef.current) {
            wasDraggingRef.current = false;
            return;
        }

        if (mode === 'select') {
            const pos = getPointerPos(e);
            const mx = pos.x / scaleX;
            const my = pos.y / scaleY;

            for (let i = defects.length - 1; i >= 0; i--) {
                const d = defects[i];
                if (d.polygon ? pointInPolygon(mx, my, d.polygon) : mx >= d.bbox[0] && mx <= d.bbox[2] && my >= d.bbox[1] && my <= d.bbox[3]) {
                    onDefectClick?.(d.id || `unknown-${i}`);
                    return;
                }
            }
        }
    }, [mode, getPointerPos, scaleX, scaleY, defects, onDefectClick]);

    // ──── Touch event wrappers ────

    const handleTouchStart = useCallback((e: React.TouchEvent) => {
        handlePointerDown(e);
    }, [handlePointerDown]);

    const handleTouchMove = useCallback((e: React.TouchEvent) => {
        handlePointerMove(e);
    }, [handlePointerMove]);

    const handleTouchEnd = useCallback((e: React.TouchEvent) => {
        handlePointerUp(e);
    }, [handlePointerUp]);

    // ──── Render ────

    return (
        <div ref={containerRef} className="cg-components-scan-defectoverlaycanvas-1" >
            {mode === 'draw' && drawShape === 'outline' && <p>Trace around the defect and release to close the outline.</p>}
            {outlineError && <p role="alert">{outlineError}</p>}
            <canvas
                ref={canvasRef}
                className="cg-components-scan-defectoverlaycanvas-2" style={{ cursor: mode === 'draw' ? 'crosshair' : 'default' }}
                onMouseDown={handlePointerDown}
                onMouseMove={handlePointerMove}
                onMouseUp={handlePointerUp}
                onMouseLeave={(e) => {
                    if (isDrawing) {
                        if (drawShape === 'outline') cancelGesture();
                        else handlePointerUp(e);
                    }
                    // Cancel any drag on mouse leave
                    if (dragOpRef.current) {
                        dragOpRef.current = null;
                        setDragPreview(null);
                        wasDraggingRef.current = false;
                    }
                    setCursorPos(null);
                    setHoveredId(null);
                }}
                onClick={handleClick}
                onTouchStart={handleTouchStart}
                onTouchMove={handleTouchMove}
                onTouchEnd={handleTouchEnd}
                onTouchCancel={cancelGesture}
            />
        </div>
    );
}
