/**
 * How long a tester is at work on an audit (alpha plan M2.2).
 *
 * The clock adds the time between one touch and the next. A gap longer than the cap counts as the cap,
 * so a tester who walks away is not counted as working. It carries on from whatever was already spent,
 * and it never runs backwards if the device clock does.
 */
export interface ActiveClock {
  /** The tester did something: a press, a key, a scroll. */
  touch(): void;
  /** Whole seconds at work so far. */
  seconds(): number;
}

export const IDLE_CAP_MS = 30_000;

export function createActiveClock(startSeconds = 0, options: { idleCapMs?: number; now?: () => number } = {}): ActiveClock {
  const now = options.now ?? (() => Date.now());
  const cap = options.idleCapMs ?? IDLE_CAP_MS;
  let total = Math.max(0, startSeconds) * 1000;
  let last: number | null = null;
  return {
    touch() {
      const at = now();
      if (last !== null) total += Math.min(Math.max(0, at - last), cap);
      last = at;
    },
    seconds: () => Math.round(total / 1000),
  };
}
