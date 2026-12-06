import { createHash } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { fetchJobImageBlob, getJobStatus, getPremiumJobImportReadyResults } from '../api/premiumJobsApi';
import { getCoverImportBatchState, markCoverImportPairsCompleteForAuditSessions, updateCoverImportPair } from '../db/coverImportDB';
import { clearAllData } from '../db/db';
import {
  getPremiumJob,
  markCoverImportPremiumJobsAuditConsumedForSessions,
  savePremiumJob,
} from '../db/premiumJobDB';
import { clearCoverBlobs } from './coverBlobStore';
import { projectCompletedCoverImportJobsToAudit } from './coverImportAuditService';
import { createCoverImportBatch } from './coverImportService';
import {
  queueReadyCoverImportPairsForGrading,
  queueReadyCoverImportSinglesForAudit,
} from './coverImportGradingService';
import type { FinalPremiumResult } from '../types/premiumJob';

vi.mock('../api/premiumJobsApi', () => ({
  fetchJobImageBlob: vi.fn(),
  fetchUploadedObjectBlob: vi.fn(),
  getJobStatus: vi.fn(),
  getPremiumJobImportReadyResults: vi.fn(),
}));

function makeBlob(value: number[], type: string): Blob {
  const blob = new Blob([new Uint8Array(value)], { type });
  Object.defineProperty(blob, 'arrayBuffer', {
    configurable: true,
    value: async () => new Uint8Array(value).buffer,
  });
  return blob;
}

function requestKey(input: RequestInfo | URL): string {
  if (typeof input === 'string') return input;
  if (input instanceof URL) return input.toString();
  return input.url;
}

function idFactory() {
  let index = 0;
  return () => `${++index}`;
}

function finalResult(jobId: string): FinalPremiumResult {
  return {
    schema_version: 'premium_v1',
    job_id: jobId,
    pipeline: 'yolo_mask2former_vlm_server',
    pipeline_version: 'grading_bulk_import_v1',
    generated_at: 1_780_000_000,
    comic_title: 'images batman 118',
    issue_number: '',
    slots_processed: ['front_cover', 'back_cover'],
    current_grade: 8.5,
    potential_grade: 9.0,
    grade_confidence: 0.88,
    grade_label: 'VF+',
    defects: [
      {
        id: 'front-defect-1',
        defect_type: 'spine_stress',
        bbox: [0.1, 0.2, 0.35, 0.55],
        confidence: 0.91,
        slot: 'front_cover',
        severity: 'minor',
        pressable: true,
        source: 'mask2former_vlm',
        vlm_verified: true,
        vlm_description: 'Small spine stress on the front cover.',
      },
      {
        id: 'back-defect-1',
        defect_type: 'foxing',
        bbox: [0.4, 0.1, 0.6, 0.3],
        confidence: 0.72,
        slot: 'back_cover',
        severity: 'moderate',
        pressable: false,
        source: 'mask2former_vlm',
        vlm_verified: true,
        vlm_description: 'Foxing cluster on the back cover.',
      },
    ],
    defect_count: 2,
    pressable_defect_count: 1,
    vlm_assessment: {
      overall_impression: 'Imported book needs review.',
      page_quality: 'OW/W',
      grade_modifier: 0,
      missed_defects: [],
      severity_overrides: [],
    },
    pressing_analysis: {
      recommendation: 'possible',
      pressable_defects: 1,
      non_pressable_defects: 1,
      grade_lift_estimate: 0.5,
    },
    bouncer_health: {
      m2f_selected: 2,
      m2f_kept: 2,
      m2f_rejected: 0,
      rejection_rate: 0,
    },
    is_stub: true,
  };
}

function readModelResult(jobId: string) {
  return {
    metadata: {
      comic_id: jobId,
      title: 'images batman 118',
      issue_number: '',
      page_quality: 'OW',
      views_captured: ['front_flat', 'back_flat'],
    },
    accepted_defects: {
      total_count: 2,
      families: [],
      items: [
        {
          id: 'read-front-1',
          defect_type: 'spine_stress',
          family: 'spine',
          trust_tier: 'confirmed',
          view: 'front_flat',
          bbox: [0.1, 0.2, 0.35, 0.55],
          severity_label: 'Major',
          severity_score: 7,
          confidence: 0.91,
          color_break: false,
          notes: 'Read-model front spine stress.',
        },
        {
          id: 'read-back-1',
          defect_type: 'writing_marking',
          family: 'marking',
          trust_tier: 'confirmed',
          view: 'back_flat',
          bbox: [0.4, 0.1, 0.6, 0.3],
          severity_label: 'Minor',
          severity_score: 3,
          confidence: 0.72,
          color_break: false,
          notes: 'Read-model back writing.',
        },
      ],
    },
    notes_and_severities: {
      items: [
        {
          defect_id: 'read-front-1',
          defect_type: 'spine_stress',
          severity_label: 'Major',
          severity_score: 7,
          view: 'front_flat',
          combined_note: 'Combined read-model note for front.',
        },
      ],
    },
    review_required: {
      total_count: 0,
      items: [],
    },
    grade_report: {
      comic_id: jobId,
      current_grade: '7.0',
      potential_grade: '7.5',
      grade_confidence: 0.88,
    },
    provenance: {
      pipeline_run_id: jobId,
      model_refs: {
        pipeline: 'premium_v1',
      },
    },
  };
}

function emptyFinalResult(jobId: string): FinalPremiumResult {
  return {
    ...finalResult(jobId),
    current_grade: 9.8,
    potential_grade: 9.8,
    grade_confidence: 0.75,
    grade_label: 'NM/MT',
    defects: [],
    defect_count: 0,
    pressable_defect_count: 0,
    vlm_assessment: {
      ...finalResult(jobId).vlm_assessment,
      overall_impression: 'No model proposals detected.',
      missed_defects: [],
      severity_overrides: [],
    },
    pressing_analysis: {
      recommendation: 'not_recommended',
      pressable_defects: 0,
      non_pressable_defects: 0,
      grade_lift_estimate: 0,
    },
    bouncer_health: {
      m2f_selected: 0,
      m2f_kept: 0,
      m2f_rejected: 0,
      rejection_rate: 0,
    },
  };
}

describe('coverImportAuditService', () => {
  const cacheBuckets = new Map<string, Map<string, Response>>();
  const mockedFetchJobImageBlob = vi.mocked(fetchJobImageBlob);
  const mockedGetJobStatus = vi.mocked(getJobStatus);
  const mockedGetPremiumJobImportReadyResults = vi.mocked(getPremiumJobImportReadyResults);

  beforeEach(async () => {
    mockedFetchJobImageBlob.mockReset();
    mockedGetJobStatus.mockReset();
    mockedGetPremiumJobImportReadyResults.mockReset();
    mockedGetPremiumJobImportReadyResults.mockResolvedValue([]);

    Object.defineProperty(globalThis.crypto, 'subtle', {
      configurable: true,
      value: {
        digest: vi.fn(async (_algorithm: AlgorithmIdentifier, data: BufferSource) =>
          createHash('sha256').update(Buffer.from(data as ArrayBuffer)).digest(),
        ),
      },
    });

    vi.stubGlobal('caches', {
      open: vi.fn(async (cacheName: string) => {
        if (!cacheBuckets.has(cacheName)) {
          cacheBuckets.set(cacheName, new Map());
        }
        const bucket = cacheBuckets.get(cacheName);
        if (!bucket) throw new Error(`Missing cache bucket ${cacheName}`);
        return {
          put: vi.fn(async (input: RequestInfo | URL, response: Response) => {
            bucket.set(requestKey(input), response.clone());
          }),
          match: vi.fn(async (input: RequestInfo | URL) => {
            const response = bucket.get(requestKey(input));
            return response ? response.clone() : undefined;
          }),
          delete: vi.fn(async (input: RequestInfo | URL) => bucket.delete(requestKey(input))),
          keys: vi.fn(async () => Array.from(bucket.keys()).map((key) => new Request(key))),
        };
      }),
    });

    cacheBuckets.clear();
    await clearCoverBlobs();
    await clearAllData();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('projects completed cover import jobs into front and back audit cases', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-audit',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_bulk_job_1');
    if (!job) throw new Error('Expected queued premium job');
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: finalResult(job.job_id),
    });

    const result = await projectCompletedCoverImportJobsToAudit();

    expect(result.importedJobCount).toBe(1);
    expect(result.cases).toHaveLength(2);
    expect(result.cases[0].title).toBe('batman 118');
    expect(result.cases.map((auditCase) => auditCase.view).sort()).toEqual(['back_flat', 'front_flat']);
    expect(result.cases[0].imageUrl).toBe('blob:mock-url');
    expect(result.cases[0].submittedCoverImageUri).toMatch(/^cover_blob:/);
    expect(result.cases[0].pageColor).toBe('off_white_to_white');
    expect(result.cases.flatMap((auditCase) => auditCase.proposals).map((proposal) => proposal.id).sort()).toEqual([
      'premium_bulk_job_1:back_flat:back-defect-1',
      'premium_bulk_job_1:front_flat:front-defect-1',
    ]);
    // No result.metadata.identity/slab_metadata present -> filename-derived
    // fallback stays byte-identical (no metadata/metadataEdits keys added).
    expect(result.cases[0].metadata).toBeUndefined();
    expect(result.cases[0].metadataEdits).toBeUndefined();

    const storedState = await getCoverImportBatchState('batch-audit');
    expect(storedState?.pairs[0].audit_session_ids).toHaveLength(2);
    expect(storedState?.pairs[0].audit_session_ids[0]).toMatch(/^audit:premium_bulk_job_1:/);
  });

  it('prefers OCR-derived identity and slab metadata over the filename fallback for pair-derived audit cases', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-identity-pair',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_bulk_job_1');
    if (!job) throw new Error('Expected queued premium job');
    const resultWithIdentity: FinalPremiumResult = {
      ...finalResult(job.job_id),
      metadata: {
        title: 'images batman 118',
        issue_number: '',
        page_quality: 'OW',
        identity: {
          series_name: 'Batman',
          issue_number: '118',
          publisher: 'DC Comics',
          year: 1958,
          source: 'label_ocr',
          verification_state: 'gcd_confirmed',
          gcd_issue_id: 4242,
          gcd_series_id: 99,
          needs_user_confirmation: false,
        },
        slab_metadata: {
          is_slabbed: true,
          slab_service: 'CGC',
          cert_no: '1234567890',
          label_grade: '9.4',
          label_page_quality: 'OW/W',
          label_restoration: 'None',
        },
        identity_match_verdict: {
          verdict: 'same_issue',
          confidence: 0.97,
          matched_elements: ['logo_trade_dress', 'issue_number'],
          mismatch_reasons: [],
          model: 'local_stub',
          latency_ms: 12,
        },
        metadata_edits: [],
      },
    };
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: resultWithIdentity,
    });

    const result = await projectCompletedCoverImportJobsToAudit();

    expect(result.importedJobCount).toBe(1);
    expect(result.cases).toHaveLength(2);
    for (const auditCase of result.cases) {
      // Never mangled by the filename structural-prefix stripper.
      expect(auditCase.title).toBe('Batman');
      expect(auditCase.issue).toBe('118');
      expect(auditCase.gcdIssueId).toBe(4242);
      expect(auditCase.metadata).toMatchObject({
        seriesTitle: 'Batman',
        issueNumber: '118',
        publisher: 'DC Comics',
        year: 1958,
        labelGrade: '9.4',
        certNo: '1234567890',
        pageQuality: 'OW/W',
        identitySource: 'label_ocr',
        identityMatchVerdict: 'same_issue',
      });
      expect(auditCase.pageColor).toBe('off_white_to_white');
    }
  });

  it('prefers OCR-derived identity for audit_single (singles) audit cases', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-identity-single',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      importMode: 'singles',
      files: [
        {
          name: 'back.jpg',
          relativePath: 'workflow/singles/batman-118/back.jpg',
          blob: makeBlob([7, 8, 9], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportSinglesForAudit(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_single_job_1');
    if (!job) throw new Error('Expected queued premium single job');
    const baseResult = finalResult(job.job_id);
    const resultWithIdentity: FinalPremiumResult = {
      ...baseResult,
      pipeline: 'audit_single_rfdetr_yolo_vlm_harness',
      pipeline_action: 'auditing',
      grade_scope: 'audit_only',
      grading_status: 'not_requested',
      pipeline_version: 'audit_single_bulk_import_v1',
      slots_processed: ['back_cover'],
      defects: baseResult.defects.filter((defect) => defect.slot === 'back_cover'),
      defect_count: 1,
      metadata: {
        title: 'images batman 118',
        issue_number: '',
        page_quality: 'OW',
        identity: {
          series_name: 'Batman',
          issue_number: '118',
          publisher: 'DC Comics',
          source: 'cover_ocr',
          verification_state: 'visual_confirmed',
        },
        metadata_edits: [
          {
            field: 'identity.series_name',
            original_value: 'images batman 118',
            original_source: 'filename',
            new_value: 'Batman',
            edited_by: 'user',
            edited_at: '2026-07-16T00:00:00.000Z',
          },
        ],
      },
    };
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: resultWithIdentity,
    });

    const result = await projectCompletedCoverImportJobsToAudit();

    expect(result.importedJobCount).toBe(1);
    expect(result.cases).toHaveLength(1);
    expect(result.cases[0].title).toBe('Batman');
    expect(result.cases[0].issue).toBe('118');
    expect(result.cases[0].metadata).toMatchObject({
      seriesTitle: 'Batman',
      issueNumber: '118',
      publisher: 'DC Comics',
      identitySource: 'cover_ocr',
    });
    expect(result.cases[0].metadataEdits).toHaveLength(1);
    expect(result.cases[0].metadataEdits?.[0]).toMatchObject({
      field: 'identity.series_name',
      original_value: 'images batman 118',
      new_value: 'Batman',
      edited_by: 'user',
    });
  });

  it('keeps VLM judge notes when raw defects are enriched by read-model notes', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-raw-judge-notes',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_bulk_job_1');
    if (!job) throw new Error('Expected queued premium job');
    const resultWithJudgeNotes = finalResult(job.job_id) as FinalPremiumResult & {
      notes_and_severities?: {
        items?: Array<{
          defect_id: string;
          combined_note?: string;
          vlm_visual_evidence?: string;
          vlm_review_reasons?: string[];
        }>;
      };
    };
    const firstDefect = resultWithJudgeNotes.defects[0] as typeof resultWithJudgeNotes.defects[number] & {
      vlm_judge_attempted?: boolean;
      vlm_verdict?: string;
      vlm_visual_evidence?: string;
      vlm_review_reasons?: string[];
      vlm_box_fit?: string;
      vlm_box_edit_reason?: string;
    };
    firstDefect.vlm_description = undefined;
    firstDefect.vlm_judge_attempted = true;
    firstDefect.vlm_verdict = 'uncertain';
    firstDefect.vlm_visual_evidence = 'frayed paper fibers at the front corner';
    firstDefect.vlm_review_reasons = ['box should focus on the one corner chip'];
    firstDefect.vlm_box_fit = 'loose';
    firstDefect.vlm_box_edit_reason = 'box includes surrounding intact margin';
    resultWithJudgeNotes.notes_and_severities = {
      items: [
        {
          defect_id: 'front-defect-1',
          combined_note: 'Combined read-model judge note for the front defect.',
        },
      ],
    };
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: resultWithJudgeNotes,
    });

    const result = await projectCompletedCoverImportJobsToAudit();

    const frontProposal = result.cases
      .flatMap((auditCase) => auditCase.proposals)
      .find((proposal) => proposal.id.endsWith(':front-defect-1'));
    expect(frontProposal?.vlm.parsed).toBe(true);
    expect(frontProposal?.vlmNotes).toContain('Combined read-model judge note for the front defect.');
    expect(frontProposal?.vlmNotes).toContain('frayed paper fibers');
    expect(frontProposal?.vlmNotes).not.toContain('box should focus');
    expect(frontProposal?.vlmReviewReasons).toEqual(['box should focus on the one corner chip']);
    expect(frontProposal?.vlm.evidence?.vlm).toMatchObject({
      judge_attempted: true,
      verdict: 'uncertain',
      visual_evidence: 'frayed paper fibers at the front corner',
      review_reasons: ['box should focus on the one corner chip'],
    });
  });

  it('projects completed single-cover jobs into only the uploaded side', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-single-audit',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      importMode: 'singles',
      files: [
        {
          name: 'back.jpg',
          relativePath: 'workflow/singles/batman-118/back.jpg',
          blob: makeBlob([7, 8, 9], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportSinglesForAudit(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_single_job_1');
    if (!job) throw new Error('Expected queued premium single job');
    const baseResult = finalResult(job.job_id);
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: {
        ...baseResult,
        pipeline: 'audit_single_rfdetr_yolo_vlm_harness',
        pipeline_action: 'auditing',
        grade_scope: 'audit_only',
        grading_status: 'not_requested',
        pipeline_version: 'audit_single_bulk_import_v1',
        slots_processed: ['back_cover'],
        defects: baseResult.defects.filter((defect) => defect.slot === 'back_cover'),
        defect_count: 1,
      },
    });

    const result = await projectCompletedCoverImportJobsToAudit();

    expect(result.importedJobCount).toBe(1);
    expect(result.cases).toHaveLength(1);
    expect(result.cases[0]).toMatchObject({
      id: 'audit:premium_single_job_1:back_flat',
      view: 'back_flat',
      pipelineVersion: 'audit_single_bulk_import_v1',
    });
    expect(result.cases[0].submittedCoverImageUri).toMatch(/^cover_blob:/);
    expect(result.cases[0].proposals.map((proposal) => proposal.id)).toEqual([
      'premium_single_job_1:back_flat:back-defect-1',
    ]);

    const storedState = await getCoverImportBatchState('batch-single-audit');
    expect(storedState?.pairs[0].audit_session_ids).toEqual([
      'audit:premium_single_job_1:back_flat',
    ]);
  });

  it('skips cover import jobs whose audit pair has been completed', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-complete',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_bulk_job_1');
    if (!job) throw new Error('Expected queued premium job');
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: finalResult(job.job_id),
    });

    const firstProjection = await projectCompletedCoverImportJobsToAudit();
    await markCoverImportPairsCompleteForAuditSessions(
      firstProjection.cases.map((auditCase) => auditCase.id),
      'collection-copy-1',
    );

    const secondProjection = await projectCompletedCoverImportJobsToAudit();
    expect(secondProjection.importedJobCount).toBe(0);
    expect(secondProjection.cases).toHaveLength(0);
  });

  it('imports recovered completed jobs whose local cover import pair was marked failed', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-recovered-failed',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_bulk_job_1');
    if (!job) throw new Error('Expected queued premium job');
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_FAILED',
      final_result: undefined,
      last_error: 'No usable views were processed for this comic',
    });

    const storedState = await getCoverImportBatchState('batch-recovered-failed');
    const pairId = storedState?.pairs[0]?.pair_id;
    if (!pairId) throw new Error('Expected cover import pair');
    await updateCoverImportPair(pairId, {
      status: 'failed',
      last_error: 'No usable views were processed for this comic',
    });

    mockedGetJobStatus.mockResolvedValue({
      job_id: job.job_id,
      user_id: 'dev-user',
      status_final: 'FINAL_COMPLETE',
      stage_final: 'complete',
      progress_final: 100,
      error: '',
      comic_title: job.comic_title,
      issue_number: job.issue_number,
      image_s3_keys: {},
      result_s3_key: 'results/dev-user/premium_bulk_job_1/final_result.json',
      pipeline_version: 'grading_bulk_import_v1',
      created_at: 1_780_000_000,
      updated_at: 1_780_000_001,
      final_result: finalResult(job.job_id),
    });

    const result = await projectCompletedCoverImportJobsToAudit();

    expect(mockedGetJobStatus).toHaveBeenCalledWith('premium_bulk_job_1');
    expect(result.importedJobCount).toBe(1);
    expect(result.cases).toHaveLength(2);

    const updatedState = await getCoverImportBatchState('batch-recovered-failed');
    expect(updatedState?.pairs[0]).toMatchObject({
      status: 'audit_ready',
      last_error: null,
      audit_session_ids: [
        'audit:premium_bulk_job_1:front_flat',
        'audit:premium_bulk_job_1:back_flat',
      ],
    });
  });

  it('skips cover import jobs already consumed by collection save', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-consumed',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_bulk_job_1');
    if (!job) throw new Error('Expected queued premium job');
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: finalResult(job.job_id),
    });

    const firstProjection = await projectCompletedCoverImportJobsToAudit();
    await markCoverImportPremiumJobsAuditConsumedForSessions(
      firstProjection.cases.map((auditCase) => auditCase.id),
      'collection-copy-1',
    );

    const secondProjection = await projectCompletedCoverImportJobsToAudit();
    expect(secondProjection.importedJobCount).toBe(0);
    expect(secondProjection.cases).toHaveLength(0);

    const consumedJob = await getPremiumJob('premium_bulk_job_1');
    expect(consumedJob?.audit_collection_item_id).toBe('collection-copy-1');
    expect(consumedJob?.audit_consumed_at).toBeTypeOf('number');
  });

  it('skips orphaned completed cover import jobs without a source pair', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-orphan',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_bulk_job_1');
    if (!job) throw new Error('Expected queued premium job');
    await savePremiumJob({
      ...job,
      cover_import_pair_id: undefined,
      finalization_status: 'FINAL_COMPLETE',
      final_result: finalResult(job.job_id),
    });

    const result = await projectCompletedCoverImportJobsToAudit();
    expect(result.importedJobCount).toBe(0);
    expect(result.cases).toHaveLength(0);
  });

  it('imports completed server-history audit jobs when local IndexedDB is empty', async () => {
    mockedFetchJobImageBlob.mockResolvedValue(makeBlob([11, 12, 13], 'image/jpeg'));
    mockedGetPremiumJobImportReadyResults.mockResolvedValue([
      {
        job_id: 'premium_single_job_server_1',
        user_id: 'recovered-user',
        status_final: 'FINAL_COMPLETE',
        stage_final: 'complete',
        progress_final: 100,
        error: '',
        comic_title: 'coverless detective comics 43',
        issue_number: '',
        image_s3_keys: {
          front_cover: 'uploads/recovered-user/premium_single_job_server_1/coverless__front_cover__1.jpg',
        },
        result_s3_key: 'results/recovered-user/premium_single_job_server_1/final_result.json',
        pipeline_version: 'audit_single_bulk_import_v1',
        job_mode: 'audit_single',
        pipeline_action: 'auditing',
        created_at: 1_780_000_000,
        updated_at: 1_780_000_001,
        final_result: {
          ...readModelResult('premium_single_job_server_1'),
          metadata: {
            title: 'coverless detective comics 43',
            issue_number: '',
            page_quality: 'OW',
          },
          accepted_defects: {
            total_count: 1,
            families: [],
            items: [
              {
                id: 'server-detached-1',
                defect_type: 'detached_cover',
                family: 'detached_cover',
                trust_tier: 'confirmed',
                view: 'front_flat',
                bbox: [0.08, 0.08, 0.92, 0.92],
                severity_label: 'Major',
                severity_score: 7,
                confidence: 0.93,
                color_break: true,
                notes: 'Cover is detached or absent.',
              },
            ],
          },
        } as unknown as FinalPremiumResult,
      },
    ]);

    const result = await projectCompletedCoverImportJobsToAudit();

    expect(mockedGetPremiumJobImportReadyResults).toHaveBeenCalledWith({
      limit: 10,
      includeDevAllUsers: true,
      excludeAudited: true,
    });
    expect(mockedFetchJobImageBlob).toHaveBeenCalledWith('premium_single_job_server_1', 'front_cover', {
      includeDevAllUsers: true,
    });
    expect(result.importedJobCount).toBe(1);
    expect(result.cases).toHaveLength(1);
    expect(result.cases[0]).toMatchObject({
      id: 'audit:premium_single_job_server_1:front_flat',
      title: 'coverless detective comics 43',
      view: 'front_flat',
      submittedCoverImageUri: 'job_image:premium_single_job_server_1:front_cover',
      imageUrl: 'blob:mock-url',
    });
    expect(result.cases[0].createdAt).toBe('2026-05-28T20:26:40.000Z');
    expect(result.cases[0].proposals.map((proposal) => proposal.family)).toEqual(['detached_cover']);
  });

  it('imports a full ten-job server-history recovery batch', async () => {
    mockedFetchJobImageBlob.mockResolvedValue(makeBlob([11, 12, 13], 'image/jpeg'));
    mockedGetPremiumJobImportReadyResults.mockResolvedValue(
      Array.from({ length: 10 }, (_, index) => {
        const jobId = `premium_single_job_server_${index + 1}`;
        return {
          job_id: jobId,
          user_id: 'recovered-user',
          status_final: 'FINAL_COMPLETE',
          stage_final: 'complete',
          progress_final: 100,
          error: '',
          comic_title: `server recovered ${index + 1}`,
          issue_number: '',
          image_s3_keys: {
            front_cover: `uploads/recovered-user/${jobId}/front.jpg`,
          },
          result_s3_key: `results/recovered-user/${jobId}/final_result.json`,
          pipeline_version: 'audit_single_bulk_import_v1',
          job_mode: 'audit_single',
          pipeline_action: 'auditing',
          created_at: 1_780_000_000 + index,
          updated_at: 1_780_000_100 + index,
          final_result: {
            ...readModelResult(jobId),
            metadata: {
              title: `server recovered ${index + 1}`,
              issue_number: '',
              page_quality: 'OW',
              views_captured: ['front_flat'],
            },
          } as unknown as FinalPremiumResult,
        };
      }),
    );

    const result = await projectCompletedCoverImportJobsToAudit();

    expect(mockedGetPremiumJobImportReadyResults).toHaveBeenCalledWith({
      limit: 10,
      includeDevAllUsers: true,
      excludeAudited: true,
    });
    expect(result.importedJobCount).toBe(10);
    expect(result.cases).toHaveLength(10);
    expect(result.cases.map((auditCase) => auditCase.id)).toEqual(
      Array.from({ length: 10 }, (_, index) => `audit:premium_single_job_server_${index + 1}:front_flat`),
    );
  });

  it('hydrates missing final results from backend job status before projection', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-hydrate',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_bulk_job_1');
    if (!job) throw new Error('Expected queued premium job');
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: undefined,
    });

    mockedGetJobStatus.mockResolvedValue({
      job_id: job.job_id,
      user_id: 'dev-user',
      status_final: 'FINAL_COMPLETE',
      stage_final: 'complete',
      progress_final: 100,
      error: '',
      comic_title: job.comic_title,
      issue_number: job.issue_number,
      image_s3_keys: {},
      result_s3_key: 'results/dev-user/premium_bulk_job_1/final_result.json',
      pipeline_version: 'grading_bulk_import_v1',
      created_at: 1_780_000_000,
      updated_at: 1_780_000_001,
      final_result: finalResult(job.job_id),
    });

    const result = await projectCompletedCoverImportJobsToAudit();

    expect(mockedGetJobStatus).toHaveBeenCalledWith('premium_bulk_job_1');
    expect(result.importedJobCount).toBe(1);
    expect(result.cases).toHaveLength(2);

    const hydratedJob = await getPremiumJob('premium_bulk_job_1');
    expect(hydratedJob?.final_result?.job_id).toBe('premium_bulk_job_1');
  });

  it('refreshes stale empty final results from backend job status before projection', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-stale-empty',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_bulk_job_1');
    if (!job) throw new Error('Expected queued premium job');
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: emptyFinalResult(job.job_id),
    });

    mockedGetJobStatus.mockResolvedValue({
      job_id: job.job_id,
      user_id: 'dev-user',
      status_final: 'FINAL_COMPLETE',
      stage_final: 'complete',
      progress_final: 100,
      error: '',
      comic_title: job.comic_title,
      issue_number: job.issue_number,
      image_s3_keys: {},
      result_s3_key: 'results/dev-user/premium_bulk_job_1/final_result.json',
      pipeline_version: 'grading_bulk_import_v1',
      created_at: 1_780_000_000,
      updated_at: 1_780_000_001,
      final_result: finalResult(job.job_id),
    });

    const result = await projectCompletedCoverImportJobsToAudit();

    expect(mockedGetJobStatus).toHaveBeenCalledWith('premium_bulk_job_1');
    expect(result.importedJobCount).toBe(1);
    expect(result.cases.flatMap((auditCase) => auditCase.proposals)).toHaveLength(2);

    const hydratedJob = await getPremiumJob('premium_bulk_job_1');
    expect(hydratedJob?.final_result?.defect_count).toBe(2);
  });

  it('keeps completed cover import jobs visible even when no proposals were detected', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-no-proposals',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_bulk_job_1');
    if (!job) throw new Error('Expected queued premium job');
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: emptyFinalResult(job.job_id),
    });

    mockedGetJobStatus.mockResolvedValue({
      job_id: job.job_id,
      user_id: 'dev-user',
      status_final: 'FINAL_COMPLETE',
      stage_final: 'complete',
      progress_final: 100,
      error: '',
      comic_title: job.comic_title,
      issue_number: job.issue_number,
      image_s3_keys: {},
      result_s3_key: 'results/dev-user/premium_bulk_job_1/final_result.json',
      pipeline_version: 'grading_bulk_import_v1',
      created_at: 1_780_000_000,
      updated_at: 1_780_000_001,
      final_result: emptyFinalResult(job.job_id),
    });

    const result = await projectCompletedCoverImportJobsToAudit();

    expect(result.importedJobCount).toBe(1);
    expect(result.cases).toHaveLength(2);
    expect(result.cases.every((auditCase) => auditCase.proposals.length === 0)).toBe(true);
    expect(result.cases.every((auditCase) => auditCase.referenceLabel === 'No proposals detected')).toBe(true);
  });

  it('falls back to backend job images when local cover blobs are missing', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-image-fallback',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_bulk_job_1');
    if (!job) throw new Error('Expected queued premium job');
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: finalResult(job.job_id),
    });
    await clearCoverBlobs();
    mockedFetchJobImageBlob.mockResolvedValue(makeBlob([7, 8, 9], 'image/jpeg'));

    const result = await projectCompletedCoverImportJobsToAudit();

    expect(mockedFetchJobImageBlob).toHaveBeenCalledWith('premium_bulk_job_1', 'front_cover');
    expect(mockedFetchJobImageBlob).toHaveBeenCalledWith('premium_bulk_job_1', 'back_cover');
    expect(result.importedJobCount).toBe(1);
    expect(result.cases).toHaveLength(2);
    expect(result.cases.every((auditCase) => auditCase.imageUrl === 'blob:mock-url')).toBe(true);
    expect(result.cases.every((auditCase) => auditCase.submittedCoverImageUri?.startsWith('cover_blob:'))).toBe(true);
  });

  it('projects backend workspace read-model results into audit cases', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-read-model',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_bulk_job_1');
    if (!job) throw new Error('Expected queued premium job');
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: readModelResult(job.job_id) as unknown as FinalPremiumResult,
    });

    const result = await projectCompletedCoverImportJobsToAudit();

    expect(result.importedJobCount).toBe(1);
    expect(result.cases).toHaveLength(2);
    expect(result.cases.map((auditCase) => auditCase.view).sort()).toEqual(['back_flat', 'front_flat']);
    expect(result.cases[0].pageColor).toBe('off_white');
    expect(result.cases.flatMap((auditCase) => auditCase.proposals).map((proposal) => proposal.id).sort()).toEqual([
      'premium_bulk_job_1:back_flat:read-back-1',
      'premium_bulk_job_1:front_flat:read-front-1',
    ]);
    expect(result.cases.flatMap((auditCase) => auditCase.proposals).map((proposal) => proposal.status)).toEqual([
      'pending',
      'pending',
    ]);
    expect(result.cases.flatMap((auditCase) => auditCase.proposals).map((proposal) => proposal.vlm.evidence?.grade_eligible)).toEqual([
      true,
      true,
    ]);
    expect(result.cases.flatMap((auditCase) => auditCase.proposals).map((proposal) => proposal.vlmNotes)).toContain(
      'Combined read-model note for front.',
    );
  });

  it('counts RF-DETR specialists when provenance stores model refs as JSON strings', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-rfdetr-provenance',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_bulk_job_1');
    if (!job) throw new Error('Expected queued premium job');
    const resultWithStructuredRefs = readModelResult(job.job_id);
    (resultWithStructuredRefs.provenance.model_refs as Record<string, string>).rfdetr_specialists = JSON.stringify({
      corner_wear: 'corner:v7',
      spine_stress: 'spine:v7',
    });
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: resultWithStructuredRefs as unknown as FinalPremiumResult,
    });

    const result = await projectCompletedCoverImportJobsToAudit();

    expect(result.importedJobCount).toBe(1);
    expect(result.cases).toHaveLength(2);
    expect(result.cases.every((auditCase) => auditCase.sourceModels.detector.startsWith('rfdetr:2+'))).toBe(true);
  });

  it('imports read-model review-required detections into audit cases', async () => {
    const state = await createCoverImportBatch({
      batchId: 'batch-review-required',
      now: '2026-06-05T12:00:00.000Z',
      idFactory: idFactory(),
      sourceType: 'folder',
      files: [
        {
          name: 'front.jpg',
          relativePath: 'workflow/images/batman-118/front.jpg',
          blob: makeBlob([1, 2, 3], 'image/jpeg'),
        },
        {
          name: 'back.jpg',
          relativePath: 'workflow/images/batman-118/back.jpg',
          blob: makeBlob([4, 5, 6], 'image/jpeg'),
        },
      ],
    });
    await queueReadyCoverImportPairsForGrading(state, {
      now: Date.parse('2026-06-05T12:01:00.000Z'),
      idFactory: idFactory(),
    });

    const job = await getPremiumJob('premium_bulk_job_1');
    if (!job) throw new Error('Expected queued premium job');
    const resultWithReviewRequired = readModelResult(job.job_id);
    resultWithReviewRequired.accepted_defects.items = [];
    resultWithReviewRequired.accepted_defects.total_count = 0;
    resultWithReviewRequired.review_required = {
      total_count: 1,
      items: [
        {
          id: 'review-front-1',
          defect_type: 'corner_wear',
          family: 'corner',
          trust_tier: 'review',
          view: 'front_flat',
          bbox: [0.1, 0.1, 0.2, 0.2],
          severity_label: 'Moderate',
          severity_score: 5,
          confidence: 0.64,
          color_break: true,
          vlm_judge_attempted: true,
          vlm_verdict: 'uncertain',
          vlm_visual_evidence: 'white paper fibers visible at the worn corner',
          vlm_review_reasons: ['single-view proposal needs auditor confirmation'],
        },
      ],
    };
    await savePremiumJob({
      ...job,
      finalization_status: 'FINAL_COMPLETE',
      final_result: resultWithReviewRequired as unknown as FinalPremiumResult,
    });

    const result = await projectCompletedCoverImportJobsToAudit();

    expect(result.importedJobCount).toBe(1);
    expect(result.cases).toHaveLength(2);
    expect(result.cases.flatMap((auditCase) => auditCase.proposals).map((proposal) => proposal.id)).toEqual([
      'premium_bulk_job_1:front_flat:review-front-1',
    ]);
    const proposal = result.cases.flatMap((auditCase) => auditCase.proposals)[0];
    expect(proposal.family).toBe('corner_wear');
    expect(proposal.status).toBe('needs_review');
    expect(proposal.originalStatus).toBe('needs_review');
    expect(proposal.vlm.evidence?.grade_eligible).toBe(false);
    expect(proposal.vlm.evidence?.needs_human_review).toBe(true);
    expect(proposal.vlmNotes).toContain('white paper fibers');
    expect(proposal.vlmNotes).not.toContain('single-view proposal needs auditor confirmation');
    expect(proposal.vlmReviewReasons).toEqual(['single-view proposal needs auditor confirmation']);
  });
});
