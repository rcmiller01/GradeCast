import { checkImageQualityFile } from '../api/nodeApi';
import type { CoverImportFileInput } from './coverImportService';
import type { ImageQualityReport } from '../types/uploadQuality';

const DEFAULT_CONCURRENCY = 4;

// Screening is advisory infrastructure for the retailer bulk-import flow. An
// unreachable or failing analyzer must never manufacture blocks: dataset and
// bulk imports ran without any screening before this gate existed, and an
// offline node (a normal condition for local dataset building) has to keep
// importing exactly as before. Fail open, record that analysis was
// unavailable, and let the server-enforced premium gate own hard blocking.
function analysisUnavailableReport(message: string): ImageQualityReport {
  const checkedAt = new Date().toISOString();
  return {
    overall_score: 0,
    passed: true,
    issues: [{
      issue: 'quality_analysis',
      severity: 'mild',
      score: 0,
      message: 'Photo quality could not be analyzed for this image.',
      details: { error: message },
    }],
    recommendations: ['Re-run quality screening when the grading node is reachable.'],
    metadata: { error: message, analysis_unavailable: true },
    verdict: 'warn',
    allowed: true,
    requires_acknowledgment: false,
    acknowledged: false,
    gate_enabled: false,
    dry_run: false,
    enforcement_mode: 'unavailable',
    policy_version: 'upload_quality_gate_v1',
    checked_at: checkedAt,
  };
}

export async function screenCoverImportFiles(
  files: CoverImportFileInput[],
  concurrency = DEFAULT_CONCURRENCY,
): Promise<CoverImportFileInput[]> {
  if (files.length === 0) return files;

  const toFile = (input: CoverImportFileInput): File =>
    input.blob instanceof File
      ? input.blob
      : new File([input.blob], input.name, {
        type: input.blob.type || 'image/jpeg',
      });

  // Probe with the first image before fanning out. If the analyzer is
  // unreachable, skip screening entirely so the import behaves exactly as it
  // did before the gate existed (no synthetic annotations, no review churn).
  const results = new Array<CoverImportFileInput>(files.length);
  try {
    results[0] = {
      ...files[0],
      qualityGate: await checkImageQualityFile(toFile(files[0])),
    };
  } catch (error) {
    console.warn(
      '[uploadQualityScreening] analyzer unreachable; skipping screening for '
      + `${files.length} file(s):`,
      error,
    );
    return files;
  }

  let cursor = 1;

  async function worker() {
    while (cursor < files.length) {
      const index = cursor;
      cursor += 1;
      const input = files[index];
      try {
        results[index] = {
          ...input,
          qualityGate: await checkImageQualityFile(toFile(input)),
        };
      } catch (error) {
        results[index] = {
          ...input,
          qualityGate: analysisUnavailableReport(
            error instanceof Error ? error.message : String(error),
          ),
        };
      }
    }
  }

  await Promise.all(
    Array.from(
      { length: Math.min(Math.max(1, concurrency), files.length - 1) },
      () => worker(),
    ),
  );
  return results;
}
