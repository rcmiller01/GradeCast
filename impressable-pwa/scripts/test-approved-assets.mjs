import assert from 'node:assert/strict';
import { mkdtemp, mkdir, writeFile, readFile, readdir, rm, realpath } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { build, loadConfigFromFile } from 'vite';

const approved = ['pwa-192x192.png', 'pwa-512x512.png'];
const excluded = ['hero-landing.png', 'hero-robot.png', 'longbox-logo.png', 'private-capture.png'];
async function fixture(t, { broken = false, missingReference = false } = {}) {
    const root = await realpath(await mkdtemp(path.join(tmpdir(), 'approved-assets-')));
    t.after(() => rm(root, { recursive: true, force: true }));
    await mkdir(path.join(root, 'public/images'), { recursive: true });
    for (const asset of [...approved, ...excluded]) {
        await writeFile(path.join(root, 'public/images', asset), 'synthetic fixture');
    }
    await writeFile(path.join(root, 'index.html'), '<script type="module" src="/entry.js"></script>');
    await writeFile(path.join(root, 'entry.js'), broken ? 'import "./missing-source.js";' : 'console.log("synthetic");');
    const loaded = await loadConfigFromFile({ command: 'build', mode: 'production' });
    const plugin = loaded.config.plugins.find(p => p.name === 'copy-and-verify-approved-public-assets');
    assert.ok(plugin);
    const manifest = {
        name: 'synthetic-manifest',
        generateBundle() {
            this.emitFile({ type: 'asset', fileName: 'manifest.webmanifest', source: JSON.stringify({
                icons: [{ src: missingReference ? '/images/missing.png' : '/images/pwa-192x192.png' }],
            }) });
        },
    };
    return { root, run: () => build({ configFile: false, root, publicDir: false,
        logLevel: 'silent', plugins: [plugin, manifest], build: { outDir: 'output' } }) };
}

test('successful emit verifies references and copies only approved assets', async t => {
    const { root, run } = await fixture(t);
    await run();
    assert.deepEqual((await readdir(path.join(root, 'output/images'))).sort(), approved.sort());
    assert.match(await readFile(path.join(root, 'output/index.html'), 'utf8'), /assets/);
});

test('an unresolved source import remains the reported build error', async t => {
    const { run } = await fixture(t, { broken: true });
    await assert.rejects(run(), /missing-source\.js/);
});

test('a missing emitted asset still fails the approved-assets contract', async t => {
    const { run } = await fixture(t, { missingReference: true });
    await assert.rejects(run(), /missing\.png/);
});
