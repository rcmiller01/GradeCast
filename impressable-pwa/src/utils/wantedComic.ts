import type { WantedComic } from '../api/collectionApi';
import type { CatalogIssue } from '../storage/collectionWorkflowDB';

/**
 * A catalogue entry as a comic to want (alpha plan M2.5).
 *
 * In a catalogue result `year` is the year the series began (1963 for The Amazing Spider-Man #300),
 * so the issue's year is read from its publication date and left out when that is not known.
 */
export function wantedFromCatalog(issue: CatalogIssue): WantedComic {
    const comic: WantedComic = { title: issue.title, issueNumber: issue.issue_number, publisher: issue.publisher };
    const cameOut = /\b(1[89]\d\d|20\d\d)\b/.exec(issue.publication_date ?? '');
    if (cameOut) comic.year = Number(cameOut[1]);
    if (issue.variant) comic.variant = issue.variant;
    const number = Number(issue.gcd_id);
    if (Number.isInteger(number) && number > 0) comic.gcdIssueId = number;
    return comic;
}
