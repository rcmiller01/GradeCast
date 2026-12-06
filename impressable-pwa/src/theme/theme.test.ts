import { beforeEach, describe, expect, it } from 'vitest';
import { applyThemePreference, readThemePreference, saveThemePreference, THEME_STORAGE_KEY } from './theme';

beforeEach(() => {
  localStorage.clear();
  delete document.documentElement.dataset.theme;
  document.head.innerHTML =
    '<meta name="theme-color" content="#0f1215" media="(prefers-color-scheme: dark)">' +
    '<meta name="theme-color" content="#f3f4f6" media="(prefers-color-scheme: light)">';
});

describe('theme preference', () => {
  it('defaults to system', () => {
    expect(readThemePreference()).toBe('system');
  });

  it('saves an override per device and applies it', () => {
    saveThemePreference('light');
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('light');
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(readThemePreference()).toBe('light');
  });

  it('system clears the override and restores the theme-color media pair', () => {
    saveThemePreference('dark');
    saveThemePreference('system');
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
    expect(document.documentElement.dataset.theme).toBeUndefined();
    const medias = Array.from(document.querySelectorAll('meta[name="theme-color"]')).map((m) => m.getAttribute('media'));
    expect(medias).toEqual(['(prefers-color-scheme: dark)', '(prefers-color-scheme: light)']);
  });

  it('ignores an unknown stored value', () => {
    localStorage.setItem(THEME_STORAGE_KEY, 'sepia');
    expect(readThemePreference()).toBe('system');
    applyThemePreference(readThemePreference());
    expect(document.documentElement.dataset.theme).toBeUndefined();
  });
});
