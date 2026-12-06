/** Theme preference: "system" (default, follows the OS), "dark" or "light". Saved per device only. */

export type ThemePreference = 'system' | 'dark' | 'light';

export const THEME_STORAGE_KEY = 'cg.theme';

const THEME_COLOR_FALLBACK = { dark: '#0f1215', light: '#f3f4f6' } as const;

export function readThemePreference(): ThemePreference {
  try {
    const value = localStorage.getItem(THEME_STORAGE_KEY);
    return value === 'dark' || value === 'light' ? value : 'system';
  } catch {
    return 'system';
  }
}

/** Sets or clears data-theme and keeps <meta name="theme-color"> in step with the active theme. */
export const THEME_CHANGED_EVENT = 'cg:theme-changed';

/** The theme actually in effect: an override if set, else the OS preference (Dark when unknown). */
export function resolvedTheme(): 'dark' | 'light' {
  const override = document.documentElement.dataset.theme;
  if (override === 'dark' || override === 'light') return override;
  const follows = document.documentElement.hasAttribute('data-follow-system');
  const prefersLight = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-color-scheme: light)').matches;
  return follows && prefersLight ? 'light' : 'dark';
}

export function applyThemePreference(preference: ThemePreference): void {
  const root = document.documentElement;
  if (preference === 'system') delete root.dataset.theme;
  else root.dataset.theme = preference;
  syncThemeColorMeta(preference);
  window.dispatchEvent(new Event(THEME_CHANGED_EVENT));
}

export function saveThemePreference(preference: ThemePreference): void {
  try {
    if (preference === 'system') localStorage.removeItem(THEME_STORAGE_KEY);
    else localStorage.setItem(THEME_STORAGE_KEY, preference);
  } catch {
    // Storage can be blocked (private window); the choice then lasts for this page only.
  }
  applyThemePreference(preference);
}

function syncThemeColorMeta(preference: ThemePreference): void {
  const metas = Array.from(document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]'));
  if (preference === 'system') {
    // Restore the media-query pair from index.html.
    metas.forEach((meta) => {
      const media = meta.getAttribute('data-media');
      if (media) meta.setAttribute('media', media);
    });
    return;
  }
  const color =
    getComputedStyle(document.documentElement).getPropertyValue('--surface-page').trim() ||
    THEME_COLOR_FALLBACK[preference];
  metas.forEach((meta, index) => {
    if (!meta.hasAttribute('data-media')) meta.setAttribute('data-media', meta.getAttribute('media') ?? '');
    // One meta stays active with the chosen colour; the rest are disabled by a never-matching media query.
    meta.setAttribute('media', index === 0 ? 'all' : 'not all');
    meta.setAttribute('content', color);
  });
}
