import { authFetchJson } from '../api/apiClient';

export interface RetakeIssue {
  slot: string; verdict: 'warn' | 'block'; reasons: string[]; asset_id: string; sha256: string;
}
export interface RetakePlan {
  plan_id: string; plan_hash: string; status: 'available' | 'started' | 'completed';
  submission_id: string; source_job_id: string; current_policy_version: string;
  required_block_slots: string[]; warning_slots: string[]; selected_slots: string[];
  kept_slots: string[]; issues: RetakeIssue[]; child_job_id?: string | null;
  slot_plan: { slots: Array<{ id: string; guide?: { title?: string; body?: string } }> };
}

export function readRetakePlan(submission: string, job: string): Promise<RetakePlan> {
  return authFetchJson(`/capture-submissions/${encodeURIComponent(submission)}/retake-plan?job_id=${encodeURIComponent(job)}`, { cache: 'no-store' });
}

export function beginRetakePlan(plan: RetakePlan, warningSlots: string[]): Promise<RetakePlan> {
  return authFetchJson(`/capture-submissions/${encodeURIComponent(plan.submission_id)}/retake-plan:begin`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source_job_id: plan.source_job_id, selected_warning_slots: warningSlots }),
  });
}

export function relaunchCurrentPhotos(plan: RetakePlan, acknowledgeWarnings: boolean): Promise<unknown> {
  if (plan.required_block_slots.length) throw new Error('Retake the blocked views first.');
  if (plan.warning_slots.length && !acknowledgeWarnings) throw new Error('Review and accept the current warnings first.');
  const acknowledgments = Object.fromEntries(plan.issues.filter(issue => issue.verdict === 'warn').map(issue => [issue.slot, {
    sha256: issue.sha256, policy_version: plan.current_policy_version,
  }]));
  return authFetchJson(`/capture-submissions/jobs/${encodeURIComponent(plan.source_job_id)}/retry`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ recheck_current_quality: true, acknowledged_warnings: acknowledgments }),
  });
}

export const captureSlotLabel = (slot: string): string => slot.replace(/_/g, ' ').replace(/^./, letter => letter.toUpperCase());
