// What comic a captured book is (alpha plan M2.7): what the cover was read as, and the owner's
// correction. The server keeps the correction beside the reading and uses it wherever the comic is
// named: the audit, the result, History and the collection entry.
import { authFetchJson } from '../api/apiClient';
import type { CatalogIssue } from '../storage/collectionWorkflowDB';

export interface ComicIdentity {
  title: string | null;
  issue_number: string | null;
  publisher: string | null;
  year: number | null;
  gcd_issue_id: number | null;
  /** "Amazing Spider-Man #300", or "Unidentified comic". */
  name: string;
  /** Who says so: the owner, the reading of the cover, or no one yet. */
  source: 'you' | 'cover' | 'none';
  /** What the cover was read as, when the owner's correction replaced it. */
  read: { title: string | null; issue_number: string | null } | null;
}

export interface IdentityCorrection {
  title: string;
  issue_number?: string;
  publisher?: string;
  year?: number;
  gcd_issue_id?: number;
}

export function correctIdentity(submissionId: string, correction: IdentityCorrection): Promise<ComicIdentity> {
  return authFetchJson<ComicIdentity>(`/capture-submissions/${encodeURIComponent(submissionId)}/identity`, {
    method: 'PUT', cache: 'no-store', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(correction),
  });
}

/** Search the Grand Comics Database by text. "Title #issue" is read as a title and an issue. */
export async function searchCatalogue(text: string): Promise<CatalogIssue[]> {
  const typed = text.trim();
  const match = typed.match(/^(.*?)\s+#([^#]+)$/);
  const params = new URLSearchParams({ query: match ? match[1].trim() : typed });
  if (match) params.set('issue_number', match[2].trim());
  const data = await authFetchJson<{ results: CatalogIssue[] }>(`/account-settings/gcd-search?${params}`);
  return data.results;
}
