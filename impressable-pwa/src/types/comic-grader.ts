// GradeCast type definitions

// ============================================================================
// COMIC & GRADING TYPES
// ============================================================================

export interface Comic {
  id: string;
  title: string;
  publisher: string;
  issueNumber: string;
  year: number;
  variant?: string;
  barcode?: string;
  coverImage: string;
  additionalImages?: ComicImage[];
  grade?: Grade;
  defects: Defect[];
  metadata: ComicMetadata;
  personalInfo: PersonalInfo;
  createdAt: Date;
  updatedAt: Date;
}

export interface ComicImage {
  id: string;
  url: string;
  type: 'cover' | 'back' | 'spine' | 'interior' | 'detail';
  annotations: Annotation[];
}

export interface Grade {
  value: number; // 0.5 - 10.0
  label: string; // e.g., "Near Mint", "Very Fine"
  certified?: boolean;
  certificationNumber?: string;
  certificationCompany?: 'CGC' | 'CBCS' | 'PGX';
}

export interface Defect {
  id: string;
  type: DefectType;
  severity: 'minor' | 'moderate' | 'major' | 'severe';
  location: BoundingBox;
  imageId: string;
  notes?: string;
  confidence?: number;
  isAutoDetected: boolean;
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

export type DefectType =
  | 'spine_tick'
  | 'spine_stress'
  | 'spine_roll'
  | 'corner_crease'
  | 'corner_blunting'
  | 'edge_chip'
  | 'tear'
  | 'color_break'
  | 'foxing'
  | 'water_stain'
  | 'soiling'
  | 'staple_rust'
  | 'surface_crease'
  | 'writing'
  | 'sticker_residue'
  | 'other';

export interface BoundingBox {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface Annotation {
  id: string;
  defectId: string;
  boundingBox: BoundingBox;
  label: string;
  color: string;
}

export interface ComicMetadata {
  series?: string;
  storyArc?: string;
  writer?: string;
  artist?: string;
  coverArtist?: string;
  printRun?: number;
  keyIssue?: boolean;
  firstAppearance?: string;
  significantEvents?: string[];
}

export interface PersonalInfo {
  purchasePrice?: number;
  purchaseDate?: Date;
  purchaseLocation?: string;
  condition?: string;
  notes?: string;
  isWishlist?: boolean;
  isForSale?: boolean;
  askingPrice?: number;
}

// ============================================================================
// MARKET & VALUE TYPES
// ============================================================================

export interface MarketValue {
  comicId: string;
  currentValue: number;
  currency: string;
  lastUpdated: Date;
  priceHistory: PricePoint[];
  sources: MarketSource[];
}

export interface PricePoint {
  date: Date;
  value: number;
  source: string;
}

export interface MarketSource {
  name: string;
  url: string;
  price: number;
  condition?: string;
  listingDate?: Date;
}

export interface MarketplaceListing {
  id: string;
  platform: 'ebay' | 'facebook' | 'mercari' | 'whatnot' | 'other';
  title: string;
  price: number;
  currency: string;
  condition?: string;
  thumbnailUrl: string;
  listingUrl: string;
  seller?: string;
  listingDate: Date;
  isAuction?: boolean;
  bidCount?: number;
  endDate?: Date;
}

// ============================================================================
// COLLECTION TYPES
// ============================================================================

export interface Collection {
  id: string;
  name: string;
  description?: string;
  comics: string[]; // Comic IDs
  totalValue: number;
  comicCount: number;
  createdAt: Date;
  updatedAt: Date;
}

export interface CollectionStats {
  totalComics: number;
  totalValue: number;
  averageGrade: number;
  gradeDistribution: Record<string, number>;
  publisherDistribution: Record<string, number>;
  yearDistribution: Record<number, number>;
  recentAdditions: Comic[];
}

// ============================================================================
// UI & COMPONENT TYPES
// ============================================================================

export interface NavItem {
  id: string;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
  path: string;
  badge?: number;
  mobileOnly?: boolean;
  webOnly?: boolean;
}

export interface FilterOptions {
  publishers?: string[];
  yearRange?: [number, number];
  gradeRange?: [number, number];
  defectTypes?: DefectType[];
  valueRange?: [number, number];
  owned?: boolean;
  wishlist?: boolean;
  forSale?: boolean;
}

export interface SortOption {
  field: 'title' | 'grade' | 'value' | 'dateAdded' | 'year';
  direction: 'asc' | 'desc';
}

export interface UploadProgress {
  fileId: string;
  fileName: string;
  progress: number;
  status: 'pending' | 'uploading' | 'processing' | 'complete' | 'error';
  error?: string;
}

export interface BatchSettings {
  publisher?: string;
  series?: string;
  year?: number;
  autoGrade?: boolean;
  tileSize?: number;
  overlapRatio?: number;
}

// ============================================================================
// API RESPONSE TYPES
// ============================================================================

export interface ApiResponse<T> {
  success: boolean;
  data?: T;
  error?: string;
  message?: string;
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  page: number;
  pageSize: number;
  hasMore: boolean;
}

export interface SearchResults {
  comics: Comic[];
  marketplace: MarketplaceListing[];
  totalResults: number;
  filters: FilterOptions;
}

// ============================================================================
// NOTIFICATION & ACTIVITY TYPES
// ============================================================================

export interface Notification {
  id: string;
  type: 'info' | 'success' | 'warning' | 'error';
  title: string;
  message: string;
  read: boolean;
  createdAt: Date;
  actionUrl?: string;
}

export interface ActivityItem {
  id: string;
  type: 'add' | 'edit' | 'grade' | 'sell' | 'price_change';
  comicId: string;
  comicTitle: string;
  description: string;
  timestamp: Date;
  metadata?: Record<string, unknown>;
}
