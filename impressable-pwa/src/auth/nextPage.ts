// Where to go after signing in (alpha plan M2.3). A link in an email opens a page that needs
// sign-in; the page asked for travels to the sign-in page as ?next= and is followed afterwards.
// Only a page of this app is followed: anything the browser would read as another site is dropped,
// because the router hands a path it cannot push to the browser as a full navigation.

export function signInPath(asked: string, signIn = '/auth'): string {
  return `${signIn}?next=${encodeURIComponent(asked)}`;
}

export function pageAskedFor(next: string | null | undefined): string | null {
  if (!next || !next.startsWith('/')) return null;
  let url: URL;
  try { url = new URL(next, window.location.origin); } catch { return null; }
  if (url.origin !== window.location.origin) return null;          // "//host", "/\host", "/<tab>/host"
  if (url.pathname.startsWith('//')) return null;
  if (url.pathname === '/auth' || url.pathname.startsWith('/auth/')) return null;   // never back to sign-in
  return url.pathname + url.search + url.hash;                     // what the browser read, not what was typed
}
