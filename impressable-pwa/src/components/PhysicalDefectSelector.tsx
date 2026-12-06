import { useEffect, useMemo, useState } from 'react';
import { getPhysicalDefectGraph } from '../db/physicalDefectDB';
import {
  applyPhysicalDefectSelection,
  CREATE_PHYSICAL_DEFECT,
  MARK_PHYSICAL_DEFECT_REVIEW,
  orderPhysicalDefectInstances,
} from '../services/physicalDefectService';
import {
  processPhysicalDefectSyncQueue,
  refreshPhysicalDefectGraph,
  startPhysicalDefectSyncService,
  stopPhysicalDefectSyncService,
  subscribePhysicalDefectSync,
} from '../services/physicalDefectSyncService';
import type { AuditCase, AuditProposal } from '../types/audit';
import type { PhysicalDefectGraph, PhysicalDefectSyncSummary } from '../types/physicalDefect';

interface PhysicalDefectSelectorProps {
  physicalComicId: string;
  auditCase: AuditCase;
  proposal: AuditProposal;
  actorId: string;
}

const emptySummary: PhysicalDefectSyncSummary = { queued: 0, syncing: 0, failed: 0, synced: 0, total: 0 };

function formatFamily(family: string): string {
  return family.split('_').map((part) => part.charAt(0).toUpperCase() + part.slice(1)).join(' ');
}

function memberViews(views: string[]): string {
  return [...new Set(views)].map((view) => view.replace(/_/g, ' ')).join(', ');
}

export function PhysicalDefectSelector({
  physicalComicId,
  auditCase,
  proposal,
  actorId,
}: PhysicalDefectSelectorProps) {
  const [graph, setGraph] = useState<PhysicalDefectGraph | null>(null);
  const [syncSummary, setSyncSummary] = useState(emptySummary);
  const [pendingTarget, setPendingTarget] = useState<string | null>(null);
  const [familyResolution, setFamilyResolution] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function loadLocalGraph() {
    setGraph(await getPhysicalDefectGraph(physicalComicId));
  }

  useEffect(() => {
    let mounted = true;
    setGraph(null);
    setPendingTarget(null);
    setFamilyResolution('');
    void getPhysicalDefectGraph(physicalComicId).then((next) => { if (mounted) setGraph(next); });
    void refreshPhysicalDefectGraph(physicalComicId)
      .then(() => getPhysicalDefectGraph(physicalComicId))
      .then((next) => { if (mounted) setGraph(next); })
      .catch(() => undefined);
    const unsubscribe = subscribePhysicalDefectSync((summary) => {
      if (!mounted) return;
      setSyncSummary(summary);
      void getPhysicalDefectGraph(physicalComicId).then((next) => { if (mounted) setGraph(next); });
    });
    startPhysicalDefectSyncService();
    return () => {
      mounted = false;
      unsubscribe();
      stopPhysicalDefectSyncService();
    };
  }, [physicalComicId]);

  useEffect(() => {
    setPendingTarget(null);
    setFamilyResolution('');
    setError(null);
  }, [auditCase.id, proposal.id]);

  const observation = useMemo(() => {
    if (!graph) return undefined;
    return [...graph.instances.flatMap((instance) => instance.observations), ...graph.needs_review]
      .find((item) => item.audit_session_id === auditCase.id && item.proposal_id === proposal.id);
  }, [auditCase.id, graph, proposal.id]);
  const instances = useMemo(
    () => orderPhysicalDefectInstances(graph?.instances ?? [], proposal.family),
    [graph?.instances, proposal.family],
  );
  const currentValue = observation?.membership_state === 'needs_review'
    ? MARK_PHYSICAL_DEFECT_REVIEW
    : observation?.physical_defect_id ?? '';
  const crossFamilyTarget = pendingTarget
    ? instances.find((instance) => instance.physical_defect_id === pendingTarget)
    : undefined;
  const resolutionFamilies = crossFamilyTarget
    ? [...new Set([crossFamilyTarget.canonical_family, proposal.family])]
    : [];

  async function apply(target: string, resolution?: string) {
    setBusy(true);
    setError(null);
    try {
      setGraph(await applyPhysicalDefectSelection({
        physicalComicId,
        auditCase,
        proposal,
        actorId,
        target,
        canonicalFamilyResolution: resolution,
      }));
      setPendingTarget(null);
      setFamilyResolution('');
      void processPhysicalDefectSyncQueue();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
      await loadLocalGraph();
    } finally {
      setBusy(false);
    }
  }

  async function handleSelection(target: string) {
    const selected = instances.find((instance) => instance.physical_defect_id === target);
    if (selected && selected.canonical_family !== proposal.family) {
      setPendingTarget(target);
      setFamilyResolution('');
      return;
    }
    await apply(target);
  }

  return (
    <div className="audit-field" data-testid="physical-defect-selector">
      <label htmlFor="audit-physical-defect">Physical defect</label>
      <select
        className="audit-select"
        disabled={busy || !graph}
        id="audit-physical-defect"
        onChange={(event) => void handleSelection(event.target.value)}
        value={pendingTarget ?? currentValue}
      >
        <option disabled value="">Choose a physical defect</option>
        {instances.map((instance) => (
          <option key={instance.physical_defect_id} value={instance.physical_defect_id}>
            {instance.display_label} · {memberViews(instance.observations.map((item) => item.view)) || 'no views'}
            {instance.book_severity ? ` · severity ${instance.book_severity}` : ''}
            {` · ${instance.link_status}`}
            {instance.canonical_family !== proposal.family ? ` · ${formatFamily(instance.canonical_family)}` : ''}
          </option>
        ))}
        <option value={CREATE_PHYSICAL_DEFECT}>Create new physical defect</option>
        <option value={MARK_PHYSICAL_DEFECT_REVIEW}>Needs link review</option>
      </select>

      {crossFamilyTarget && (
        <div className="audit-readonly-note compact" data-testid="physical-defect-family-resolution">
          <p>
            This links {formatFamily(proposal.family)} evidence to {crossFamilyTarget.display_label}, currently
            {' '}{formatFamily(crossFamilyTarget.canonical_family)}. Choose the canonical family explicitly.
          </p>
          <select
            aria-label="Canonical physical defect family"
            className="audit-select"
            onChange={(event) => setFamilyResolution(event.target.value)}
            value={familyResolution}
          >
            <option disabled value="">Choose canonical family</option>
            {resolutionFamilies.map((family) => <option key={family} value={family}>{formatFamily(family)}</option>)}
          </select>
          <div className="audit-button-row two">
            <button className="audit-button" onClick={() => { setPendingTarget(null); setFamilyResolution(''); }} type="button">
              Cancel
            </button>
            <button
              className="audit-button success"
              disabled={!familyResolution || busy}
              onClick={() => void apply(crossFamilyTarget.physical_defect_id, familyResolution)}
              type="button"
            >
              Confirm link
            </button>
          </div>
        </div>
      )}

      <p className="audit-subtitle">
        Groups the same physical defect across views for audit and training truth. It does not change the grade.
        {syncSummary.failed > 0
          ? ` ${syncSummary.failed} change${syncSummary.failed === 1 ? '' : 's'} waiting to retry.`
          : syncSummary.total > 0
            ? ` ${syncSummary.total} change${syncSummary.total === 1 ? '' : 's'} queued.`
            : ''}
      </p>
      {error && <div className="capture-queue-error" role="alert">{error}</div>}
    </div>
  );
}
