import {
  getAuditEventEntries,
  getAuditSyncQueueEntries,
  getAuditSyncSummary,
  getAuditWorkspace,
  restoreAuditWorkspace,
} from '../db/auditDB';
import {
  getStorageCounts,
  getStorageUsage,
} from '../db/db';
import type { ReadinessResponse } from '../types/nodeTypes';
import type { AuditWorkspace } from '../types/audit';
import { buildTrainingCandidateExport } from './auditTrainingExportService';
import { getCaptureReviewDiagnostics, type CaptureReviewDiagnosticRecord } from './captureQueueService';

export interface RecoveryBundle {
  schema_version: 'comic_grader_recovery_bundle.v1';
  exported_at: string;
  app: {
    source: 'impressable-pwa';
    api_base_url: string;
    online: boolean;
  };
  backend_readiness: ReadinessResponse | null;
  local_storage: {
    usage: Awaited<ReturnType<typeof getStorageUsage>>;
    counts: Awaited<ReturnType<typeof getStorageCounts>>;
  };
  audit: {
    workspace: Awaited<ReturnType<typeof getAuditWorkspace>> | null;
    events?: Awaited<ReturnType<typeof getAuditEventEntries>>;
    sync_summary: Awaited<ReturnType<typeof getAuditSyncSummary>>;
    sync_queue: Awaited<ReturnType<typeof getAuditSyncQueueEntries>>;
    training_candidates: ReturnType<typeof buildTrainingCandidateExport> | null;
    capture_review_diagnostics?: CaptureReviewDiagnosticRecord[];
  };
}

export interface RecoveryRestoreResult {
  restored_cases: number;
  restored_queue_entries: number;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isAuditWorkspace(value: unknown): value is AuditWorkspace {
  if (!isRecord(value) || !Array.isArray(value.cases) || !Array.isArray(value.undoStack)) {
    return false;
  }
  return value.cases.every((auditCase) => isRecord(auditCase) && typeof auditCase.id === 'string');
}

export function parseRecoveryBundle(payload: unknown): RecoveryBundle {
  if (!isRecord(payload)) {
    throw new Error('Recovery bundle must be a JSON object.');
  }
  if (payload.schema_version !== 'comic_grader_recovery_bundle.v1') {
    throw new Error('Unsupported recovery bundle version.');
  }
  if (!isRecord(payload.audit)) {
    throw new Error('Recovery bundle is missing audit data.');
  }
  if (payload.audit.workspace !== null && !isAuditWorkspace(payload.audit.workspace)) {
    throw new Error('Recovery bundle audit workspace is invalid.');
  }
  if (!Array.isArray(payload.audit.sync_queue)) {
    throw new Error('Recovery bundle sync queue is invalid.');
  }
  if (payload.audit.events !== undefined && !Array.isArray(payload.audit.events)) {
    throw new Error('Recovery bundle audit events are invalid.');
  }
  if (payload.audit.capture_review_diagnostics !== undefined && !Array.isArray(payload.audit.capture_review_diagnostics)) {
    throw new Error('Recovery bundle capture review diagnostics are invalid.');
  }
  return payload as unknown as RecoveryBundle;
}

export async function buildRecoveryBundle(params: {
  apiBaseUrl: string;
  readiness?: ReadinessResponse | null;
  exportedAt?: string;
  owner?: string | null;
}): Promise<RecoveryBundle> {
  const exportedAt = params.exportedAt ?? new Date().toISOString();
  const [
    workspace,
    auditEvents,
    syncSummary,
    syncQueue,
    usage,
    counts,
    captureReviewDiagnostics,
  ] = await Promise.all([
    getAuditWorkspace(),
    getAuditEventEntries(),
    getAuditSyncSummary(),
    getAuditSyncQueueEntries(),
    getStorageUsage(),
    getStorageCounts(),
    params.owner ? getCaptureReviewDiagnostics(params.owner) : Promise.resolve([]),
  ]);

  return {
    schema_version: 'comic_grader_recovery_bundle.v1',
    exported_at: exportedAt,
    app: {
      source: 'impressable-pwa',
      api_base_url: params.apiBaseUrl,
      online: typeof navigator === 'undefined' ? true : navigator.onLine,
    },
    backend_readiness: params.readiness ?? null,
    local_storage: {
      usage,
      counts,
    },
    audit: {
      workspace: workspace ?? null,
      events: auditEvents,
      sync_summary: syncSummary,
      sync_queue: syncQueue,
      training_candidates: workspace
        ? buildTrainingCandidateExport(workspace.cases, exportedAt)
        : null,
      capture_review_diagnostics: captureReviewDiagnostics,
    },
  };
}

export async function restoreRecoveryBundle(payload: unknown): Promise<RecoveryRestoreResult> {
  const bundle = parseRecoveryBundle(payload);
  if (!bundle.audit.workspace) {
    throw new Error('Recovery bundle does not contain an audit workspace.');
  }

  const result = await restoreAuditWorkspace(
    bundle.audit.workspace,
    bundle.audit.sync_queue,
  );

  return {
    restored_cases: result.restoredCases,
    restored_queue_entries: result.restoredQueueEntries,
  };
}
