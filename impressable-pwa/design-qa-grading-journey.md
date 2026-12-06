# WO-2026-07-23-B Design QA Addendum

Validated on the existing `/premium/job/:job_id` route with the checked-in
full and minimal workspace read-model fixtures. The development-only
`?fixture=full|minimal|pressing` selector makes these states reproducible
without a backend run and is removed from production by Vite's `DEV` branch.

## ROADMAP 2.1d comparison

| Contract row | Result | Evidence |
| --- | --- | --- |
| Visible grading journey | Satisfied | Five named steps render status only from read-model evidence. The minimal fixture yields partial/unavailable states, and Page quality remains a separate visible modality row. |
| Reference/mint comparison | Satisfied | The step completes only when clean-reference/DINO evidence is present. Copy describes recorded comparison evidence and makes no physical-mint inspection claim. |
| Condition assessment | Satisfied | Whole-book copy is template-composed from the grade band, ranked `worst_defects`, accepted counts, confidence, and pending review count. |
| Grader notes + severity | Satisfied | Accepted-defect cards use retained-view crops, structured bbox/location/geometry, severity, confidence, family lanes, and `worst_defects.grade_impact`. Free-form VLM text is never rendered. |
| Pressability explanation | Satisfied | The yellow GradeCast panel uses PressingAnalysis projection fields for likely pressable defect IDs, modeled grade-point range, and probability-weighted ROI/cost framing. A rendered-copy test rejects guarantee language and outcome claims. |

Grade confirmation mechanics remain out of scope. The UI shows complete only
when `audit_locked` is true; otherwise the step remains partial/pending.

## Screenshot set

- `design-qa-screenshots/grading-journey-desktop.png` — desktop condition and journey
- `design-qa-screenshots/grading-journey-desktop-evidence.png` — Page quality and evidence cards
- `design-qa-screenshots/grading-journey-desktop-pressability.png` — set-aside disclosure and pressing forecast
- `design-qa-screenshots/grading-journey-desktop-degraded.png` — partial/unavailable journey
- `design-qa-screenshots/grading-journey-desktop-page-quality-unavailable.png` — explicit missing page-quality modality
- `design-qa-screenshots/grading-journey-mobile-375-top.png` — 375 px condition summary
- `design-qa-screenshots/grading-journey-mobile-375.png` — 375 px journey cards

Visual checks passed for token-only color use, premium-only yellow on the
forecast panel, mono numerics, no horizontal overflow at 375 px, evidence crop
clipping, and no browser console errors.
