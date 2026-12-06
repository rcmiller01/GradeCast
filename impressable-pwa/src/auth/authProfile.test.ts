// Which sign-in mode a build gets (alpha plan M1.7). Before this, a build named "staging", or a
// production bundle with no name at all, quietly ran with development sign-in: no token needed to
// open a protected page, and the app sent an X-User-Id header instead of proving who it was.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { authBuildProblems, devAuthFallback, devUserHeader, strictAuth } from './authProfile';

const strictFlags = { VITE_BETA_AUTH_STRICT: 'true', VITE_ALLOW_DEV_AUTH_FALLBACKS: 'false', VITE_ALLOW_X_USER_ID_AUTH: 'false' };
afterEach(() => vi.unstubAllEnvs());

describe('at run time', () => {
  it('is strict for every build that is not explicitly a development build', () => {
    for (const name of ['beta', 'production', 'prod', 'staging', 'preview', 'qa', 'Production', 'anything-else']) {
      expect(strictAuth({ VITE_APP_ENV: name }), name).toBe(true);
      expect(devAuthFallback({ VITE_APP_ENV: name, VITE_ALLOW_DEV_AUTH_FALLBACKS: 'true' }), name).toBe(false);
      expect(devUserHeader({ VITE_APP_ENV: name, VITE_ALLOW_X_USER_ID_AUTH: 'true' }), name).toBe(false);
    }
  });

  it('is strict for a built bundle that was given no name', () => {
    expect(strictAuth({ DEV: false })).toBe(true);
    expect(strictAuth({ DEV: false, VITE_APP_ENV: '' })).toBe(true);
    expect(devAuthFallback({ DEV: false })).toBe(false);
  });

  it('keeps development sign-in for the dev server and for a build explicitly named development', () => {
    for (const env of [{ DEV: true }, { DEV: false, VITE_APP_ENV: 'development' }, { VITE_APP_ENV: 'local' }, { VITE_ENVIRONMENT: 'dev' }]) {
      expect(strictAuth(env)).toBe(false);
      expect(devAuthFallback(env)).toBe(true);
      expect(devUserHeader(env)).toBe(true);
    }
    expect(devAuthFallback({ DEV: true, VITE_ALLOW_DEV_AUTH_FALLBACKS: 'false' })).toBe(false);
    expect(devUserHeader({ DEV: true, VITE_ALLOW_X_USER_ID_AUTH: 'false' })).toBe(false);
    expect(strictAuth({ DEV: true, VITE_BETA_AUTH_STRICT: 'true' })).toBe(true);      // strict can always be turned on
  });

  it('is what the app itself uses', async () => {
    vi.stubEnv('VITE_APP_ENV', 'staging');
    const mode = await import('./authMode');
    expect(mode.strictAuthEnabled()).toBe(true);
    expect(mode.devAuthFallbackAllowed()).toBe(false);
    expect(mode.devUserHeaderAllowed()).toBe(false);
    vi.stubEnv('VITE_APP_ENV', 'development');
    expect(mode.strictAuthEnabled()).toBe(false);
  });
});

describe('at build time', () => {
  it('refuses a build that does not say what it is for', () => {
    expect(authBuildProblems({})).toEqual([expect.stringContaining('VITE_APP_ENV is not set')]);
    expect(authBuildProblems({ VITE_APP_ENV: '', ...strictFlags })).toHaveLength(1);
  });

  it('refuses a deployed build unless all three strict flags are set the strict way', () => {
    expect(authBuildProblems({ VITE_APP_ENV: 'beta', ...strictFlags })).toEqual([]);
    expect(authBuildProblems({ VITE_APP_ENV: 'production', ...strictFlags })).toEqual([]);
    expect(authBuildProblems({ VITE_APP_ENV: 'staging', ...strictFlags })).toEqual([]);
    expect(authBuildProblems({ VITE_APP_ENV: 'beta' })).toHaveLength(3);                                   // none given
    expect(authBuildProblems({ VITE_APP_ENV: 'staging', ...strictFlags, VITE_BETA_AUTH_STRICT: 'false' }))
      .toEqual([expect.stringContaining('VITE_BETA_AUTH_STRICT')]);
    expect(authBuildProblems({ VITE_APP_ENV: 'beta', ...strictFlags, VITE_ALLOW_DEV_AUTH_FALLBACKS: 'true' }))
      .toEqual([expect.stringContaining('VITE_ALLOW_DEV_AUTH_FALLBACKS')]);
    expect(authBuildProblems({ VITE_APP_ENV: 'beta', ...strictFlags, VITE_ALLOW_X_USER_ID_AUTH: '' }))
      .toEqual([expect.stringContaining('VITE_ALLOW_X_USER_ID_AUTH')]);                                    // left empty
  });

  it('lets an explicit development build through', () => {
    expect(authBuildProblems({ VITE_APP_ENV: 'development' })).toEqual([]);
    expect(authBuildProblems({ VITE_APP_ENV: 'development', VITE_ALLOW_DEV_AUTH_FALLBACKS: 'true' })).toEqual([]);
  });
});
