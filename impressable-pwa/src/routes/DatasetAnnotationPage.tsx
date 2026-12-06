/**
 * Dataset Annotation Page for YOLOv8 Training
 *
 * Comprehensive annotation UI with:
 * - Image upload and queue management
 * - Canvas-based bbox drawing
 * - VLM pre-fill integration
 * - COCO format export
 * - Progress tracking
 */

import { useState, useEffect, useRef } from 'react';
import { nodeClient } from '../lib/nodeClient';

// ============================================================================
// Types
// ============================================================================

interface COCOImage {
  id: string;
  file_name: string;
  width: number;
  height: number;
  date_captured: string;
  annotated: boolean;
  annotation_count: number;
}

interface COCOAnnotation {
  defect_type: string;
  bbox: [number, number, number, number]; // [x, y, width, height]
  severity: number; // 1-10
  description?: string;
  confidence: number; //1.0 = manual, <1.0 = VLM
  source: 'manual' | 'vlm' | 'hybrid';
}

interface BackendAnnotation {
  category_name?: string;
  bbox?: [number, number, number, number];
  attributes?: {
    severity?: number;
    description?: string;
    confidence?: number;
    source?: 'manual' | 'vlm' | 'hybrid';
  };
}

interface AnnotationStats {
  total_images: number;
  annotated_images: number;
  unannotated_images: number;
  total_annotations: number;
  avg_annotations_per_image: number;
  defect_type_counts: Record<string, number>;
  avg_severity_by_type: Record<string, number>;
}

// Defect types matching backend categories
const DEFECT_TYPES = [
  'corner_crease', 'edge_crease', 'surface_crease',
  'corner_chip', 'edge_chip', 'surface_chip',
  'spine_stress', 'spine_issue', 'spine_roll',
  'color_fade', 'sun_damage', 'water_damage',
  'stain', 'dirt', 'writing',
  'tear', 'hole', 'missing_piece',
  'restoration'
];

const DEFECT_COLORS: Record<string, string> = {
  'corner_crease': 'var(--color-danger)',
  'edge_crease': 'var(--accent-teal)',
  'surface_crease': 'var(--accent-teal)',
  'corner_chip': 'var(--color-danger)',
  'edge_chip': 'var(--accent-yellow)',
  'surface_chip': 'var(--color-danger)',
  'spine_stress': 'var(--accent-blue)',
  'spine_issue': 'var(--overlay-purple)',
  'spine_roll': 'var(--accent-blue)',
  'color_fade': 'var(--color-text-muted)',
  'sun_damage': 'var(--accent-yellow)',
  'water_damage': 'var(--accent-teal)',
  'stain': 'var(--accent-yellow)',
  'dirt': 'var(--accent-yellow)',
  'writing': 'var(--overlay-purple)',
  'tear': 'var(--color-danger)',
  'hole': 'var(--color-danger)',
  'missing_piece': 'var(--color-danger)',
  'restoration': 'var(--color-success)',
};

// ============================================================================
// Main Component
// ============================================================================

export function DatasetAnnotationPage() {
  // State
  const [images, setImages] = useState<COCOImage[]>([]);
  const [currentImageIndex, setCurrentImageIndex] = useState(0);
  const [currentImage, setCurrentImage] = useState<COCOImage | null>(null);
  const [imageUrl, setImageUrl] = useState<string>('');
  const [annotations, setAnnotations] = useState<COCOAnnotation[]>([]);
  const [stats, setStats] = useState<AnnotationStats | null>(null);

  // Drawing state
  const [isDrawing, setIsDrawing] = useState(false);
  const [drawStart, setDrawStart] = useState<{x: number, y: number} | null>(null);
  const [currentBbox, setCurrentBbox] = useState<[number, number, number, number] | null>(null);
  const [selectedDefectType, setSelectedDefectType] = useState<string>('corner_crease');
  const [selectedSeverity, setSelectedSeverity] = useState<number>(5);
  const [selectedAnnotationIndex, setSelectedAnnotationIndex] = useState<number | null>(null);

  // UI state
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showVLMPanel, setShowVLMPanel] = useState(false);
  const [vlmLoading, setVLMLoading] = useState(false);

  const canvasRef = useRef<HTMLCanvasElement>(null);
  const imageRef = useRef<HTMLImageElement>(null);

  // ============================================================================
  // Data Fetching
  // ============================================================================

  const loadImages = async () => {
    setLoading(true);
    setError(null);
    try {
      const response = await nodeClient.get<{ images: COCOImage[], total: number }>('/coco/images?limit=1000');
      setImages(response.data.images);

      if (response.data.images.length > 0 && !currentImage) {
        // Load first unannotated image
        const firstUnannotated = response.data.images.findIndex(img => !img.annotated);
        const index = firstUnannotated >= 0 ? firstUnannotated : 0;
        setCurrentImageIndex(index);
        await loadImage(response.data.images[index]);
      }
    } catch (err) {
      setError(`Failed to load images: ${err}`);
    } finally {
      setLoading(false);
    }
  };

  const loadImage = async (image: COCOImage) => {
    setLoading(true);
    setError(null);
    try {
      // Get image annotations
      const response = await nodeClient.get<{ image: COCOImage, annotations: BackendAnnotation[] }>(`/coco/images/${image.id}`);

      setCurrentImage(response.data.image);

      // Convert backend annotations to frontend format
      const cocoAnnotations: COCOAnnotation[] = response.data.annotations.map((anno) => ({
        defect_type: anno.category_name || 'unknown',
        bbox: anno.bbox || [0, 0, 0, 0],
        severity: anno.attributes?.severity || 5,
        description: anno.attributes?.description || '',
        confidence: anno.attributes?.confidence || 1.0,
        source: anno.attributes?.source || 'manual',
      }));

      setAnnotations(cocoAnnotations);

      // Load image for display
      setImageUrl(`/coco/images/${image.file_name}`);

    } catch (err) {
      setError(`Failed to load image: ${err}`);
    } finally {
      setLoading(false);
    }
  };

  const loadStats = async () => {
    try {
      const response = await nodeClient.get<AnnotationStats>('/coco/stats');
      setStats(response.data);
    } catch (err) {
      console.error('Failed to load stats:', err);
    }
  };

  // ============================================================================
  // Canvas Drawing
  // ============================================================================

  const drawCanvas = () => {
    const canvas = canvasRef.current;
    const image = imageRef.current;
    if (!canvas || !image || !image.complete) return;

    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    // Set canvas size to match image
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;

    // Draw image
    ctx.drawImage(image, 0, 0);

    // Draw existing annotations
    annotations.forEach((anno, index) => {
      const [x, y, width, height] = anno.bbox;
      const color = DEFECT_COLORS[anno.defect_type] || 'var(--color-text)';

      // Draw bbox
      ctx.strokeStyle = index === selectedAnnotationIndex ? 'var(--color-success)' : color;
      ctx.lineWidth = index === selectedAnnotationIndex ? 4 : 2;
      ctx.strokeRect(x, y, width, height);

      // Draw label background
      const label = `${anno.defect_type} (${anno.severity}/10)`;
      ctx.font = '14px Arial';
      const textWidth = ctx.measureText(label).width;

      ctx.fillStyle = color;
      ctx.fillRect(x, y - 20, textWidth + 10, 20);

      // Draw label text
      ctx.fillStyle = 'var(--color-text)';
      ctx.fillText(label, x + 5, y - 5);

      // Draw confidence indicator
      if (anno.confidence < 1.0) {
        ctx.fillStyle = 'var(--accent-yellow)';
        ctx.fillText(`VLM ${Math.round(anno.confidence * 100)}%`, x + 5, y + 15);
      }
    });

    // Draw current bbox being drawn
    if (currentBbox) {
      const [x, y, width, height] = currentBbox;
      ctx.strokeStyle = 'var(--color-success)';
      ctx.lineWidth = 3;
      ctx.setLineDash([5, 5]);
      ctx.strokeRect(x, y, width, height);
      ctx.setLineDash([]);
    }
  };

  const handleCanvasMouseDown = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const rect = canvas.getBoundingClientRect();
    const scaleX = canvas.width / rect.width;
    const scaleY = canvas.height / rect.height;

    const x = (e.clientX - rect.left) * scaleX;
    const y = (e.clientY - rect.top) * scaleY;

    setIsDrawing(true);
    setDrawStart({ x, y });
    setCurrentBbox([x, y, 0, 0]);
  };

  const handleCanvasMouseMove = (e: React.MouseEvent<HTMLCanvasElement>) => {
    if (!isDrawing || !drawStart) return;

    const canvas = canvasRef.current;
    if (!canvas) return;

    const rect = canvas.getBoundingClientRect();
    const scaleX = canvas.width / rect.width;
    const scaleY = canvas.height / rect.height;

    const x = (e.clientX - rect.left) * scaleX;
    const y = (e.clientY - rect.top) * scaleY;

    const width = x - drawStart.x;
    const height = y - drawStart.y;

    setCurrentBbox([drawStart.x, drawStart.y, width, height]);
  };

  const handleCanvasMouseUp = () => {
    if (!isDrawing || !currentBbox) return;

    // Normalize bbox (handle negative width/height)
    let [x, y, width, height] = currentBbox;
    if (width < 0) {
      x = x + width;
      width = -width;
    }
    if (height < 0) {
      y = y + height;
      height = -height;
    }

    // Only add if bbox is large enough (>10px)
    if (width > 10 && height > 10) {
      const newAnnotation: COCOAnnotation = {
        defect_type: selectedDefectType,
        bbox: [Math.round(x), Math.round(y), Math.round(width), Math.round(height)],
        severity: selectedSeverity,
        description: '',
        confidence: 1.0,
        source: 'manual',
      };

      setAnnotations([...annotations, newAnnotation]);
    }

    setIsDrawing(false);
    setDrawStart(null);
    setCurrentBbox(null);
  };

  // ============================================================================
  // Annotation Management
  // ============================================================================

  const handleDeleteAnnotation = (index: number) => {
    setAnnotations(annotations.filter((_, i) => i !== index));
    setSelectedAnnotationIndex(null);
  };

  const handleSaveAnnotations = async () => {
    if (!currentImage) return;

    setLoading(true);
    setError(null);

    try {
      await nodeClient.post(`/coco/images/${currentImage.id}/annotations`, {
        image_id: currentImage.id,
        annotations: annotations,
        annotator: 'user',
        notes: '',
      });

      // Move to next image
      await handleNextImage();
      await loadStats();

    } catch (err) {
      setError(`Failed to save annotations: ${err}`);
    } finally {
      setLoading(false);
    }
  };

  const handleVLMPreFill = async () => {
    if (!currentImage) return;

    setVLMLoading(true);
    setError(null);

    try {
      const response = await nodeClient.post<{ annotations: COCOAnnotation[], count: number }>(`/coco/images/${currentImage.id}/vlm-prefill`, {
        image_id: currentImage.id,
        ollama_url: 'http://localhost:11434',
        model: 'qwen3-vl:235b-cloud',
      });

      setAnnotations(response.data.annotations);
      setShowVLMPanel(false);

    } catch (err) {
      setError(`VLM pre-fill failed: ${err}`);
    } finally {
      setVLMLoading(false);
    }
  };

  // ============================================================================
  // Navigation
  // ============================================================================

  const handleNextImage = async () => {
    const nextIndex = (currentImageIndex + 1) % images.length;
    setCurrentImageIndex(nextIndex);
    await loadImage(images[nextIndex]);
    setSelectedAnnotationIndex(null);
  };

  const handlePreviousImage = async () => {
    const prevIndex = (currentImageIndex - 1 + images.length) % images.length;
    setCurrentImageIndex(prevIndex);
    await loadImage(images[prevIndex]);
    setSelectedAnnotationIndex(null);
  };

  const handleJumpToImage = async (index: number) => {
    setCurrentImageIndex(index);
    await loadImage(images[index]);
    setSelectedAnnotationIndex(null);
  };

  // ============================================================================
  // Effects
  // ============================================================================

  useEffect(() => {
    loadImages();
    loadStats();
  }, []);

  useEffect(() => {
    if (imageRef.current && imageRef.current.complete) {
      drawCanvas();
    }
  }, [annotations, currentBbox, selectedAnnotationIndex]);

  // ============================================================================
  // Render
  // ============================================================================

  return (
    <div className="annotation-page cg-routes-datasetannotationpage-1" >
      {/* Left Sidebar - Image List */}
      <div className="cg-routes-datasetannotationpage-2" >
        <h3>Image Queue ({images.length})</h3>

        {stats && (
          <div className="cg-routes-datasetannotationpage-3" >
            <div><strong>{stats.annotated_images}</strong> annotated</div>
            <div><strong>{stats.unannotated_images}</strong> remaining</div>
            <div><strong>{stats.total_annotations}</strong> total defects</div>
            <div><strong>{stats.avg_annotations_per_image.toFixed(1)}</strong> avg/image</div>
          </div>
        )}

        <div>
          {images.map((img, index) => (
            <div
              key={img.id}
              onClick={() => handleJumpToImage(index)}
              className="cg-routes-datasetannotationpage-4" style={{ border: index === currentImageIndex ? '2px solid var(--accent-blue)' : '1px solid var(--color-border)', backgroundColor: img.annotated ? 'var(--color-success-light)' : 'var(--color-surface)' }}
            >
              <div className="cg-routes-datasetannotationpage-5" >{img.id}</div>
              <div className="cg-routes-datasetannotationpage-6" >
                {img.annotation_count} defects
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Main Canvas Area */}
      <div className="cg-routes-datasetannotationpage-7" >
        <div className="cg-routes-datasetannotationpage-8" >
          <button onClick={handlePreviousImage} disabled={loading}>← Previous</button>
          <button onClick={handleNextImage} disabled={loading}>Next →</button>
          <button onClick={() => setShowVLMPanel(!showVLMPanel)} className="cg-routes-datasetannotationpage-9" >
            🤖 VLM Pre-Fill
          </button>
          <button onClick={handleSaveAnnotations} disabled={loading || annotations.length === 0} className="cg-routes-datasetannotationpage-10" >
            💾 Save & Next
          </button>
          <span className="cg-routes-datasetannotationpage-11" >
            Image {currentImageIndex + 1} of {images.length}
            {currentImage && ` • ${currentImage.width}×${currentImage.height}px`}
          </span>
        </div>

        {error && (
          <div className="cg-routes-datasetannotationpage-12" >
            {error}
          </div>
        )}

        {showVLMPanel && (
          <div className="cg-routes-datasetannotationpage-13" >
            <h4>VLM Auto-Annotation</h4>
            <p>Generate defect suggestions using Vision-Language Model. Review and correct before saving.</p>
            <button onClick={handleVLMPreFill} disabled={vlmLoading}>
              {vlmLoading ? 'Analyzing...' : 'Generate Suggestions'}
            </button>
            <button onClick={() => setShowVLMPanel(false)} className="cg-routes-datasetannotationpage-14" >Cancel</button>
          </div>
        )}

        <div className="cg-routes-datasetannotationpage-15" >
          {currentImage && (
            <>
              <img
                ref={imageRef}
                src={imageUrl}
                alt="Annotation"
                onLoad={drawCanvas}
                className="cg-routes-datasetannotationpage-16"
              />
              <canvas
                ref={canvasRef}
                onMouseDown={handleCanvasMouseDown}
                onMouseMove={handleCanvasMouseMove}
                onMouseUp={handleCanvasMouseUp}
                onMouseLeave={() => { setIsDrawing(false); setCurrentBbox(null); }}
                className="cg-routes-datasetannotationpage-17"
              />
            </>
          )}
        </div>
      </div>

      {/* Right Sidebar - Annotation Tools */}
      <div className="cg-routes-datasetannotationpage-18" >
        <h3>Drawing Tools</h3>

        <div className="cg-routes-datasetannotationpage-19" >
          <label><strong>Defect Type:</strong></label>
          <select
            value={selectedDefectType}
            onChange={(e) => setSelectedDefectType(e.target.value)}
            className="cg-routes-datasetannotationpage-20"
          >
            {DEFECT_TYPES.map(type => (
              <option key={type} value={type}>
                {type.replace(/_/g, ' ')}
              </option>
            ))}
          </select>
        </div>

        <div className="cg-routes-datasetannotationpage-21" >
          <label><strong>Severity: {selectedSeverity}/10</strong></label>
          <input
            type="range"
            min="1"
            max="10"
            value={selectedSeverity}
            onChange={(e) => setSelectedSeverity(parseInt(e.target.value))}
            className="cg-routes-datasetannotationpage-22"
          />
        </div>

        <h3>Annotations ({annotations.length})</h3>
        <div>
          {annotations.map((anno, index) => (
            <div
              key={index}
              onClick={() => setSelectedAnnotationIndex(index)}
              className="cg-routes-datasetannotationpage-23" style={{ border: index === selectedAnnotationIndex ? '2px solid var(--color-success)' : '1px solid var(--color-border)', backgroundColor: anno.source === 'vlm' ? 'var(--color-warning-light)' : 'var(--color-surface)' }}
            >
              <div className="cg-routes-datasetannotationpage-24" >
                <strong>{anno.defect_type.replace(/_/g, ' ')}</strong>
                <button onClick={(e) => { e.stopPropagation(); handleDeleteAnnotation(index); }} className="cg-routes-datasetannotationpage-25" >
                  ✕
                </button>
              </div>
              <div className="cg-routes-datasetannotationpage-26" >
                Severity: {anno.severity}/10
              </div>
              <div className="cg-routes-datasetannotationpage-27" >
                [{anno.bbox.map(v => Math.round(v)).join(', ')}]
              </div>
              {anno.source === 'vlm' && (
                <div className="cg-routes-datasetannotationpage-28" >
                  🤖 VLM {Math.round(anno.confidence * 100)}% - Review Required
                </div>
              )}
            </div>
          ))}
        </div>

        {annotations.length === 0 && (
          <div className="cg-routes-datasetannotationpage-29" >
            <p>No annotations yet.</p>
            <p className="cg-routes-datasetannotationpage-30" >Draw on the canvas to add defects, or use VLM Pre-Fill.</p>
          </div>
        )}
      </div>
    </div>
  );
}
