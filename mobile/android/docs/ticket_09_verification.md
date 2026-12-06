# Ticket 09 Verification: Audit / results screen

Date: 2026-08-23. Scope: `ui/results/` (real Audit screen), new
`collection/` package, matching tests, verification note only. No files in
`network/`, `auth/`, `session/`, `upload/`, `jobs/`, `camera/`,
`ui/capture/`, or `ui/progress/` were touched. No methods were added to
`ComicGraderApi`; all grade data comes from the opaque
`PremiumJobStatus.result` JsonObject already carried by ticket 08.

## What landed

- `ui/results/AuditModels.kt`:
  - `GradeProvenance`: the four provenance states with their display wording,
    traveling with the grade data (`ai` -> Graded, `ai_human_edited` ->
    Graded, user-adjusted, `self_graded` -> Self-graded, `certified` ->
    Certified). Unknown or absent wire values fall back to `ai`.
  - `AuditResult`: defensive parse of the served GradeReport projection
    (`current_grade`, `per_defect_attribution[]`
    {detection_id, defect_type, severity_band, points},
    `cap_absorptions[]` {category, absorbed_points}, `caps_applied[]`,
    `total_deduction`, views for per-photo status).
  - Reconciliation BY CONSTRUCTION: `displayedTotalDeduction` is always
    derived as sum(lines) minus sum(cap absorptions). The served total is
    checked against that derivation via `reconcilesWithServed()`, never
    trusted alone. `capBinding` flags when any cap actually absorbed points.
  - `gradeScaleColor()` bands numeric grades onto the reserved scale hues from
    `ui/theme/Theme.kt`. Those hues are used for nothing else.
- `ui/results/AuditScreen.kt`: Compose Audit screen. Grade in mono typography
  with its reserved hue; provenance wording directly under the grade;
  attributed defect lines each with a mono deduction figure; explicit cap-
  binding callout rows ("Cap binding: tape absorbed 0.90 pts") instead of any
  number distortion; a reconciliation warning row if the served total ever
  disagrees with the derived one; per-photo status rows; one teal Accept
  action. The screen computes no grade math of any kind.
- `ui/results/ResultsPlaceholderScreen.kt`: now delegates to `AuditScreen`
  when a result payload is present; degrades to a job-landing stub without
  one. Same public signature, so `ui/progress/` routing is unchanged.
- `collection/CollectionStore.kt`: Room-free v1 store (in-memory with optional
  JSON file persistence). `accept()` records an item with `owned=true` and the
  provenance wording saved verbatim alongside the grade.

## Test results

Full unit + compose suite from scratch: **109 tests, 0 failures**
(`./gradlew :app:testDebugUnitTest assembleDebug` green).

New tests:

- `AuditReconciliationTest` (6): uncapped fixture (0.6 + 0.2 + 0.1 = 0.90),
  capped fixture (3.5 + 0.8 gross minus 0.9 absorbed = 3.40) both reconcile;
  cap binding called out explicitly; a lying served total (0.4 vs 0.9) is
  detected and never trusted; missing served total still renders the derived
  value; zero absorption does not count as binding.
- `ProvenanceMappingTest` (4): the full four-state mapping table, wire value
  mapping, unknown/missing fallback to Graded, and wording survival into a
  saved record.
- `AuditScreenTest` (4, Robolectric compose): fixture payload renders grade,
  provenance wording "Graded, user-adjusted", derived total 3.40 with line
  deductions, the cap callout, per-photo status; Accept saves one owned
  Collection record carrying comicId, grade, provenance display, and the
  derived deduction.
- `CollectionStoreTest` (4): owned=true on accept, file-backed persistence
  across relaunch, accumulation, persisted JSON contains `"owned":true`.

## Rendered output vs PRD section 5 examples

| PRD requirement | Rendered behavior |
|---|---|
| "Audit renders: grade" | Mono `7.0` in reserved hue Grade8 |
| "defect list with attributed deductions" | `tape (severe)` `-3.50`, `spine_stress (moderate)` `-0.80` |
| "sum to the displayed total by construction" | Header shows `Total deduction` `3.40`, computed from the list, not read from the payload |
| "where a cap binds, the UI says so explicitly" | Callout: `Cap binding: tape absorbed 0.90 pts` |
| "provenance marking" | `Graded, user-adjusted` under the grade, saved verbatim into the Collection record |
| "per-photo status" | `front_flat analyzed`, `back_flat analyzed` |
| "accepts (auto-saves to Collection as owned)" | Single teal Accept button; tap stores `owned=true` locally |

No em dashes anywhere in this ticket's files.
