import React from 'react'
import ReactDOM from 'react-dom/client'
import { registerSW } from 'virtual:pwa-register'
import App from './App'
import { applyThemePreference, readThemePreference } from './theme/theme'
import './index.css'
import './styles/design-system.css'
import './styles/slab-night.css'
import './styles/globals.css'
import './styles/route-migrations.css'

applyThemePreference(readThemePreference())

let updateServiceWorker: ((reloadPage?: boolean) => Promise<void>) | undefined;

async function disableServiceWorkerForDev(): Promise<void> {
    if (!('serviceWorker' in navigator)) return;

    const registrations = await navigator.serviceWorker.getRegistrations();
    await Promise.all(registrations.map((registration) => registration.unregister()));

    if ('caches' in window) {
        const cacheNames = await caches.keys();
        await Promise.all(
            cacheNames
                .filter((cacheName) =>
                    cacheName.includes('workbox') ||
                    cacheName.includes('precache') ||
                    cacheName === 'runtime',
                )
                .map((cacheName) => caches.delete(cacheName)),
        );
    }
}

if (import.meta.env.DEV) {
    void disableServiceWorkerForDev();
} else if ('serviceWorker' in navigator) {
    updateServiceWorker = registerSW({
        immediate: true,
        onNeedRefresh() {
            void updateServiceWorker?.(true);
        },
    });

    void navigator.serviceWorker.ready
        .then((registration) => registration.update())
        .catch(() => undefined);
}

ReactDOM.createRoot(document.getElementById('root') as HTMLElement).render(
    <React.StrictMode>
        <App />
    </React.StrictMode>,
)
