import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import { VitePWA } from 'vite-plugin-pwa'
import path from 'node:path'
import { access, cp, mkdir, readFile } from 'node:fs/promises'
import type { Plugin, ResolvedConfig } from 'vite'
import { authBuildProblems, strictAuth } from './src/auth/authProfile'

// Only images the app shows: the service worker caches every one of these on the visitor's device.
// Three left over from the old landing page (4.8 MB, one of them the old logo) were dropped in M2.12.
const APPROVED_PUBLIC_IMAGE_ASSETS = [
    'pwa-192x192.png',
    'pwa-512x512.png',
] as const

async function assertBuildAsset(dist: string, assetPath: string): Promise<void> {
    const pathname = new URL(assetPath, 'https://build.local').pathname
    const relativePath = pathname.replace(/^\/+/, '')
    if (!relativePath || relativePath.startsWith('..')) {
        throw new Error(`Unsafe or empty build asset path: ${assetPath}`)
    }
    await access(path.resolve(dist, relativePath))
}

function copyAndVerifyApprovedPublicAssets(): Plugin {
    let config: ResolvedConfig
    return {
        name: 'copy-and-verify-approved-public-assets',
        apply: 'build',
        configResolved(resolved) { config = resolved },
        // writeBundle only runs after a successful emit. closeBundle also runs
        // after build failures and can mask the original Rollup error. Copy
        // before the PWA closeBundle hook scans assets for its service worker.
        writeBundle: {
            order: 'post',
            sequential: true,
            async handler() {
                const dist = path.resolve(config.root, config.build.outDir)
                const source = path.resolve(config.root, 'public/images')
                const destination = path.join(dist, 'images')
                await mkdir(destination, { recursive: true })
                await Promise.all(
                    APPROVED_PUBLIC_IMAGE_ASSETS.map((asset) =>
                        cp(
                            path.join(source, asset),
                            path.join(destination, asset),
                            { force: true },
                        ),
                    ),
                )

                const indexHtml = await readFile(path.join(dist, 'index.html'), 'utf8')
                const manifest = JSON.parse(
                    await readFile(path.join(dist, 'manifest.webmanifest'), 'utf8'),
                ) as { icons?: Array<{ src?: string }> }
                const indexAssets = Array.from(
                    indexHtml.matchAll(/(?:href|src)=["']([^"']+)["']/g),
                    (match) => match[1],
                ).filter((asset) =>
                    asset.startsWith('/') && !asset.startsWith('//'),
                )
                const manifestAssets = (manifest.icons ?? [])
                    .map((icon) => icon.src)
                    .filter((src): src is string => Boolean(src))

                await Promise.all(
                    [...new Set([...indexAssets, ...manifestAssets])].map((asset) => assertBuildAsset(dist, asset)),
                )
            },
        },
    }
}

// https://vite.dev/config/
// A build must say what it is for, and a deployed build must carry the strict sign-in settings
// (alpha plan M1.7). Without this a build with missing flags shipped with development sign-in.
// The settings are read the way the bundle will see them: .env files, then the process environment.
function refuseBuildWithoutStrictSignIn(): Plugin {
    return {
        name: 'refuse-build-without-strict-sign-in',
        apply: 'build',
        configResolved(resolved) {
            const env = loadEnv(resolved.mode, resolved.envDir || resolved.root, 'VITE_')
            const problems = authBuildProblems(env)
            if (problems.length) {
                throw new Error(
                    'This build was refused because its sign-in settings are missing or contradict each other:\n  - '
                    + problems.join('\n  - ')
                    + '\nA deployed build needs VITE_APP_ENV=beta (or production), VITE_BETA_AUTH_STRICT=true, '
                    + 'VITE_ALLOW_DEV_AUTH_FALLBACKS=false and VITE_ALLOW_X_USER_ID_AUTH=false. '
                    + 'A local build needs VITE_APP_ENV=development.',
                )
            }
            if (!strictAuth(env)) {
                resolved.logger.warn('\nThis is a DEVELOPMENT build: pages open without sign-in. Never deploy it.\n')
            }
        },
    }
}

export default defineConfig({
    // public/audit-imports is a local, ignored audit workspace. Never copy the
    // whole public tree into a deployable bundle; copy only approved UI assets.
    publicDir: false,
    plugins: [
        refuseBuildWithoutStrictSignIn(),
        react(),
        VitePWA({
            registerType: 'autoUpdate',
            manifest: {
                name: 'GradeCast',
                short_name: 'GradeCast',
                description: 'AI-powered comic book grading and collection management',
                theme_color: '#05070d',
                start_url: '/audit-queue',
                icons: [
                    {
                        src: '/images/pwa-192x192.png',
                        sizes: '192x192',
                        type: 'image/png',
                        purpose: 'any maskable'
                    },
                    {
                        src: '/images/pwa-512x512.png',
                        sizes: '512x512',
                        type: 'image/png',
                        purpose: 'any maskable'
                    }
                ]
            },
            workbox: {
                skipWaiting: true,
                clientsClaim: true,
                cleanupOutdatedCaches: true,
                navigateFallback: null,
                // Keep hashed assets cacheable, but never precache the app shell.
                globPatterns: ['**/*.{js,css,ico,png,svg}'],
                maximumFileSizeToCacheInBytes: 3 * 1024 * 1024 // 3 MB
            }
        }),
        copyAndVerifyApprovedPublicAssets(),
    ],
    server: {
        port: Number(process.env.PORT) || 5173,
        strictPort: !process.env.PORT,
        fs: {
            allow: [path.resolve(__dirname, '..')]
        },
        proxy: {
            // Proxy API requests to the backend server
            '/api': {
                target: 'http://localhost:5031',
                changeOrigin: true,
                secure: false,
                rewrite: (proxyPath) => proxyPath.replace(/^\/api/, ''),
            }
        }
    }
})
