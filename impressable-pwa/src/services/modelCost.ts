// Money a comic costs on an account's own model key (alpha plan M2.10). The figures come from the
// server: an estimate before a comic is submitted (GET /account-settings/entitlement) and the measured
// cost after (the result's `cost`). The only money the web shows that it did not get from the tester.

/** What a comic is expected to cost, and where the figure comes from. */
export interface CostEstimate {
  low_usd: number; typical_usd: number; high_usd: number;
  /** `measured`: our own runs on the current models. `your_books`: this account's recent comics. */
  basis: 'measured' | 'your_books' | string;
  books: number;
}

/** What one graded comic used, and what it cost when it ran on the owner's key. */
export interface ModelCost {
  paid_by: 'you' | 'gradecast';
  cost_usd?: number; cost_complete?: boolean;
  calls: number;
  models: { model: string; providers: string[]; calls: number; cost_usd?: number }[];
}

/** Whose key the account's next comic runs on. */
export interface NextBook { paid_by: 'gradecast' | 'you' | 'nobody'; reason: string | null }

export function usd(value: number): string {
  return value > 0 && value < 0.005 ? 'less than $0.01' : `$${value.toFixed(2)}`;
}

/**
 * "about $1.40 (usually $0.97 to $2.18, measured on the current models)". Once the account has graded on
 * its own key, the figure is a running average of its own comics (Robert, 12 Nov): "about $0.62, what
 * your first comic on your own key cost", then "about $0.46 (the average of your last 4 comics, $0.30 to $0.62)".
 */
export function estimateWords(estimate: CostEstimate): string {
  if (estimate.basis === 'your_books' && estimate.books === 1)
    return `about ${usd(estimate.typical_usd)}, what your first comic on your own key cost`;
  if (estimate.basis === 'your_books')
    return `about ${usd(estimate.typical_usd)} (the average of your last ${estimate.books} comics, ${usd(estimate.low_usd)} to ${usd(estimate.high_usd)})`;
  return `about ${usd(estimate.typical_usd)} (usually ${usd(estimate.low_usd)} to ${usd(estimate.high_usd)}, measured on the current models)`;
}
