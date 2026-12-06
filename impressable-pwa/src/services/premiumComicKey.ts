/** The comic key a premium job is saved under: "<title>_#<issue>", with "unknown" for a missing part. */
export function premiumComicKey(title: string, issue: string): string {
  return `${title || 'unknown'}_#${issue || 'unknown'}`;
}
