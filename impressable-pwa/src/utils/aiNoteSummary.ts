// The AI's note on a box, in plain words for the guided audit (15 Nov). Robert: "in the guided audit the vlm text can
// be extremely verbose ... summarize and clarify the source and notes".
//
// The node writes the note by joining up to seven pipeline fields, one per line (impressable-node
// app/services/audit_import.py, _vlm_notes): the checker's description, "VLM verdict: ...", "VLM evidence: ...",
// "VLM box: ...", the describer's wording ("... (family, damage=yes)"), a clean-reference reason and
// "Consensus: ...". This reads that shape back. Nothing is invented: every word shown comes from the note, and the
// note itself is never changed (the page keeps it, unfolded on request).

export type AiNoteSummary = { saw?: string; verdict?: string; foundBy?: string };

const VERDICTS: Record<string, string> = {
    confirm: 'The checker agreed this is damage.',
    reject: 'The checker thought this was not damage.',
    review_rebox_reclass: 'The checker thinks the box or the kind of damage is off.',
    abstain: 'The checker could not tell.',
};

// In the order they are named. "detector" is how older imports name the current finder.
const FINDERS: [string, string][] = [
    ['rfdetr', 'the damage finder'], ['detector', 'the damage finder'], ['yolo', 'the older damage finder'], ['vlm', 'the AI checker'],
];

const EMPTY_NOTES = new Set(['VLM judge attempted; no narrative note returned.']);
const DESCRIBER_TAG = /\s*\([a-z_]+, damage=(?:yes|no|unsure)\)/g;
// What the AI saw is cut to whole sentences within this many characters; the full note keeps the rest.
const LONG_SENTENCE = 240;
// The checker arguing with its own two passes is about the pipeline, not the comic; the describer's words say what is there.
const ABOUT_ITS_PASSES = /context-first|zoom pass|cloud critic/i;

const NO_ANSWER = /judge produced no verdict|api[ _]error/i;

/** Whole sentences, as many as fit in the limit (at least one). */
function firstSentences(text: string, limit: number): string {
    if (text.length <= limit) return text;
    const sentences = text.split(/(?<=[.!?])\s+(?=[A-Z])/);
    let kept = sentences[0].trim();
    if (kept.length > limit * 1.5) return `${kept.slice(0, limit).replace(/\s+\S*$/, '')}…`;
    for (const next of sentences.slice(1)) {
        if ((kept + ' ' + next.trim()).length > limit) break;
        kept = `${kept} ${next.trim()}`;
    }
    return kept;
}

const MERGED = /duplicate compactor merged this/i;

function plain(text: string): string {
    if (NO_ANSWER.test(text) || MERGED.test(text)) return '';
    const cleaned = text
        .split(/(?<=[.!?]);\s+/)[0]                                          // the first of several joined readings
        .split('; review=')[0]                                              // the checker's look at context and zoom
        .replace(/\s*\[Jev read:[^\]]*\]/g, '')                              // the router's scores
        .replace(/\s*Color-fading proposals require human QA[^\n]*/g, '')    // a pipeline rule, not about this box
        .replace(/Cloud critic saw possible physical damage; routed to review instead of auto-confirming from a non-primary visual judge\.\s*/g, '')
        .replace(/^VLM corrected class from \S+ to \S+\.\s*/, '')            // the heading already names the kind
        .replace(/^VLM (?:rejected|confirmed|accepted|verdict|note):\s*/i, '')   // a code; the verdict line says it in words
        .replace(/\s*\(\s*image \d+[^)]*\)/gi, '')                         // "(Image 3)": the pictures the checker was shown
        .replace(/\s+(?:in|on|from|of)\s+(?:both\s+)?(?:the\s+)?(?:angled\s+)?image \d+(?:\s+and\s+image \d+)?/gi, '')
        .replace(DESCRIBER_TAG, '')
        .replace(/\b([a-z]+)_([a-z]+)(?:_([a-z]+))?\b/g, (_m, a, b, c) => [a, b, c].filter(Boolean).join(' ')) // water_damage -> water damage
        .replace(/\s+/g, ' ')
        .trim();
    if (!cleaned) return '';
    return firstSentences(/[.!?]$/.test(cleaned) ? cleaned : `${cleaned}.`, LONG_SENTENCE);
}

function listOf(names: string[]): string {
    if (names.length < 2) return names[0] ?? '';
    return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
}

export function summarizeAiNote(note: string | undefined | null): AiNoteSummary {
    const text = (note ?? '').trim();
    if (!text || EMPTY_NOTES.has(text)) return {};

    let verdictCode: string | undefined;
    let evidence: string | undefined;
    let sources: string[] = [];
    const free: { line: string; beforeVerdict: boolean }[] = [];
    for (const raw of text.split('\n')) {
        const line = raw.trim();
        if (!line) continue;
        if (line.startsWith('VLM verdict:')) verdictCode = line.slice('VLM verdict:'.length).trim();
        else if (line.startsWith('VLM evidence:')) evidence = line.slice('VLM evidence:'.length).trim();
        else if (line.startsWith('VLM box:')) continue;
        else if (line.startsWith('Consensus:')) sources = line.slice('Consensus:'.length).split(',').map(s => s.trim()).filter(Boolean);
        else free.push({ line, beforeVerdict: verdictCode === undefined });
    }

    const own = free.find(f => f.beforeVerdict && !/damage=(?:yes|no|unsure)\)/.test(f.line))?.line ?? evidence;
    const describer = free.find(f => /damage=(?:yes|no|unsure)\)/.test(f.line))?.line;
    const ownPlain = own ? plain(own) : '';
    const describerPlain = describer ? plain(describer) : '';
    let saw = ownPlain || describerPlain;
    if (describerPlain && ABOUT_ITS_PASSES.test(ownPlain)) saw = describerPlain;
    if (!saw && free.length) saw = plain(free[0].line);
    if (!saw && NO_ANSWER.test(text)) saw = 'The checker gave no answer: its request failed.';
    if (!saw && MERGED.test(text)) saw = 'Merged into another box that shows the same damage.';

    const names: string[] = [];
    for (const source of sources) {
        const known = FINDERS.find(([code]) => code === source.toLowerCase())?.[1];
        const name = known ?? source;
        if (!names.includes(name)) names.push(name);
    }
    names.sort((a, b) => order(a) - order(b));

    const summary: AiNoteSummary = {};
    if (saw) summary.saw = saw;
    if (verdictCode && VERDICTS[verdictCode]) summary.verdict = VERDICTS[verdictCode];
    if (names.length) summary.foundBy = listOf(names);
    return summary;
}

function order(name: string): number {
    const index = FINDERS.findIndex(([, label]) => label === name);
    return index < 0 ? FINDERS.length : index;
}
