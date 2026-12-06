// Which sign-in mode a build gets, decided from its VITE_ settings (alpha plan M1.7).
//
// Strict sign-in means real tokens only. Development sign-in lets a page open with nobody signed in
// and sends an X-User-Id header instead of proving who the caller is; it exists for local work.
// The rule fails closed: a build is strict unless it is explicitly a development build. Before
// this, only the names "beta", "production" and "prod" were strict, so a build named "staging", or
// a production bundle given no name, ran with development sign-in.
//
// No browser or Vite APIs here: the app uses it at run time (authMode.ts) and vite.config.ts uses
// it to refuse a build whose settings are missing or contradict each other.

export type BuildEnv = Record<string, unknown>;

/** The only names that mean "this is not a deployed build". */
export const DEVELOPMENT_ENVIRONMENTS = ['development', 'dev', 'local', 'test'];
const TRUE_WORDS = ['1', 'true', 'yes', 'on'];
const given = (value: unknown): boolean => value !== undefined && value !== null && String(value).trim() !== '';

function flag(env: BuildEnv, name: string, fallback = false): boolean {
    return given(env[name]) ? TRUE_WORDS.includes(String(env[name]).trim().toLowerCase()) : fallback;
}

/** The name the build was given, if any. */
function givenName(env: BuildEnv): string | undefined {
    const name = [env.VITE_APP_ENV, env.VITE_ENVIRONMENT].find(given);
    return name === undefined ? undefined : String(name).trim().toLowerCase();
}

/** A build with no name counts as production. Only Vite's own dev server (DEV) counts as development. */
export function environmentName(env: BuildEnv): string {
    return givenName(env) ?? (env.DEV === true ? 'development' : 'production');
}

export function strictAuth(env: BuildEnv): boolean {
    return flag(env, 'VITE_BETA_AUTH_STRICT') || !DEVELOPMENT_ENVIRONMENTS.includes(environmentName(env));
}

/** May a protected page open with nobody signed in? Development only. */
export function devAuthFallback(env: BuildEnv): boolean {
    return !strictAuth(env) && flag(env, 'VITE_ALLOW_DEV_AUTH_FALLBACKS', true);
}

/** May the app send X-User-Id instead of a token? Development only. */
export function devUserHeader(env: BuildEnv): boolean {
    const fallbacks = devAuthFallback(env);
    return fallbacks && flag(env, 'VITE_ALLOW_X_USER_ID_AUTH', fallbacks);
}

/** Why `vite build` must refuse these settings. Empty when they are fine. */
export function authBuildProblems(env: BuildEnv): string[] {
    const name = givenName(env);
    if (name === undefined) {
        return ['VITE_APP_ENV is not set. Say what this build is for: development, beta or production.'];
    }
    if (DEVELOPMENT_ENVIRONMENTS.includes(name)) return [];
    const problems: string[] = [];
    if (!flag(env, 'VITE_BETA_AUTH_STRICT')) {
        problems.push(`VITE_BETA_AUTH_STRICT must be true for a "${name}" build.`);
    }
    for (const off of ['VITE_ALLOW_DEV_AUTH_FALLBACKS', 'VITE_ALLOW_X_USER_ID_AUTH']) {
        if (!given(env[off]) || flag(env, off)) problems.push(`${off} must be false for a "${name}" build.`);
    }
    return problems;
}
