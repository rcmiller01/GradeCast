import { describe, expect, it } from 'vitest';
import { createActiveClock } from './activeTime';

// How long a tester is at work on an audit (alpha plan M2.2): the time between touches, with a long pause cut short.

describe('the active clock', () => {
  it('counts the time between touches and cuts a long pause to half a minute', () => {
    let now = 1_000_000;
    const clock = createActiveClock(0, { now: () => now });
    clock.touch();                       // the first touch starts the count
    expect(clock.seconds()).toBe(0);
    now += 4_000; clock.touch();
    now += 12_000; clock.touch();
    expect(clock.seconds()).toBe(16);
    now += 10 * 60_000; clock.touch();   // went to make tea
    expect(clock.seconds()).toBe(46);
  });

  it('carries on from the time already spent', () => {
    let now = 0;
    const clock = createActiveClock(125, { now: () => now });
    clock.touch(); now += 5_000; clock.touch();
    expect(clock.seconds()).toBe(130);
  });

  it('never runs backwards when the device clock does', () => {
    let now = 50_000;
    const clock = createActiveClock(10, { now: () => now });
    clock.touch(); now -= 20_000; clock.touch(); now += 3_000; clock.touch();
    expect(clock.seconds()).toBe(13);
  });
});
