import type { AuditView } from './audit';

export type PhysicalDefectEventType =
  | 'physical_defect_created'
  | 'observation_linked'
  | 'observation_unlinked'
  | 'instances_merged'
  | 'instance_split'
  | 'link_marked_review'
  | 'book_severity_resolved';

export type PhysicalDefectLinkMethod = 'human' | 'system_singleton' | 'automatic_suggestion';
export type PhysicalDefectMembershipState = 'assigned' | 'needs_review';
export type PhysicalDefectEventSyncStatus = 'queued' | 'syncing' | 'synced' | 'failed';

export interface PhysicalDefectObservationDefinition {
  observation_id: string;
  audit_session_id: string;
  proposal_id: string;
}

export interface PhysicalDefectInstanceDefinition {
  physical_defect_id: string;
  display_label: string;
  canonical_family: string;
}

export interface PhysicalDefectMembershipChange {
  observation_id: string;
  before_physical_defect_id: string | null;
  after_physical_defect_id: string | null;
  after_state: PhysicalDefectMembershipState;
}

export interface PhysicalDefectLinkEventCreate {
  event_id: string;
  client_event_id: string;
  physical_comic_id: string;
  event_type: PhysicalDefectEventType;
  actor_id: string;
  created_at_client: string;
  link_method: PhysicalDefectLinkMethod;
  reason?: string;
  observation_definitions: PhysicalDefectObservationDefinition[];
  instance_definitions: PhysicalDefectInstanceDefinition[];
  membership_changes: PhysicalDefectMembershipChange[];
  before_instance_ids: string[];
  after_instance_ids: string[];
  canonical_family_resolutions: Record<string, string>;
  policy_version?: string;
  model_version?: string;
  activation_threshold?: number;
  link_confidence?: number;
}

export interface PhysicalDefectLinkEventRecord extends PhysicalDefectLinkEventCreate {
  sync_status: PhysicalDefectEventSyncStatus;
  created_at_server?: string | null;
  server_event_id?: string;
}

export interface PhysicalDefectObservation {
  observation_id: string;
  physical_comic_id: string;
  audit_session_id: string;
  proposal_id: string;
  session_proposal_key: string;
  view: AuditView;
  family: string;
  view_severity: number | null;
  source_kind: string;
  membership_state: PhysicalDefectMembershipState;
  physical_defect_id: string | null;
}

export interface PhysicalDefectInstance {
  physical_defect_id: string;
  physical_comic_id: string;
  display_label: string;
  canonical_family: string;
  state: 'active' | 'superseded';
  link_status: 'singleton' | 'linked';
  book_severity: number | null;
  severity_basis_observation_id: string | null;
  severity_evidence_view_slots: AuditView[];
  observations: PhysicalDefectObservation[];
}

export interface PhysicalDefectGraph {
  physical_comic_id: string;
  instances: PhysicalDefectInstance[];
  needs_review: PhysicalDefectObservation[];
  link_event_count: number;
}

export interface PhysicalDefectLinkEventResponse {
  server_event_id: string;
  created_at_server: string;
  idempotent: boolean;
  graph: PhysicalDefectGraph;
}

export interface PhysicalDefectSyncQueueEntry {
  id: string;
  event_id: string;
  client_event_id: string;
  physical_comic_id: string;
  created_at: string;
  retry_count: number;
  status: PhysicalDefectEventSyncStatus;
  last_error?: string;
  next_retry_at?: string;
}

export interface PhysicalDefectSyncSummary {
  queued: number;
  syncing: number;
  failed: number;
  synced: number;
  total: number;
}
