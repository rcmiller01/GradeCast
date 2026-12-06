// Key issues on a collection row (alpha plan M2.13). The node says which comics the Grand Comics
// Database's records show to be keys, and why (app/services/key_issues.py). GCD data is CC BY-SA 4.0,
// so wherever a key is shown the credit line is shown too.
import type { KeyIssue } from '../types/collection';

const KIND: Record<KeyIssue['kind'], string> = { first_appearance: '1st appearance', origin: 'Origin', death: 'Death' };
// Robert, 12 Nov: "Major Key 50+, Key 25+, Minor Key 10+", by how often the key's character appears in GCD.
const TIERS = ['major', 'key', 'minor'] as const;
const TIER_NAME: Record<(typeof TIERS)[number], string> = { major: 'Major key', key: 'Key', minor: 'Minor key' };

function keyIssueText(key: KeyIssue): string {
    const names = key.names.join(', ');
    return `${KIND[key.kind] ?? key.kind}: ${names}${key.more > 0 ? ` and ${key.more} more` : ''}`;
}

export function KeyIssueTags({ keys }: { keys?: KeyIssue[] }) {
    if (!keys?.length) return null;
    const tier = TIERS.find(name => keys.some(key => (key.tier ?? 'key') === name)) ?? 'key';     // the highest of its keys
    return <div className="collection-keys">
        <span className={`collection-tag collection-tag--key collection-tag--key-${tier}`}>{TIER_NAME[tier]}</span>
        <ul>{keys.map(key => <li key={key.kind}>{keyIssueText(key)}</li>)}</ul>
    </div>;
}

/** The credit GCD's licence asks for, once under a list that shows any key. */
export function KeyIssueCredit() {
    return <p className="collection-keys-credit" role="note" aria-label="Key issue source">
        Key issues adapted from Grand Comics Database (<a href="https://www.comics.org/" target="_blank" rel="noreferrer">comics.org</a>) data,{' '}
        <a href="https://creativecommons.org/licenses/by-sa/4.0/" target="_blank" rel="noreferrer">CC BY-SA 4.0</a>. A key is a first appearance, an origin or a death GCD records; teams, cameos and famous covers are not covered.
        A major key's character appears in 50 issues or more, a key's in 25 or more, a minor key's in 10 or more.
    </p>;
}
