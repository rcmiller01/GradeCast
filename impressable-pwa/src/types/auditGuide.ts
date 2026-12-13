import type { AttachmentState } from './audit';

/** What the audit shows beside each choice. Served with the review; it says what to look for, never what a band costs. */
export interface AuditGuideKind {
  label: string;
  measured_by: string;
  /** One description for each band, Trace to Severe. Absent for a kind that is a state (a detached cover). */
  descriptions?: string[];
  guidance?: string;
  band_state?: AttachmentState;
  states?: { id: AttachmentState; label: string }[];
  asks_colour_break: boolean;
  /** A counted kind (spine damage, counted as ticks): the highest count of each band but the last. The band comes
   *  from how many the box holds, so the tester is not asked for one. */
  count_bands?: number[];
  /** The kind it is graded as (spine damage is graded as ticks). */
  graded_as?: string;
}

export interface AuditGuide {
  version: string;
  bands: string[];
  check_by_eye: string[];
  /** The kinds a tester can choose, in the order to list them. */
  offered: string[];
  kinds: Record<string, AuditGuideKind>;
}
