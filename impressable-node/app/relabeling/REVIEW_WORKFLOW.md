# Family Review Workflow

This workflow is for pass-1 family review batches generated from prior detector or VLM outputs.

## Family States

- `gold_ready`: enough distinct images exist to run a 50-image gold review batch now.
- `seed_ready`: enough examples exist to start a seed set, but not enough for a full gold batch.
- `candidate_sparse`: there are some candidates, but coverage is still too thin to support confident family review at scale.
- `externally_needed`: internal sources are not enough; targeted external acquisition is justified.
- `family_hard_case`: the family has some coverage, but proposal quality or label consistency is the main problem rather than pure scarcity.

Current intended interpretation:

- `surface_wear` should be treated as `family_hard_case`.
- `foxing_aging` and `tape_restoration` should usually be treated as sparse-acquisition problems unless later diagnostics show otherwise.

## Reviewer Expectations

Every reviewed record should end in one of these states:

- `kept`
- `corrected_bbox`
- `removed_false_positive`
- `relabeled`
- `added_missing`

For completed records, fill:

- `final_annotation`
- `reviewer`
- `reviewed_at`
- `notes_freeform`

If `review_action` is `corrected_bbox`, also fill `corrected_bbox_xyxy`.

## Family Notes

### spine_defects

Active subtypes for pass1 review: **`spine_stress`** and **`spine_tick`** only.

- Box the visible defect, not the whole spine.
- Split adjacent ticks if they are visually distinct.
- Treat glare streaks, bindery texture, and art lines as hard negatives.

**`spine_issue` is the current structural-spine label.** Legacy `spine_split` rows should be normalized to `spine_issue` before premium training/eval. For this pass, do not newly label full-length spine separation from flat scans alone; mark uncertain structural splits `low_confidence_deferred` in `notes_freeform` and set `review_action` to `removed_false_positive`. These cases require angled spine photos and will be addressed in a separate targeted acquisition pass using books graded 1.0-4.0.

### corner_edge_wear

- Box only the damaged corner or edge segment.
- Keep corner naming consistent.
- If both crease and wear are visible, choose the dominant type and mention the secondary effect in notes.

### crease_fold_defects

- Box the crease or fold itself, not the entire affected cover quadrant.
- Distinguish long cover creases from short spine ticks.
- Non-color-break indents still count if they are visibly real.

### tear_chip_loss

- Box only the broken or missing paper area.
- Do not inflate the box to include clean margin.
- Distinguish structural paper breaks from fold shadows.

### stain_discoloration

- Prefer localized anomalies first.
- Distinguish spotting, moisture effects, and broad discoloration consistently.
- Printed yellow backgrounds and scanner tint shifts are common hard negatives.

### foxing_aging

- Use only for real age spotting or clearly separable aging patterns.
- Broad paper tone alone is not enough unless the pattern is clearly defect-like.
- Keep confidence conservative if the signal is weak.

### surface_wear

- This is a hard family. Only annotate where the surface anomaly is actually visible.
- Watch for glare, printed highlights, and distressed art effects.
- Lower `confidence_in_label` when reflection ambiguity is real.

### writing_markings

- Box only the written mark itself.
- Do not confuse printed text or art hatching with writing.
- Use `signature_unknown` when provenance is uncertain.

### tape_restoration

- Prefer explicit tape, residue, or restoration evidence.
- Weak staple irregularities should not be forced into this family.
- Treat this family as sparse until stronger candidate coverage exists.

### color_printing_defects

- Use for color loss, shift, fading, or clear print-production anomalies.
- Avoid mixing ordinary wear whitening into this bucket unless color production itself is affected.

## Merge Rules

- Never overwrite proposal batches in place.
- Merge reviewed batches into a separate `merged/` output.
- Completed duplicate reviews for the same candidate should be treated as conflicts and resolved intentionally.
- Validation issues should be reviewed before the merged batch is promoted into a training manifest.
