export type CoverImportSide = 'front' | 'back';

export type CoverImportDetectedSide = CoverImportSide | 'unknown';

export type CoverImportMode = 'pairs' | 'singles';

export type CoverBlobStorageBackend = 'opfs' | 'cache';

export type CoverBlobStatus = 'local' | 'uploaded' | 'missing' | 'deleted';

export type CoverImportSourceType = 'files' | 'folder' | 'zip' | 'manifest';

export type CoverImportBatchStatus = 'draft' | 'ready' | 'needs_review' | 'processing' | 'complete' | 'failed';

export type CoverImportPairStatus =
  | 'ready'
  | 'single_ready'
  | 'needs_review'
  | 'queued'
  | 'auditing'
  | 'grading'
  | 'audit_ready'
  | 'complete'
  | 'failed';

export type CoverImportItemPairStatus = 'paired' | 'single' | 'unpaired' | 'ambiguous';

export type CoverImportEventType =
  | 'batch_created'
  | 'item_imported'
  | 'pair_created'
  | 'single_created'
  | 'single_audit_case_created'
  | 'pair_needs_review'
  | 'item_unpaired'
  | 'audit_job_created'
  | 'grading_job_created';

export interface CoverBlobRecord {
  id: string;
  batch_id: string;
  item_id: string;
  side: CoverImportDetectedSide;
  original_filename: string;
  storage_backend: CoverBlobStorageBackend;
  storage_path: string;
  sha256: string;
  size_bytes: number;
  mime_type: string;
  created_at: string;
  updated_at: string;
  status: CoverBlobStatus;
  uploaded_object_uri?: string | null;
  uploaded_at?: string | null;
}

export interface CoverImportBatchRecord {
  batch_id: string;
  source_type: CoverImportSourceType;
  import_mode?: CoverImportMode;
  created_at: string;
  updated_at: string;
  status: CoverImportBatchStatus;
  imported_count: number;
  paired_count: number;
  single_count?: number;
  failed_count: number;
  needs_review_count: number;
  rl_group_id?: string | null;
  rl_group_size?: number | null;
  storage_bytes: number;
  quality_pass_count?: number;
  quality_warn_count?: number;
  quality_block_count?: number;
}

export interface CoverImportItemRecord {
  item_id: string;
  batch_id: string;
  side: CoverImportDetectedSide;
  original_filename: string;
  relative_path: string;
  blob_ref_id: string;
  sha256: string;
  size_bytes: number;
  mime_type: string;
  pair_group_key: string;
  pair_status: CoverImportItemPairStatus;
  manifest_row_id?: string | null;
  created_at: string;
  updated_at: string;
  quality_gate?: ImageQualityReport;
}

export interface CoverImportPairRecord {
  pair_id: string;
  batch_id: string;
  single_item_id?: string | null;
  front_item_id: string | null;
  back_item_id: string | null;
  title?: string | null;
  issue?: string | null;
  gcd_issue_id?: number | null;
  collection_item_id?: string | null;
  premium_job_id?: string | null;
  audit_session_ids: string[];
  pair_group_key: string;
  status: CoverImportPairStatus;
  last_error?: string | null;
  created_at: string;
  updated_at: string;
}

export interface CoverImportEventRecord {
  event_id: string;
  batch_id: string;
  pair_id?: string | null;
  item_id?: string | null;
  event_type: CoverImportEventType;
  before?: Record<string, unknown> | null;
  after?: Record<string, unknown> | null;
  created_at: string;
  sync_status: 'local' | 'queued' | 'synced' | 'failed';
}
import type { ImageQualityReport } from './uploadQuality';
