import { beforeEach, describe, expect, it } from 'vitest';
import {
  clearPhysicalDefectData,
  getAllPhysicalDefectInstances,
  getPhysicalDefectGraph,
  getPhysicalDefectSyncQueueEntries,
} from '../db/physicalDefectDB';
import type { AuditCase, AuditProposal } from '../types/audit';
import {
  applyPhysicalDefectSelection,
  CREATE_PHYSICAL_DEFECT,
  MARK_PHYSICAL_DEFECT_REVIEW,
  orderPhysicalDefectInstances,
  physicalComicIdForAuditCase,
} from './physicalDefectService';

const sourceModels = { detector: 'detector', dino: 'dino', vlm: 'vlm', policy_version: 'policy' };

function proposal(id: string, family: AuditProposal['family'], severityBand: AuditProposal['severityBand']): AuditProposal {
  return {
    id, family, originalFamily: family, severityBand, originalSeverityBand: severityBand,
    bbox: [1, 2, 3, 4], originalBbox: [1, 2, 3, 4], status: 'accepted', source: 'model',
    pressability: 'none', colorBreak: true, vlm: { mode: 'combined', model: 'vlm', confidence: 0.9, parsed: true },
    vlmNotes: '', originalVlmNotes: '', reviewerNote: '', updatedAt: '2026-09-04T12:00:00.000Z',
  };
}

function auditCase(id: string, view: AuditCase['view'], item: AuditProposal): AuditCase {
  return {
    id, title: 'Test', issue: '1', view, imageUrl: '/test.jpg', referenceLabel: '', pipelineVersion: 'test',
    sourceModels, pageColor: 'unknown', createdAt: '2026-09-04T12:00:00.000Z', updatedAt: '2026-09-04T12:00:00.000Z',
    proposals: [item], auditLog: [],
  };
}

describe('physicalDefectService', () => {
  beforeEach(clearPhysicalDefectData);

  it('derives the physical comic id from five-view audit sessions', () => {
    const item = proposal('p1', 'surface_wear', 2);
    expect(physicalComicIdForAuditCase(auditCase('capture:submission-1:front_angled', 'front_angled', item))).toBe('submission-1');
    expect(physicalComicIdForAuditCase(auditCase('custom-session', 'front_flat', item), 'explicit-id')).toBe('explicit-id');
  });

  it('keeps a stable observation id and never reuses a superseded friendly label', async () => {
    const item = proposal('p1', 'surface_wear', 2);
    const currentCase = auditCase('capture:comic-1:front_flat', 'front_flat', item);
    await applyPhysicalDefectSelection({
      physicalComicId: 'comic-1', auditCase: currentCase, proposal: item, actorId: 'reviewer', target: CREATE_PHYSICAL_DEFECT,
    });
    const first = await getPhysicalDefectGraph('comic-1');
    const observationId = first.instances[0].observations[0].observation_id;
    expect(first.instances[0].display_label).toBe('Surface Wear 1');

    await applyPhysicalDefectSelection({
      physicalComicId: 'comic-1', auditCase: currentCase, proposal: item, actorId: 'reviewer', target: MARK_PHYSICAL_DEFECT_REVIEW,
    });
    await applyPhysicalDefectSelection({
      physicalComicId: 'comic-1', auditCase: currentCase, proposal: item, actorId: 'reviewer', target: CREATE_PHYSICAL_DEFECT,
    });
    const next = await getPhysicalDefectGraph('comic-1');
    expect(next.instances[0].display_label).toBe('Surface Wear 2');
    expect(next.instances[0].observations[0].observation_id).toBe(observationId);
    expect((await getAllPhysicalDefectInstances('comic-1')).map((instance) => instance.state).sort()).toEqual(['active', 'superseded']);
    expect(await getPhysicalDefectSyncQueueEntries()).toHaveLength(3);
  });

  it('requires a canonical-family decision before a cross-family link and computes book severity', async () => {
    const spine = proposal('spine', 'spine_stress', 2);
    const front = auditCase('capture:comic-2:front_flat', 'front_flat', spine);
    let graph = await applyPhysicalDefectSelection({
      physicalComicId: 'comic-2', auditCase: front, proposal: spine, actorId: 'reviewer', target: CREATE_PHYSICAL_DEFECT,
    });
    const target = graph.instances[0].physical_defect_id;
    const crease = proposal('crease', 'crease_bend', 5);
    const angled = auditCase('capture:comic-2:front_angled', 'front_angled', crease);

    await expect(applyPhysicalDefectSelection({
      physicalComicId: 'comic-2', auditCase: angled, proposal: crease, actorId: 'reviewer', target,
    })).rejects.toThrow('explicit canonical family');

    graph = await applyPhysicalDefectSelection({
      physicalComicId: 'comic-2', auditCase: angled, proposal: crease, actorId: 'reviewer', target,
      canonicalFamilyResolution: 'crease_bend',
    });
    expect(graph.instances[0]).toMatchObject({
      canonical_family: 'crease_bend', link_status: 'linked', book_severity: 5,
      severity_evidence_view_slots: ['front_angled'],
    });
    expect(graph.instances[0].observations).toHaveLength(2);
    expect(orderPhysicalDefectInstances(graph.instances, 'crease_bend')[0].physical_defect_id).toBe(target);
  });
});
