import type { AnnotationPolygon } from '../utils/annotationPolygon';
export interface HealthResponse {
  status: string;
  mode: string;
  model_version: string;
  hardware_summary: {
    cpu: string;
    gpu: string | null;
    gpu_vram_gb: number | null;
    supports_gpu_inference: boolean;
  };
}

export interface ReadinessCheck {
  name: string;
  status: string;
  detail: string;
  metadata: Record<string, unknown>;
}

export interface ReadinessResponse {
  status: string;
  checked_at: number;
  queue_mode: string;
  checks: ReadinessCheck[];
}

export interface SupportJobSummary {
  job_id: string;
  status_final: string;
  stage_final: string;
  progress_final: number;
  error: string;
  comic_title: string;
  issue_number: string;
  pipeline_version: string;
  created_at: number;
  updated_at: number;
}

export interface SupportSnapshotResponse {
  status: string;
  checked_at: number;
  job_queue_mode: string;
  job_status_counts: Record<string, number>;
  failed_jobs: SupportJobSummary[];
}

export interface PricingSettings {
  press_cost: number;
  grading_fee: number;
  min_roi_threshold: number;
}

export interface ComicIdentity {
  id: string;
  name: string;
  image_url?: string;
  year?: string;
  publisher?: string;
}

export interface ThresholdSettings {
  defect_confidence_min: number;
  pressability_confidence_min: number;
}

export interface ConfigResponse {
  mode: string;
  pricing_settings: PricingSettings;
  thresholds: ThresholdSettings;
}

export interface ConfigUpdateRequest {
  mode?: string;
  pricing_settings?: Partial<PricingSettings>;
  thresholds?: Partial<ThresholdSettings>;
}

export interface Defect {
  id: string;
  type: string;
  severity?: 'minor' | 'moderate' | 'major' | 'critical';
  severity_band?: 1 | 2 | 3 | 4 | 5;
  color_break: boolean;
  pressability: 'high' | 'medium' | 'low' | 'none' | 'unknown';
  fix_method_category: string;
  safety_level: 'low' | 'medium' | 'high' | 'professional_only';
  expected_grade_delta_min: number;
  expected_grade_delta_max: number;
  polygon?: AnnotationPolygon;
  bbox: [number, number, number, number]; // [x1, y1, x2, y2] in 0-1000 virtual canvas space
  confidence: number;
  label?: string;
  description?: string;
  // Resolved subtype (server-side, from app.core.subtype_resolver). The
  // detector emits the coarse YOLO `type`; these fields hold the specific
  // subtype with its own pressability, derived from the VLM description.
  subtype?: string;
  subtype_name?: string;
  pressable?: boolean;
}

export interface AtomicDefect {
  id: string;
  type: string;
  severity?: 'minor' | 'moderate' | 'major' | 'critical';
  confidence: number;
  
  // Spatial information
  bbox?: {
    x_min: number;
    y_min: number;
    x_max: number;
    y_max: number;
  };
  location_roi?: {
    x: number;
    y: number;
    width: number;
    height: number;
  };
  roi_region?: string;
  
  // Pressing and ROI metadata
  pressability: 'high' | 'medium' | 'low' | 'none' | 'unknown';
  color_break: boolean;
  fix_method_category?: string;
  safety_level?: 'low' | 'medium' | 'high' | 'professional_only';
  expected_grade_delta_min: number;
  expected_grade_delta_max: number;
  
  // Source tracking
  source?: string;
  model_version?: string;
}

export interface ConditionDelta {
  grade_before: string;
  grade_after?: string;
  pressability_assessment?: 'recommended' | 'possible' | 'not_recommended';
  estimated_cost?: number;
  estimated_value_gain?: number;
  roi_recommendation?: 'slab_candidate' | 'list_raw' | 'bulk_bin';
  notes?: string;
}

export interface ROIInfo {
  current_value: number | null;
  potential_value: number | null;
  press_cost: number;
  grading_fee: number;
  estimated_profit: number | null;
  recommendation: 'slab_candidate' | 'list_raw' | 'bulk_bin' | 'unknown';
  pricing_source?: 'live' | 'mixed' | 'none';
}

export interface AnalyzeResponse {
  issue_id: string | null;
  current_grade: string;
  potential_grade: string;
  defects: Defect[];
  atomic_defects?: AtomicDefect[];
  page_quality?: string;
  roi: ROIInfo;
  candidates?: ComicIdentity[];
  variant_detected?: boolean;
  mode: string;
  model_version: string;
  comic_name?: string;
  issue_number?: string;
  publication_year?: string;
  publisher?: string;

  // Explainability fields (CIL)
  confidence_score?: number;
  confidence_display?: string; // "8.0-8.5 (85% confidence)"
  grade_range?: [number, number];
  dimension_scores?: Record<string, number>; // 0.0=perfect, 1.0=destroyed

  grading_meta?: {
    calculated_score: number;
    cap_applied: boolean;
    cap_reason?: string;
    cap_value?: number;
    deduction_breakdown?: Record<string, number>;
    dimension_scores?: Record<string, number>;
    confidence_display?: string;
  };

  // Fair Market Value fields
  fmv_current?: number | null;
  fmv_potential?: number | null;
  fmv_source?: string | null;
  fmv_last_updated?: string | null;
  fmv_locked?: boolean;
  fmv_upgrade_message?: string | null;
}

export interface AnalyzeRequest {
  image: string;
  image_role?: 'front_cover' | 'back_cover' | 'interior_page' | 'staples_centerfold' | 'defect_closeup';
  options?: {
    deep_grade?: boolean;
    include_defect_map?: boolean;
  };
}

export interface FullGradingSession {
  session_id: string;
  front: AnalyzeResponse | null;
  back: AnalyzeResponse | null;
  interior: AnalyzeResponse | null;
  staples: AnalyzeResponse | null;
  final_grade: string;
  final_potential_grade: string | null;
  page_quality: string | null;
  notes: string[];
  deduction_breakdown?: Record<string, number>;
  caps_applied?: string[];
  defect_count_total?: number;
  defect_count_by_view?: Record<string, number>;
  defect_count_by_type?: Record<string, number>;
  defect_count_by_severity?: Record<string, number>;
  defect_count_by_pressability?: Record<string, number>;
  defect_risk_tags?: string[];
}

export interface FullGradeRequest {
  front: AnalyzeResponse | null;
  back: AnalyzeResponse | null;
  interior: AnalyzeResponse | null;
  staples: AnalyzeResponse | null;
}

export interface FinalizeRequest {
  comic_id: string;
  view: string;
  defects: Defect[];
  notes?: string;
}

export type AnnotationStyles = Record<string, string>;

export interface UiAnnotationCreate {
  comicId: string;
  filename: string;
  view: string;
  defectType: string;
  bbox: [number, number, number, number]; // [x1, y1, x2, y2] in 0-1000 virtual canvas space
  severity?: string;
  notes?: string;
}

export interface AnnotationsCreateResponse {
  saved: number;
}

// Combined CIL grading (front + back defects -> single grade)
export interface CombineGradeRequest {
  front_defects: Defect[];
  back_defects: Defect[];
  comic_name?: string;
}

export interface CombineGradeResponse {
  current_grade: string;
  potential_grade: string;
  confidence_score: number;
  grade_range: [number, number] | null;
  confidence_display: string | null;
  dimension_scores: Record<string, number> | null;
  deduction_breakdown: Record<string, number> | null;
  total_deduction: number | null;
  caps_applied: string[] | null;
  notes: string[] | null;
  total_defect_count: number;
  front_defect_count: number;
  back_defect_count: number;
  roi: {
    current_value: number;
    potential_value: number;
    estimated_profit: number;
    recommendation: string;
    pressing_cost: number;
    pressing_probability: number;
    value_range: [number, number];
    pressing_notes: string;
  } | null;
}

