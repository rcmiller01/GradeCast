// The AI's note on a box, in plain words for the guided audit (15 Nov). Robert: "in the guided audit the vlm text can
// be extremely verbose ... summarize and clarify the source and notes". The node joins up to seven pipeline fields
// (audit_import._vlm_notes); live notes ran a median 1,131 characters, the longest 5,325. The samples below are live.
import { describe, expect, it } from 'vitest';
import { summarizeAiNote } from './aiNoteSummary';

const CORNER = `Slight corner rounding and tiny edge abrasion/indentation right at the bottom-right corner tip.; review=context=Image 1 shows the bottom-right page corner with slight edge unevenness and rounding compared to a crisp 90-degree cut., zoom=Image 2 confirms physical fiber softness and a small indentation along the edge immediately above the bottom-right corner point.
VLM verdict: confirm
VLM evidence: Slight corner rounding and tiny edge abrasion/indentation right at the bottom-right corner tip.
Slight blunting and a small nick or wear mark along the paper edge at the bottom-right corner (corner_wear, damage=yes)
Consensus: rfdetr, vlm`;

const CREASE = `Edge tear and step-cut indentation into the edge of the comic cover with an adjacent minor crease.; review=context=Image 1 shows the location along the right edge of the comic cover., zoom=Image 2 and the angled image 3 clearly confirm physical paper rupture and edge tear/notch rather than any color fading. [Jev read: damage_present (0.97); same_feature=0.87, family_only_dispute=0.73, judge_attributes_to_artifact=0.06, describer_claim_specific=0.96] Color-fading proposals require human QA; the judge verdict is retained for audit but excluded from automated grading.
VLM verdict: review_rebox_reclass
VLM evidence: Edge tear and step-cut indentation into the edge of the comic cover with an adjacent minor crease.
Edge tear and indentation along the outer edge where a shallow cut or tear occurs into the margin (tear_chip, damage=yes); Small bend/crease radiating slightly inward from the edge tear (crease_bend, damage=yes)
Consensus: rfdetr`;

const SPINE = `VLM corrected class from spine_stress to spine_issue. Color-breaking white stress line radiating from the spine edge into the dark printed artwork, visible also under angled light in Image 3.; review=context=Context confirms position directly on the spine fold of the book., zoom=Zoom shows physical paper fiber disruption and color break along the stress line.
VLM verdict: confirm
VLM evidence: Color-breaking white stress line radiating from the spine edge into the dark printed artwork, visible also under angled light in Image 3.
small spine stress tick with color breaking radiating from the spine fold into the black artwork, accompanied by minor paper wear at the spine edge (spine_issue, damage=yes)
Consensus: rfdetr, vlm`;

describe('the AI note in plain words', () => {
    it('says what the AI saw once, without the review context, the scores or the codes', () => {
        const corner = summarizeAiNote(CORNER);
        expect(corner.saw).toBe('Slight corner rounding and tiny edge abrasion/indentation right at the bottom-right corner tip.');
        expect(corner.verdict).toBe('The checker agreed this is damage.');
        expect(corner.foundBy).toBe('the damage finder and the AI checker');
        for (const s of [corner, summarizeAiNote(CREASE), summarizeAiNote(SPINE)]) {
            const shown = [s.saw, s.verdict, s.foundBy].join(' ');
            expect(shown).not.toMatch(/review=|context=|zoom=|Jev read|same_feature|damage=yes|VLM|rfdetr|Image \d|human QA/);
            expect(s.saw!.length).toBeLessThan(200);
        }
    });

    it('prefers the checker\'s own sentence, and drops the class correction the heading already shows', () => {
        expect(summarizeAiNote(CREASE).saw).toBe('Edge tear and step-cut indentation into the edge of the comic cover with an adjacent minor crease.');
        expect(summarizeAiNote(CREASE).verdict).toBe('The checker thinks the box or the kind of damage is off.');
        expect(summarizeAiNote(CREASE).foundBy).toBe('the damage finder');
        expect(summarizeAiNote(SPINE).saw)
            .toBe('Color-breaking white stress line radiating from the spine edge into the dark printed artwork, visible also under angled light.');
    });

    it('names every verdict and finder seen live in plain words', () => {
        const verdict = (code: string) => summarizeAiNote(`A mark.\nVLM verdict: ${code}`).verdict;
        expect(verdict('reject')).toBe('The checker thought this was not damage.');
        expect(verdict('abstain')).toBe('The checker could not tell.');
        expect(verdict('something_new')).toBeUndefined();
        const by = (sources: string) => summarizeAiNote(`A mark.\nConsensus: ${sources}`).foundBy;
        expect(by('yolo')).toBe('the older damage finder');
        expect(by('vlm, yolo')).toBe('the older damage finder and the AI checker');
        expect(by('detector, rfdetr, vlm')).toBe('the damage finder and the AI checker');
        expect(by('detector')).toBe('the damage finder');
    });

    it('handles the other shapes found across all 1,400 live notes', () => {
        // The checker arguing with its own passes: the describer's words say what is there.
        expect(summarizeAiNote(`Context-first reject undercounts the visible speckled discoloration as mere aging, but the irregular shape is a genuine defect; zoom pass correctly flags real damage but mislabels class since no tide-line is present.
VLM verdict: review_rebox_reclass
Small dark speckled spots on the unprinted margin (stain, damage=yes)
Consensus: yolo`).saw).toBe('Small dark speckled spots on the unprinted margin.');
        // A failed request, and a box merged before the checker saw it, in words.
        expect(summarizeAiNote(`VLM confirmation required but the judge produced no verdict: api error:peer closed connection without sending complete message body (incomplete chunked read).
VLM verdict: abstain
Consensus: yolo`)).toEqual({ saw: 'The checker gave no answer: its request failed.', verdict: 'The checker could not tell.', foundBy: 'the older damage finder' });
        expect(summarizeAiNote('Pre-VLM duplicate compactor merged this redundant same-view candidate into canonical candidate a334e85332.\nConsensus: rfdetr').saw)
            .toBe('Merged into another box that shows the same damage.');
        // The pictures the checker was shown, a family code, and a long description cut at a whole sentence.
        expect(summarizeAiNote('Tiny physical tear along the paper edge, confirmed clearly in the angled view (Image 3).\nVLM verdict: confirm').saw)
            .toBe('Tiny physical tear along the paper edge, confirmed clearly in the angled view.');
        expect(summarizeAiNote('Spotting on the margin, not water_damage.\nVLM verdict: confirm').saw).toBe('Spotting on the margin, not water damage.');
        const long = summarizeAiNote(`${'A small chip with slight material loss along the edge of the cover. '.repeat(5)}\nVLM verdict: confirm`).saw!;
        expect(long.length).toBeLessThanOrEqual(240);
        expect(long).toMatch(/^A small chip.*cover\.$/);
    });

    it('leaves a note it cannot read as it is', () => {
        expect(summarizeAiNote('Imported from grading pipeline.')).toEqual({ saw: 'Imported from grading pipeline.' });
        expect(summarizeAiNote('VLM judge attempted; no narrative note returned.')).toEqual({});
        expect(summarizeAiNote('')).toEqual({});
    });
});
