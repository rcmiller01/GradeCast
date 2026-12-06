import { authFetchJson } from '../api/apiClient';
import type { AuditCase } from '../types/audit';
import { importGradingResultForAudit } from './auditImportService';
import { refreshAuditCaseImageUrls } from './coverImportAuditService';

interface CaptureReadyList {
  submissions: Array<{ submission_id: string }>;
}

interface CaptureAuditPackage {
  grade_result: unknown;
  import_id: string;
  submission_id: string;
  submitted_cover_image_uris: Record<string, string>;
}

export async function importAuditReadyCaptures(existing: AuditCase[]): Promise<{
  cases: AuditCase[];
  importedSubmissionCount: number;
}> {
  const listing = await authFetchJson<CaptureReadyList>('/capture-submissions/audit-ready');
  const known = new Set(existing.map((auditCase) => auditCase.id));
  const imported: AuditCase[] = [];
  let importedSubmissionCount = 0;

  for (const item of listing.submissions) {
    const packagePayload = await authFetchJson<CaptureAuditPackage>(
      `/capture-submissions/${item.submission_id}/audit-package`,
    );
    const sessions = await importGradingResultForAudit(packagePayload);
    const unseen = sessions.filter((auditCase) => !known.has(auditCase.id));
    if (unseen.length === 0) continue;
    unseen.forEach((auditCase) => known.add(auditCase.id));
    imported.push(...unseen);
    importedSubmissionCount += 1;
  }
  return {
    cases: [...existing, ...(await refreshAuditCaseImageUrls(imported))],
    importedSubmissionCount,
  };
}
