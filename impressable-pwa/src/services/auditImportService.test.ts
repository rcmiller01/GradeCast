import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  extractAuditExportCases,
  importGradingResultForAudit,
  normalizeImportedAuditCases,
} from './auditImportService';

const backendSession = {
  id: 'job-1:front_flat',
  title: 'Batman',
  issue: '118',
  view: 'front_flat',
  imageUrl: '/covers/front.jpg',
  referenceLabel: 'Clean reference available',
  pipelineVersion: 'grading-v1',
  sourceModels: {
    detector: 'dino_focus_zone',
    dino: 'facebook/dinov3-vits16-pretrain-lvd1689m',
    vlm: 'gemini-3.1-flash-image-preview',
    policy_version: 'dino-vlm-cover-audit-v1',
    pipeline: 'grading_pipeline',
  },
  pageColor: 'off_white',
  createdAt: '2026-06-04T14:00:00.000Z',
  updatedAt: '2026-06-04T14:01:00.000Z',
  collectionItemId: null,
  gcdIssueId: 123,
  rlGroupId: 'rl-job-1-00001',
  rlGroupIndex: 1,
  rlGroupSize: 100,
  submittedCoverImageUri: '/covers/front.jpg',
  cleanReferenceImageUri: '/covers/clean-front.jpg',
  reviewerId: 'reviewer-1',
  proposals: [
    {
      id: 'defect-1',
      family: 'surface_wear',
      originalFamily: 'surface_wear',
      bbox: [10, 14, 90, 100],
      originalBbox: [10, 14, 90, 100],
      status: 'pending',
      originalStatus: 'pending',
      source: 'dino_vlm',
      pressability: 'low',
      colorBreak: false,
      dino: { rank: 1, score: 0.91, percentile: 91, componentPad: 0.02 },
      vlm: {
        mode: 'combined',
        model: 'gemini-3.1-flash-image-preview',
        confidence: 0.91,
        parsed: true,
        evidence: {
          source: 'dino_vlm',
          detector_confidence: 0.74,
          post_fusion_confidence: 0.84,
          proposal_sources: ['rfdetr:surface_wear_v7', 'qwen:235b'],
          proposal_source_count: 2,
          audit_auto_accept: true,
          auto_accept_policy_version: 'unit-v3',
          auto_accept_reason: 'wilson_precision_floor_met',
          qa_sample: true,
        },
      },
      vlmNotes: 'Light surface rub near the lower right.',
      originalVlmNotes: 'Light surface rub near the lower right.',
      reviewerNote: '',
      updatedAt: '2026-06-04T14:01:00.000Z',
    },
  ],
};

describe('auditImportService', () => {
  it.each(['camel', 'snake'])('preserves rejected duplicate linkage in %s snapshots through repeated imports', (style) => {
    const fields = style === 'camel'
      ? { rejectionReason: 'rejected_duplicate', duplicateResolution: 'linked', canonicalDuplicateAuditSessionId: backendSession.id, canonicalDuplicateProposalId: 'canonical-1' }
      : { rejection_reason: 'rejected_duplicate', duplicate_resolution: 'linked', canonical_duplicate_audit_session_id: backendSession.id, canonical_duplicate_proposal_id: 'canonical-1' };
    const input = [{ ...backendSession, proposals: [{ ...backendSession.proposals[0], status: 'rejected', ...fields }] }];
    const result = normalizeImportedAuditCases(normalizeImportedAuditCases(input));
    expect(result[0].proposals[0]).toMatchObject({ status: 'rejected', rejectionReason: 'rejected_duplicate',
      duplicateResolution: 'linked', canonicalDuplicateAuditSessionId: backendSession.id, canonicalDuplicateProposalId: 'canonical-1' });
  });
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('normalizes imported backend sessions into audit cases', () => {
    const cases = normalizeImportedAuditCases([backendSession]);

    expect(cases).toHaveLength(1);
    expect(cases[0]).toMatchObject({
      id: 'job-1:front_flat',
      title: 'Batman',
      issue: '118',
      view: 'front_flat',
      imageUrl: '/covers/front.jpg',
      pageColor: 'off_white',
      gcdIssueId: 123,
      rlGroupId: 'rl-job-1-00001',
      rlGroupIndex: 1,
      rlGroupSize: 100,
    });
    expect(cases[0].proposals[0]).toMatchObject({
      id: 'defect-1',
      family: 'surface_wear',
      bbox: [10, 14, 90, 100],
      originalBbox: [10, 14, 90, 100],
      vlmNotes: 'Light surface rub near the lower right.',
    });
    expect(cases[0].proposals[0].vlm.evidence).toMatchObject({
      detector_confidence: 0.74,
      post_fusion_confidence: 0.84,
      proposal_sources: ['rfdetr:surface_wear_v7', 'qwen:235b'],
      audit_auto_accept: true,
      auto_accept_policy_version: 'unit-v3',
      auto_accept_reason: 'wilson_precision_floor_met',
      qa_sample: true,
    });
    expect(cases[0].auditLog).toEqual([]);
  });

  it('preserves an unavailable staged confidence as null', () => {
    const noModelSession = {
      ...backendSession,
      proposals: [{
        ...backendSession.proposals[0],
        vlm: {
          ...backendSession.proposals[0].vlm,
          model: 'no_model_calls',
          confidence: null,
        },
      }],
    };

    const cases = normalizeImportedAuditCases([noModelSession]);

    expect(cases[0].proposals[0].vlm.confidence).toBeNull();
  });

  it('preserves comic identity metadata and the edit ledger from an AuditSessionUpsert-shaped sync payload', () => {
    // Shaped exactly like AuditSessionUpsert.model_dump(mode="json", by_alias=True)
    // returned in AuditImportResponse.sessions (WO-2026-07-17-A's audit sync
    // upsert contract) — camelCase metadata block, aliased metadataEdits.
    const sessionWithMetadata = {
      ...backendSession,
      metadata: {
        seriesTitle: 'Batman',
        issueNumber: '118',
        publisher: 'DC Comics',
        year: 1958,
        labelGrade: '9.4',
        certNo: '1234567890',
        pageQuality: 'OW/W',
        identitySource: 'label_ocr',
        identityMatchVerdict: 'same_issue',
      },
      metadataEdits: [
        {
          field: 'identity.series_name',
          original_value: 'batman',
          original_source: 'filename',
          new_value: 'Batman',
          edited_by: 'user',
          edited_at: '2026-06-04T14:29:30.000Z',
        },
      ],
    };

    const cases = normalizeImportedAuditCases([sessionWithMetadata]);

    expect(cases[0].metadata).toEqual({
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
    expect(cases[0].metadataEdits).toEqual(sessionWithMetadata.metadataEdits);
  });

  it('uses slab label page quality when an imported audit page color is still unknown', () => {
    const cases = normalizeImportedAuditCases([{
      ...backendSession,
      pageColor: 'unknown',
      metadata: {
        labelGrade: '9.8',
        certNo: '1234567890',
        pageQuality: 'WHITE Pages',
        identitySource: 'label_ocr',
      },
    }]);

    expect(cases[0].pageColor).toBe('white');
  });

  it('does not derive raw-book audit page color from metadata text', () => {
    const cases = normalizeImportedAuditCases([{
      ...backendSession,
      pageColor: 'unknown',
      metadata: {
        pageQuality: 'WHITE Pages',
        identitySource: 'cover_ocr',
      },
    }]);

    expect(cases[0].pageColor).toBe('unknown');
  });

  it('leaves metadata undefined and metadataEdits empty when the sync payload has no comic metadata block', () => {
    const cases = normalizeImportedAuditCases([backendSession]);

    expect(cases[0].metadata).toBeUndefined();
    expect(cases[0].metadataEdits).toEqual([]);
  });

  it('can reload an exported audit workspace without a backend call', () => {
    const cases = extractAuditExportCases({
      exportedAt: '2026-06-04T14:05:00.000Z',
      cases: [backendSession],
    });

    expect(cases?.[0].id).toBe('job-1:front_flat');
    expect(cases?.[0].proposals).toHaveLength(1);
  });

  it('normalizes proposal severity bands and severity change events', () => {
    const cases = normalizeImportedAuditCases([
      {
        ...backendSession,
        proposals: [
          {
            ...backendSession.proposals[0],
            severity_band: 3,
            original_severity_band: 2,
          },
        ],
        auditLog: [
          {
            event_id: 'event-severity',
            audit_session_id: backendSession.id,
            proposal_id: 'defect-1',
            event_type: 'severity_changed',
            created_at_client: '2026-06-10T14:25:00.000Z',
            before: { severity_band: 2, proposal_exists: true },
            after: { severity_band: 3, proposal_exists: true },
            sync_status: 'queued',
            display: { action: 'Severity Changed', details: 'minor (2) to moderate (3)' },
          },
        ],
      },
    ]);

    expect(cases[0].proposals[0]).toMatchObject({
      severityBand: 3,
      originalSeverityBand: 2,
    });
    expect(cases[0].auditLog[0]).toMatchObject({
      event_type: 'severity_changed',
      before: { severity_band: 2 },
      after: { severity_band: 3 },
    });
  });

  it('loads draw-from-scratch audit imports with no proposals', () => {
    const cases = extractAuditExportCases({
      exportedAt: '2026-07-06T12:00:00.000Z',
      cases: [
        {
          ...backendSession,
          id: 'tierC:batch01:front_flat',
          imageUrl: '/data/new_image_sets/comic_scraper_2026-07-06/images/book.jpg',
          proposals: [],
        },
      ],
    });

    expect(cases).toHaveLength(1);
    expect(cases?.[0].proposals).toEqual([]);
  });

  it('drops malformed imported audit events and normalizes valid partial events', () => {
    const cases = normalizeImportedAuditCases([
      {
        ...backendSession,
        sourceModels: {
          ...backendSession.sourceModels,
          pipeline_action: 'grading',
        },
        auditLog: [
          {
            at: '2026-06-10T14:24:00.000Z',
            action: 'proposal_removed',
            proposalIds: ['defect-removed'],
          },
          {
            event_id: 'event-valid',
            audit_session_id: backendSession.id,
            proposal_id: 'defect-1',
            event_type: 'proposal_accepted',
            created_at_client: '2026-06-10T14:25:00.000Z',
            sync_status: 'queued',
            display: { action: 'Proposal Accepted', details: 'Accepted during QA' },
          },
        ],
      },
    ]);

    expect(cases[0].sourceModels.pipeline_action).toBe('grading');
    expect(cases[0].auditLog).toHaveLength(1);
    expect(cases[0].auditLog[0]).toMatchObject({
      event_id: 'event-valid',
      client_event_id: 'event-valid',
      audit_session_id: backendSession.id,
      event_type: 'proposal_accepted',
      proposal_id: 'defect-1',
    });
  });

  it('does not fabricate dino provenance when backend proposal omits it', () => {
    const session = {
      ...backendSession,
      sourceModels: {
        detector: 'rfdetr+yolo',
        dino: 'none',
        vlm: 'qwen3-vl',
        policy_version: 'grading-v1',
        pipeline: 'grading_pipeline',
      },
      proposals: [
        {
          ...backendSession.proposals[0],
          source: undefined,
          dino: undefined,
        },
      ],
    };

    const cases = normalizeImportedAuditCases([session]);

    expect(cases[0].sourceModels.detector).toBe('rfdetr+yolo');
    expect(cases[0].sourceModels.dino).toBe('none');
    expect(cases[0].proposals[0].source).toBe('detector');
    expect(cases[0].proposals[0].dino).toBeUndefined();
  });

  it('posts grading results to the audit import endpoint', async () => {
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          imported_sessions: 1,
          imported_proposals: 1,
          persisted: true,
          sessions: [backendSession],
          server_sessions: [],
        }),
        {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        },
      ),
    );
    vi.stubGlobal('fetch', fetchMock);

    const cases = await importGradingResultForAudit({
      grade_result: { comic_id: 'comic-1' },
      import_id: 'job-1',
    });

    expect(cases).toHaveLength(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(String(fetchMock.mock.calls[0][0])).toContain('/audit/import/grading-result');
    const options = fetchMock.mock.calls[0][1] as RequestInit;
    expect(JSON.parse(options.body as string)).toMatchObject({
      import_id: 'job-1',
      grade_result: { comic_id: 'comic-1' },
    });
  });
});

it('retains exact human outlines and their originals through JSON import', () => {
  const polygon = [[100,100],[400,200],[300,400],[200,250],[100,400]];
  const p = {...backendSession.proposals[0], polygon, original_polygon:polygon};
  const imported = normalizeImportedAuditCases([{...backendSession, proposals:[p]}])[0].proposals[0];
  expect(imported.polygon).toEqual(polygon);
  expect(imported.originalPolygon).toEqual(polygon);
  expect(imported.bbox).toEqual([100,100,400,400]);
  expect(()=>normalizeImportedAuditCases([{...backendSession,proposals:[{...p,polygon:[[0,0],[1,1]]}]}])).toThrow('Invalid defect outline');
});

describe('what a box says in the guided audit', () => {
  const load = (proposal: Record<string, unknown>) => normalizeImportedAuditCases([
    { id: 's', view: 'front_flat', imageUrl: 'blob:fixture', proposals: [{ id: 'p', family: 'crease_bend', bbox: [1, 1, 50, 50], ...proposal }] }])[0].proposals[0];

  it('keeps a colour break as it was read, and leaves an unread one unread', () => {
    expect(load({}).colorBreak).toBeNull();
    expect(load({ colorBreak: null }).colorBreak).toBeNull();
    expect(load({ colorBreak: true }).colorBreak).toBe(true);
    expect(load({ color_break: false }).colorBreak).toBe(false);
    expect(load({ colorBreak: 'yes' }).colorBreak).toBeNull();
  });

  it('keeps how many defects a box holds and how far off a cover is, and drops what makes no sense', () => {
    expect(load({ defectCount: 3, attachmentState: 'one_staple' })).toMatchObject({ defectCount: 3, attachmentState: 'one_staple' });
    expect(load({ defect_count: 2, attachment_state: 'detached' })).toMatchObject({ defectCount: 2, attachmentState: 'detached' });
    const odd = load({ defectCount: 0, attachmentState: 'hanging' });
    expect('defectCount' in odd).toBe(false);
    expect('attachmentState' in odd).toBe(false);
  });
});
