import { describe, expect, it } from 'vitest';

import { premiumComicKey } from './premiumComicKey';

// The key used to be `${title}_#${issue}` || 'unknown_#unknown': the template always holds "_#",
// so the fallback never applied and an untitled job got the key "_#".
describe('premiumComicKey', () => {
  it('joins the title and issue', () => {
    expect(premiumComicKey('Batman', '118')).toBe('Batman_#118');
  });

  it('says unknown for a missing part instead of leaving it empty', () => {
    expect(premiumComicKey('', '')).toBe('unknown_#unknown');
    expect(premiumComicKey('Batman', '')).toBe('Batman_#unknown');
    expect(premiumComicKey('', '118')).toBe('unknown_#118');
  });
});
