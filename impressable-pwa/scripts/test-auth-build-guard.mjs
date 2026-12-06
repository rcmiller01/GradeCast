// A real `vite build` with the project's own guard plugin (alpha plan M1.7): a build without the
// strict flags fails, a strict build and an explicit development build go through.
// Run: node --test scripts/test-auth-build-guard.mjs
import assert from 'node:assert/strict';
import { mkdtemp, writeFile, rm, realpath } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { build, loadConfigFromFile } from 'vite';

const FLAGS = ['VITE_APP_ENV', 'VITE_ENVIRONMENT', 'VITE_BETA_AUTH_STRICT', 'VITE_ALLOW_DEV_AUTH_FALLBACKS', 'VITE_ALLOW_X_USER_ID_AUTH'];
const STRICT = { VITE_BETA_AUTH_STRICT: 'true', VITE_ALLOW_DEV_AUTH_FALLBACKS: 'false', VITE_ALLOW_X_USER_ID_AUTH: 'false' };

async function buildWith(t, env) {
    const root = await realpath(await mkdtemp(path.join(tmpdir(), 'auth-build-guard-')));
    t.after(() => rm(root, { recursive: true, force: true }));
    await writeFile(path.join(root, 'index.html'), '<script type="module" src="/entry.js"></script>');
    await writeFile(path.join(root, 'entry.js'), 'console.log("synthetic");');
    const saved = Object.fromEntries(FLAGS.map(name => [name, process.env[name]]));
    for (const name of FLAGS) delete process.env[name];
    Object.assign(process.env, env);
    try {
        const loaded = await loadConfigFromFile({ command: 'build', mode: 'production' });
        const guard = loaded.config.plugins.find(plugin => plugin?.name === 'refuse-build-without-strict-sign-in');
        assert.ok(guard, 'vite.config.ts has the sign-in build guard');
        return await build({ configFile: false, root, envDir: root, publicDir: false, logLevel: 'silent',
            plugins: [guard], build: { outDir: 'output' } });
    } finally {
        for (const name of FLAGS) { if (saved[name] === undefined) delete process.env[name]; else process.env[name] = saved[name]; }
    }
}

test('a build with no flags at all fails', async t => {
    await assert.rejects(buildWith(t, {}), /VITE_APP_ENV is not set/);
});

test('a deployed build without the strict flags fails and names each one', async t => {
    await assert.rejects(buildWith(t, { VITE_APP_ENV: 'beta' }),
        error => ['VITE_BETA_AUTH_STRICT', 'VITE_ALLOW_DEV_AUTH_FALLBACKS', 'VITE_ALLOW_X_USER_ID_AUTH'].every(name => error.message.includes(name)));
    await assert.rejects(buildWith(t, { VITE_APP_ENV: 'staging', ...STRICT, VITE_ALLOW_DEV_AUTH_FALLBACKS: 'true' }), /VITE_ALLOW_DEV_AUTH_FALLBACKS/);
    await assert.rejects(buildWith(t, { VITE_APP_ENV: 'production', VITE_BETA_AUTH_STRICT: 'true' }), /VITE_ALLOW_X_USER_ID_AUTH/);
});

test('a strict build goes through', async t => {
    await buildWith(t, { VITE_APP_ENV: 'beta', ...STRICT });
    await buildWith(t, { VITE_APP_ENV: 'production', ...STRICT });
});

test('an explicit development build goes through', async t => {
    await buildWith(t, { VITE_APP_ENV: 'development' });
});

test('the flags are also read from the build folder\'s .env file', async t => {
    const root = await realpath(await mkdtemp(path.join(tmpdir(), 'auth-build-guard-env-')));
    t.after(() => rm(root, { recursive: true, force: true }));
    await writeFile(path.join(root, 'index.html'), '<script type="module" src="/entry.js"></script>');
    await writeFile(path.join(root, 'entry.js'), 'console.log("synthetic");');
    await writeFile(path.join(root, '.env'), 'VITE_APP_ENV=beta\nVITE_BETA_AUTH_STRICT=false\n');
    const saved = Object.fromEntries(FLAGS.map(name => [name, process.env[name]]));
    for (const name of FLAGS) delete process.env[name];
    try {
        const loaded = await loadConfigFromFile({ command: 'build', mode: 'production' });
        const guard = loaded.config.plugins.find(plugin => plugin?.name === 'refuse-build-without-strict-sign-in');
        assert.ok(guard);
        await assert.rejects(build({ configFile: false, root, envDir: root, publicDir: false, logLevel: 'silent',
            plugins: [guard], build: { outDir: 'output' } }), /VITE_BETA_AUTH_STRICT/);
    } finally {
        for (const name of FLAGS) { if (saved[name] !== undefined) process.env[name] = saved[name]; }
    }
});
