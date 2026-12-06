import {
  getAllPhysicalDefectInstances,
  getPhysicalDefectGraph,
  getPhysicalDefectObservation,
  physicalDefectObservationKey,
  savePhysicalDefectEventAndGraph,
} from '../db/physicalDefectDB';
import type { AuditCase, AuditProposal, AuditView } from '../types/audit';
import type {
  PhysicalDefectGraph,
  PhysicalDefectInstance,
  PhysicalDefectLinkEventCreate,
  PhysicalDefectLinkEventRecord,
  PhysicalDefectObservation,
} from '../types/physicalDefect';

export const CREATE_PHYSICAL_DEFECT = '__create__';
export const MARK_PHYSICAL_DEFECT_REVIEW = '__review__';

export interface PhysicalDefectSelection {
  physicalComicId: string;
  auditCase: AuditCase;
  proposal: AuditProposal;
  actorId: string;
  target: string;
  canonicalFamilyResolution?: string;
  reason?: string;
}

function uniqueId(prefix: string): string {
  return `${prefix}-${crypto.randomUUID()}`;
}

function formatFamily(family: string): string {
  return family.split('_').map((part) => part.charAt(0).toUpperCase() + part.slice(1)).join(' ');
}

export function physicalComicIdForAuditCase(auditCase: AuditCase, explicit?: string): string {
  if (explicit) return explicit;
  const match = auditCase.id.match(/^(?:capture|audit):(.+):(front_flat|back_flat|front_angled|back_angled|centerfold)$/);
  return match?.[1] ?? auditCase.id;
}

export function orderPhysicalDefectInstances(
  instances: PhysicalDefectInstance[],
  family: string,
): PhysicalDefectInstance[] {
  return [...instances].filter((instance) => instance.state === 'active').sort((a, b) => {
    const familyRank = Number(b.canonical_family === family) - Number(a.canonical_family === family);
    return familyRank || a.display_label.localeCompare(b.display_label);
  });
}

function recomputeInstance(
  instance: PhysicalDefectInstance,
  observations: PhysicalDefectObservation[],
  canonicalFamilyResolution?: string,
): PhysicalDefectInstance {
  const members = observations
    .filter((observation) =>
      observation.membership_state === 'assigned'
      && observation.physical_defect_id === instance.physical_defect_id,
    )
    .sort((a, b) => a.observation_id.localeCompare(b.observation_id));
  if (members.length === 0) {
    return {
      ...instance,
      state: 'superseded',
      observations: [],
      book_severity: null,
      severity_basis_observation_id: null,
      severity_evidence_view_slots: [],
    };
  }
  const severities = members.filter((member) => member.view_severity !== null);
  const worst = severities.length ? Math.max(...severities.map((member) => member.view_severity as number)) : null;
  const supporting = worst === null ? [] : severities.filter((member) => member.view_severity === worst);
  return {
    ...instance,
    canonical_family: canonicalFamilyResolution ?? instance.canonical_family,
    state: 'active',
    link_status: members.length === 1 ? 'singleton' : 'linked',
    observations: members,
    book_severity: worst,
    severity_basis_observation_id: supporting[0]?.observation_id ?? null,
    severity_evidence_view_slots: [...new Set(supporting.map((member) => member.view))].sort() as AuditView[],
  };
}

function eventRecord(event: PhysicalDefectLinkEventCreate): PhysicalDefectLinkEventRecord {
  return { ...event, sync_status: 'queued', created_at_server: null };
}

export async function applyPhysicalDefectSelection(
  selection: PhysicalDefectSelection,
): Promise<PhysicalDefectGraph> {
  const { physicalComicId, auditCase, proposal, actorId, target } = selection;
  if (proposal.status !== 'accepted') throw new Error('Only accepted observations can be linked.');

  const [graph, allInstances, storedObservation] = await Promise.all([
    getPhysicalDefectGraph(physicalComicId),
    getAllPhysicalDefectInstances(physicalComicId),
    getPhysicalDefectObservation(auditCase.id, proposal.id),
  ]);
  const observation: PhysicalDefectObservation = storedObservation ?? {
    observation_id: uniqueId('observation'),
    physical_comic_id: physicalComicId,
    audit_session_id: auditCase.id,
    proposal_id: proposal.id,
    session_proposal_key: physicalDefectObservationKey(auditCase.id, proposal.id),
    view: auditCase.view,
    family: proposal.family,
    view_severity: proposal.severityBand ?? null,
    source_kind: proposal.source === 'manual' ? 'human_added' : 'model_proposal',
    membership_state: 'needs_review',
    physical_defect_id: null,
  };
  const currentInstanceId = observation.physical_defect_id;
  const now = new Date().toISOString();
  const base: Omit<PhysicalDefectLinkEventCreate, 'event_type' | 'membership_changes' | 'before_instance_ids' | 'after_instance_ids'> = {
    event_id: uniqueId('link-event'),
    client_event_id: uniqueId('link-client'),
    physical_comic_id: physicalComicId,
    actor_id: actorId,
    created_at_client: now,
    link_method: 'human',
    ...(selection.reason ? { reason: selection.reason } : {}),
    observation_definitions: [{
      observation_id: observation.observation_id,
      audit_session_id: observation.audit_session_id,
      proposal_id: observation.proposal_id,
    }],
    instance_definitions: [],
    canonical_family_resolutions: {},
  };

  let event: PhysicalDefectLinkEventCreate;
  let nextObservation: PhysicalDefectObservation;
  let nextInstances = [...allInstances];

  if (target === MARK_PHYSICAL_DEFECT_REVIEW) {
    event = {
      ...base,
      event_type: 'link_marked_review',
      membership_changes: [{
        observation_id: observation.observation_id,
        before_physical_defect_id: currentInstanceId,
        after_physical_defect_id: null,
        after_state: 'needs_review',
      }],
      before_instance_ids: currentInstanceId ? [currentInstanceId] : [],
      after_instance_ids: [],
    };
    nextObservation = { ...observation, membership_state: 'needs_review', physical_defect_id: null };
  } else if (target === CREATE_PHYSICAL_DEFECT) {
    const newId = uniqueId('defect');
    const familyCount = allInstances.filter((instance) => instance.canonical_family === proposal.family).length;
    const newInstance: PhysicalDefectInstance = {
      physical_defect_id: newId,
      physical_comic_id: physicalComicId,
      display_label: `${formatFamily(proposal.family)} ${familyCount + 1}`,
      canonical_family: proposal.family,
      state: 'active',
      link_status: 'singleton',
      book_severity: proposal.severityBand ?? null,
      severity_basis_observation_id: proposal.severityBand ? observation.observation_id : null,
      severity_evidence_view_slots: proposal.severityBand ? [auditCase.view] : [],
      observations: [],
    };
    base.instance_definitions = [{
      physical_defect_id: newId,
      display_label: newInstance.display_label,
      canonical_family: proposal.family,
    }];
    event = {
      ...base,
      event_type: currentInstanceId ? 'observation_unlinked' : 'physical_defect_created',
      membership_changes: [{
        observation_id: observation.observation_id,
        before_physical_defect_id: currentInstanceId,
        after_physical_defect_id: newId,
        after_state: 'assigned',
      }],
      before_instance_ids: currentInstanceId ? [currentInstanceId] : [],
      after_instance_ids: [newId],
    };
    nextObservation = { ...observation, membership_state: 'assigned', physical_defect_id: newId };
    nextInstances.push(newInstance);
  } else {
    const targetInstance = allInstances.find((instance) => instance.physical_defect_id === target && instance.state === 'active');
    if (!targetInstance) throw new Error('The selected physical defect is no longer active.');
    if (targetInstance.physical_defect_id === currentInstanceId) return graph;
    if (targetInstance.canonical_family !== proposal.family) {
      if (!selection.canonicalFamilyResolution) {
        throw new Error('Cross-family linking requires an explicit canonical family.');
      }
      base.canonical_family_resolutions[targetInstance.physical_defect_id] = selection.canonicalFamilyResolution;
    }
    event = {
      ...base,
      event_type: 'observation_linked',
      membership_changes: [{
        observation_id: observation.observation_id,
        before_physical_defect_id: currentInstanceId,
        after_physical_defect_id: targetInstance.physical_defect_id,
        after_state: 'assigned',
      }],
      before_instance_ids: currentInstanceId ? [currentInstanceId] : [],
      after_instance_ids: [targetInstance.physical_defect_id],
    };
    nextObservation = {
      ...observation,
      membership_state: 'assigned',
      physical_defect_id: targetInstance.physical_defect_id,
    };
  }

  const existingObservations = [
    ...graph.instances.flatMap((instance) => instance.observations),
    ...graph.needs_review,
  ].filter((item) => item.observation_id !== nextObservation.observation_id);
  const nextObservations = [...existingObservations, nextObservation];
  nextInstances = nextInstances.map((instance) => recomputeInstance(
    instance,
    nextObservations,
    base.canonical_family_resolutions[instance.physical_defect_id],
  ));
  await savePhysicalDefectEventAndGraph(eventRecord(event), nextInstances, nextObservations);
  return getPhysicalDefectGraph(physicalComicId);
}
